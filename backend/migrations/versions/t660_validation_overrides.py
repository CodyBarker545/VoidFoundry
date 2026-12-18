"""T-BE-34: operator overrides that let a workbench branch merge without validation, bound to one commit."""
from alembic import op
import sqlalchemy as sa

revision = "t660"
down_revision = "s650"


def upgrade():
    op.create_table(
        "validation_overrides",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id"), nullable=False),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("revision", sa.String, nullable=False),
        sa.Column("decided_by", sa.String, nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
    )
    op.create_index("ix_validation_overrides_session", "validation_overrides", ["session_id", "revision"])


def downgrade():
    op.drop_index("ix_validation_overrides_session", table_name="validation_overrides")
    op.drop_table("validation_overrides")
