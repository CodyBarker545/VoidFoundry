"""T-DIR-3: the session whiteboard (scene per session) and its item cards."""
from alembic import op
import sqlalchemy as sa

revision = "u670"
down_revision = "t660"


def upgrade():
    op.create_table(
        "session_boards",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id"), nullable=False, unique=True),
        sa.Column("scene", sa.JSON, nullable=False),
        sa.Column("viewport", sa.JSON),
        sa.Column("revision", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_table(
        "board_items",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id"), nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("origin", sa.String, nullable=False),
        sa.Column("source", sa.JSON, nullable=False),
        sa.Column("content", sa.JSON, nullable=False),
        sa.Column("x", sa.Float, nullable=False),
        sa.Column("y", sa.Float, nullable=False),
        sa.Column("width", sa.Float, nullable=False),
        sa.Column("height", sa.Float, nullable=False),
        sa.Column("z", sa.Integer, nullable=False, server_default="0"),
        sa.Column("hidden", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_board_items_session_id", "board_items", ["session_id"])


def downgrade():
    op.drop_index("ix_board_items_session_id", table_name="board_items")
    op.drop_table("board_items")
    op.drop_table("session_boards")
