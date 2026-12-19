"""T-DIR-4: automatic board items. auto_key marks an item made from a changed file (unique per session);
auto_checkpoint is the last checkpoint already turned into items."""
from alembic import op
import sqlalchemy as sa

revision = "v680"
down_revision = "u670"


def upgrade():
    with op.batch_alter_table("session_boards") as batch:
        batch.add_column(sa.Column("auto_checkpoint", sa.Integer, nullable=False, server_default="0"))
    with op.batch_alter_table("board_items") as batch:
        batch.add_column(sa.Column("auto_key", sa.String))
    op.create_index("ux_board_items_auto", "board_items", ["session_id", "auto_key"], unique=True)


def downgrade():
    op.drop_index("ux_board_items_auto", table_name="board_items")
    with op.batch_alter_table("board_items") as batch:
        batch.drop_column("auto_key")
    with op.batch_alter_table("session_boards") as batch:
        batch.drop_column("auto_checkpoint")
