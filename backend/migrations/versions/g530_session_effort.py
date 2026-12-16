"""Reasoning effort on agent sessions (C.5 workbench)."""
from alembic import op
import sqlalchemy as sa

revision = "g530"
down_revision = "f520"


def upgrade():
    with op.batch_alter_table("agent_sessions") as batch:
        batch.add_column(sa.Column("effort", sa.String, nullable=True))


def downgrade():
    with op.batch_alter_table("agent_sessions") as batch:
        batch.drop_column("effort")
