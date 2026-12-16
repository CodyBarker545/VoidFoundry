"""Record target validation measurements and per-attempt regression evidence."""
from alembic import op
import sqlalchemy as sa

revision = "n600"
down_revision = "m590"


def upgrade():
    op.create_table(
        "validation_baselines",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("revision", sa.String, nullable=False),
        sa.Column("profile", sa.String, nullable=False),
        sa.Column("checks", sa.JSON, nullable=False),
    )
    op.create_index("ix_validation_baselines_project_id", "validation_baselines", ["project_id"])
    op.add_column("validation_runs", sa.Column("regression", sa.JSON))


def downgrade():
    op.drop_column("validation_runs", "regression")
    op.drop_index("ix_validation_baselines_project_id", table_name="validation_baselines")
    op.drop_table("validation_baselines")
