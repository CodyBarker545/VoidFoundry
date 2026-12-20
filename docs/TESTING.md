# Verification

Run from VoidFoundry after setup. Stop existing dev servers before verify.py.

For timing, append `--durations=15` to the pytest command below. This separates fixture setup, test execution and teardown. For a focused run, replace `backend/tests` with a test file or a `file.py::test_name` selector. Run the full suite for regression verification.

The [SQLite fixtures](../backend/tests/conftest.py) give each test a fresh file under `tmp_path`. They set `PRAGMA synchronous=OFF` on each connection to avoid waiting for disk flushes during schema creation and commits. Foreign keys, transactions and application restart tests still use real SQLite files. These fixtures cannot verify durability across an OS crash or power loss. Use the normal database factory on a disposable file for checks that require production synchronization settings. The separate Alembic and startup checks use normal settings.

If another instance owns the default ports, use `scripts/verify.py --alternate` for startup checks on 5174 and 8001. This diagnostic exits after verification. Chat writes still require the normal 5173 origin. The script refuses occupied ports. For disposable pytest fixtures set `$env:TEMP=$env:TMP='D:\SoftwareEng\VoidFoundryWorkspaces'` in the test shell.

## Writing tests

This section is the one home for how tests are designed. It applies to Claude and Codex builders, the test engineer and reviewers.

**The design rule: use the cheapest test that still proves the behaviour.** There is no time limit per test. Slowness is a symptom; the 2026-12-18 test audit (`D:\SoftwareEng\VoidFoundryWorkspaces\test-audit\REPORT.md`) found the cause was design. Tests rebuilt a whole system (plan, task run, real checker, review) just to assert one response. Many neighbouring tests rebuilt the same system for each case.

1. **Start from existing coverage.** The ticket's brief (docs/ORCHESTRATOR.md, "The brief") names the tests and fixtures that already cover the behaviour; read them before editing. Extend an existing test when the new assertion belongs to a flow it already builds. Add a new test only for behaviour nothing proves yet. Never add a duplicate.
2. **Don't build a system to check a decision.** Don't start a real checker, create a Git repository or worktree, or run a full workflow just to assert a response, a status code, a validation message or a policy decision. Call the function, or use the lightest fixture in the table below.
3. **Keep real integration checks where the interaction itself can break.** That means:
   - subprocess validation (success, failure, timeout);
   - Git worktree, merge and revert mechanics;
   - database concurrency on the app's real settings;
   - the exit gate on real change sets;
   - one end-to-end flow per feature.

   The feature's other cases test their own branch directly.
