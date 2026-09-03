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
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from ...errors import OdaError
from .binding import approval_fingerprint, has_valid_approval_binding, inspection_snapshot, utc
from .contracts import ActionActor, ActionInspection, ActionIntent, InvocationRecord, ResolvedAction
from .migrations import upgrade_action_metadata
from .validation import frozen_validation_contract, inspection_fingerprint, request_fingerprint

_AUDIT_DDL = """
CREATE TABLE IF NOT EXISTS oda.action_audit (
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
CREATE TABLE IF NOT EXISTS oda.action_approvals (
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
CREATE TABLE IF NOT EXISTS oda.action_idempotency (
    idempotency_key TEXT PRIMARY KEY,
    response        JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def ensure_tables(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE SCHEMA IF NOT EXISTS oda"))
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
            INSERT INTO oda.action_audit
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
            "UPDATE oda.action_audit SET result_status = :s, detail = :d WHERE id = :id"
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
                    INSERT INTO oda.action_audit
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
                INSERT INTO oda.action_approvals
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
                FROM oda.action_approvals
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
                FROM oda.action_approvals WHERE id = :id
                """
            ),
            {"id": approval_id},
        ).first()
    return _approval_row(row) if row is not None else None


def list_approvals(engine: sa.Engine, status: Optional[str] = None) -> list[dict]:
    sql = (
        "SELECT id, requested_at, tenant, concept, action, instance_key, args, args_hash, status "
        "FROM oda.action_approvals"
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
                UPDATE oda.action_approvals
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
            sa.text("SELECT response FROM oda.action_idempotency WHERE idempotency_key = :k"),
            {"k": key},
        ).scalar_one_or_none()
    return row


