# agent_admin (archived 2026-12-20, T-DIR-9b)

What: the agent registry, role revisions and team-versions read routes behind the old Agents page.
Why: the human's rule to archive, not delete, what the new direction no longer needs (`docs/DIRECTION.md`). The Agents page
was archived in T-DIR-9a and no live code calls these routes.
Replaced by: the session screen and Settings. Tables (`agent_revisions`, team versions) and migrations are unchanged.
Restore: a normal ticket. Move `agent_admin.py` to `backend/app/`, re-add `api.include_router(...agent_admin...)` in `main.py`,
move `backend/tests/archive/test_agent_admin.py` back, run it.