4. **Load once, run all, close.** (The human's rule, 2026-12-19.) A test file loads everything it needs once (a module- or session-scoped fixture: one Git repository, one app, one database, one fake session), runs all its tests against that setup, then closes everything at the end. Don't rebuild the setup per test. Loop over cases inside one test, or share the fixture when the tests don't change it; a test that must change shared state works on its own copy or restores it. Parametrize only for genuinely different code paths.
5. **A slow test needs a reason, not rejection.** Its docstring says what interaction it proves. If conftest doesn't already mark it `slow`, mark it.
6. **Validation assertions opt in to the real checker** with `@pytest.mark.validation_test` and `@pytest.mark.usefixtures("real_checks")` (see Test tiers). Everything else gets prepared results.
7. **No sleeps as waits.** Wait on a signal with a deadline of at most 60 s. Stop every thread, executor or background turn a test starts in `finally`, with a bounded wait (`hanging_sends` in `test_workbench.py` for scripted turns).
8. **Shared fixtures live in `backend/tests/conftest.py`.** Extend them rather than copying a rig or importing a fixture from another test module. Changing a shared fixture is test-engineer work (docs/ORCHESTRATOR.md).
9. **Assert codes and states, not copy,** unless the wording is the requirement. Name the behaviour a test protects in its name or docstring.

### Unit or integration?

Added 2026-12-19 at the human's request. The test asks one of two questions: "does this logic decide correctly?" (unit test) or "do these real pieces work together?" (integration test). Decide in this order:

1. **Can plain inputs and outputs show the behaviour?** Write a unit test: no Git, no subprocess, no real checker; a database fixture only if the rule reads rows. Examples: upload limits and image headers, the push regex and other command classifiers, state transitions, approval and budget rules, redaction, analytics totals, badge mapping.
2. **Does the bug only appear with real Git, the file system, the migrated database or a child process?** Write an integration test (rule 3 above lists where).
3. **Does an integration test already build this flow?** Test the new case on the deciding function as a unit test. Don't add another integration test for one more branch of the same flow.
4. **Is it a security or data-loss boundary** (push guard, path containment, reserved locations, protected paths, execution switches, revert)? Keep at least one real integration test for it, even when unit tests cover the logic; a fake can hide the exact failure that matters.

**Frontend:** component tests with a fake server are the unit level and the default. The proxy, real backend and browser checks are integration-level and happen in the orchestrator's screenshots or an approved demo, not in the Vitest suite.

**Balance:** aim for most tests (about 70–80%) to be unit tests, with about one end-to-end flow per feature. A brief that adds integration tests says why each one needs the real piece. A reviewer flags an integration test that only checks a decision.

### Which fixture to use

Pick the first row that can express the test. Costs are the audit's means (2026-12-18, before prepared validation made the review-flow rows faster). They show what each fixture builds; they are not limits.

| Need | Fixture | Builds per test | Cost (mean) |
|---|---|---|---|
| Pure function, parser, policy rule | none | nothing | ~0 s |
| Database rows only | `schema_engine` (conftest) | a copy of the migrated schema | ~0.05 s |
| Empty database | `empty_engine` (conftest) | a blank SQLite file | ~0.01 s |
| Git repository, exit gate, diff rules | `rig` (test_execution_core.py) | Git repository, commit and app | ~3 s |
| Runtime and policy checks | `rt` (test_runtime.py) | Git repository | ~2.6 s |
| Local worker and worktrees | `lo` (test_local.py) | Git repository and LocalWorker | ~2.6 s |
| Workbench (hand-driven) sessions | `wb`, `workbench`, `gate` | app, session and validation | ~4–6 s |
| A reviewed branch, approvals, merge | `review_rig` (test_review.py) | full flow with prepared checks | ~6.5 s |
| A kept branch with assets or approval | `kept` (several files) | `review_rig` plus plan, run and review | ~7–14 s |
| Validation itself | `real_checks` + `validation_test` | a real child pytest | ~14 s |

If you need a branch that has already been proposed, and the test doesn't change it, share one per module rather than building one per test. To see what a test costs, run `python -m pytest <file> -q -n 4 --durations=0 --durations-min=1`.

## What the suites cover

Session transcript, timeline and shell checks live under `frontend/tests`, alongside `board-live.test.tsx`, `board-history.test.tsx`, `board-files.test.tsx`, `board-close.test.tsx` and `board-overlap.test.tsx`. Backend orchestration tests (`backend/tests/test_orchestration.py`) use scripted providers and the labelled mock. They make no model calls. `test_acceptance_workflow` covers the full select, ask, plan, revise and restart workflow, with byte-identical project files at the end. `alembic check` compares against `var/foundry.db`. Upgrade that file with both servers stopped and backed up, or point `VF_DATABASE` at a disposable file after `alembic upgrade head`.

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

**Zero model calls.** `backend/tests/conftest.py` has a session fixture that ends the run with exit code 2 unless `VF_MODEL_CALL_BUDGET` is exactly `0` in the environment when pytest starts (unset counts as refused), so a suite run can never reach a real model. Tests may still monkeypatch the variable inside a test. Set it before every run, as the commands below do.

**Test workspace root.** Tests build synthetic repositories under pytest's temporary folder (`TEMP`/`TMP`), and that folder must be inside the test workspace root, so a test can never write a real project. `backend/tests/conftest.py` sets `policy.WORKSPACES` (the root the app code and several test modules check against) and a session fixture ends the run with exit code 2 if pytest's temp folder is outside it. The default root is `D:\SoftwareEng\VoidFoundryWorkspaces`. To use a faster disk, create a folder on an SSD and set `VF_TEST_WORKSPACES` to it, with `TEMP` and `TMP` pointing at the same folder. The override is refused (a usage error, no tests run) if the folder is not an existing absolute local folder, is or contains the platform repository, or is or contains or lies inside `Game` (Pawns of Divinity) or `ChampionsInsight`. Failed-test folders stay under the root (`pytest-of-<user>`); delete them by hand, and keep the root itself.

Hang safety (T-SUITE-1): `pytest.ini` sets `faulthandler_timeout = 300`, so a test stuck for 5 minutes prints every thread's stack (it only dumps; it does not stop the test, and under xdist the dump goes to the worker's stderr). `backend/tests/test_database_concurrency.py` opens the engine with the app's real settings (WAL plus busy timeout, no journal override) and runs 12 threads that open new pooled connections together, then create sessions, append events and read them back; the T-BE-37 bug (a journal-mode switch on every connect) fails it with "database is locked". The human-workbench specs built by `lo.make` use `session_timeout=60` so a stuck turn ends inside the test.

