"""Milestone D best of two: the operator's pick between two kept attempts (contract section 11)."""
from alembic import op
import sqlalchemy as sa

revision = "p620"
down_revision = "o610"


def upgrade():
    op.create_table(
        "candidate_decisions",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("winner_execution_id", sa.String, sa.ForeignKey("task_executions.id"), nullable=False),
        sa.Column("loser_execution_id", sa.String, sa.ForeignKey("task_executions.id"), nullable=False),
        sa.Column("winner_revision", sa.String, nullable=False),
        sa.Column("loser_revision", sa.String, nullable=False),
        sa.Column("decided_by", sa.String, nullable=False),
        sa.UniqueConstraint("winner_execution_id", name="uq_candidate_decisions_winner"),
        sa.UniqueConstraint("loser_execution_id", name="uq_candidate_decisions_loser"),
    )


def downgrade():
    op.drop_table("candidate_decisions")
