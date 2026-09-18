"""Record the authenticated Agent app separately from the employee owner."""

import sqlalchemy as sa
from alembic import op

revision = "0004_calling_principal"
down_revision = "0003_sql_execution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = "oda" if op.get_bind().dialect.name == "postgresql" else None
    op.add_column("action_invocations", sa.Column("calling_principal_id", sa.String(), nullable=True), schema=schema)


def downgrade() -> None:
    schema = "oda" if op.get_bind().dialect.name == "postgresql" else None
    op.drop_column("action_invocations", "calling_principal_id", schema=schema)
