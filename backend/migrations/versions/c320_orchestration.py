"""Conversational orchestration: message roles, plan versions and approvals."""
from alembic import op
import sqlalchemy as sa

revision = "c320"
down_revision = "b210"


def base():
    return (
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
    )


def upgrade():
    with op.batch_alter_table("messages") as batch:
        batch.add_column(sa.Column("role", sa.String, nullable=False, server_default="user"))
        batch.add_column(sa.Column("content", sa.Text, nullable=False, server_default=""))
        batch.add_column(sa.Column("status", sa.String, nullable=False, server_default="complete"))
        batch.add_column(sa.Column("meta", sa.JSON))
    op.execute("UPDATE messages SET content = COALESCE(json_extract(request, '$.text'), '')")
    op.create_table("plans", *base(),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("conversation_id", sa.String, sa.ForeignKey("conversations.id"),
                  nullable=False, unique=True),
        sa.Column("current_version", sa.Integer, nullable=False))
    op.create_table("plan_versions", *base(),
        sa.Column("plan_id", sa.String, sa.ForeignKey("plans.id"), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("message_id", sa.String, sa.ForeignKey("messages.id")),
        sa.Column("body", sa.JSON, nullable=False),
        sa.Column("changes", sa.JSON, nullable=False),
        sa.UniqueConstraint("plan_id", "version"))
    op.create_table("plan_approvals", *base(),
        sa.Column("plan_id", sa.String, sa.ForeignKey("plans.id"), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("target", sa.String, nullable=False),
        sa.Column("fingerprint", sa.String, nullable=False))


def downgrade():
    op.drop_table("plan_approvals")
    op.drop_table("plan_versions")
    op.drop_table("plans")
    with op.batch_alter_table("messages") as batch:
        batch.drop_column("meta")
        batch.drop_column("status")
        batch.drop_column("content")
        batch.drop_column("role")
