"""Snapshot lifecycle (SPEC §11, ADR-0005): registry and garbage collection.

A T-Box snapshot is pinned by its content hash. ``register`` records a
snapshot as currently indexed; ``gc_snapshots`` removes snapshots that
have not been touched for ``older_than_days`` along with their recall
index rows. Session-level pinning arrives with multi-tenancy.
"""

from __future__ import annotations

from typing import Optional

import sqlalchemy as sa

_SNAPSHOTS_DDL = """
CREATE TABLE IF NOT EXISTS ontoda.snapshots (
    snapshot_hash    TEXT PRIMARY KEY,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_indexed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def ensure_table(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE SCHEMA IF NOT EXISTS ontoda"))
        conn.execute(sa.text(_SNAPSHOTS_DDL))


def register(engine: sa.Engine, snapshot_hash: str) -> None:
    ensure_table(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                INSERT INTO ontoda.snapshots (snapshot_hash)
                VALUES (:h)
                ON CONFLICT (snapshot_hash) DO UPDATE
                SET last_indexed_at = now()
                """
            ),
            {"h": snapshot_hash},
        )


def list_snapshots(engine: sa.Engine) -> list[dict]:
    ensure_table(engine)
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT snapshot_hash, created_at, last_indexed_at "
                "FROM ontoda.snapshots ORDER BY created_at DESC"
            )
        ).all()
    return [
        {
            "snapshot_hash": row[0],
            "created_at": str(row[1]),
            "last_indexed_at": str(row[2]),
        }
        for row in rows
    ]


def gc_snapshots(engine: sa.Engine, older_than_days: int) -> int:
    """Collect snapshots untouched for ``older_than_days``; returns the count."""
    ensure_table(engine)
    with engine.begin() as conn:
        stale = [
            row[0]
            for row in conn.execute(
                sa.text(
                    "SELECT snapshot_hash FROM ontoda.snapshots "
                    "WHERE last_indexed_at < now() - make_interval(days => :days)"
                ),
                {"days": older_than_days},
            ).all()
        ]
        if stale:
            conn.execute(
                sa.text(
                    "DELETE FROM ontoda.snapshots WHERE snapshot_hash = ANY(:hashes)"
                ),
                {"hashes": stale},
            )
            # recall_index may not exist yet; guard with to_regclass
            has_table = conn.execute(
                sa.text(
                    "SELECT to_regclass('ontoda.recall_index') IS NOT NULL"
                )
            ).scalar()
            if has_table:
                conn.execute(
                    sa.text(
                        "DELETE FROM ontoda.recall_index "
                        "WHERE snapshot_hash = ANY(:hashes)"
                    ),
                    {"hashes": stale},
                )
    return len(stale)
