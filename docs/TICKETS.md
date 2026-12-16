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
| T-BE-0 | D/G sprint 1 backend | Orchestrator | none (verify and commit only) | — | focused: test_readiness, test_review, test_validation_requirements, test_execution_core, test_baselines, test_candidates, test_sprint_policy, test_database, test_integration pass; `alembic heads` single head | already reviewed for features 1–2 | failed twice: BE0-r1 (under load, 18 failed) and BE0-r2 (quiet machine, exit 1: 198 passed, 3 failed, 1 error; review session branch not deleted after a failed review (test_review.py:211), KeyError status in the corrected-review test, WinError 32 file locks on worktree cleanup) |
| T-TOOL-1 | tooling | Claude | `scripts/run-job.ps1`, `scripts/check.ps1`, `docs/ORCHESTRATOR.md`, `docs/TESTING.md` | — | a dummy job records run ID, status, log, deadline and exit code; a job past its deadline is killed and recorded as `timeout`; `check.ps1` prints fingerprint and counts and exits non-zero on failure | no | done (commit d3e72f9; runner spot-checked by orchestrator; check.ps1 backend and alembic parts not yet run end to end) |
| T-TOOL-2 | test reliability (the "worker did not finish" timeout on `main` only; the empty-output failure is T-BE-6) | Claude | `backend/tests/conftest.py`, `backend/tests/test_execution_core.py` helpers, `scripts/stress.py`; diagnosis note if the cause is in app code | — | reproduce "worker did not finish" and the parallel-worktrees flake under load with a recorded rate, then 0 failures in the same number of runs after the fix | no | ready (UNRESOLVED flake: "worker did not finish" not reproduced or explained yet; never closed by a green rerun) |
| T-BE-1 | G readiness (B1) | Claude | `backend/app/readiness.py`, `backend/app/database.py`, new Alembic revision, `backend/tests/test_readiness.py` | T-BE-0 | activation accepts only level = highest + 1 (409 otherwise); a unique (project, level) constraint; concurrent duplicate refused; test_readiness passes | yes (migration) | ready |
| T-BE-2 | D review defaults (B2, B4, B5) | Claude | `backend/app/projects.py`, `backend/tests/test_review.py` | T-BE-0 | a catalog with `review: {mode: off}` and no reason still loads (warning recorded); an opt-out reason with mode on keeps the defaults; nested `.github` covered; test_review passes | yes (approvals) | ready |
| T-BE-3 | D policy hash (B3) | Claude | `backend/app/execution.py`, `docs/IMPLEMENTATION.md`, its tests | T-BE-2 | decision recorded: existing approvals either stay valid when the effective policy equals the pre-sprint default, or the one-time invalidation is documented; tests assert it | yes (approvals) | ready |
| T-FE-1 | G readiness UI (F1) | Codex | `frontend/src/projects/ReadinessPanel.tsx`, `frontend/tests/readiness.test.tsx` | T-BE-0 | posts `next_level`, button labelled with it, hidden when null; npm test and build pass | no | done (run FE1-r1 exit 0, commit 8ff682c) |
| T-CT-1 | contract gaps | Claude | `docs/SPRINT1_CONTRACT_ADDITIONS.md` only | T-BE-0 | shapes written for: per-change review trigger, re-run selection preview, accept-regression note, best-of-two pick and discard | no | ready |
| T-BE-4 | D best of two (row 22) | Claude | `backend/app/candidates.py`, `backend/app/execution.py`, tests | T-CT-1 | parallel dispatch on two mock providers, human pick, loser discarded by compare-and-swap; tests pass | yes (refs) | blocked on T-CT-1 |
| T-FE-2 | D UI gaps | Codex | `frontend/src/validation/*`, `frontend/src/workbench/approval.tsx`, their tests | T-CT-1 and the matching backend tickets | each gap wired to its contract; npm test and build pass | no | blocked on T-CT-1 |

New tickets come from the open rows of the current milestones (D, G level 1, then C.5). Add them here before they start.

| ID | Milestone row | Owner | Allowed files | Depends on | Check | Review | Status |
|---|---|---|---|---|---|---|---|
| T-BE-5 | unblocks T-BE-0 | Claude | backend/app/review.py, validation_loop.py, sessions.py, local.py, correction.py, execution.py; test_review.py / test_execution_core.py only if the test is wrong | — | test_review + test_execution_core pass twice; the 4 failing tests from BE0-r2 pass 5 times alone; then T-BE-0's check rerun by the orchestrator | yes if the fix touches session cleanup or refs | failed: none of the 4 BE0-r2 failures reproduced or explained (all UNRESOLVED). Check not clean: unmodified tree failed 2 of 5 runs (KeyError status/validation from empty execution output; other tests each time), builder version 1 of 2. Builder left speculative retry and sleep changes in local.py and execution.py, uncommitted, not a fix |
| T-TOOL-3 | tooling | Claude | scripts/check.ps1, scripts/run-job.ps1, docs/TESTING.md | T-TOOL-1 | each step records its own tool exit code (pytest, alembic, npm) separately from log collection and parsing; a missing or unreadable log, or a parse error, is recorded as a `collection_error` warning and never changes a step's pass or fail; a test that deliberately deletes the log after a passing step shows `passed` with a warning | no | ready |

## Recovery (2026-12-16, after T-BE-5)

- Snapshot of the c-local tree (sprint 1 backend + T-BE-5 retries): `refs/snapshots/c-local-20261216-pre-separation` (`bdcc334`) and `D:\SoftwareEng\VoidFoundryWorkspaces\snapshots\c-local-20261216-pre-separation.zip`.
- T-BE-5's four retry hunks: `snapshots\T-BE-5-retry-hunks.patch`. They are excluded from the candidate and are not a fix.
- Sprint candidate: branch `c-local-sprint-candidate` (`397a47b`, parent `8981608`), fingerprint `FBAD4B030D52`, identical to the BE0-r1 and BE0-r2 tree. Status: implemented, unverified (failed BE0-r1 and BE0-r2).

| ID | Milestone row | Owner | Allowed files | Depends on | Check | Review | Status |
|---|---|---|---|---|---|---|---|
| T-BE-6 | empty execution output on the sprint candidate (separate from T-TOOL-2) | Claude | test-only diagnostic in `backend/tests/test_review.py` / `backend/tests/test_execution_core.py` helpers (no app change, no retry) | — | on failure the diagnostic records run ID, run state, every TaskExecution row (id, state, created_at, output length, exit or error) and the worker result, so the failing boundary is named: worker did not exit successfully / adapter received no output / Foundry did not save it / the test read the wrong row. Then a fixed budget of N=5 runs of test_review.py + test_execution_core.py (-n 4, same settings, nothing else running) on `8981608` and on `c-local-sprint-candidate`, recording every run. Not reproduced = inconclusive. | no | ready (UNRESOLVED; existing logs have no captured output, so they cannot name the boundary) |
