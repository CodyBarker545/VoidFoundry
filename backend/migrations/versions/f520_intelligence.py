"""B.5 project analysis and proposal history."""
from alembic import op
import sqlalchemy as sa

revision = "f520"
down_revision = "e510"


def field(name, kind=sa.String, nullable=False):
    return sa.Column(name, kind, nullable=nullable)


def create(table, *columns, unique=()):
    base = [sa.Column("id", sa.String, primary_key=True),
            field("created_at", sa.DateTime), field("updated_at", sa.DateTime)]
    if table != "profile_revisions":
        base.append(sa.Column("project_id", sa.String, sa.ForeignKey("projects.id"), nullable=False))
    if unique:
        base.append(sa.UniqueConstraint(*unique))
    op.create_table(table, *base, *columns)


def upgrade():
    create("profile_revisions", field("role"), field("fingerprint"), field("body", sa.JSON),
           unique=("role", "fingerprint"))
    create("project_documents", field("source"), field("version", sa.Integer),
           field("body", sa.Text, True), unique=("project_id", "source", "version"))
    create("knowledge_sections", field("anchor"), field("digest"), field("analyzed", nullable=True),
           field("stale", sa.Boolean), unique=("project_id", "anchor"))
    for table in ("requirement_sets", "roadmaps"):
        create(table, field("current_version", sa.Integer), unique=("project_id",))
    for table in ("requirement_set_versions", "project_team_versions", "roadmap_versions"):
        create(table, field("version", sa.Integer), field("body", sa.JSON),
               field("fingerprints", sa.JSON), field("changes", sa.JSON),
               unique=("project_id", "version"))
    create("trace_links", sa.Column("roadmap_version", sa.String, sa.ForeignKey("roadmap_versions.id"), nullable=False),
           field("item"), field("requirement", nullable=True),
           sa.Column("plan_version", sa.String, sa.ForeignKey("plan_versions.id")), field("task", nullable=True))
    create("configuration_approvals", field("target"), field("fingerprint"), field("decision"))
    create("analysis_jobs", field("kind"), field("provider"), field("state"),
           field("usage", sa.JSON, True), field("report", sa.JSON, True))


def downgrade():
    for name in ("analysis_jobs", "configuration_approvals", "trace_links", "roadmap_versions",
                 "project_team_versions", "requirement_set_versions", "roadmaps", "requirement_sets",
                 "knowledge_sections", "project_documents", "profile_revisions"):
        op.drop_table(name)
