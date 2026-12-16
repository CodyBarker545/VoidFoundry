"""Milestone D follow-up: the outcome of the last revert attempt, kept apart from the
validation outcome (a failed revert no longer overwrites validation_failed / checks_failed)."""
from alembic import op
import sqlalchemy as sa

revision = "k570"
down_revision = "j560"


def upgrade():
    with op.batch_alter_table("integrations") as batch:
        batch.add_column(sa.Column("revert_reason", sa.String))


def downgrade():
    # Not a batch recreate: recreating `integrations` drops the table that validation_runs
    # references, which fails with foreign keys enforced as soon as post-integration runs exist.
    op.execute("ALTER TABLE integrations DROP COLUMN revert_reason")
