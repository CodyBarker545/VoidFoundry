"""Milestone G: activation records (project, level, settings hash, who, when, note)."""
from alembic import op
import sqlalchemy as sa

revision = "l580"
down_revision = "k570"


def upgrade():
    op.create_table(
        "activations",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("level", sa.Integer, nullable=False),
        sa.Column("settings_hash", sa.String, nullable=False),
        sa.Column("approved_by", sa.String, nullable=False),
        sa.Column("note", sa.Text))
    op.create_index("ix_activations_project_level", "activations", ["project_id", "level"])


def downgrade():
    op.drop_index("ix_activations_project_level", table_name="activations")
    op.drop_table("activations")
