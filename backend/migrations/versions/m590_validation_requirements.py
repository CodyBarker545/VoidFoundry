"""Persist validation requirement proposals and operator decisions."""
from alembic import op
import sqlalchemy as sa

revision = "m590"
down_revision = "l580"


def upgrade():
    op.create_table(
        "validation_requirements",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("key", sa.String, nullable=False),
        sa.Column("label", sa.String, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("check", sa.JSON),
        sa.Column("decided_by", sa.String),
        sa.Column("decided_at", sa.DateTime),
        sa.UniqueConstraint("project_id", "key"),
    )


def downgrade():
    op.drop_table("validation_requirements")
