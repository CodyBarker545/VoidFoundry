# Archived backend (2026-12-20, T-DIR-9b)

The human's rule: "do not delete but archive the old code and things we no longer will need, same with the tests."
Nothing here was deleted; modules were moved with `git mv` (history follows). Tables and migrations are untouched.

| Folder | What | Replaced by |
| --- | --- | --- |
| `agent_admin/` | `GET /api/agents`, `/api/agents/{role}/revisions`, `/api/projects/{id}/team/versions` (the Agents page) | The session screen and Settings; the Agents page is archived in `frontend/src/archive/agents/` (T-DIR-9a). |

**Router verdicts (T-DIR-9b)**
- `agent_admin`: retired and moved (no live frontend or backend caller).
- `workflows`: retired (unregistered in `main.py`); the module stays in `backend/app/workflows.py` because the live
  `backend/tests/test_contract_trace.py` imports `workflows.refuse_authority`. Move it here when that test stops needing it.
- `chat`: partly retired, kept (live: `POST /chat/knowledge/search` from the Knowledge page; `guard` is imported by most routers).
- `assets`: live (Changes card asset preview; `assets.glb_problem` used by `boards.py` and `sessions.py`).
- All other routers: live.

Restoring is a normal ticket: move the module back to `backend/app/`, re-add its `include_router` line in `main.py`,
move its tests back from `backend/tests/archive/`, and run the checks.
