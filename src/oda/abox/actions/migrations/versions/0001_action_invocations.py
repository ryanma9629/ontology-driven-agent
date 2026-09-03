"""Create the durable Action invocation ledger.

Revision ID: 0001_action_invocations
Revises:
Create Date: 2026-09-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_action_invocations"
down_revision = None
branch_labels = ("oda_actions",)
depends_on = None


def _schema() -> str | None:
    return "oda" if op.get_bind().dialect.name == "postgresql" else None


def upgrade() -> None:
    schema = _schema()
    if schema is not None:
        op.execute("CREATE SCHEMA IF NOT EXISTS oda")
    op.create_table(
        "action_invocations",
        sa.Column("invocation_id", sa.String(length=36), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("principal_id", sa.String(), nullable=False),
        sa.Column("concept", sa.String(), nullable=False),
        sa.Column("action_name", sa.String(), nullable=False),
        sa.Column("schema_ver", sa.String(), nullable=False),
        sa.Column("execution_ver", sa.String(), nullable=False),
        sa.Column("target_key", sa.JSON(), nullable=True),
        sa.Column("args", sa.JSON(), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("effect_state", sa.String(length=32), nullable=False),
        sa.Column("attempt_token", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        schema=schema,
    )
    op.create_index(
        "ix_action_invocations_owner_key",
        "action_invocations",
        ["tenant_id", "principal_id", "idempotency_key"],
        unique=True,
        schema=schema,
    )
    op.create_table(
        "action_invocation_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("invocation_id", sa.String(length=36), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("effect_state", sa.String(length=32), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        schema=schema,
    )
    op.create_index(
        "ix_action_invocation_events_invocation",
        "action_invocation_events",
        ["invocation_id", "id"],
        schema=schema,
    )


def downgrade() -> None:
    schema = _schema()
    op.drop_index("ix_action_invocation_events_invocation", table_name="action_invocation_events", schema=schema)
    op.drop_table("action_invocation_events", schema=schema)
    op.drop_index("ix_action_invocations_owner_key", table_name="action_invocations", schema=schema)
    op.drop_table("action_invocations", schema=schema)
