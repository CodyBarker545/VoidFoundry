"""Milestone F evaluation foundation: benchmark runs and their results (human_ratings comes later)."""
from alembic import op
import sqlalchemy as sa

revision = "s650"
down_revision = "r640"


def upgrade():
    op.create_table(
        "evaluation_runs",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("finished_at", sa.DateTime),
        sa.Column("suite", sa.String, nullable=False),
        sa.Column("suite_hash", sa.String(64), nullable=False),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("stop_reason", sa.String),
        sa.Column("budget", sa.JSON, nullable=False),
        sa.Column("used", sa.JSON, nullable=False),
        sa.Column("configuration", sa.JSON, nullable=False),
        sa.Column("note_length", sa.Integer, nullable=False),
    )
    op.create_table(
        "benchmark_results",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("run_id", sa.String, sa.ForeignKey("evaluation_runs.id"), nullable=False),
        sa.Column("task_key", sa.String, nullable=False),
        sa.Column("repetition", sa.Integer, nullable=False),
        sa.Column("outcome", sa.String, nullable=False),
        sa.Column("checks", sa.JSON, nullable=False),
        sa.Column("seconds", sa.Float, nullable=False),
        sa.Column("usage", sa.JSON, nullable=False),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id")),
    )
    op.create_index("ix_benchmark_results_run", "benchmark_results", ["run_id", "task_key", "repetition"])


def downgrade():
    op.drop_index("ix_benchmark_results_run", table_name="benchmark_results")
    op.drop_table("benchmark_results")
    op.drop_table("evaluation_runs")
