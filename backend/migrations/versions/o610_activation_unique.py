"""Milestone G: one activation per (project, level); the plain index becomes unique."""
import logging

from alembic import op
import sqlalchemy as sa

revision = "o610"
down_revision = "n600"
log = logging.getLogger("alembic.runtime.migration")


def upgrade():
    conn = op.get_bind()
    # Keep the earliest row per (project_id, level); ties on created_at break on id.
    rows = conn.execute(sa.text(
        "SELECT id, project_id, level FROM activations ORDER BY created_at, id")).fetchall()
    seen, doomed = set(), []
    for row_id, project_id, level in rows:
        key = (project_id, level)
        if key in seen:
            doomed.append(row_id)
        seen.add(key)
    for row_id in doomed:
        conn.execute(sa.text("DELETE FROM activations WHERE id = :id"), {"id": row_id})
    log.info("o610: removed %d duplicate activation row(s)", len(doomed))
    op.drop_index("ix_activations_project_level", table_name="activations")
    op.create_index("uq_activations_project_level", "activations", ["project_id", "level"], unique=True)


def downgrade():
    op.drop_index("uq_activations_project_level", table_name="activations")
    op.create_index("ix_activations_project_level", "activations", ["project_id", "level"])
