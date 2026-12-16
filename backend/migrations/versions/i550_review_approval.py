"""Milestone D: independent review runs and their findings, and human change approvals bound to
the branch patch. The legacy review_findings table from A stays; nothing writes it."""
from alembic import op
import sqlalchemy as sa

revision = "i550"
down_revision = "h540"


def base():
    return (sa.Column("id", sa.String, primary_key=True),
            sa.Column("created_at", sa.DateTime, nullable=False),
            sa.Column("updated_at", sa.DateTime, nullable=False))


def upgrade():
    op.create_table("review_runs", *base(),
        sa.Column("execution_id", sa.String, sa.ForeignKey("task_executions.id"), nullable=False),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id"), nullable=False),
        sa.Column("review_session_id", sa.String, sa.ForeignKey("agent_sessions.id")),
        sa.Column("attempt", sa.Integer, nullable=False),
        sa.Column("revision", sa.String, nullable=False),
        sa.Column("provider", sa.String, nullable=False),
        sa.Column("model", sa.String),
        sa.Column("same_provider", sa.Boolean, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("reason", sa.String),
        sa.Column("usage", sa.JSON),
        sa.Column("seconds", sa.Integer, nullable=False),
        sa.UniqueConstraint("execution_id", "attempt"))
    op.create_table("review_run_findings", *base(),
        sa.Column("review_id", sa.String, sa.ForeignKey("review_runs.id"), nullable=False),
        sa.Column("severity", sa.String, nullable=False),
        sa.Column("path", sa.String, nullable=False),
        sa.Column("line", sa.Integer),
        sa.Column("evidence", sa.Text, nullable=False),
        sa.Column("rule", sa.String, nullable=False))
    op.create_table("change_approvals", *base(),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id"), nullable=False),
        sa.Column("branch", sa.String, nullable=False),
        sa.Column("revision", sa.String, nullable=False),
        sa.Column("patch_sha256", sa.String, nullable=False),
        sa.Column("base_revision", sa.String, nullable=False),
        sa.Column("target", sa.String),
        sa.Column("target_revision", sa.String),
        sa.Column("policy_hash", sa.String, nullable=False),
        sa.Column("profile_version", sa.String),
        sa.Column("decided_by", sa.String, nullable=False),
        sa.Column("revoked_at", sa.DateTime))


def downgrade():
    for table in ("change_approvals", "review_run_findings", "review_runs"):
        op.drop_table(table)
