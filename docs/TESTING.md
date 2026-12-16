# Verification

Run from VoidFoundry after setup. Stop existing dev servers before verify.py.

For timing, append `--durations=15` to the pytest command below. This separates fixture setup, test execution and teardown. For a focused run, replace `backend/tests` with a test file or a `file.py::test_name` selector. Run the full suite for regression verification.

The [SQLite fixtures](../backend/tests/conftest.py) give each test a fresh file under `tmp_path`. They set `PRAGMA synchronous=OFF` on each connection to avoid waiting for disk flushes during schema creation and commits. Foreign keys, transactions and application restart tests still use real SQLite files. These fixtures cannot verify durability across an OS crash or power loss. Use the normal database factory on a disposable file for checks that require production synchronization settings. The separate Alembic and startup checks use normal settings.

If another instance owns the default ports, use `scripts/verify.py --alternate` for startup checks on 5174 and 8001. This diagnostic exits after verification. Chat writes still require the normal 5173 origin. The script refuses occupied ports. For disposable pytest fixtures set `$env:TEMP=$env:TMP='D:\SoftwareEng\VoidFoundryWorkspaces'` in the test shell.

Orchestration tests (`backend/tests/test_orchestration.py`, `frontend/tests/chat.test.tsx`) use scripted providers and the labelled mock. They make no model calls. `test_acceptance_workflow` covers the full select, ask, plan, revise and restart workflow, with byte-identical project files at the end. `alembic check` compares against `var/foundry.db`. Upgrade that file with both servers stopped and backed up, or point `VF_DATABASE` at a disposable file after `alembic upgrade head`.

Execution tests (`backend/tests/test_execution.py`, `frontend/tests/execution.test.tsx`) build real disposable Git repositories under the test temp folder and use scripted specialists or the labelled mock. They cover:

* the end-to-end run with upstream patches;
* gateway path, content, hardlink and junction attacks;
* refused escalations and approval binding;
* cancellation and leases;
* crash recovery and resume;
* plan supersession.

Each test asserts that the synthetic project is unchanged and that no workspace is left. Run them with `TEMP` and `TMP` set to `VoidFoundryWorkspaces`. `test_execution.py` drives the legacy restricted mode (tool-less specialist, `vf-edits` gateway) and is kept, not extended.

Runtime tests (`backend/tests/test_runtime.py`, Milestone C) run sessions through `SessionManager` with the script-driven mock adapter and `DirWorker` (`backend/tests/dirworker.py`), a test-only worker that mirrors the `vf-*` helper semantics with host directories and never runs programs. They cover exit-gate rules on synthetic and real Git change sets, `wsl.exe` argv construction and fail-closed worker status, start guards, task and human approvals, plan/ask/auto modes, limits and budgets, event redaction, discard and recovery. Worker escape tests (`backend/tests/test_worker_escape.py`) probe the real `vf-worker` distribution and run only with `VF_WORKER_TESTS=1`: Windows mounts and programs, egress including DNS and the Windows host, firewall and `sudo`, platform files, cross-project access, `vf-run` program allowlist and the gate diff.

Execution core tests (`backend/tests/test_execution_core.py`, Milestone C0) cover the code that carries over to the agent runtime. They register scripted fakes under the `mock` provider name, so `VF_MODEL_CALL_BUDGET` stays 0, and set `VF_SCHEDULER=0` to drive the scheduler tick by tick. They cover:

* task contracts and `build_contract`;
* approval states (approved, stale per bound field, invalidated, pending) and re-checks at dispatch;
* dependency order, blocked dependents, concurrency and lease conflicts;
* workspace creation and cleanup, change collection and the patch-gate re-check of paths written outside the gateway;
* `recover()` after a simulated crash;
* `gitsafe` (scrubbed environment, hooks and fsmonitor never run, with a control run proving the vector is live), `secretscan` and `scope`.

The fixture refuses to run unless the pytest temp folder is inside `VoidFoundryWorkspaces`.

Validation, review and change approval tests (Milestone D: `backend/tests/test_validation_loop.py`, `test_review.py`, `test_change_approval.py`) run local task sessions in real Git worktrees of a synthetic repository with a real pytest validation profile. The implementer and the reviewers are scripted mock adapters; a second mock is registered under the `codex` name in the test only, for cross-provider selection, so `VF_MODEL_CALL_BUDGET` stays 0. They cover review pass, correction of blocking findings, escalation, fail-closed reviewer output, reviewer edits, same-provider fallback, change approval, staleness after branch, target, policy and profile changes, the route guard and the merge gate.

Integration tests (`backend/tests/test_integration.py`) use the same rig plus disposable repositories: integration records, post-integration validation, rollback and automatic revert, refusal on conflict, the swap-back failure paths, and escalation resolution.

**Speed (2026-12-16).** The suite runs in parallel with `pytest-xdist` (`-n 4` on the spinning `D:` drive, where 4 workers beat 8: 2 min 48 s against 3 min 17 s; `-n auto` on an SSD; each worker has its own temporary folders and its own copy of the schema). The full database schema is built once per worker and copied for each test (`schema_template` and `schema_copy` in `backend/tests/conftest.py`); test engines skip disk flushes and keep the rollback journal in memory. `pytest.ini` keeps temporary folders only for failed tests. Most remaining time is real Git and child processes writing small files: on a spinning disk (`D:` on the development machine) a `git add` plus `git commit` takes about 0.5 s, against about 0.1 s on an SSD, so the workspace drive dominates the run time.

~~~powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q -n 4
.\.venv\Scripts\python.exe -m alembic check
npm test --prefix frontend
npm run build --prefix frontend
.\.venv\Scripts\python.exe scripts/verify.py
git rev-parse --show-toplevel
git fsck --full
git -C ../Game ls-files VoidFoundry
~~~

The last command should print nothing. The startup check uses ports 5173 and 8000, tests the HTML, transformed module and proxied health, registry, project and real provider probes, then terminates the servers. Automated tests use temporary SQLite databases, fixtures and local Python child processes. If Windows denies junction creation the test examines an existing profile junction with lstat only. Vitest renders the app against mocked responses.

## Optional model use

### B.5 mock checks

With the same TEMP and TMP settings above, run `python -m pytest backend/tests/test_intelligence.py -q` using the repository virtual environment. Each scenario gets its own synthetic catalog, SQLite file and project folder under the sibling test workspace. The fixture substitutes a reserved root inside that test directory so production overlap checks stay enabled. It uses scripted providers under the mock name and a zero real-call budget. The game, analytics and empty concept cases each restart, change one section, check affected items and task links, and request a selective revision. Frontend tests include `frontend/tests/projects.test.tsx`.

### Approved provider smoke only
Only after the operator reviews credentials, permissions and possible charges, choose one command. Never run these in CI.

~~~powershell
.\.venv\Scripts\python.exe -m backend.smoke codex --approve-model-use
.\.venv\Scripts\python.exe -m backend.smoke claude --approve-model-use
~~~

Each uses a single fixed prompt, no retries, a 30-second execution deadline, and a disposable Git repository inside D:/SoftwareEng/VoidFoundryWorkspaces/scratch. The expected answer is OK. The smoke tool checks task and execution status, approval, event order, session UUID, final answer and text redaction against a fresh SQLite database inside the disposable Git metadata. It prints event kinds, status, fixed error codes, session verification, event count and available token counts. It deletes the database with the repository. Codex smoke mode uses --ephemeral. CLI-owned histories can persist. A successful run would verify one interaction, not continuation, project permissions or implementation quality.