def idempotency_put(engine: sa.Engine, key: str, response: dict) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                INSERT INTO oda.action_idempotency (idempotency_key, response)
                VALUES (:k, CAST(:r AS jsonb))
                ON CONFLICT (idempotency_key) DO NOTHING
                """
            ),
            {"k": key, "r": json.dumps(response, sort_keys=True, default=str)},
        )


# -- durable invocation ledger (Action Service v1) -----------------------


def migrate_action_metadata(engine: sa.Engine) -> None:
    """Apply only the packaged Action-ledger migrations for *engine*."""
    upgrade_action_metadata(engine)


class InvocationStore:
    """Tenant- and owner-scoped durable Action invocation records.

    The legacy audit/approval helpers above remain temporarily for the old
    Action transport.  New lifecycle code must use this store instead.
    """

    def __init__(self, engine: sa.Engine) -> None:
        self._engine = engine

    @property
    def engine(self) -> sa.Engine:
        """The ledger and SQL business effects must share this exact bind."""
        return self._engine

    def reserve(
        self,
        intent: ActionIntent,
        inspection: ActionInspection | None = None,
        *,
        now: datetime | None = None,
    ) -> InvocationRecord:
        occurred_at = utc(now or datetime.now(timezone.utc))
        fingerprint = request_fingerprint(intent)
        table, events = _ledger_tables(self._engine)
        with self._engine.begin() as conn:
            existing = self._lookup_key_conn(conn, table, intent.actor, intent.idempotency_key)
            if existing is not None:
                return _replay_or_conflict(existing, fingerprint)
            invocation_id = uuid4()
            try:
                # SQLite's legacy transaction mode can commit an outermost
                # SAVEPOINT before the later binding/event writes. Its failed
                # INSERT does not abort the transaction, so no savepoint is
                # needed there. PostgreSQL needs one to recover a unique race.
                savepoint = nullcontext() if conn.dialect.name == "sqlite" else conn.begin_nested()
                with savepoint:
                    conn.execute(
                        sa.insert(table).values(
                            invocation_id=str(invocation_id),
                            tenant_id=intent.actor.tenant_id,
                            principal_id=intent.actor.principal_id,
                            concept=intent.resolved.concept,
                            action_name=intent.resolved.action_name,
                            provider_kind=intent.resolved.action.effect,
                            schema_ver=intent.resolved.schema_ver,
                            execution_ver=intent.resolved.execution_ver,
                            target_key=intent.target_key,
                            args=intent.args,
                            request_fingerprint=fingerprint,
                            idempotency_key=intent.idempotency_key,
                            status="prepared",
                            effect_state="not_started",
                            validation_contract=frozen_validation_contract(intent),
                            inspection=inspection_snapshot(inspection) if inspection else None,
                            inspection_fingerprint=inspection_fingerprint(inspection) if inspection else None,
                            inspected_at=occurred_at if inspection else None,
                            expires_at=occurred_at + timedelta(seconds=900),
                            created_at=occurred_at,
                            updated_at=occurred_at,
                        )
                    )
            except IntegrityError:
                existing = self._lookup_key_conn(conn, table, intent.actor, intent.idempotency_key)
                if existing is not None:
                    return _replay_or_conflict(existing, fingerprint)
                raise
            record = self._get_conn(conn, table, intent.actor, invocation_id)
            if inspection is not None:
                conn.execute(sa.update(table).where(table.c.invocation_id == str(invocation_id)).values(
                    approval_fingerprint=approval_fingerprint(record),
                ))
                record = self._get_conn(conn, table, intent.actor, invocation_id)
            self._append_event(
                conn,
                events,
                record,
                occurred_at,
                {"event": "reserved", "inspection_fingerprint": inspection_fingerprint(inspection) if inspection else None},
            )
            return record

    def lookup_key(self, actor: ActionActor, key: str) -> InvocationRecord | None:
        table, _ = _ledger_tables(self._engine)
        with self._engine.connect() as conn:
            return self._lookup_key_conn(conn, table, actor, key)

    def get(self, actor: ActionActor, invocation_id: UUID) -> InvocationRecord:
        table, _ = _ledger_tables(self._engine)
        with self._engine.connect() as conn:
            return self._get_conn(conn, table, actor, invocation_id)

    def mark_ready(self, actor: ActionActor, invocation_id: UUID, *, now: datetime | None = None) -> InvocationRecord:
        occurred_at = now or datetime.now(timezone.utc)
        table, events = _ledger_tables(self._engine)
        with self._engine.begin() as conn:
            result = conn.execute(
                sa.update(table)
                .where(
                    table.c.invocation_id == str(invocation_id),
                    table.c.tenant_id == actor.tenant_id,
                    table.c.principal_id == actor.principal_id,
                    table.c.status == "prepared",
                )
                .values(status="ready", updated_at=occurred_at)
            )
            if result.rowcount != 1:
                raise OdaError("conflict", "invocation cannot transition to ready")
            record = self._get_conn(conn, table, actor, invocation_id)
            self._append_event(conn, events, record, occurred_at, {"event": "ready"})
            return record

    def mark_pending(
        self, intent: ActionIntent, inspection: ActionInspection, *, now: datetime | None = None,
    ) -> InvocationRecord:
        """Reserve an invocation and require a separate trusted review decision."""
        if inspection.allowed is not True:
            raise OdaError("validation_error", "approval requires an allowed inspection")
        record = self.reserve(intent, inspection, now=now)
        if not has_valid_approval_binding(record):
            raise OdaError("conflict", "Action approval binding is missing or invalid; create a new invocation")
        occurred_at = utc(now or datetime.now(timezone.utc))
        table, events = _ledger_tables(self._engine)
        with self._engine.begin() as conn:
            if record.status in {"prepared", "pending_approval"} and record.expires_at <= occurred_at:
                return self._invalidate(conn, table, events, record, occurred_at, "expired", "approval_expired")
            if record.status == "pending_approval":
                return record
            result = conn.execute(
                sa.update(table)
                .where(
                    table.c.invocation_id == str(record.invocation_id), table.c.status == "prepared",
                    table.c.tenant_id == intent.actor.tenant_id,
                    table.c.principal_id == intent.actor.principal_id,
                    table.c.approval_fingerprint == record.approval_fingerprint,
                    table.c.expires_at > occurred_at,
                )
                .values(status="pending_approval", updated_at=occurred_at)
            )
            if result.rowcount != 1:
                current = self._get_conn(conn, table, record.actor, record.invocation_id)
                if current.status == "pending_approval" and current.approval_fingerprint == record.approval_fingerprint:
                    return current
                raise OdaError("conflict", "invocation cannot transition to pending approval")
            pending = self._get_conn(conn, table, record.actor, record.invocation_id)
            self._append_event(conn, events, pending, occurred_at, {"event": "pending_approval"})
            return pending

    def get_for_review(self, tenant_id: str, invocation_id: UUID) -> InvocationRecord:
        table, _ = _ledger_tables(self._engine)
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.select(table).where(
                    table.c.invocation_id == str(invocation_id), table.c.tenant_id == tenant_id
                )
            ).mappings().first()
            if row is None:
                raise OdaError("not_found", "Action invocation not found")
            return _record(row)

    def list_for_review(self, tenant_id: str, *, status: str | None = None, limit: int = 100) -> list[InvocationRecord]:
        if not 1 <= limit <= 100:
            raise OdaError("validation_error", "Review limit must be between 1 and 100")
        table, _ = _ledger_tables(self._engine)
        query = sa.select(table).where(table.c.tenant_id == tenant_id)
        if status is not None:
            query = query.where(table.c.status == status)
        with self._engine.connect() as conn:
            return [_record(row) for row in conn.execute(query.order_by(table.c.created_at, table.c.invocation_id).limit(limit)).mappings()]

    def request_review(self, record: InvocationRecord) -> InvocationRecord:
        if not has_valid_approval_binding(record):
            raise OdaError("conflict", "Action approval binding is missing or invalid")
        table, events = _ledger_tables(self._engine)
        now = datetime.now(timezone.utc)
        with self._engine.begin() as conn:
            if record.expires_at <= now:
                return self._invalidate(conn, table, events, record, now, "expired", "approval_expired")
            result = conn.execute(sa.update(table).where(*self._transition_predicate(table, record),
                                                        table.c.status == "prepared")
                                  .values(status="pending_approval", updated_at=now))
            if result.rowcount != 1:
                raise OdaError("conflict", "Action invocation has already progressed")
            pending = self._get_conn(conn, table, record.actor, record.invocation_id)
            self._append_event(conn, events, pending, now, {"event": "pending_approval"})
            return pending

    def reject_before_dispatch(self, record: InvocationRecord, *, code: str, status="failed") -> InvocationRecord:
        table, events = _ledger_tables(self._engine)
        now = datetime.now(timezone.utc)
        with self._engine.begin() as conn:
            result = conn.execute(sa.update(table).where(*self._transition_predicate(table, record),
                                      table.c.status.in_(["prepared", "pending_approval", "ready"]))
                                  .values(status=status, effect_state="not_applied", updated_at=now,
                                          error={"code": code, "message": "The Action was not dispatched; inspect its configuration, version, or preconditions."}))
            current = self._get_conn(conn, table, record.actor, record.invocation_id)
            if result.rowcount == 1:
                self._append_event(conn, events, current, now, {"event": status, "reason_code": code})
            return current

    def decide_review(
        self, reviewer: ActionActor, expected: InvocationRecord, decision: str, *,
        current: ResolvedAction, now: datetime | None = None,
    ) -> InvocationRecord:
        status = {"approve": "ready", "deny": "denied"}.get(decision)
        if status is None:
            raise OdaError("validation_error", "Action decision must be approve or deny")
        invocation_id = expected.invocation_id
        table, events = _ledger_tables(self._engine)
        with self._engine.begin() as conn:
            row = conn.execute(
                sa.select(table).where(
                    table.c.invocation_id == str(invocation_id), table.c.tenant_id == reviewer.tenant_id
                ).with_for_update()
            ).mappings().first()
            if row is None:
                raise OdaError("not_found", "Action invocation not found")
            record = _record(row)
            if record.status != "pending_approval":
                raise OdaError("conflict", "Action invocation has already been decided")
            if not has_valid_approval_binding(record) or record.approval_fingerprint != expected.approval_fingerprint:
                raise OdaError("conflict", "Action approval binding is missing or changed; review a new invocation")
            # Read the clock after obtaining the row lock, not before waiting.
            occurred_at = utc(now or datetime.now(timezone.utc))
            if record.expires_at <= occurred_at:
                return self._invalidate(conn, table, events, record, occurred_at, "expired", "approval_expired")
            if (record.schema_ver, record.execution_ver, record.concept, record.action_name) != (
                current.schema_ver, current.execution_ver, current.concept, current.action_name,
            ):
                return self._invalidate(conn, table, events, record, occurred_at, "failed", "action_version_changed")
            result = conn.execute(
                sa.update(table)
                .where(*self._transition_predicate(table, record), table.c.expires_at > occurred_at)
                .values(
                    status=status, updated_at=occurred_at,
                    effect_state="not_started" if decision == "approve" else "not_applied",
                    reviewed_by=reviewer.principal_id, reviewed_at=occurred_at,
                )
            )
            if result.rowcount != 1:
                raise OdaError("conflict", "Action invocation has already been decided")
            decided = self._get_conn(conn, table, record.actor, invocation_id)
            self._append_event(
                conn, events, decided, occurred_at, {
                    "event": decision, "reviewer": reviewer.principal_id,
                    "approval_fingerprint": record.approval_fingerprint,
                },
            )
            return decided

    def claim(
        self, actor: ActionActor, invocation_id: UUID, *, now: datetime | None = None
    ) -> InvocationRecord | None:
        table, events = _ledger_tables(self._engine)
        attempt = uuid4()
        with self._engine.begin() as conn:
            row = conn.execute(sa.select(table).where(
                table.c.invocation_id == str(invocation_id),
                table.c.tenant_id == actor.tenant_id, table.c.principal_id == actor.principal_id,
                table.c.status == "ready",
            ).with_for_update()).mappings().first()
            if row is None:
                return None
            ready = _record(row)
            occurred_at = utc(now or datetime.now(timezone.utc))
            if ready.expires_at is None:
                raise OdaError("conflict", "Action invocation has no expiry binding; create a new invocation")
            has_binding = any(value is not None for value in (
                ready.inspection, ready.approval_fingerprint, ready.reviewed_by,
            ))
            if has_binding and not has_valid_approval_binding(ready):
                raise OdaError("conflict", "Action approval binding is missing or changed")
            if ready.expires_at <= occurred_at:
                self._invalidate(conn, table, events, ready, occurred_at, "expired", "approval_expired")
                return None
            result = conn.execute(
                sa.update(table)
                .where(
                    table.c.invocation_id == str(invocation_id),
                    table.c.tenant_id == actor.tenant_id,
                    table.c.principal_id == actor.principal_id,
                    table.c.status == "ready",
                    table.c.expires_at > occurred_at,
                    table.c.approval_fingerprint == ready.approval_fingerprint,
                )
                .values(status="running", attempt_token=str(attempt), updated_at=occurred_at,
                        lease_expires_at=occurred_at + timedelta(seconds=60))
            )
            if result.rowcount != 1:
                return None
            record = self._get_conn(conn, table, actor, invocation_id)
            self._append_event(conn, events, record, occurred_at, {"event": "claimed"})
            return record

    @staticmethod
    def _transition_predicate(table: sa.Table, record: InvocationRecord) -> list:
        return [
            table.c.invocation_id == str(record.invocation_id),
            table.c.tenant_id == record.actor.tenant_id,
            table.c.principal_id == record.actor.principal_id,
            table.c.status == record.status,
            table.c.approval_fingerprint == record.approval_fingerprint,
            table.c.request_fingerprint == record.request_fingerprint,
            table.c.schema_ver == record.schema_ver,
            table.c.execution_ver == record.execution_ver,
            table.c.inspection_fingerprint == record.inspection_fingerprint,
            table.c.expires_at == record.expires_at,
        ]

    def _invalidate(self, conn, table, events, record, occurred_at, status, reason) -> InvocationRecord:
        result = conn.execute(sa.update(table).where(*self._transition_predicate(table, record)).values(
            status=status, effect_state="not_applied", updated_at=occurred_at,
        ))
        if result.rowcount != 1:
            raise OdaError("conflict", "Action invocation has already been decided")
        invalid = self._get_conn(conn, table, record.actor, record.invocation_id)
        self._append_event(conn, events, invalid, occurred_at, {"event": status, "reason_code": reason})
        return invalid

    def finish(
        self,
        conn: sa.Connection,
        record: InvocationRecord,
        *,
        status: str,
        effect_state: str,
        receipt: dict | None = None,
        error: dict | None = None,
        now: datetime | None = None,
    ) -> InvocationRecord:
        """Complete a claimed Action inside the caller's existing transaction."""
        occurred_at = now or datetime.now(timezone.utc)
        table, events = _ledger_tables(conn)
        if record.attempt_token is None:
            raise OdaError("conflict", "invocation completion requires an execution claim")
        predicate = [
            table.c.invocation_id == str(record.invocation_id),
            table.c.tenant_id == record.actor.tenant_id,
            table.c.principal_id == record.actor.principal_id,
            table.c.status == "running",
        ]
        predicate.append(table.c.attempt_token == str(record.attempt_token))
        values = {
            "status": status, "effect_state": effect_state, "updated_at": occurred_at,
            "receipt": receipt, "error": error,
        }
        if status == "running":
            values["lease_expires_at"] = occurred_at + timedelta(seconds=60)
        result = conn.execute(
            sa.update(table)
            .where(*predicate)
            .values(**values)
        )
        if result.rowcount != 1:
            raise OdaError("conflict", "invocation completion lost its execution claim")
        finished = self._get_conn(conn, table, record.actor, record.invocation_id)
        self._append_event(
            conn,
            events,
            finished,
            occurred_at,
            {"event": "accepted" if status == "running" else "finished",
             "attempt_token": str(record.attempt_token), "receipt": receipt, "error": error},
        )
        return finished

    def lock_invocation(
        self, conn: sa.Connection, actor: ActionActor, invocation_id: UUID,
    ) -> InvocationRecord:
        """Lock an owner-scoped invocation within an execution/settlement transaction."""
        table, _ = _ledger_tables(conn)
        row = conn.execute(sa.select(table).where(
            table.c.invocation_id == str(invocation_id),
            table.c.tenant_id == actor.tenant_id, table.c.principal_id == actor.principal_id,
        ).with_for_update()).mappings().first()
        if row is None:
            raise OdaError("not_found", "Action invocation not found")
        return _record(row)

    def lock_due_sql(
        self, conn: sa.Connection, tenant_id: str, *, now: datetime, limit: int,
    ) -> list[InvocationRecord]:
        """Skip active SQL transactions; never recover a different provider."""
        table, _ = _ledger_tables(conn)
        rows = conn.execute(sa.select(table).where(
            table.c.tenant_id == tenant_id, table.c.provider_kind == "sql",
            table.c.status == "running", table.c.lease_expires_at <= now,
            table.c.attempt_token.is_not(None),
        ).order_by(table.c.lease_expires_at, table.c.invocation_id)
          .limit(limit).with_for_update(skip_locked=True)).mappings().all()
        return [_record(row) for row in rows]

    def claim_due_http(
        self, conn: sa.Connection, tenant_id: str, *, now: datetime, limit: int,
    ) -> list[InvocationRecord]:
        """Fence one bounded reconciliation pass without sending another request."""
        table, events = _ledger_tables(conn)
        rows = conn.execute(sa.select(table).where(
            table.c.tenant_id == tenant_id, table.c.provider_kind == "http",
            table.c.status == "running", table.c.lease_expires_at <= now,
            table.c.attempt_token.is_not(None),
        ).order_by(table.c.lease_expires_at, table.c.invocation_id)
          .limit(limit).with_for_update(skip_locked=True)).mappings().all()
        claimed: list[InvocationRecord] = []
        for row in rows:
            record = _record(row)
            updated = conn.execute(sa.update(table).where(
                table.c.invocation_id == str(record.invocation_id), table.c.status == "running",
                table.c.attempt_token == str(record.attempt_token), table.c.lease_expires_at <= now,
            ).values(updated_at=now, lease_expires_at=now + timedelta(seconds=60)))
            if updated.rowcount != 1:
                continue
            current = self._get_conn(conn, table, record.actor, record.invocation_id)
            self._append_event(conn, events, current, now, {"event": "reconciliation_claimed"})
            claimed.append(current)
        return claimed

    def event_count(self, invocation_id: UUID) -> int:
        """Internal verification helper; public callers use owner-scoped status."""
        _, events = _ledger_tables(self._engine)
        with self._engine.connect() as conn:
            return int(
                conn.execute(
                    sa.select(sa.func.count()).select_from(events).where(events.c.invocation_id == str(invocation_id))
                ).scalar_one()
            )

    @staticmethod
    def _append_event(
        conn: sa.Connection,
        events: sa.Table,
        record: InvocationRecord,
        occurred_at: datetime,
        detail: dict[str, Any],
    ) -> None:
        conn.execute(
            sa.insert(events).values(
                invocation_id=str(record.invocation_id),
                occurred_at=occurred_at,
                status=record.status,
                effect_state=record.effect_state,
                detail=detail,
            )
        )

    @staticmethod
    def _lookup_key_conn(
        conn: sa.Connection,
        table: sa.Table,
        actor: ActionActor,
        key: str | None,
    ) -> InvocationRecord | None:
        if key is None:
            return None
        row = conn.execute(
            sa.select(table).where(
                table.c.tenant_id == actor.tenant_id,
                table.c.principal_id == actor.principal_id,
                table.c.idempotency_key == key,
            )
        ).mappings().first()
        return _record(row) if row is not None else None

    @staticmethod
    def _get_conn(
        conn: sa.Connection,
        table: sa.Table,
        actor: ActionActor,
        invocation_id: UUID,
    ) -> InvocationRecord:
        row = conn.execute(
            sa.select(table).where(
                table.c.invocation_id == str(invocation_id),
                table.c.tenant_id == actor.tenant_id,
                table.c.principal_id == actor.principal_id,
            )
        ).mappings().first()
        if row is None:
            raise OdaError("not_found", "Action invocation not found")
        return _record(row)