Validation, review and change approval tests (Milestone D: `backend/tests/test_validation_loop.py`, `test_review.py`, `test_change_approval.py`) run local task sessions in real Git worktrees of a synthetic repository. Since T-SUITE-2, `review_rig` returns a prepared passing validation result by default; only tests that opt in with the `real_checks` fixture run the real child pytest (correction, failed, post-merge and re-validation tests). The implementer and the reviewers are scripted mock adapters; a second mock is registered under the `codex` name in the test only, for cross-provider selection, so `VF_MODEL_CALL_BUDGET` stays 0. They cover review pass, correction of blocking findings, escalation, fail-closed reviewer output, reviewer edits, same-provider fallback, change approval, staleness after branch, target, policy and profile changes, the route guard and the merge gate.

Integration tests (`backend/tests/test_integration.py`) use the same rig plus disposable repositories: integration records, post-integration validation, rollback and automatic revert, refusal on conflict, the swap-back failure paths, and escalation resolution.

**Test tiers (T-SUITE-3).** `pytest.ini` registers two markers and turns on `--strict-markers`. A plain `python -m pytest backend/tests` and `scripts/check.ps1` still run every test: markers only select, nothing skips by default.

* `slow`: a full-flow test (git repository, worktrees, review, merge or workbench; about 3 s or more). `backend/tests/conftest.py` marks a test slow when its fixtures include any of `review_rig`, `kept`, `escalated`, `pair_rig`, `pair`, `gate`, `wb`, `workbench` or `loop` (`SLOW_FIXTURES`); a few other tests over about 3 s carry an explicit `@pytest.mark.slow`.
* Fast tier: `python -m pytest -m "not slow" backend/tests -q -n 4`. Which tier each check uses is set in docs/ORCHESTRATOR.md; the full gate (`scripts/check.ps1`) always runs every test.
* `validation_test` guard: a test that asserts about validation results must carry `@pytest.mark.validation_test` and `@pytest.mark.usefixtures("real_checks")`. If it has the marker but not `real_checks`, `review_rig` fails the test at setup with a message saying so, instead of silently giving it a prepared passing result. The guard cannot detect a validation test that has neither, so add both whenever a test asserts about validation, correction rounds, failed or post-merge validation (Writing tests #6).

**Speed (2026-12-16).** The suite runs in parallel with `pytest-xdist` (each worker has its own temporary folders and its own copy of the schema). The full database schema is built once per worker and copied for each test (`schema_template` and `schema_copy` in `backend/tests/conftest.py`); test engines skip disk flushes and keep the rollback journal in memory. `pytest.ini` keeps temporary folders only for failed tests. Most remaining time is real Git and child processes writing small files, so the workspace drive dominates the run time: on the spinning `D:` drive a `git add` plus `git commit` takes about 0.5 s, against about 0.1 s on an SSD.

Measured on the 8-logical-core development machine with 554 tests passing and 15 skipped (isolated mode, `vf-worker` uninstalled), `VF_MODEL_CALL_BUDGET=0`. The runs were back to back while two other lanes were working on the same machine (CPU load 18-34% at the start and end of each run), so treat differences under about 10% as noise:

| Workspace root | Workers | Wall time | Result |
|---|---|---|---|
| `D:` (HDD) `VoidFoundryWorkspaces` | `-n 4` | 3 min 00 s | 554 passed, 15 skipped |
| `C:` (NVMe) `VoidFoundryTestWorkspaces` | `-n 4` | 1 min 45 s | 553 passed, 1 failed (flaky, below), 15 skipped |
| `C:` (NVMe) | `-n 4`, second run | 1 min 58 s | 554 passed, 15 skipped |
| `C:` (NVMe) | `-n 8` | 1 min 35 s | 554 passed, 15 skipped |

An SSD cuts the suite from about 3 min to about 1 min 45 s to 2 min (`-n 4`), and `-n 8` gains little more. `test_local.py::test_two_sessions_in_parallel_in_separate_worktrees` fails intermittently on either disk (2 of 5 isolated runs on `D:`, 1 of 5 on the SSD, "the session could not be started"); it is not caused by the disk, so rerun it alone before treating it as a regression. Keep an eye on free space on a system drive: the suite itself leaves little behind when it passes.

Recommended command (adjust the folder to your SSD; it needs a few hundred MB free):

~~~powershell
$root = 'C:\VoidFoundryTestWorkspaces'
$env:VF_TEST_WORKSPACES = $root; $env:TEMP = $root; $env:TMP = $root; $env:VF_MODEL_CALL_BUDGET = '0'
.\.venv\Scripts\python.exe -m pytest backend/tests -q -n 8
~~~

Without an SSD, use the default root with `TEMP` and `TMP` set to it and `-n 4` (on the spinning drive `-n 4` beat `-n 8` in an earlier measurement, 2 min 48 s against 3 min 17 s).

~~~powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q -n 4   # or the SSD setup above
.\.venv\Scripts\python.exe -m alembic check
npm test --prefix frontend
npm run build --prefix frontend
.\.venv\Scripts\python.exe scripts/verify.py
git rev-parse --show-toplevel
git fsck --full
git -C ../Game ls-files VoidFoundry
~~~

The last command should print nothing. The startup check uses ports 5173 and 8000, tests the HTML, transformed module and proxied health, registry, project and real provider probes, then terminates the servers. Automated tests use temporary SQLite databases, fixtures and local Python child processes. If Windows denies junction creation the test examines an existing profile junction with lstat only. Vitest renders the app against mocked responses.

## Prepared vs real validation in review-flow tests

The `review_rig` fixture (`backend/tests/test_review.py`) returns a prepared passing validation result, the shape the real runner returns, instead of running a child `pytest` per check. Tests about approval, assets, merge, audit and review behaviour use it by default. A test that asserts about validation results, correction rounds, failed validation, post-merge validation or re-validation requests the `real_checks` fixture (`backend/tests/conftest.py`), for example `@pytest.mark.usefixtures("real_checks")`. Real subprocess validation stays covered for success, failure and timeout in `test_validation.py` and `test_validation_loop.py`, and by one end to end test, `test_supervised_review_merge_and_rollback_on_a_disposable_repo` in `test_g_rehearsal.py`.

## One-command candidate check (`scripts/check.ps1`)

`scripts/check.ps1 [-Path <worktree>] [-Workers 4] [-Workspaces <root>]` runs the whole candidate check on one tree: the backend suite (`TEMP` and `TMP` inside the workspaces root, `VF_MODEL_CALL_BUDGET=0`, `-p no:cacheprovider`, `-n <Workers>`), `alembic heads` (fails unless exactly one head), `npm test --prefix frontend` and `npm run build --prefix frontend`. It first prints the tree fingerprint (HEAD sha plus a hash of the uncommitted diff and untracked files), then writes `<root>\runs\check-<sha>-<hash>-<time>.json` with the fingerprint, per-part status, counts, failed test names and wall time, and one log per part. It exits non-zero if any part fails. A green summary counts only for the exact fingerprint it names. The interpreter is `<Path>\.venv` or else the platform checkout's `.venv` (override with `-Python`); `-SkipBackend` and `-SkipFrontend` run a subset and the summary then says `passed_partial`.

Exit codes and logs are kept apart. Each step's pass or fail comes only from the tool's own exit code (`alembic heads` also needs exactly one head). Reading or parsing a step's log happens afterwards and cannot change the verdict: if the log is missing, unreadable or fails to parse, the step keeps its tool-decided status and gains a `collection_error` field (and a `warnings` entry) with the message; its counts and failure list are then empty. The overall result and exit code are failed (non-zero) only when a tool failed. A `collection_error` means the summary's detail for that step is incomplete, not that the step failed; read the log path if it exists.

`-Trace` is off by default and leaves the command line and environment untouched. When set, the backend step runs pytest with `-p vf_trace -p vf_diag`, `PYTHONPATH` prefixed with `D:\SoftwareEng\VoidFoundryWorkspaces\diag` (override with `-TraceDir`), `VF_TRACE_OUT` and `VF_DIAG_OUT` set to `<run base>-trace.jsonl` and `<run base>-diag.jsonl` beside the summary, and `VF_TRACE_OBSERVE=120`; the summary's `trace` object records `enabled` and both paths. The plugins are observe-only. Gate selection, including when the push gate requires trace, lives in [Orchestrator](ORCHESTRATOR.md).

Helpers for checking the script itself: `-PytestTarget`/`-PytestArgs` narrow the backend run, `-DryRun` prints each command line and the trace environment without running anything or writing a summary, and `-SimulateLogLoss` deletes each log before it is parsed (to exercise `collection_error`).

Run it through the job runner so it has a deadline and a record:

~~~powershell
.\scripts\run-job.ps1 -RunId check-<id> -Ticket <id> -Minutes 15 -Command powershell `
  -Arguments '-NoProfile -File scripts\check.ps1 -Path D:\SoftwareEng\VoidFoundry-ui'
~~~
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
