# Ticket board

Process: [ORCHESTRATOR.md](ORCHESTRATOR.md). One active ticket per builder. Status: `ready`, `active`, `verify`, `done`, `blocked`, `failed`. Run records: `D:\SoftwareEng\VoidFoundryWorkspaces\runs\<run-id>.json`.

## State at 2026-12-16 checkpoint

- `main` at `8981608` (local, not pushed). Full suite: 630 passed, 4 failed ("worker did not finish" timeouts that passed on rerun), 15 skipped; frontend 115 and build passed; Alembic single head `k570`.
- `c5-ui` at `65683c4`: sprint 1 frontend, 132 frontend tests and build passed on that tree. `fdfc6aa` reviewed (finding F1 open); `65683c4` not reviewed.
- `c-local`: sprint 1 backend uncommitted (31 files on `8981608`), focused checks not run on the final tree. Status unknown.
- `c-tools`: nothing committed; the flaky-test work stopped on a usage limit.

Review findings referenced below are in `D:\SoftwareEng\VoidFoundryWorkspaces\sprint1-findings.md`.

## Tickets

| ID | Milestone row | Owner | Allowed files | Depends on | Check | Review | Status |
|---|---|---|---|---|---|---|---|
| T-BE-0 | D/G sprint 1 backend | Orchestrator | none (verify and commit only) | — | focused: test_readiness, test_review, test_validation_requirements, test_execution_core, test_baselines, test_candidates, test_sprint_policy, test_database, test_integration pass; `alembic heads` single head | already reviewed for features 1–2 | ready |
| T-TOOL-1 | tooling | Claude | `scripts/run-job.ps1`, `scripts/check.ps1`, `docs/ORCHESTRATOR.md`, `docs/TESTING.md` | — | a dummy job records run ID, status, log, deadline and exit code; a job past its deadline is killed and recorded as `timeout`; `check.ps1` prints fingerprint and counts and exits non-zero on failure | no | ready |
| T-TOOL-2 | test reliability | Claude | `backend/tests/conftest.py`, `backend/tests/test_execution_core.py` helpers, `scripts/stress.py`; diagnosis note if the cause is in app code | — | reproduce "worker did not finish" and the parallel-worktrees flake under load with a recorded rate, then 0 failures in the same number of runs after the fix | no | ready |
| T-BE-1 | G readiness (B1) | Claude | `backend/app/readiness.py`, `backend/app/database.py`, new Alembic revision, `backend/tests/test_readiness.py` | T-BE-0 | activation accepts only level = highest + 1 (409 otherwise); a unique (project, level) constraint; concurrent duplicate refused; test_readiness passes | yes (migration) | ready |
| T-BE-2 | D review defaults (B2, B4, B5) | Claude | `backend/app/projects.py`, `backend/tests/test_review.py` | T-BE-0 | a catalog with `review: {mode: off}` and no reason still loads (warning recorded); an opt-out reason with mode on keeps the defaults; nested `.github` covered; test_review passes | yes (approvals) | ready |
| T-BE-3 | D policy hash (B3) | Claude | `backend/app/execution.py`, `docs/IMPLEMENTATION.md`, its tests | T-BE-2 | decision recorded: existing approvals either stay valid when the effective policy equals the pre-sprint default, or the one-time invalidation is documented; tests assert it | yes (approvals) | ready |
| T-FE-1 | G readiness UI (F1) | Codex | `frontend/src/projects/ReadinessPanel.tsx`, `frontend/tests/readiness.test.tsx` | T-BE-0 | posts `next_level`, button labelled with it, hidden when null; npm test and build pass | no | ready |
| T-CT-1 | contract gaps | Claude | `docs/SPRINT1_CONTRACT_ADDITIONS.md` only | T-BE-0 | shapes written for: per-change review trigger, re-run selection preview, accept-regression note, best-of-two pick and discard | no | ready |
| T-BE-4 | D best of two (row 22) | Claude | `backend/app/candidates.py`, `backend/app/execution.py`, tests | T-CT-1 | parallel dispatch on two mock providers, human pick, loser discarded by compare-and-swap; tests pass | yes (refs) | blocked on T-CT-1 |
| T-FE-2 | D UI gaps | Codex | `frontend/src/validation/*`, `frontend/src/workbench/approval.tsx`, their tests | T-CT-1 and the matching backend tickets | each gap wired to its contract; npm test and build pass | no | blocked on T-CT-1 |

New tickets come from the open rows of the current milestones (D, G level 1, then C.5). Add them here before they start.
