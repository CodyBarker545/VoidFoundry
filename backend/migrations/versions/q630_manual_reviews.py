"""Milestone D manual review of a kept task branch (contract section 8): one row per request."""
from alembic import op
import sqlalchemy as sa

revision = "q630"
down_revision = "p620"


def upgrade():
    op.create_table(
        "manual_reviews",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id"), nullable=False),
        sa.Column("review_session_id", sa.String, sa.ForeignKey("agent_sessions.id")),
        sa.Column("revision", sa.String, nullable=False),
        sa.Column("validation_attempt", sa.Integer),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("reason", sa.String),
        sa.Column("provider", sa.String),
        sa.Column("model", sa.String),
        sa.Column("same_provider", sa.Boolean),
        sa.Column("findings", sa.JSON, nullable=False),
        sa.Column("usage", sa.JSON),
        sa.Column("seconds", sa.Integer),
        sa.Column("finished_at", sa.DateTime),
    )
    op.create_index("ix_manual_reviews_session", "manual_reviews", ["session_id", "revision"])


def downgrade():
    op.drop_index("ix_manual_reviews_session", table_name="manual_reviews")
    op.drop_table("manual_reviews")
