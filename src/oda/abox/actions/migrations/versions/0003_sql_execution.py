"""Persist atomic execution receipts and fenced attempt deadlines."""

import sqlalchemy as sa
from alembic import op

revision = "0003_sql_execution"
down_revision = "0002_approval_binding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = "oda" if op.get_bind().dialect.name == "postgresql" else None
    for column in (
        sa.Column("provider_kind", sa.String(16), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("receipt", sa.JSON(), nullable=True),
        sa.Column("error", sa.JSON(), nullable=True),
    ):
        op.add_column("action_invocations", column, schema=schema)
    op.create_index("ix_action_invocations_recovery", "action_invocations",
                    ["tenant_id", "provider_kind", "status", "lease_expires_at"], schema=schema)


def downgrade() -> None:
    schema = "oda" if op.get_bind().dialect.name == "postgresql" else None
    op.drop_index("ix_action_invocations_recovery", table_name="action_invocations", schema=schema)
    for name in ("error", "receipt", "lease_expires_at", "provider_kind"):
        op.drop_column("action_invocations", name, schema=schema)
