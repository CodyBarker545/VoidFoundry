"""Milestone D: validation runs, correction requests and escalations. The legacy
validation_results and review_findings tables from A stay; nothing writes them."""
from alembic import op
import sqlalchemy as sa

revision = "h540"
down_revision = "g530"


def base():
    return (sa.Column("id", sa.String, primary_key=True),
            sa.Column("created_at", sa.DateTime, nullable=False),
            sa.Column("updated_at", sa.DateTime, nullable=False))


def links():
    return (sa.Column("execution_id", sa.String, sa.ForeignKey("task_executions.id"), nullable=False),
            sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id"), nullable=False))


def upgrade():
    op.create_table("validation_runs", *base(), *links(),
        sa.Column("attempt", sa.Integer, nullable=False),
        sa.Column("revision", sa.String, nullable=False),
        sa.Column("base_revision", sa.String, nullable=False),
        sa.Column("profile", sa.String, nullable=False),
        sa.Column("passed", sa.Boolean, nullable=False),
        sa.Column("checks", sa.JSON, nullable=False),
        sa.Column("failures", sa.JSON, nullable=False),
        sa.Column("integrity", sa.JSON, nullable=False),
        sa.Column("gate", sa.JSON, nullable=False),
        sa.Column("patch_lines", sa.Integer, nullable=False),
        sa.Column("seconds", sa.Integer, nullable=False),
        sa.UniqueConstraint("execution_id", "attempt"))
    op.create_table("correction_requests", *base(), *links(),
        sa.Column("round", sa.Integer, nullable=False),
        sa.Column("items", sa.JSON, nullable=False),
        sa.Column("reason", sa.String, nullable=False),
        sa.Column("message", sa.Text, nullable=False),
        sa.UniqueConstraint("execution_id", "round"))
    op.create_table("escalations", *base(), *links(),
        sa.Column("trigger", sa.String, nullable=False),
        sa.Column("reason", sa.String, nullable=False),
        sa.Column("package", sa.JSON, nullable=False),
        sa.Column("resolution", sa.String))


def downgrade():
    for table in ("escalations", "correction_requests", "validation_runs"):
        op.drop_table(table)
