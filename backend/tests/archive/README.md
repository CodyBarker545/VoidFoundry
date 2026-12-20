# Archived backend tests (2026-12-20, T-DIR-9b)

Kept, not deleted (the human's rule). `pytest.ini` `norecursedirs` skips this folder, so they are not collected.

| File | Covered | Why archived |
| --- | --- | --- |
| `test_agent_admin.py` | the archived `agent_admin` routes | module moved to `backend/app/archive/agent_admin/` |
| `test_workflows.py` | `GET /api/workflows`, `plan/from-workflow` | router unregistered (Main Chat workflow picker archived in T-DIR-9a) |

To run one anyway: `pytest backend/tests/archive/<file> --override-ini norecursedirs=` after restoring its route.
Restoring is a normal ticket: move the test back to `backend/tests/` with its module and route.
