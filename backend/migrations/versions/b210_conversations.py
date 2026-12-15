"""Project conversations and immutable request history."""
from alembic import op
import sqlalchemy as sa

revision = "b210"
down_revision = "1b5a676bc9a9"


def common():
    return (
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
    )


def upgrade():
    op.create_table("conversations", *common(),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("archived", sa.Boolean, nullable=False))
    op.create_table("messages", *common(),
        sa.Column("conversation_id", sa.String, sa.ForeignKey("conversations.id"), nullable=False),
        sa.Column("request", sa.JSON, nullable=False),
        sa.Column("route", sa.String, nullable=False),
        sa.Column("proposal", sa.JSON),
        sa.UniqueConstraint("conversation_id", "revision"))


def downgrade():
    op.drop_table("messages")
    op.drop_table("conversations")
