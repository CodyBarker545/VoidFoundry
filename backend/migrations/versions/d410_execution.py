"""Milestone C: plan runs, task executions, events, patches, leases, approval bindings."""
from alembic import op
import sqlalchemy as sa

revision = "d410"
down_revision = "c320"


def base():
    return (sa.Column("id", sa.String, primary_key=True),
            sa.Column("created_at", sa.DateTime, nullable=False),
            sa.Column("updated_at", sa.DateTime, nullable=False))


def upgrade():
    with op.batch_alter_table("plan_approvals") as batch:
        batch.add_column(sa.Column("binding", sa.JSON))
        batch.add_column(sa.Column("decided_by", sa.String))
    op.create_table("plan_runs", *base(),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("plan_id", sa.String, sa.ForeignKey("plans.id"), nullable=False),
        sa.Column("plan_version", sa.Integer, nullable=False),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("selection", sa.JSON, nullable=False),
        sa.Column("requested_by", sa.String, nullable=False),
        sa.Column("detail", sa.String))
    op.create_table("task_executions", *base(),
        sa.Column("run_id", sa.String, sa.ForeignKey("plan_runs.id"), nullable=False),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("plan_id", sa.String, sa.ForeignKey("plans.id"), nullable=False),
        sa.Column("plan_version", sa.Integer, nullable=False),
        sa.Column("task_key", sa.String, nullable=False),
        sa.Column("attempt", sa.Integer, nullable=False),
        sa.Column("state", sa.String, nullable=False),
        sa.Column("contract", sa.JSON, nullable=False),
        sa.Column("contract_sha", sa.String, nullable=False),
        sa.Column("provider", sa.String, nullable=False),
        sa.Column("model", sa.String),
        sa.Column("workspace", sa.String),
        sa.Column("error", sa.String),
        sa.Column("usage", sa.JSON),
        sa.Column("output", sa.JSON),
        sa.Column("started_at", sa.DateTime),
        sa.Column("finished_at", sa.DateTime),
        sa.Column("heartbeat_at", sa.DateTime),
        sa.UniqueConstraint("plan_id", "plan_version", "task_key", "attempt"))
    op.create_table("task_events", *base(),
        sa.Column("execution_id", sa.String, sa.ForeignKey("task_executions.id"), nullable=False),
        sa.Column("sequence", sa.Integer, nullable=False),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("summary", sa.String),
        sa.Column("data", sa.JSON),
        sa.UniqueConstraint("execution_id", "sequence"))
    op.create_table("patches", *base(),
        sa.Column("execution_id", sa.String, sa.ForeignKey("task_executions.id"), nullable=False, unique=True),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("base_revision", sa.String, nullable=False),
        sa.Column("sha256", sa.String, nullable=False),
        sa.Column("manifest", sa.JSON, nullable=False),
        sa.Column("diff", sa.Text, nullable=False),
        sa.Column("violations", sa.JSON, nullable=False),
        sa.Column("status", sa.String, nullable=False))
    op.create_table("leases", *base(),
        sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("resource", sa.String, nullable=False),
        sa.Column("execution_id", sa.String, sa.ForeignKey("task_executions.id"), nullable=False),
        sa.Column("released", sa.Boolean, nullable=False))
    op.create_index("uq_active_lease", "leases", ["project_id", "resource"], unique=True,
                    sqlite_where=sa.text("released = 0"))


def downgrade():
    op.drop_index("uq_active_lease", "leases")
    for name in ("leases", "patches", "task_events", "task_executions", "plan_runs"):
        op.drop_table(name)
    with op.batch_alter_table("plan_approvals") as batch:
        batch.drop_column("decided_by")
        batch.drop_column("binding")
