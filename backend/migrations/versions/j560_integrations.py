"""Milestone D: integration records (merge and integration-branch writes, post-integration
validation, rollback), validation runs linked to an integration, and human escalation
resolution (who, when, note)."""
from alembic import op
import sqlalchemy as sa

revision = "j560"
down_revision = "i550"


def base():
    return (sa.Column("id", sa.String, primary_key=True),
            sa.Column("created_at", sa.DateTime, nullable=False),
            sa.Column("updated_at", sa.DateTime, nullable=False))


def upgrade():
    op.create_table("integrations", *base(),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("session_id", sa.String, sa.ForeignKey("agent_sessions.id")),
        sa.Column("run_id", sa.String, sa.ForeignKey("plan_runs.id")),
        sa.Column("target", sa.String, nullable=False),
        sa.Column("target_before", sa.String, nullable=False),
        sa.Column("merge_commit", sa.String, nullable=False),
        sa.Column("patch_sha256", sa.String),
        sa.Column("approval_id", sa.String, sa.ForeignKey("change_approvals.id")),
        sa.Column("members", sa.JSON, nullable=False),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("reason", sa.String),
        sa.Column("revert_commit", sa.String),
        sa.Column("reverted_by", sa.String),
        sa.Column("reverted_at", sa.DateTime),
        sa.Column("validated_at", sa.DateTime))
    # Post-integration validation runs have no task execution (and a run's integration branch no
    # single session). The (execution_id, attempt) unique key stays as it is.
    with op.batch_alter_table("validation_runs") as batch:
        batch.alter_column("execution_id", existing_type=sa.String, nullable=True)
        batch.alter_column("session_id", existing_type=sa.String, nullable=True)
        batch.add_column(sa.Column("integration_id", sa.String,
                                   sa.ForeignKey("integrations.id", name="fk_validation_runs_integration")))
    with op.batch_alter_table("escalations") as batch:
        batch.add_column(sa.Column("note", sa.Text))
        batch.add_column(sa.Column("resolved_by", sa.String))
        batch.add_column(sa.Column("resolved_at", sa.DateTime))


def downgrade():
    with op.batch_alter_table("escalations") as batch:
        for name in ("resolved_at", "resolved_by", "note"):
            batch.drop_column(name)
    # Post-integration runs cannot exist without an execution in the i550 schema.
    op.execute("DELETE FROM validation_runs WHERE integration_id IS NOT NULL OR execution_id IS NULL "
               "OR session_id IS NULL")
    with op.batch_alter_table("validation_runs") as batch:
        batch.drop_constraint("fk_validation_runs_integration", type_="foreignkey")
        batch.drop_column("integration_id")
        batch.alter_column("session_id", existing_type=sa.String, nullable=False)
        batch.alter_column("execution_id", existing_type=sa.String, nullable=False)
    op.drop_table("integrations")