def _ledger_tables(engine: sa.Engine | sa.Connection) -> tuple[sa.Table, sa.Table]:
    metadata = sa.MetaData()
    schema = "oda" if engine.dialect.name == "postgresql" else None
    invocations = sa.Table("action_invocations", metadata, schema=schema, autoload_with=engine)
    events = sa.Table("action_invocation_events", metadata, schema=schema, autoload_with=engine)
    return invocations, events


def _record(row: Any) -> InvocationRecord:
    return InvocationRecord(
        invocation_id=UUID(str(row["invocation_id"])),
        actor=ActionActor(tenant_id=row["tenant_id"], principal_id=row["principal_id"]),
        concept=row["concept"],
        action_name=row["action_name"],
        schema_ver=row["schema_ver"],
        execution_ver=row["execution_ver"],
        target_key=row["target_key"],
        args=row["args"],
        request_fingerprint=row["request_fingerprint"],
        idempotency_key=row["idempotency_key"],
        status=row["status"],
        effect_state=row["effect_state"],
        created_at=utc(row["created_at"]),
        updated_at=utc(row["updated_at"]),
        attempt_token=UUID(str(row["attempt_token"])) if row["attempt_token"] else None,
        validation_contract=row["validation_contract"],
        inspection=row["inspection"],
        inspection_fingerprint=row["inspection_fingerprint"],
        inspected_at=utc(row["inspected_at"]) if row["inspected_at"] else None,
        expires_at=utc(row["expires_at"]) if row["expires_at"] else None,
        approval_fingerprint=row["approval_fingerprint"],
        reviewed_by=row["reviewed_by"],
        reviewed_at=utc(row["reviewed_at"]) if row["reviewed_at"] else None,
        provider_kind=row["provider_kind"],
        lease_expires_at=utc(row["lease_expires_at"]) if row["lease_expires_at"] else None,
        receipt=row["receipt"],
        error=row["error"],
    )


def _replay_or_conflict(record: InvocationRecord, fingerprint: str) -> InvocationRecord:
    if record.request_fingerprint != fingerprint:
        raise OdaError("conflict", "idempotency_key is already bound to a different Action intent")
    return record
