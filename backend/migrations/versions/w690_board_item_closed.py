"""T-DIR-11: closing a board card. closed is a state, rows are never deleted; a closed card stays out of the
board until it is reopened."""
from alembic import op
import sqlalchemy as sa

revision = "w690"
down_revision = "v680"


def upgrade():
    with op.batch_alter_table("board_items") as batch:
        batch.add_column(sa.Column("closed", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade():
    with op.batch_alter_table("board_items") as batch:
        batch.drop_column("closed")
