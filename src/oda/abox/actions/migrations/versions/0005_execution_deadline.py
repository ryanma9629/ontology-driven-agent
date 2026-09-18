"""Store the post-approval execution deadline independently of approval expiry."""

import sqlalchemy as sa
from alembic import op

revision = "0005_execution_deadline"
down_revision = "0004_calling_principal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = "oda" if op.get_bind().dialect.name == "postgresql" else None
    op.add_column("action_invocations", sa.Column(
        "execution_expires_at", sa.DateTime(timezone=True), nullable=True,
    ), schema=schema)


def downgrade() -> None:
    schema = "oda" if op.get_bind().dialect.name == "postgresql" else None
    op.drop_column("action_invocations", "execution_expires_at", schema=schema)
