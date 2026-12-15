"""Milestone C runtime: agent sessions, their events and approval requests."""
from alembic import op
import sqlalchemy as sa

revision = "e510"
down_revision = "d410"


def base():
    return (sa.Column("id", sa.String, primary_key=True),
            sa.Column("created_at", sa.DateTime, nullable=False),
            sa.Column("updated_at", sa.DateTime, nullable=False))


def upgrade():
    op.create_table("agent_sessions", *base(),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("execution_id", sa.String, sa.ForeignKey("task_executions.id")),
        sa.Column("driver", sa.String, nullable=False),
        sa.Column("provider", sa.String, nullable=False),
        sa.Column("model", sa.String),
        sa.Column("mode", sa.String, nullable=False),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("outcome", sa.String),
        sa.Column("workspace", sa.JSON),
        sa.Column("base_revision", sa.String, nullable=False),
        sa.Column("start_tree", sa.String),
        sa.Column("policy_hash", sa.String, nullable=False),
        sa.Column("provider_session", sa.String),
        sa.Column("turns", sa.Integer, nullable=False),
        sa.Column("tool_calls", sa.Integer, nullable=False),
        sa.Column("denials", sa.Integer, nullable=False),
        sa.Column("usage", sa.JSON),
        sa.Column("error", sa.String),
        sa.Column("ended_at", sa.DateTime))
    op.create_table("session_events", *base(),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id"), nullable=False),
        sa.Column("sequence", sa.Integer, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
        sa.UniqueConstraint("session_id", "sequence"))
    op.create_table("session_approvals", *base(),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id"), nullable=False),
        sa.Column("request_id", sa.String, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("details", sa.JSON, nullable=False),
        sa.Column("decision", sa.String),
        sa.Column("decided_by", sa.String),
        sa.Column("decided_at", sa.DateTime),
        sa.UniqueConstraint("session_id", "request_id"))


def downgrade():
    for name in ("session_approvals", "session_events", "agent_sessions"):
        op.drop_table(name)
