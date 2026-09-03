"""Freeze approval evidence and deadlines; never authorize legacy rows."""

import sqlalchemy as sa
from alembic import op

revision = "0002_approval_binding"
down_revision = "0001_action_invocations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = "oda" if op.get_bind().dialect.name == "postgresql" else None
    # Nullable deliberately: previous rows have no trustworthy approval evidence.
    for column in (
        sa.Column("validation_contract", sa.JSON(), nullable=True),
        sa.Column("inspection", sa.JSON(), nullable=True),
        sa.Column("inspection_fingerprint", sa.String(64), nullable=True),
        sa.Column("inspected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approval_fingerprint", sa.String(64), nullable=True),
        sa.Column("reviewed_by", sa.String(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    ):
        op.add_column("action_invocations", column, schema=schema)


def downgrade() -> None:
    schema = "oda" if op.get_bind().dialect.name == "postgresql" else None
    for name in (
        "reviewed_at", "reviewed_by", "approval_fingerprint", "expires_at",
        "inspected_at", "inspection_fingerprint", "inspection", "validation_contract",
    ):
        op.drop_column("action_invocations", name, schema=schema)
