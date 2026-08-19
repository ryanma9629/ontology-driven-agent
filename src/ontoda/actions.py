"""Action support tables: audit log, approvals, idempotency (SPEC §13, ADR-0006).

- Audit: every action execution is recorded; write actions are mandatory
  (audited atomically via savepoints so failures are recorded too).
- Approvals: write actions denied by default create a pending approval
  request; a human approves/denies it, then the caller retries with the
  approval id.
- Idempotency: non-idempotent actions deduplicate on ``idempotency_key``.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

import sqlalchemy as sa

_AUDIT_DDL = """
CREATE TABLE IF NOT EXISTS ontoda.action_audit (
    id              BIGSERIAL PRIMARY KEY,
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant          TEXT NOT NULL DEFAULT 'default',
    concept         TEXT NOT NULL,
    action          TEXT NOT NULL,
    instance_key    TEXT,
    args_hash       TEXT NOT NULL,
    result_status   TEXT NOT NULL,
    idempotency_key TEXT,
    detail          TEXT
)
"""
_APPROVALS_DDL = """
CREATE TABLE IF NOT EXISTS ontoda.action_approvals (
    id            BIGSERIAL PRIMARY KEY,
    requested_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant        TEXT NOT NULL DEFAULT 'default',
    concept       TEXT NOT NULL,
    action        TEXT NOT NULL,
    instance_key  TEXT,
    args          JSONB NOT NULL,
    args_hash     TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending',
    decided_at    TIMESTAMPTZ,
    decided_by    TEXT
)
"""
_IDEMPOTENCY_DDL = """
CREATE TABLE IF NOT EXISTS ontoda.action_idempotency (
    idempotency_key TEXT PRIMARY KEY,
    response        JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def ensure_tables(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE SCHEMA IF NOT EXISTS ontoda"))
        conn.execute(sa.text(_AUDIT_DDL))
        conn.execute(sa.text(_APPROVALS_DDL))
        conn.execute(sa.text(_IDEMPOTENCY_DDL))


def args_hash(args: Optional[dict]) -> str:
    canonical = json.dumps(args or {}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# -- audit ---------------------------------------------------------------

def audit_started(
    conn: sa.Connection,
    *,
    tenant: str,
    concept: str,
    action: str,
    instance_key: Any,
    args_hash: str,
    idempotency_key: Optional[str],
) -> int:
    return conn.execute(
        sa.text(
            """
            INSERT INTO ontoda.action_audit
                (tenant, concept, action, instance_key, args_hash,
                 result_status, idempotency_key)
            VALUES (:t, :c, :a, :k, :h, 'started', :ik)
            RETURNING id
            """
        ),
        {
            "t": tenant,
            "c": concept,
            "a": action,
            "k": str(instance_key) if instance_key is not None else None,
            "h": args_hash,
            "ik": idempotency_key,
        },
    ).scalar_one()


def audit_finish(conn: sa.Connection, audit_id: int, status: str, detail: str) -> None:
    conn.execute(
        sa.text(
            "UPDATE ontoda.action_audit SET result_status = :s, detail = :d WHERE id = :id"
        ),
        {"s": status, "d": detail, "id": audit_id},
    )


def audit_best_effort(
    engine: sa.Engine,
    *,
    tenant: str,
    concept: str,
    action: str,
    instance_key: Any,
    args_hash: str,
    idempotency_key: Optional[str],
    status: str,
    detail: str,
) -> None:
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    """
                    INSERT INTO ontoda.action_audit
                        (tenant, concept, action, instance_key, args_hash,
                         result_status, idempotency_key, detail)
                    VALUES (:t, :c, :a, :k, :h, :s, :ik, :d)
                    """
                ),
                {
                    "t": tenant,
                    "c": concept,
                    "a": action,
                    "k": str(instance_key) if instance_key is not None else None,
                    "h": args_hash,
                    "s": status,
                    "ik": idempotency_key,
                    "d": detail,
                },
            )
    except Exception:  # audit must never break the action
        pass


# -- approvals -----------------------------------------------------------

def _approval_row(row: sa.Row) -> dict:
    return {
        "id": row[0],
        "requested_at": str(row[1]),
        "tenant": row[2],
        "concept": row[3],
        "action": row[4],
        "instance_key": row[5],
        "args": row[6],
        "args_hash": row[7],
        "status": row[8],
    }


def create_approval(
    engine: sa.Engine,
    *,
    tenant: str,
    concept: str,
    action: str,
    instance_key: Any,
    args: dict,
) -> int:
    with engine.begin() as conn:
        return conn.execute(
            sa.text(
                """
                INSERT INTO ontoda.action_approvals
                    (tenant, concept, action, instance_key, args, args_hash)
                VALUES (:t, :c, :a, :k, CAST(:args AS jsonb), :h)
                RETURNING id
                """
            ),
            {
                "t": tenant,
                "c": concept,
                "a": action,
                "k": str(instance_key) if instance_key is not None else None,
                "args": json.dumps(args, sort_keys=True),
                "h": args_hash(args),
            },
        ).scalar_one()


def find_pending_approval(
    engine: sa.Engine,
    *,
    tenant: str,
    concept: str,
    action: str,
    instance_key: Any,
    args_hash: str,
) -> Optional[dict]:
    with engine.connect() as conn:
        row = conn.execute(
            sa.text(
                """
                SELECT id, requested_at, tenant, concept, action, instance_key, args, args_hash, status
                FROM ontoda.action_approvals
                WHERE tenant = :t AND concept = :c AND action = :a
                  AND instance_key = :k AND args_hash = :h AND status = 'pending'
                ORDER BY id DESC LIMIT 1
                """
            ),
            {
                "t": tenant,
                "c": concept,
                "a": action,
                "k": str(instance_key) if instance_key is not None else None,
                "h": args_hash,
            },
        ).first()
    return _approval_row(row) if row is not None else None


def get_approval(engine: sa.Engine, approval_id: int) -> Optional[dict]:
    with engine.connect() as conn:
        row = conn.execute(
            sa.text(
                """
                SELECT id, requested_at, tenant, concept, action, instance_key, args, args_hash, status
                FROM ontoda.action_approvals WHERE id = :id
                """
            ),
            {"id": approval_id},
        ).first()
    return _approval_row(row) if row is not None else None


def list_approvals(engine: sa.Engine, status: Optional[str] = None) -> list[dict]:
    sql = (
        "SELECT id, requested_at, tenant, concept, action, instance_key, args, args_hash, status "
        "FROM ontoda.action_approvals"
    )
    params: dict = {}
    if status is not None:
        sql += " WHERE status = :status"
        params["status"] = status
    sql += " ORDER BY id"
    with engine.connect() as conn:
        rows = conn.execute(sa.text(sql), params).all()
    return [_approval_row(row) for row in rows]


def set_approval_status(
    engine: sa.Engine, approval_id: int, status: str, decided_by: Optional[str] = None
) -> bool:
    with engine.begin() as conn:
        result = conn.execute(
            sa.text(
                """
                UPDATE ontoda.action_approvals
                SET status = :s, decided_at = now(), decided_by = :by
                WHERE id = :id AND status = 'pending'
                """
            ),
            {"s": status, "by": decided_by, "id": approval_id},
        )
        return result.rowcount == 1


# -- idempotency ---------------------------------------------------------

def idempotency_get(engine: sa.Engine, key: str) -> Optional[dict]:
    with engine.connect() as conn:
        row = conn.execute(
            sa.text("SELECT response FROM ontoda.action_idempotency WHERE idempotency_key = :k"),
            {"k": key},
        ).scalar_one_or_none()
    return row


def idempotency_put(engine: sa.Engine, key: str, response: dict) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                INSERT INTO ontoda.action_idempotency (idempotency_key, response)
                VALUES (:k, CAST(:r AS jsonb))
                ON CONFLICT (idempotency_key) DO NOTHING
                """
            ),
            {"k": key, "r": json.dumps(response, sort_keys=True, default=str)},
        )
