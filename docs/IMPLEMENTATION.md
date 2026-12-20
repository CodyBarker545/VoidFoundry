# Void Foundry implementation tracker

Dated verification evidence. Milestone definitions and status are in [MILESTONE.md](MILESTONE.md) and [milestones/](milestones/).

## December 18, 2026 - T-BE-36 A valid .glb on a branch is allowed but flagged for review

Human rule: a valid `.glb` within 50 MiB on a local branch is allowed but is a finding, so the operator confirms before merge; other binaries stay refused. `exitgate.review` takes an optional `glb_check` (passed only for local sessions by `SessionManager._gate`, which uses `assets.glb_blob_check` on the blob id); a valid file yields `GP-ASSET-1 binary 3D asset: review required`, a bad header, wrong length, over-cap or unreadable one yields `GP-FS-6 invalid 3D asset: <reason>`, other binaries `GP-FS-6 binary content`. Local findings already end the session `blocked`, which needs `confirm` to merge, so no new mechanism. The gate diff (`LocalWorker.changes`) and the approval hash (`local.revision_patch`) drop `--binary` (blob ids on the `--full-index` lines bind the bytes) and the raw record now uses `--no-abbrev` so the manifest holds full blob ids; `MAX_OUTPUT` is unchanged. The reviewer prompt gets path, size and blob id for binary files (`review.binary_notes`). The asset routes also accept a kept workbench session id. UI: the asset list shows the review note. Approvals recorded before this change for branches with binary content would go stale (text-only hashes are unchanged). Evidence: `backend/tests/test_binary_assets.py` (18 tests, 5.5 MiB GLB).

## December 18, 2026 - T-BE-35 A Keep that errors never deletes the agent's work

Live demo bug: a 5.3 MB `.glb` made `git diff --binary` exceed `gitsafe.MAX_OUTPUT`, and `SessionManager.end` then discarded the worktree and branch and recorded a clean `discarded` with no error. Rule now: in local mode a propose that raises anywhere (gate, git limit, adapter close, failed turn, event or Patch write, a locked database) keeps the worktree and branch, ends the session `state=failed`, `outcome=keep_failed`, `error="keep_failed: <reason>"` (also on `session.ended`), and raises `SessionError("keep_failed")`. The outcome is deliberately not in `KEPT`: `kept()` refuses it, so review, approval, merge and integrate all refuse it with `state`; only `discard_branch` (via `unchecked()`) and startup recovery know it. The Keep route answers 409 `keep_failed` naming the branch. No retry was implemented: discard is the way out. Decided discards, `no_changes` and `rejected` still delete; `gitsafe.MAX_OUTPUT` and the exit gate's binary rule are unchanged (T-BE-36). The workbench session view shows the kept-branch text. Evidence: `backend/tests/test_keep_failure.py` (8 tests, real 5 MiB file).

## December 18, 2026 - T-BE-34 Workbench branches need validation or a commit-bound override

Rule: with a `validation` section, a workbench branch is change-approved and merged only with a passing `ValidationRun` of its exact tip, or an override recorded for that exact tip when validation is missing. "Validate this branch" (`POST /sessions/{id}/validate`, `branch.validate`) runs the profile in a background thread like post-merge validation, applies `baselines.assess` (a regression finding fails the run; regression acceptance is still checked at approval and merge) and writes a `ValidationRun` (no execution, attempt = per-session count). Overrides live in the new `validation_overrides` table (Alembic `t660`, parent `s650`, single head) and are made by `POST /sessions/{id}/validation-override` (`merge.validation_override`, reason length only). The override never stands in for failed or running validation (409 `validation_failed`, `validation_running`), the cross-provider review (`_require_cross_provider` no longer skips workbench rows), change approval or the merge, and a moved tip voids evidence and override at approval and at merge (409 `validation_stale`). Task branches are unchanged. UI: `ValidationOverride.tsx` in the approval panel. Mock only; no real model run.

## December 17, 2026 - T-BE-31 Codex 0.178 groundwork (no model call) and docs housekeeping

Part A. The installed Codex resolves to the npm package's `vendor/.../bin/codex.exe` and reports `codex-cli 0.178.0` (`--version`); the adapter is still verified only against 0.130.0 and is unchanged. From `--help` output only: `app-server`, `--listen stdio://` (now also the default) and `--disable <FEATURE>` are all present; nothing the adapter uses was removed or renamed. The help cannot confirm the JSON-RPC protocol, the `thread/start` reply fields or that `hooks`, `plugins` and `apps` are still feature names (isolated mode only); those need one real session. `docs/CODEX_0178_NOTES.md` records the help excerpts, the unknowns and what happens at startup today: local mode does not refuse (it emits `session.cli` with `verified=false`, `codex.py:141-143`) but aborts on any protocol mismatch; isolated mode refuses (`wire.py:120-123`, `codex.py:132`); doctor warns (`doctor.py:187-189`). New operator command `backend/app/codex_reverify.py` (`prepare`, `record`, `clean`), modeled on `compare.py`: `prepare` builds a disposable synthetic repository under `VoidFoundryWorkspaces\benchmarks\codex-reverify-<random>` and prints the model, call limit (1), timeout, CLI path and version, exact argv and plan hash with no model call; `record --plan P --confirm HASH --allow-real` refuses unless the hash, flag, `VF_MODEL_CALL_BUDGET`, repository fingerprint, argv and CLI still match and `record.lock` is absent, then runs one app-server session with one turn (every server request declined, no retry) and writes the raw stream to `fixture-candidate.jsonl` in the plan folder, never to `backend/tests/fixtures`. `backend/tests/test_codex_reverify.py` (29 tests) uses a fake `.py` CLI only. Not run: any real Codex session; it needs the human's yes.

Review fixes (same day). `record` now checks the `thread/start` reply like the adapter's local-mode checks (cwd, `on-request`, `user` reviewer, `workspaceWrite`, writable roots in the repo or CODEX_HOME) and stops with `settings_mismatch`, before any turn, on a mismatch or missing field; candidate, client writes and `result.json` are written in `finally` blocks; the CLI runs under `local.LocalProcess` (job object, KILL_ON_JOB_CLOSE); the candidate is scanned with `find_secret` (count only); the prepare summary and the notes state the sandbox and local-configuration limits. RECOVERY.md "Known gaps (collected)" item 1 is marked fixed with its test. `test_codex_reverify.py` now has 29 tests.

Part B. `README.md` ended with 15 NUL bytes (a UTF-16LE `# VoidFoundry` heading appended after the last paragraph); only the NUL bytes were removed, so the file is text again. `docs/RECOVERY.md` citations were re-checked against the code and 22 lines of line numbers were updated (main.py startup block, `Executor.recover`, `resume_run`, integration revert, chat budget checks, `tasks.py` resume route, evaluation folders and others); no wording changed. Several numbers had already drifted before T-BE-27/29/30. 
## December 18, 2026 - T-BE-32 Contract traceability (C12, C14)

`TaskContract` gains `team_version` (newest operator-approved team version, from `teams.approved_team_version`, same rule as the team versions API), `profile_hash` (sha256 of the full profile snapshot), `requirement_ids` and `roadmap_ids`. `schema_version` stays "1": the fields are additive with "unknown" defaults, so stored contracts still validate and keep their `contract_sha`; re-execution compares an old contract without the new fields. `PlanTask` gets optional capped `requirement_ids` and `roadmap_ids`; `save_plan` refuses IDs missing from the project's current requirement or roadmap version (only for new or changed tasks). Empty fields are omitted from task content, so existing plan fingerprints and approvals are unchanged (pinned in `backend/tests/test_contract_trace.py`). Workflow templates cannot set the IDs: `workflows.py` lists them in `AUTHORITY` and leaves them out of `TASK_FIELDS`, so a template carrying them is refused at load; the from-workflow route also returns 422 (nothing written) if `save_plan` raises `PlanRejected`. C12 and C14 are `[~]`: no test yet dispatches a run through the executor and checks the stored contract's `team_version` and `profile_hash`. No migration. Mock only.
## December 18, 2026 - T-BE-33 workbench `/review` (Milestone C5)

`POST /sessions/{id}/review` accepts an optional `provider` (claude, codex or mock; it must be in the project's permitted providers and registered adapters, else 409 `provider`). Without it `review.select` is unchanged; with it the choice replaces the rule and `same_provider` is still computed, so the protected-path and large-patch cross-provider refusal applies to a chosen same provider. Workbench sessions (no execution) can now be reviewed: `review.workbench_contract` synthesizes a read-only contract (project, session id, base revision, policy hash, execution limits; deliverables, acceptance and validation read "not available (workbench session)"; empty write scope), and a passing validation is not required because workbench sessions have no validation concept. Task-branch behaviour is unchanged. The reviewer still runs as a `review` driver, Plan mode session. The `review.request` audit row gains `workbench: true` for workbench sessions only. Frontend: `/review [claude|codex]` (bad argument shows help) and a Review branch button open `ReviewPanel` (queued, running, passed, failed with findings, error), polling every second until a terminal state or unmount. Evidence: test_workbench_review, test_manual_review, test_review, test_audit_coverage, test_g_rehearsal 73 passed; vitest workbench.test.tsx and workbench-review.test.tsx 34 passed; npm run build ok. Mock adapters only, no browser render.

## December 17, 2026 - T-BE-27 audit coverage (revert, manual review, runs) and dispatch execution check

New audit rows, written post-commit by the existing pattern (actor `local-operator`, trusted metadata only, `audit_record_failed` on the response when the append fails): `integration.revert` and `integration.auto_revert` (actor `platform`) from `Integrations.revert` (data: integration_id, kind, merge_commit, revert_commit, reason), `review.request` from the manual review route (review_id, revision, reviewer_provider, same_provider; no model output), and `run.create`, `run.cancel`, `run.resume`, `run.reexecute` from `tasks.py` (run_id, plan_version, plus conversation_id / task_count / source_run_id as applicable). `Executor._dispatch` now refuses when the project lost `agent_execution`: nothing is queued, the run becomes `interrupted` (the state `resume_run` accepts) with `DISPATCH_DISABLED` as its detail. `test_g_rehearsal.py` expects the full seven-entry order. Finding: `advance` already fails a run with stale approvals when permissions change (the policy hash covers them), so the dispatch guard is reachable only between `advance` and dispatch; the test calls `dispatch` directly. Tests: `test_audit_coverage.py` (9), `test_g_rehearsal.py`.
## December 17, 2026 - T-BE-29 one-command start and read-only preflight

`backend/app/doctor.py` (`python -m backend.app.doctor [--json] [--production]`) reports ok, warn or fail with a fix per check: Python and packages, database path and alembic current versus head (read-only SQLite connection, never upgraded or created), node, npm, node_modules and dist freshness, claude and codex `--version` against the adapters' verified versions, a guarded write probe under the workspaces root plus free disk, ports 8000 and 5173 (bind test), the model call budget, and the project catalog with each project's execution setting (catalog JSON only). Exit code 1 on any fail; output passes the secret filter. `scripts/start.ps1` runs doctor, `alembic upgrade head`, starts the backend and frontend with logs in var/logs and stops exactly those process trees on exit; `-Production` builds the frontend and sets `VF_SERVE_FRONTEND=1`. `main.create` mounts `frontend/dist` at `/` after all routes when that variable is 1 and the build exists (off by default) and sets `VF_UI_PORT=8000` so the existing origin guard accepts same-origin requests from port 8000 only in that mode. `test_doctor.py` 17 tests. Not verified: start.ps1 was not run by the tests; the production mode was exercised with a stub dist only.
## December 17, 2026 - T-BE-30 Reusable workflow templates (plan shapes), Milestone F

Three built-in templates in `backend/workflows` (`fix-with-test`, `feature-with-review` with a `code_reviewer` task last, `refactor-safe`): an objective, declared `{placeholders}` (label, length cap of at most 300) and tasks that carry only `PlanTask` fields. `workflows.py` refuses unknown or authority fields (permissions, execution, validation commands, approvals, assignment, provider, model and similar) at load, caps the file at 32 KiB, requires the name to match the file, refuses undeclared placeholders and credential-shaped template text, and builds a worst-case plan (every value at its cap) so a template can never fail validation at fill time. `GET /api/workflows` lists them (422 when a file is malformed, like `/templates`). `POST /api/projects/{pid}/conversations/{cid}/plan/from-workflow` takes `{workflow, values}`: values must be exactly the declared set, 1 to cap characters, whitespace-collapsed and screened with `find_secret`; substitution is single-pass plain text, so `{...}` in a value stays literal. The plan is checked with `check_assignments` against the project's team and stored as a new unapproved version through the new shared `plans.save_plan` (chat's `store_plan` now calls it too; behavior unchanged), with a system message carrying `meta.plan` so the plan card renders, and an `plan.from_workflow` audit entry (workflow name, hash, version, task count, never the values). Approval is untouched: no approval row is written, no run is created, and the operator approves with the existing routes. A conversation that already has any plan gets 409 (chat keeps one plan per conversation and changes it only by revising it, so an existing plan is treated as pending). Frontend: `chat/WorkflowPicker.tsx` (lazy list, choose, fill, task preview with the values filled in, Create plan) is rendered above the composer in `Chat.tsx` only when planning is permitted and the conversation has no plan. Checks: `test_workflows.py` 27 passed; with `test_chat.py` and `test_audit.py` 58 passed; `test_orchestration.py` and `test_plan_assignment.py` 19 passed; `workflow-picker.test.tsx` 5 passed; `tsc --noEmit` passed. Not verified: this worktree has no `node_modules`, and the shared one lacks `three`, so `vite build` and the existing `chat.test.tsx` and `plan-assignment.test.tsx` could not run here (they fail on the `three` import before any test); the picker was never rendered in a real browser; no CSS was added.
## December 17, 2026 - T-BE-24 supervised native vs Foundry comparison (prepared, not run; review fixes applied)

`compare.py` (operator command: `prepare`, `launch`, `clean`; no route) prepares ONE comparison of Claude Code run natively and the same task through Foundry's single-agent session: one synthetic task (`backend/benchmarks/compare-task.json`), a reproducible start commit, two clones without a remote under `VoidFoundryWorkspaces\benchmarks\compare-<random>`, the Claude Code executable and version Foundry's worker uses (refused unless it is the adapter's verified 2.1.347) and a plan with a hash the human confirms after seeing the model, call limit, timeout, both full command lines, permission statement, asymmetries and database. `launch` needs `--confirm`, `--allow-real` and `VF_MODEL_CALL_BUDGET` of at least the limit, refuses changed copies, edited or malformed plans and mismatched command lines, takes `launched.lock` exclusively, runs each side once with no retry, verifies with the task's checks and writes `report.json` and `report.md`. Review fixes: Foundry's side now has the same request cap (`CappedClaudeAdapter` appends `--max-turns N`; `--max-turns` counts agentic turns, not API requests, and not auxiliary small-model calls); `--test-fake` accepts only a `.py` script; the lock blocks a re-launch after a crash; the default database is a migrated file inside the plan folder and the app database is refused; command lines are recomputed and compared and a missing plan key is a clean refusal; permission wording says what the CLI may auto-allow; Foundry exit-gate findings are reported with a note when it failed only on them; Foundry's stop reason is the failing reason; a native timeout that still verifies is noted; kill errors cannot stop the report; `clean` prints what it leaves. `evaluation.py` gained `SupervisedSessionManager` (a subclass: edit requests allowed, every other request denied at once, `sessions.py` untouched), `run_supervised`, an optional `repo` argument on `attempt` and `Attempt.findings`. Verified with a fake CLI and the mock adapter only (`test_compare.py`); no real model was called, and the real flags' behaviour (`acceptEdits` denying other requests headlessly, `--max-turns` semantics) is unverified until the first supervised launch.
## December 17, 2026 - T-BE-25 Milestone E first slice: .glb on the Changes card

`backend/app/assets.py` adds `GET /api/projects/{pid}/changes/{patch_id}/assets` (the change id is the Patch id the Changes card already uses) and `.../assets/{path}`. The listing is derived from the kept branch (`manifest.branch`) against the patch base revision with `git diff --raw`, added or modified regular `.glb` files only, read with `git cat-file` (never the working tree); each has path, size, sha256 and a GLB header check (glTF magic, version 2, declared length equals size, JSON first chunk with a plausible length, and both the total length and the JSON chunk length 4-byte aligned). Invalid files are listed with a reason and refused (409); files over 50 MiB are listed as too large and refused (413); the single-asset route reads and hashes only the requested blob once (the blob id is content addressed), a Git timeout is a 409, the branch is always addressed as `refs/heads/<branch>` so a same-named tag cannot win, symlink `.glb` entries are never listed; paths must be in the listing (traversal, absolute, backslash, drive and unlisted paths are 404). Responses carry `model/gltf-binary`, `nosniff` and `no-store`. No table, nothing is written to the project. `frontend/src/changes/AssetPreview.tsx` renders an Assets area on each Changes card with a kept branch and an inline three.js viewer (GLTFLoader, orbit, zoom, reset, no external fetches, compressed meshes and no-WebGL show a message, GLTFLoader gets its own LoadingManager, everything including materials, textures and the GL context is disposed on close or unmount) loaded lazily; `three` 0.187.0 is the only new dependency. Checks: `test_assets.py` 37 passed, `asset-preview.test.tsx` 8 passed, execution, validation and app tests 15 passed, build ok. Not verified: the viewer was never rendered with real WebGL (tests use a mocked viewer); no asset approval, provenance, placement or generation yet. Known gaps: no texture or triangle-count limits (a valid 50 MiB GLB can still be heavy to render) and the viewer does not resize with its container.
## December 17, 2026 - T-BE-26 Milestone G rehearsal, recover() fix, activation checklist

`backend/tests/test_g_rehearsal.py` walks one disposable synthetic repository through the real app with mock adapters: chat plan, plan approval, run, kept blocked branch, merge gate refusals (cross_provider_review_required, findings), passing manual cross-provider review, change approval, merge (commit, parent and file contents asserted on the target), validated integration, revert through the app route (target tree equals the pre-merge tree, revert on top of the merge in first-parent history), a second revert refused (409 state), the audit chain (`plan.approve` x2, `change.approve`, `branch.merge`; verifies), no push (subprocess spy, no remote) and an untouched sentinel folder. A second test proves a project without `agent_execution` is refused at run creation, approve-and-run, session start, resume, re-execute, branch actions and revert, and creates no rows. `discard_workspace` (`execution.py:317-331`) now catches `OSError` per folder, logs name and errno only and returns false, so `Executor.recover()` continues past a locked folder (RECOVERY.md known gap 1, fixed; tested with a monkeypatched `rmtree`). New `docs/ACTIVATION.md` is the operator checklist with file:line for each switch. Found, not fixed: the revert route, manual reviews and run creation write no audit row; `Executor._dispatch` has no execution check of its own (the refusal is at run creation). Not verified: any real project, provider, remote, UI or real Windows file lock. Check: see the commit message and final report.

## December 17, 2026 - T-BE-21 benchmark results page

`frontend/src/analytics/Benchmarks.tsx` adds a read-only "Benchmarks" section to the Analytics page, loaded on click like Token usage: a paged runs table (started, suite, provider/model, strategy, state with stop reason such as "stopped: budget (model calls)", verified rate, median seconds, repetitions, budget used/limit), a run detail (configuration with "profile not injected (label only)", results grouped by task with outcome, checks, seconds and usage, "not reported" when absent), and a side-by-side comparison of two or more runs that refuses different suite hashes. Empty state names the operator command; no control starts, stops or changes a run. Verified with mocked fetch only (`tests/benchmarks.test.tsx` 7 passed, existing analytics tests 9 passed, `npm run build` ok); not run against a live backend or a browser, and no benchmark results exist yet.

## December 17, 2026 - T-BE-22 recovery runbook and tests

`docs/RECOVERY.md` is an operator runbook for the failures the app can hit: restart mid-run (what `Executor.recover`, `SessionManager.recover` and the lifespan reconcile, and how to resume), orphaned worktrees, branches and workspace folders (Resources page, the safe Git cleanup, what each `VoidFoundryWorkspaces` folder is for and what is safe to lose), failed or half-done integrations (`integration_record_failed`, `audit_record_failed`, revert refusal reasons), SQLite backup, restore and migration failure, a broken audit chain, provider failures, the call budget, and accidental deletion of the workspaces folder (2026-12-17 Explorer delete, restored from the Recycle Bin). Every claim cites code with file:line and a test. `backend/tests/test_recovery.py` adds 6 tests through `main.create`: startup marks live sessions, running manual reviews and analysis jobs interrupted and keeps ended branches; startup removes orphan local worktrees and `vf/` branches (including one whose folder was deleted by hand) and keeps a proposed branch; Resources reports an orphan executor folder, a restart removes it and leaves another database's folder; the manual `git worktree prune`, `remove`, `branch -d` refusal and `-D` sequence; a file-copy backup restored, migrated from r640 to head, audit chain verifying and the app starting on it (rows written after the backup are lost without the chain showing it); an unknown stamped revision refuses the upgrade and changes nothing. App code is unchanged. Known gaps recorded in the runbook, not fixed: `discard_workspace` does not catch an `rmtree` error, so a locked file could abort startup (code reading only); no reconciliation of merge commits against integration records; migration atomicity on SQLite untested; `VF_MODEL_CALL_BUDGET` resets at each restart; interrupted sessions cannot be resumed. Not verified: nothing ran against a real `var/foundry.db`, a real provider, or the WSL worker. Check: `test_recovery.py` 6 passed.
## December 17, 2026 - T-BE-23 reusable project templates

`backend/templates/*.json` holds three onboarding presets (python-library, web-frontend, godot-game). `onboarding.read_template` accepts only marker, description, technologies, specialties, sections and execution limits, rejects any authority field (permissions, providers, best_of_two, write classes, validation and so on) with a clear error, and builds a probe `ProjectSpec` so the real models validate every template at load. `Registration` gained optional `template`; `register` applies the template defaults, then explicit operator fields win, an unknown template is a 422, and the response reports the template name and file hash. `GET /api/projects/templates` lists them. The Projects registration form has a template select (None default) with a preview. The origin is not stored (needs a migration). Checks: test_templates, test_onboard, test_intelligence 35 passed; vitest templates, projects, config-panel, app 15 passed; `npm run build` built.

## December 17, 2026 - T-BE-18 audit log page, audit flush deprecation

`audit.py` appends with a Core `insert(AuditLog)` executed under the writer slot and process lock instead of the deprecated `Session.flush([row])`, so seq and prev_hash stay race-free and no unrelated pending objects flush; test_audit.py is clean under `-W error::sqlalchemy.exc.SADeprecationWarning`. Settings gains an "Audit log" section (`settings/AuditLog.tsx`): newest-first table of time, action label, project, subject, data pairs (values cut at 200 chars) and short hash, an action filter, "Older" paging by `before_seq` (50 per page) and "Verify chain". settings.test.tsx now allows exactly one select (the filter) and the buttons Refresh, Verify chain, Older. Not done: `providers-settings.test.tsx` still asserts no select and needs the same one-line update (outside this ticket's files).
## December 17, 2026 - T-BE-19 project configuration panel

`frontend/src/projects/ConfigPanel.tsx` is now the single configuration UI on the Projects page; the old inline Approve/Reject buttons, "Edit proposal JSON" editor and TeamEditor were removed from `Projects.tsx` and their capabilities moved into it. It shows each part (requirements, team, roadmap) with version, state and history; pending parts and the whole configuration with impact (stale and uncovered requirements, changed roadmap items, plan tasks to re-review) and approve or reject buttons that confirm first and POST `/decisions` with `{target, fingerprint, decision}`; the team editor (role selection, responsibilities, addendum and member `preference` provider class, which stays editable as role assignment); item edits for requirements and roadmap; and an "Advanced: edit proposal JSON" disclosure for requirements and roadmap that posts the same body as before (so `questions` and `recommendation` stay reachable). Decisions stay disabled while a part has unsaved edits. Only the project's provider allowlist is shown locked ("Changed in the permissions workflow"). 409/422 detail is shown bounded to 400 characters and the overview refreshes after each request. Gap: the overview does not report when or by whom a part was decided. Checked: config-panel, projects and app frontend tests 13 passed, build passed, test_intelligence 24 passed. Not opened against a running backend.
## December 17, 2026 - T-BE-20 evaluation foundation: benchmark runner and results

`evaluation.py` (migration `s650`: `evaluation_runs`, `benchmark_results`; `human_ratings` deliberately not created) adds a JSON suite format (synthetic tasks with inline fixture files, a prompt, verification scripts and a mock script that only the mock adapter reads), `backend/benchmarks/smoke.json` (two tasks, one passing and one failing by design), and `run_suite`. Each task x repetition builds a throwaway Git repo in a fresh folder, runs ONE single-agent session through `SessionManager` (human driver, auto mode, local worktree, exit gate, edits only under `src/`), then runs the verification scripts on the kept branch with the platform validation runner (fixed interpreter, scrubbed environment, job object), records one result row (outcome, check counts and capped failing ids, seconds, reported usage only, session id) and deletes the repo and branch. The operator command is `python -m backend.app.evaluation run|show`; a non-mock provider needs `--allow-real` and a positive `VF_MODEL_CALL_BUDGET`, and `max_model_calls` is capped by that variable and becomes the same `Budget` the session manager takes from before every real turn. A budget stop (model calls or an injected-clock time check) ends the run `stopped` with reason `budget`, records the rest as `skipped` and starts no further attempt. Read-only `GET /api/evaluation/runs` (limit 100) and `/runs/{id}` (results limit 500) use the usual guard; no route starts a run. Review fix round: `--database PATH` (the command prints which database it opened and refuses with "not migrated to s650; run alembic upgrade head" when the tables are missing), a delete guard (only a direct `bench-` child of the work folder is removed), `profile_injected: false` beside `profile_revision` in the configuration, and a failure-path cleanup test. Limits to know before a real benchmark: the call budget is per process (the CLI and the server each hold their own `VF_MODEL_CALL_BUDGET`); suite files are trusted operator input whose scripts run on the host with no sandbox, so use only operator-reviewed suites with real providers; the driver is human with no human present, so in a real run non-edit tool requests stall until the session timeout, which must be solved before the first real benchmark; the command is operator-only by convention, not an enforced boundary; `max_seconds` is checked before each attempt, so verification can exceed it. Leftover `projects` rows are named `benchmark <task key>` (find them with `name LIKE 'benchmark %'`) and stay because `agent_sessions` references them. Verified: `test_evaluation.py` plus `test_database.py` 30 passed, one head `s650`. Not verified: no real provider ran (budget 0); each attempt leaves one `projects` row (path of a deleted repo) because `agent_sessions` needs it; session sessions run in auto mode, so a real CLI approval request would wait for the session timeout.

## December 17, 2026 - T-BE-16 provider management, read-only

`provider_admin.py` adds `GET /api/providers/overview`: per provider availability, CLI version verified against the adapter fixture version, default model, projects allowing it, the newest categorized turn failure in the last 7 days with the fixed operator sentence from T-BE-11 (unknown codes show category `other` and no message, never raw provider text), recent session and failure counts, and the shared model-call budget. Status reuses the existing locked, threaded probes; no model session starts. Settings shows one card per provider; Resources' Refresh stays the page's only button. Built by Codex; checked by the orchestrator: provider_admin plus providers, adapters, failure_reasons, chat and resources 130 passed, frontend suite 202 passed, build passed.
## December 17, 2026 - T-BE-17 tamper-evident audit log

`audit_log` (migration `r640`) is an append-only, SHA-256 hash-chained record of operator actions: change approval and revocation, merge, discard, escalation resolve, candidate decision, plan approve and approve-all, and regression acceptance (note length only). `audit.py` appends under SQLite's writer slot then a process lock, screens data for secrets, and exposes `GET /api/audit` (filters, newest first, limit 500, `before_seq` paging) and `GET /api/audit/verify` (first bad seq and reason). SQLite triggers reject UPDATE and DELETE; this guards against accidents, not against someone with the database file (`id` is outside the hash and tail truncation needs an external anchor to detect). Candidate decisions, plan approvals and regression accepts record in the action's transaction; branch actions record after the manager commits, and a failed audit write there keeps the successful response and adds `audit_record_failed: true` (merge validation still schedules; no-op revokes are not audited). Built by Codex, independently reviewed, fix round applied; checked by the orchestrator: audit plus database, change_approval, integration, candidates, baselines, chat, orchestration and local 184 passed, one head r640. Known nit: `Session.flush(objects)` at audit.py:106 raises a SQLAlchemy deprecation warning.

## December 17, 2026 - T-FE-7 UI for the live-demo findings

`Reexecute.tsx` shows a 409's `problems` under the refusal text (at most 20, then "and N more"); `Regressions.tsx` names the test for per-test findings and keeps the check-level wording otherwise; the Changes page (`Execution.tsx`) offers "Review and merge on Tasks" for kept branches, switching pages through `App.tsx`'s page state and opening that run. Built by Codex; checked by the orchestrator: full frontend suite 195 passed, build passed.

## December 17, 2026 - T-BE-11 say why things failed

Known provider `turn.failed` categories (usage or rate limit, sign-in required, context exceeded) map to fixed operator sentences (`providers.py`) in task error text (`execution.py`, `tasks.py` `execution_view`; code stays `session`) and in automatic and manual review reasons (`review.py`, `sessions.py`); unknown reasons keep the old text. `stale_run` detail names the real cause (base changed, approval, attempt limit, or the bounded problem list) with `problems` unchanged, and run summaries name tasks waiting for a decision instead of "All selected tasks completed". Found in the Sprint 3 live demo (Codex usage limit). Built by Codex; checked by the orchestrator: test_failure_reasons plus local, runtime, providers, review, manual_review, reexecute_preview, policy_hash, execution_core and validation_loop: 360 passed.

## December 17, 2026 - T-BE-10 regressions per test

Baselines record each check's failing test ids (`Measurement.failed`, sorted, capped at 500) and `compare()` reports each newly failing test as a `new_failure` with `test` set, so a baseline with known failing tests no longer hides new ones (seen in the live demo with test_shipping). The check-level finding stays when no per-test data explains a failure (crash, build error, old baseline without `failed`); stored JSON stays compatible, no migration. Check: test_baselines, test_candidates, test_integration 63 passed.

## December 17, 2026 - T-BE-12 token usage analytics endpoint and Token usage section

Added `backend/app/analytics.py` and read-only `GET /api/projects/{pid}/analytics/usage?group_by=provider|model|role|task|kind|day&since&until` (guarded like the other project reads, 404 for an unknown project, 422 for a bad group or date, at most 500 rows by calls then key). Calls come from chat assistant messages, analysis jobs, task sessions (and task executions that have no session), automatic review runs and manual reviews; review sessions are not double counted. Numbers go through `telemetry.normalize`; a metric is None when no call reported it and listed in `unavailable` when any call lacked it; nothing is estimated. `Analytics.tsx` gains a "Token usage" section (group-by selector, rows, totals, "not reported", unavailable note) that loads when opened, so the existing slice and its single-request test are unchanged. Verified: `test_analytics.py` 7 passed; `analytics-usage.test.tsx` and `analytics.test.tsx` 9 passed; frontend build ok. Not verified: real provider data, large histories (rows are aggregated in Python).

## December 17, 2026 - T-FE-6 finish a half-done decision, refresh after manual review

`CandidateComparison.tsx` offers an operator-clicked "Finish the decision" built from the `decision_incomplete` 409's `pending` (no auto-submit, no retry on failure; without `pending` it explains instead). `approval.tsx` `ManualReview` refreshes approval data once when polling reaches passed, findings or failed. Built by Codex; checked by the orchestrator: vitest d-gaps + sprint-validation 28 passed, full frontend 188 passed, build passed.

## December 17, 2026 - T-BE-8 re-run selection preview and selection_hash (contract section 9)

Added read-only `GET /api/projects/{pid}/runs/{run_id}/reexecute-preview` (tasks in plan order with `reason` and `because`, `retained`, `selection_hash`). Preview and `POST .../reexecute` share one selection and precondition function (`execution.py` `Executor._reexecution_selection`); the hash is canonical JSON hashed in `reexecution.py`. POST accepts an optional `{selection_hash}` and recomputes it under `dispatch_lock`: a difference is 409 `selection_stale` and nothing is created; no body keeps the old behaviour. Built by Codex; checked by the orchestrator: test_reexecute_preview, test_execution_core, test_policy_hash, test_sprint_policy 146 passed.

## December 17, 2026 - T-BE-7 accept-regressions requires a note (contract section 10)

`POST .../validation-runs/{id}/accept-regressions` now requires `{"note"}`: stripped, 1 to 500 characters, 422 on a credential-looking value or an extra field, no body-less fallback. `Regression.accepted_note` (null by default) lives in the existing `ValidationRun.regression` JSON, so no migration. A second accept returns the stored regression unchanged (first note and time kept). Check: test_baselines, test_candidates, test_integration 37 passed.

## December 17, 2026 - T-BE-9 manual re-review of a kept task branch (contract section 8)

Added `POST /api/projects/{pid}/sessions/{session_id}/review` (202 with `review_id`, `validation_attempt`, `trigger: "manual"`, `state: "running"`) and `GET .../sessions/{session_id}/reviews/{review_id}` (`branches.py`), and `reviews` in GET review now lists manual reviews with `review_id`, `trigger` and `validation_attempt`. Storage is a new `manual_reviews` table (Alembic `q630`, down `p620`), not new `ReviewRun` columns: `ReviewRun` is unique on (execution_id, attempt) and its attempt number is the correction loop's, so a separate table cannot occupy or renumber a slot. Preconditions and the "running" record are created in `SessionManager.start_manual_review` under `merge_lock` (the lock merge, discard and approval already use, so the tip check cannot race them); the worker is a daemon thread owned by the manager (`manual_workers`, the same pattern as the scheduler and integration threads) and does not hold the lock while the reviewer runs. Any worker error ends the record in `failed` with a generic reason; `SessionManager.recover()` (called by `Executor.recover` at start) marks a leftover `running` manual review `failed` with reason `interrupted`. Completed automatic reviews of the same revision also count for `already_reviewed`. Follow-up (human approved): the merge gate (`sessions.py` `_require_cross_provider`) takes the most recent completed review of the revision, automatic or manual, and needs it cross-provider, not failed and without blocking findings; a worker that cannot start fails its record (`review_start_failed`); and candidate-comparison's `decision_incomplete` carries `pending` (`candidates.py`). `candidates.py` candidate review status still reads only `ReviewRun`.

Checks (TEMP and TMP on D:, `VF_MODEL_CALL_BUDGET` 0): `python -m pytest backend/tests/test_manual_review.py backend/tests/test_review.py backend/tests/test_change_approval.py backend/tests/test_candidates.py -q -n 4 -p no:cacheprovider --tb=short` gave 85 passed in 125.71 s; `python -m alembic heads` gave `q630 (head)`. Follow-up final check (test_manual_review, test_candidates, test_review, test_change_approval, test_integration): 125 passed in 311.33 s; `alembic heads` gave `q630 (head)`.

## December 17, 2026 - T-BE-4 best of two: pick one candidate, discard the other (contract section 11)

Added `POST /api/projects/{pid}/tasks/{execution_id}/candidate-decision` (`candidates.py`), the `candidate_decisions` table (Alembic `p620`, unique on each execution id) and `decision` on candidate-comparison. Under the session manager's `merge_lock` (the lock merges take) it checks compatibility, validation and review, then both expected revisions; any difference is 409 `stale_revision` with `changed` and nothing touched. The loser branch is then deleted by compare-and-swap (`LocalWorker.delete_branch`, one `update-ref` transaction); only after that succeeds the loser outcome `discarded` and the decision row are written in one transaction, then the worktree is removed (a failure there is a `worktree_cleanup_failed` warning). Follow-up fixes after independent review: the winner's tip is verified in the same `update-ref` transaction as the loser delete, `discard_branch` takes `merge_lock`, both expected revisions are compared before validation state, the decision stores both revisions (repeats compare both and answer from the row even after the winner was merged), and a failed decision write is 500 `decision_record_failed` with the loser branch deleted: an identical repeat completes it and candidate-comparison answers 409 `decision_incomplete` meanwhile. The CAS deletes the loser branch even though it is checked out in the loser's own worktree, by design; no check was added. Tests in `backend/tests/test_candidates.py` use real branches and worktrees of a synthetic repository, no model runs. Parallel dispatch of two providers does not exist yet (`execution.py` dispatches one attempt per task with one provider).

## December 16, 2026 - Independent review test timings on D:

At `84bdebb` and after editing only `backend/tests/test_review.py`, ran `.\.venv\Scripts\python.exe -B -m pytest backend/tests/test_review.py -q -n 0 --durations=20 --tb=short` with one process for test scheduling, model budget zero and TEMP, TMP and VF_TEST_WORKSPACES set to `D:\SoftwareEng\VoidFoundryWorkspaces`. Discarded two overlapping baselines. No competing test jobs observed for the measured pair (pytest-436 and pytest-437). Both passed all 35 tests. Elapsed time fell from 167.38 s to 109.11 s (34.8%). One pair, no full-suite extrapolation.

Ten reviewer cases spent 81.76 s before and 32.79 s after in their test bodies, including 42.60 s to 17.20 s for the five failure cases. They now supply passing check results for base and task revisions instead of creating validation checkouts and running nested pytest. Git task and reviewer worktrees, integrity checks, review decisions and persistence remain real. Two policy tests build typed specs without Git or SQLite. The successful review, correction and re-review, repeated blocking, failing validation and review-off paths retain real validation. Scripted adapters only. No other test files run.

## December 16, 2026 - T-FLAKE-4 post-merge worktree cleanup no longer turns a merge into an error

After a successful merge, `SessionManager.merge` discarded the session worktree and let a `PermissionError` (WinError 32, a scanner briefly holding a file) escape, so the API returned an error, the outcome stayed unmerged and the response lacked `integration_id` although the merge commit and integration row existed. The cleanup now catches only `OSError` and `GitError`, logs the exception class, records a `session.warning` with `code=worktree_cleanup_failed`, the worktree path and the class and message, then sets `outcome=merged` and returns the result normally. `discard_branch` (the user discarding a branch) stays fatal because cleanup is the operation there. A leftover worktree blocks nothing: `create_workspace` uses new session ids and `discard` already runs `worktree remove`, `rmtree` and `worktree prune` against an existing folder, so a later discard of the same ref can succeed. `LocalWorker.discard` now compares paths through `_contained` (strips the `\\?\` prefix) like T-FLAKE-3. Tests: merge with a failing discard (`PermissionError`, `GitError`; failed on the old code with a 409) and discard under a long-path-prefixed `resolve` plus an outside-path refusal. No retries or sleeps.

## December 16, 2026 - T-FLAKE-3 worktree containment check no longer fails at random on Windows

`LocalWorker.create_workspace` resolved the not-yet-existing worktree path, which on Python 3.13 / Windows intermittently came back with the `\\?\` long-path prefix and failed the "under the worktrees folder" test, reported as "worktree inside project". It now creates and resolves only the worktrees folder, builds the candidate as `resolved_worktrees / project_id / session_id` (ids are validated UUIDs), and compares through `_contained`, which strips `\\?\` and `\\?\UNC\`. Both refusals stay, with distinct messages: "worktree inside project" and "worktree outside the worktrees folder" (not reachable through `create_workspace` now; tested on the helper). Tests: a deterministic long-path-prefix test (failed on the old code), the inside-project refusal, and the helper. No security check was loosened; no retries or sleeps.

## December 16, 2026 - T-BE-3 execution policy hash upgrade

For projects with validation configured, policy hash version 2 binds the effective review policy, including the Sprint 1 defaults and T-BE-2 changes. The upgrade intentionally invalidates existing plan and task approvals and bound task contracts. The readiness settings hash also changes, so existing activation records show hashes from the older settings. Re-approve the plan and tasks under the current policy. If the UI calls for a new activation record, record it when the UI offers the next eligible level.

Run creation, scheduling and selective re-execution report an execution policy change when the stored hash identifies it. Task execution and review-session contract checks report the same cause using the existing error codes. Verification for `backend/tests/test_policy_hash.py` was by source review. The orchestrator runs pytest on the lane tree.

## December 16, 2026 - T-BE-2 review defaults: tolerant loading, opt-out only when off, nested .github

`ReviewPolicy` no longer raises for `mode: "off"` without `opt_out_reason`, so an old catalog entry cannot stop startup. `effective()` keeps review on with the platform defaults and sets `warning`, shown in `GET /tasks` `policy.review_policy.warning` (no catalog warning mechanism exists). The reason replaces the defaults only when `mode` is `off`; `on` plus a reason keeps them, with operator globs added and a lower line threshold respected. Default protected paths now include `**/.github/**`. An existing assertion that `on` plus a reason waives review now uses `mode="off"`. Tests: `backend/tests/test_review_policy.py`.

## December 16, 2026 - T-BE-1 activation: only the next level, once per project

`POST /activation` now accepts exactly the highest recorded level plus one (1 when none); anything else is 409 `not_next_level` naming the expected level. The not-ready and blocked-item refusals are unchanged. `previous_level` is removed (no frontend or other test used it; the one test was updated). Alembic `o610_activation_unique` replaces the plain index with a unique index on (project_id, level); the upgrade keeps the earliest row per pair (created_at, then id), deletes the rest and logs the count, and the downgrade restores the plain index. A concurrent duplicate hits the unique index, the IntegrityError becomes 409 `not_next_level`, and one row remains. No locks or retries. `backend/tests/test_readiness.py` covers the sequence, the simulated race and a migration round trip with seeded duplicates.

## December 16, 2026 - T-G-1 line-ending-only differences are not uncommitted

`local.dirty` and `readiness.uncommitted` no longer report a tracked file that differs from the index only by line endings (LF committed, CRLF checked out, Foundry ignoring the user's `core.autocrlf`). Both share `repo_state.drop_eol_only`: unstaged-modified entries from `git status` are re-checked with `git diff --ignore-cr-at-eol --numstat`, which lists only real hunks, mode and binary changes. Staged, deleted, renamed and untracked entries are unchanged, and a failed comparison keeps the checkout reported dirty. Because `--ignore-cr-at-eol` also hides a changed final newline, a candidate is dropped only if its working-tree bytes also equal the index blob (`git cat-file blob :path`, 4 MiB cap) after CRLF to LF on both sides; over the cap or on any read error it stays reported. `gitsafe` defaults are untouched. `backend/tests/test_repo_state.py` covers eight cases (four failed before the change).

## December 16, 2026 - T-RT-1 per-task agent and model at plan approval

The plan view returns `allowed_providers` and a per-task `assignment` (binding, approved, preference or default). Approve and approve-all accept an optional assignment with the contract's 422 and 409 checks. The choice is stored in the approval's binding JSON, so no migration is needed (head stays `n600`); a changed choice makes earlier approvals stale like any binding change. Execution and the plan view share one selection function and the execution emits one `assignment` event. `task_driver.perform()` re-derives the approved choice from the stored approval binding and still rejects a row whose provider or model differs, before any adapter launches.

## December 16, 2026 ? Sprint 1 backend lane

7. **Session counters and effective policy.** Session listings expose tool calls and denials. Task listings expose the configured validation profile name, effective correction rounds and review defaults.
6. **Best-of-two first slice.** The guarded candidate comparison reads two existing task attempts and their current validation and review evidence. Parallel dispatch, choice, CAS discard and recommendation remain open.
5. **Measured baselines.** The operator can measure target HEAD using the configured checks. Task and integration attempts compare against the latest baseline for their profile. Task approval and merge require current validation evidence and explicit acceptance of recorded regressions. A duration must exceed the baseline by both 50% and two seconds. Alembic `n600`: upgrade, schema check, downgrade to `m590`, re-upgrade and schema check passed on a disposable database.
4. **Selective re-execution.** A new run reuses the approved plan and base and checks the previous contract hashes for re-executed tasks. Selection uses recorded paths and transitive dependents among the source run's tasks. Paths with no retained patch are unknown. Existing attempt limits and approval checks apply.
3. **Validation requirements.** Deterministic stack recommendations are stored as proposals. A human can approve one with an operator-supplied command or reject it. Approved checks participate in the effective profile and policy digest and are reloaded on restart. Alembic `m590` passed the disposable round trip through `l580` with matching schema.
2. **Default cross-provider review.** The default is 500 changed lines and protected globs covering migrations, auth and permissions, CI and build configuration, lockfiles and instructions. Operators can add protected paths and lower the limit. Bypassing the defaults requires a recorded reason. Enforcement and approval checks cover local task runs with validation profiles.
1. **Readiness and activation.** The routes preserve the frontend handoff contract. Git checks use local state and the operator's catalog. Guarded activation records bind settings and never update the catalog. Higher levels record ordered decisions. Alembic `l580` passed the disposable round trip through `k570` with matching schema.

The requested four-worker runs could not start or set up fixtures due to Windows temp-directory access denials. The escalation request failed. Test discovery collected 163 focused cases. Direct synthetic smoke checks passed for readiness and activation, review defaults, validation requirement persistence and hashing, selective scheduling from stored attempts, baseline capture and guarded acceptance, candidate compatibility, and the added policy and session fields. The separate full selective-worker smoke could not create its synthetic Git workspace. The final disposable upgrade to head, schema check, downgrade to k570, re-upgrade and schema check passed. Windows denied appending to the shared contract and its escalation request failed. The feature 1 handoff stays there, and [contract additions](SPRINT1_CONTRACT_ADDITIONS.md) contain features 2?7.

## December 16, 2026 · Sprint 1 frontend accessibility and integration follow-up

Reverting an integration updates the parent status from the returned record. Readiness, integration, validation and escalation states have named status announcements. Escalation actions remain native buttons outside the alert itself. A rendered workbench test verifies the operator-action message when a merge succeeds but its integration record cannot be saved.

## December 16, 2026 · Sprint 1 candidate comparison

Tasks can compare two attempts with different providers, with compatibility enforced by the backend. The table shows each branch, revision, patch hash, validation and review. It shows a changed-file count when the existing task patch matches the reported hash. Line counts, a reviewer recommendation and winner selection with discard await a contract.

## December 16, 2026 · Sprint 1 validation baselines

Validation lists project baselines and measures a new one after confirmation. Task and integration results show measured regressions. The operator can confirm acceptance on a task attempt and see the returned decision. The acceptance route takes an empty body, so a persisted operator note awaits a contract.

## December 16, 2026 · Sprint 1 selective re-run

The run view lists failed, cancelled or held seeds before asking for confirmation. It lists the server's full task selection after queueing and links to the new attempts. An authoritative list of overlapping and dependent tasks before dispatch awaits a preview contract.

## December 16, 2026 · Sprint 1 validation requirements

The Requirements tab lists proposals and approved checks. Discovery, rejection and approval require an explicit click and confirmation. Approval records a command supplied by the operator and uses the proposal's check kind.

## December 16, 2026 · Sprint 1 review defaults

Settings shows the effective review mode, protected paths, line threshold and operator override from the task policy. Review and merge display the backend's reason when a current cross-provider review is required. The current review response does not identify which protected path or line threshold triggered the requirement.

The full frontend suite passed with 132 tests across 15 files. Fixtures cover the published API shapes. The production build passed. The browser flows have not been exercised against a running sprint backend.

## December 16, 2026 · Sprint 1 analytics session counters

Analytics displays tool calls and denials from the session listing. A mixed-response fixture verifies totals, provider and model breakdowns, per-session counts, reported zeroes and missing values. The totals now describe availability in terms of which sessions report each metric.

All six Analytics tests passed in the 123-test frontend suite, and the production build passed. The current backend listing still omits both fields, so live counter display awaits the backend addition.

## December 16, 2026 · Sprint 1 project readiness on Projects

Projects reads the selected project's readiness independently of chat availability. The checklist shows statuses, details and paths, including uncommitted files. The operator can refresh, review prior activation records and confirm a level 1 record with an optional note when all checks allow it. Execution state and the transition from activated to active come from the API. Levels 2–4 remain separate decisions.

Mock verification covered seven readiness cases and five Projects and App tests in the 122-test frontend suite. The production build passed. Live readiness and activation against the backend are unverified.

## December 16, 2026 · Milestone D round 2 fixes: revert outcome, record failure, refusal tests (mock only, branch `c-local`, Claude lane)

**1. A failed revert keeps the validation outcome** (`integration.py` `Integrations.revert`, Alembic `k570`, `database.Integration.revert_reason`). New nullable `integrations.revert_reason` holds the fixed code of the last refused revert (cleared by a successful one). A refusal from `merged`, `validated` or `revert_failed` sets `state` `revert_failed` and `reason` as before (and `revert_reason` to the same code). A refusal from `validation_failed` (also after an automatic `revert_on_failure` revert that was refused) leaves `state` `validation_failed` and `reason` `checks_failed` or `validation_error` untouched and sets only `revert_reason`; `can_revert` stays true. Response shape change, exactly: the `Integration` object gains `revert_reason: string | null`. `state` values and meanings are unchanged, except that `validation_failed` is now also what a failed revert of a validation-failed merge shows (before, it became `revert_failed` and lost `checks_failed`). The 409 revert body is unchanged.

**2. Scope and record failure** (`sessions.py` `SessionManager._record_integration`). Only merges and run integration branches that write a commit are recorded; the row is written after the commit exists. If `integration.record` raises, the merge or integrate response is now 409 `{detail: {code: "integration_record_failed", detail}}` where `detail` states that the change was written and names the target and the commit; the same commit is logged (ERROR, `backend.app.sessions`) and added to the session as a `session.warning` event `integration_record_failed` with `target` and `merge_commit`. The merge is not undone, the session branch is kept (not discarded), and no post-merge validation or revert row exists, so the operator reverts in Git by hand. The documentation of the scope is in `docs/milestones/MILESTONE_D.md`.

**3. Tests** (`test_integration.py` 30 tests, `test_database.py` 8): revert refused with the target unchanged for `moved` (compare-and-swap refused), `dirty_target`, `target_checked_out` (session worktree) and `not_restored` (the one case where the ref did move); `not_a_merge`, `not_on_target`, `Moved` and `NotRestored` at `local.revert`; `drop_branch` compare-and-swap when the branch tip moved; post-validation `validation_error` from `GitError`, `OSError` and `ValueError`; a failed revert keeping `validation_failed` (manual and `revert_on_failure`); a failed record for a merge and for an integration branch (409 code, commit in detail and log, no row, branch kept); `j560`/`k570` round trip with rows (downgrade to `i550` deletes post-integration validation runs, restores the non-null `execution_id` and `session_id`, drops `integrations` and the escalation columns; upgrade again is clean). The round trip found a real defect in the first draft of the `k570` downgrade: a batch recreate of `integrations` fails with `FOREIGN KEY constraint failed` once `validation_runs` rows reference it, so the downgrade uses `ALTER TABLE ... DROP COLUMN`.

**4. Nits.** `ValueError` from `local.revert` maps to a 409 `git` refusal (recorded as `revert_failed`/`revert_reason` `git`) instead of a 500. `resume_with_note` has exactly one way out: `discard` (it keeps the branch but merge and integrate refuse it, and a resolution is final, so a second resolve is 409 `resolved`); no re-open path was added.

**Verification.** See the run counts in the lane report; the full suite was not run.

## December 16, 2026 · Milestone D integration records, post-integration validation, rollback and escalation resolution (mock only, branch `c-local`, Claude lane)

**Integrations (Alembic `j560`).** Every merge (`SessionManager.merge`) and run integration branch (`SessionManager.integrate`) that writes a commit adds one `integrations` row (`integration.record`): kind `merge` or `integrate`, session or run, target, target tip before, merge commit, approved patch sha256 and approval id (single-branch merges), per-branch `members`, state `merged`, `validated`, `validation_failed`, `reverted` or `revert_failed`. `validation_runs` gains a nullable `integration_id`; `execution_id` and `session_id` become nullable for those runs and the `(execution_id, attempt)` key is unchanged. The merge and integrate routes start post-integration validation in the background (`Integrations.validate_later`) for projects with a `validation` section: `validation.validate` on a fresh detached checkout of the merge commit, failures classified against the pre-merge target tip. Rollback: `local.revert` runs `git revert -m 1` in a detached worktree at the current target tip and moves the target by compare-and-swap (`_advance`, the same path as a merge); allowed while the merge commit is the tip or an ancestor of it; a conflict, a moved target, a dirty checkout or a missing merge aborts with nothing changed (`revert_failed`, fixed reason). A run integration branch is rolled back by deleting it by compare-and-swap (`local.drop_branch`). `validation.revert_on_failure` (default off, left out of the dump and policy hash while off) reverts automatically after a failed validation (`reverted_by` `platform`). Escalation decisions are recorded in `escalations` (`note`, `resolved_by`, `resolved_at`).

**Round 1 follow-ups.** `local._advance` checks the swap-back after a failed `read-tree`: a successful swap-back raises `GitError` "the merge was reverted"; a refused one raises `local.NotRestored` ("the target moved again; the merge was not reverted", route code `not_restored`). `worktree add` is inside the try in `_detached`. SECURITY.md and the MILESTONE_D.md row corrected.

**Response shapes for the frontend lane** (all routes `/api/projects/{pid}/...`, local header and origin guard, errors never echo Git output).
- `GET /integrations?session_id=&run_id=` returns `{integrations: [Integration]}` (newest first, 200 at most). `GET /integrations/{id}` returns one `Integration`; unknown id is 404.
- `Integration`: `id`, `kind` (`merge`|`integrate`), `state`, `reason` (fixed code or null: `checks_failed`, `validation_error`, `conflict`, `moved`, `not_a_merge`, `not_on_target`, `empty`, `dirty_target`, `target_checked_out`, `not_restored`, `git`), `session_id`, `run_id`, `target`, `target_before`, `merge_commit`, `patch_sha256`, `approval_id`, `members` (`[{session_id, branch, revision, patch_sha256, approval_id}]`), `revert_commit`, `reverted_by` (`local-operator` or `platform`), `reverted_at`, `validated_at`, `can_revert` (state is not `reverted`), `validation` (`{required, revert_on_failure, runs: [{id, attempt, passed, revision, base_revision, seconds, checks: [{name, kind, exit_code, total, timed_out, missing, evidence}], failures: [{check, cls, detail, test, route}], created_at}]}`), `created_at`, `updated_at`. `state` is `merged` until the background validation finishes: poll.
- `POST /integrations/{id}/revert` (no body) returns `{reverted: true, commit, integration}`. Refusals are 409 `{detail: {code, detail, conflicts}}` with code `state` (already reverted), `conflict` (conflicts lists paths), `moved`, `not_on_target`, `dirty_target`, `target_checked_out`, `not_restored`, `git`.
- `POST /sessions/{sid}/merge` and `/runs/{run_id}/integrate` responses gain `integration_id` (and merge gains `target_before`, `revision`).
- `POST /escalations/{id}/resolve` body `{decision: "accept_and_hold"|"discard"|"resume_with_note", note?: string (max 2000)}`, extra fields are 422. Returns `{escalation: Escalation}`; 404 unknown, 409 `{code}` `resolved` (once only), `note` (resume_with_note without a note), `secret` (note contains a credential value).
- `Escalation`: `id`, `execution_id`, `session_id`, `trigger`, `reason`, `options`, `resolution`, `note`, `resolved_by`, `resolved_at`, `branch` (`held`, `resume_pending`, `discarded`, `merged`, `none`). It is also returned additively as `escalation` (or null) in `GET /sessions/{sid}/review`, and the task run view's `validation.escalation` gains `id`, `note`, `resolved_by`, `resolved_at`.
- Branch effects: `accept_and_hold` keeps the branch held for the normal merge decision (confirm, and a change approval with a validation section); `discard` deletes the branch and worktree; `resume_with_note` keeps the branch but merge and integrate refuse it with 409 `escalation_resume` until it is discarded. Only this route resolves an escalation.

**Verification.** `backend/tests/test_integration.py` (14 tests): merge record and post-validation pass and fail, auto-revert, clean human revert after a later commit, refusal on conflict with the target unchanged, route guard, integration-branch record and rollback, swap-back cases (read-tree fails, swap-back refused), worktree pruning, escalation decisions and guard. 14 passed. With `test_local.py`, `test_change_approval.py`, `test_validation_loop.py`, `test_parallel.py`: 91 passed and one failure of `test_local.py::test_two_sessions_in_parallel_in_separate_worktrees` under `-n 4` ("session could not be started"), which passed alone and in two reruns of `test_local.py` under `-n 4` (52 passed each), so it looks like a load flake of worktree start, not a regression. Alembic `j560`: upgrade head, check, downgrade `i550`, upgrade head, check on a disposable database: no drift. Not run: the full suite (test-runner).

## December 16, 2026 · Milestone D independent review and human change approval (mock only, branch `c-local`, Claude lane)

**Review.** `ValidationSetup.review` (`ReviewPolicy`: `mode` on/off, `require_cross_provider` globs, `cross_provider_lines`, `timeout`, operator `rules`) turns on an independent review per project. It is left out of the dump while unset, so it enters the policy hash only when set. In `validation_loop.run`, once an attempt's validation, integrity and exit gate are clean, `review.run`:
1. picks the reviewer: another provider configured for the project and registered (the `code_reviewer` preference first), else the implementer's provider and model, recorded as `same_provider`; a patch matching `require_cross_provider` or over `cross_provider_lines` without another provider fails closed;
2. builds the prompt from the diff of the checkpoint commit against the base, the contract's task fields and the cited rules (six platform rules plus the operator's) only, within the contract's prompt limit and the credential scan;
3. starts a `review` driver session (Plan mode, local mode, its own worktree branched from the task branch's commit, no execution link, every approval request denied, its own `timeout`), sends one turn, checks with `SessionManager.review_result` that the worktree has no change (committed, tracked or untracked), parses the final message and always discards the session and its branch.

`review.parse` accepts exactly one fenced `vf-review` block with JSON matching `ReviewOutput` (findings: severity `blocking`, `should_fix` or `nit`, path, optional line, evidence, rule); extra fields, unknown rules, paths that fail `scope.normalize` and credential values are rejected. Any review problem (malformed output, failed or refused session, timeout, cancellation, reviewer change, missing cross-provider reviewer) escalates with the new trigger `review` and holds the branch. Blocking findings become `correction.Attempt.review` signatures (`review|path|rule`), so they count as open items in `decide` (round limit, ineffective-correction and repeated-failure guards) and appear in `correction.request` as quoted data; after the correction the branch is re-validated and re-reviewed. A blocking finding outside the task's write scope escalates instead of widening scope. Non-blocking findings are recorded only. Records: `review_runs` (provider, model, same_provider, status, reason, usage of the review session, seconds) and `review_run_findings`; the task output's `validation` gains a `review` summary only when a review ran.

**Change approval.** `change_approvals` binds branch, tip revision, sha256 of the branch diff against the session base (`local.branch_patch`, platform Git without text conversion or external diff), base revision, merge target and its tip, policy hash and profile version (`SessionManager.change_binding`). `POST /sessions/{id}/approval` takes only the patch hash the operator was shown and an optional target (a different current hash returns 409 `changed`); `POST /sessions/{id}/approval/revoke` revokes. Both sit behind the local header and origin guard. `SessionManager.merge` and `integrate` re-check the approval at merge time for projects with a `validation` section (409 `approval_missing`, `approval_stale` with the changed fields, `approval_revoked`; integration ignores the target fields), after the existing confirm-on-blocked check. Projects without a validation section merge as before. `GET /sessions/{id}/review` keeps every existing field and adds `reviews` (review runs with findings) and `approval` (required, state, stale fields, current patch hash, revision, target, the latest approval).

**Decisions.** Review sessions are not linked to the task execution, so run views and the task's usage lookup see only the implementer session; review usage is stored on `review_runs`. The approval binds the merge target's tip as the "base revision" check, because a kept session's own base never changes. Cross-provider review for protected paths and large patches is opt-in per project rather than on by default. The approval does not replace `confirm` on blocked branches: both are needed.

**Files.** `backend/app/review.py` (new), `validation_loop.py`, `correction.py` (trigger `review`, `Attempt.review`, review items in `request`), `sessions.py` (driver `review`, `timeout`, `review_result`, change approval and the merge gate), `branches.py` (approval routes, additive review view), `local.py` (`branch_tip`, `branch_patch`), `projects.py` (`ReviewPolicy`), `database.py` and `migrations/versions/i550_review_approval.py`; tests `backend/tests/test_review.py` and `test_change_approval.py` (new).

**Verification.** `test_review.py`, 28 tests: cross-provider review in its own Plan-mode worktree (prompt holds the diff and rules but no hashes or AGENTS.md; session discarded with its branch); a blocking finding corrected in the same session, re-validated and re-reviewed; a repeated blocking finding escalates `ineffective_correction`; 0 rounds escalates `rounds_exhausted`; prose without a block, an unknown rule, an extra `approve` field, a failed reviewer turn and a reviewer that writes despite Plan mode each fail closed with the branch held and untouched; Plan mode refuses a reviewer edit; same-provider fallback recorded; a protected path without another provider fails closed before any reviewer starts; `mode: off` and failing validation skip review; the policy hash is unchanged while review is unset; 11 strict-parser cases, operator rules and credential rejection; reviewer selection and cross-provider triggers. `test_change_approval.py`, 9 tests: approve then merge; merge refused without approval, wrong hash and extra fields refused, revoke refuses merge; stale after a new branch commit (then re-approved and merged), a target change, a policy change and a profile change; integration needs approvals; header and origin guard; projects without validation merge unchanged. Backend suite with `-n 4`: 591 passed, 15 skipped in 4 min 52 s. Alembic on a disposable `VF_DATABASE`: upgrade head, `check` clean, downgrade to `h540`, upgrade, `check` clean. No model ran (budget 0). Not verified: a real Claude Code or Codex review, real Plan-mode enforcement by the CLIs (the platform's own check after the turn is what is tested), a reviewer timeout through the real deadline (a failed turn stands in for it), and UI for review findings and approval.

**Fix round 1 (Codex cross-review).** All six findings and the nit were confirmed and fixed:
- merge and integrate merge the approved commit by SHA (`local._pinned`, `Moved`). They do this only while the branch tip and the target tip still equal the approval, and they run under `SessionManager.merge_lock` together with approve and revoke. A branch that moves after the merge keeps its unreviewed commit.
- Integration checks the approval's own target and its tip, and an approval must name a target.
- `ReviewOutput.findings` is required, and the `vf-review` block must be the last thing in the reply.
- Any reviewer edit attempt fails the review, even one Plan mode refused (`_Live.write_attempts`).
- Reviewer evidence reaches the implementer only as JSON lines between `<<<vf-reviewer-data` and `>>>vf-reviewer-data`, after a fixed untrusted-data preface and the must-nots. It is capped at 500 characters per finding and 20 findings.
- The credential scan covers path, rule and evidence.
- The review row in MILESTONE_D is `[~]` (cross-provider by default for protected paths and large patches is still open).

New tests:
- strict parser cases (`{}`, null findings, trailing text, a dangling fence);
- a credential in a finding's path;
- the fenced injection evidence;
- integration with a moved target;
- a branch commit after the approval check (refused);
- a branch commit after the tip check (only the approved SHA merged, branch kept);
- a target move after the check (refused).

`test_review.py` 33 and `test_change_approval.py` 13 pass. Backend suite with `-n 4`: 600 passed, 15 skipped in 4 min 32 s. No model ran (budget 0).

**Fix round 2 (Codex re-review).**
- External Git processes are now handled by compare-and-swap ref updates; the in-process lock only serializes Void Foundry's own actions.
- `local.merge` builds the merge commit in a temporary worktree detached at the pinned target tip. It then moves the target with one `git update-ref --stdin` transaction that expects that tip (`_update_refs`). A checked-out target must be clean and is advanced with `read-tree -u -m` after the swap. If that step fails, the swap is reverted by compare-and-swap.
- `local.integrate` builds in a detached worktree from the run base. It creates the branch in one transaction that verifies every approved target pin (carried from `SessionManager.integrate`) and expects the branch to be absent. A conflict or any mismatch creates nothing.
- Finding 5 (reviewer evidence reaching the implementer) is accepted as reduced risk and stated in SECURITY.md.

New tests:
- a target commit from a separate Git process just before the ref update (merge refused, the target keeps the external commit, the checkout is clean, no temporary worktree is left, the branch is kept);
- integration with the target moved after the approval check;
- integration with the target moved at the ref write (refused, no branch created).

Focused run after a machine crash (test_change_approval, test_review, test_local, test_validation_loop, test_parallel, `-n 4`): 125 passed. The full suite is left to the coordinator on the finished candidate.

## December 16, 2026 · Escalation resolution and integration history with revert (frontend)

New shared `EscalationPanel` (`frontend/src/escalation/EscalationPanel.tsx`) shows trigger, reason, options, resolution, note, resolver and branch state, and for an unresolved escalation offers Accept and hold, Discard branch (`window.confirm`) and Resume with note (a note is required before any call). It posts `POST /escalations/{id}/resolve` and the caller refetches (run view `run.refetch`, Validation page run query, workbench review plus session). 409 codes `resolved`, `note` and `secret` read as human messages; nested `{detail: {code}}` bodies are parsed. The panel is used by `ValidationPanel` (Validation page and run view) and by the workbench session diff via the review response's `escalation`. New `frontend/src/integrations/` module: an integrations list (kind, target, short merge commit, state with validation result, reverted info) on a new Integrations tab of the Validation page and compactly under each change on Changes (by session id), a detail view with members and validation runs that polls every 3 s while the state is `merged` and validation is required (stops on a state change or after 60 polls), and a Revert button shown only when `can_revert` is true. Revert asks `window.confirm` naming target and commit, posts with no body, and maps 409 codes `state`, `conflict`, `moved`, `not_on_target`, `dirty_target`, `target_checked_out`, `git`; `not_restored` is shown as an alert headed "Operator action needed". Nothing reverts automatically. A successful merge (BranchActions, workbench) or integrate shows a "View integration {id}" control from `integration_id`. Text-only rendering; local header on every call. Built against the contract with mocked fetch only; the backend branch was not merged and not run.

**Verification (mock).** New `tests/escalation.test.tsx` (10), `tests/integrations.test.tsx` (16), `tests/integration-wiring.test.tsx` (2) and two cases added to `frontend/src/workbench.test.tsx`; `npm test --prefix frontend` passed 104 tests in 13 files; `npm run build --prefix frontend` passed. No live backend or browser walkthrough.

## December 16, 2026 · Settings and Knowledge pages (frontend)

New read-only Settings page (`frontend/src/Settings.tsx`, secret masking in `frontend/src/settings/redact.ts`) shows workspace info from `GET /api/workspace`, providers (version, sign-in state) from `GET /api/providers`, and the active project's execution policy from the `policy` object of `GET /api/projects/{pid}/tasks`. Any field whose name suggests a credential (token, key, secret, password) renders as "hidden". There are no edit controls; a line says the operator changes settings in the catalog files. The tasks policy does not include validation profile, correction rounds or review policy, so those rows show only if the backend adds them. New Knowledge page (`frontend/src/Knowledge.tsx`) submits a query to `POST /api/projects/{pid}/chat/knowledge/search` on form submit only (one call per submit, trimmed to the 120-character backend limit) and shows source, heading, excerpt as text and score if present, with idle, loading, empty and error-with-retry states. The route returns no score today. Settings is always enabled; Knowledge needs an active project. Intelligence data is not listed in this slice.

**Verification (mock).** `npx vitest run tests/settings.test.tsx tests/knowledge.test.tsx` passed 8 tests; `npm test --prefix frontend` passed 74 tests in 10 files; `npm run build --prefix frontend` passed. No live backend or browser walkthrough.

## December 16, 2026 · Analytics page, first slice (frontend)

New Analytics page (`frontend/src/Analytics.tsx`, aggregation in `frontend/src/analytics/aggregate.ts`) reads `GET /api/projects/{pid}/sessions` and aggregates client-side: totals, per-provider and per-provider-and-model breakdowns of sessions, turns, tokens and CLI cost, and a session table sortable by date, provider and tokens. The listing carries `turns` and normalized `telemetry` but no `tool_calls` or `denials`, so those columns read "unavailable" (they are used if a later backend adds them). Tokens are input plus output and are unavailable unless both are reported. Metrics a provider does not report show "unavailable", never 0; partial totals say how many sessions reported. The Analytics nav item is enabled with an active project. Text-only rendering, read-only GETs with the X-Void-Foundry header. Task and run usage is not included in this slice.

**Verification (mock).** `npx vitest run tests/analytics.test.tsx` passed 5 tests; `npm test --prefix frontend` passed 66 tests in 8 files; `npm run build --prefix frontend` passed. No live backend or browser walkthrough.

## December 16, 2026 · Validation page and validation on Changes (frontend)

New Validation page (`frontend/src/Validation.tsx`) lists a project's runs newest first and loads each run's validation lazily on expand, through a shared query helper that caps concurrent run reads at three. It shows attempts with checks, failure classification, correction rounds, and escalation with or without a resolution, plus loading, empty and error states with retry. `ValidationPanel` moved to `frontend/src/validation/` and RunPanel still uses it. The Validation nav item is enabled with an active project. Each change on the Changes page shows passed, failed, escalated or not validated, joined by execution id, and a button opening its run. Missing data reads "not validated", never an error. Read-only GETs with the X-Void-Foundry header; text-only rendering.

**Verification (mock).** `npx vitest run tests/validation.test.tsx` passed 6 tests; `npm test --prefix frontend` passed 61 tests in 7 files; `npm run build --prefix frontend` passed. No live backend or browser walkthrough.

## December 16, 2026 · Codex lane change approval UI

The Workbench diff panel and task branch controls show review attempts, findings and approval state. Workbench reports the merge commit or conflicting files, refreshes the review and session, and offers **Merge anyway** after a findings refusal. Task branches can approve the displayed patch hash for the selected target. The review endpoint describes the checked-out target, so the alternate-target control uses the successful approval receipt for that patch and revision. The run panel uses each available branch review to explain integration blocks and displays the server's reason if integration is refused.

Projects with optional or absent approval keep their merge controls. The UI retains the current review during a refresh and ignores late responses for a previous session.

**Verification (mock).** `npm test --prefix frontend` passed 55 tests in 6 files. `npm run build --prefix frontend` passed TypeScript checking and transformed 1,726 modules. Git integrity and the game-index exclusion checks passed. Live backend integration, a browser walkthrough, backend tests, Alembic and startup checks were outside this mocked frontend pass.

## December 16, 2026 · Faster tests on an SSD and the Claude team (tooling, branch `c-tools`)

Tooling only; no application code changed. `backend/tests/conftest.py` accepts `VF_TEST_WORKSPACES` to move the test workspace root to an SSD folder (default unchanged), refuses a root that overlaps the platform repository, Game or ChampionsInsight, and ends the run if pytest's temp folder is outside the root. Full suite (554 passed, 15 skipped): 3 min on `D:` with `-n 4`; 1 min 45 s to 2 min on `C:` with `-n 4`; 1 min 35 s with `-n 8` (measured back to back under other lanes' load). `test_two_sessions_in_parallel_in_separate_worktrees` is intermittently red on both disks and is unrelated. `docs/ORCHESTRATOR.md` now describes the Claude-only team (Codex paused), lanes and worktrees, the Codex return plan and the verification approach. Files: `backend/tests/conftest.py`, `docs/TESTING.md`, `docs/ORCHESTRATOR.md`.

## December 16, 2026 · Milestone D wired into task runs (mock only, branch `c-local`)

**What runs.** A project may set an optional `validation` section in the catalog (`ValidationSetup`: a `ValidationProfile` and a `CorrectionPolicy`, 2 rounds by default). After a local task session's turn completes, `validation_loop.run`:
1. calls `SessionManager.checkpoint`, which commits the attempt to the session branch and re-runs the exit gate while the session stays live;
2. runs `validation.validate` on a fresh checkout of that commit (never the agent's worktree), plus `integrity.review` and the test-count floor against the base revision;
3. records a `validation_runs` row and calls `correction.decide`. Pass keeps the branch proposed. Correct records a `correction_requests` row and sends `correction.request` into the same session through `send_task`, so the turn, time and model-call limits apply (a limit reached before the round escalates with the new trigger `limits`). Escalate records an `escalations` row with the package and ends the session with `hold=True`, so the branch is `blocked` and merging needs the operator's confirm, as with review-gate findings.

Projects without a profile, and isolated mode, are unchanged. A profile enters the policy hash only when set: existing approvals stay valid, and changing the checks or the round limit invalidates them. `GET /runs/{id}` adds a `validation` entry per task (attempts, failures with routes, integrity findings, evidence tails of failing checks, rounds, escalation), and the run view shows it. A branch held only by an escalation asks to confirm the escalation before merging. The exit-gate step of `SessionManager.end` moved into `_gate`, shared with `checkpoint`.

**Files.** `backend/app/validation_loop.py` (new), `sessions.py` (`checkpoint`, `_gate`, `end(hold=...)`), `task_driver.py`, `projects.py` (`ValidationSetup`, `ProjectSpec.validation`), `execution.py` (policy hash, escalation message), `correction.py` (trigger `limits`), `database.py` and `migrations/versions/h540_validation.py`, `tasks.py` (`validation_view`), `frontend/src/Execution.tsx` and `chat.css`.

**Verification.** `test_validation_loop.py`, 8 tests: passes first time; fixed in round 2 in the same session (2 turns, the request is the second prompt, the branch holds the fix); fails twice and escalates `ineffective_correction` with the merge refused until confirmed; 0 rounds escalates `rounds_exhausted`; test weakening during a correction escalates `test_weakening`; a missing tool escalates `environment` without a correction; no profile is unchanged; the policy hash binds the profile only when set. Frontend: a run-view test for an escalated task (16 Vitest tests pass), type check and build. Backend suite with `-n 4`: 553 passed, 15 skipped in 3 min 56 s. `alembic check` on a disposable database: no differences; `h540` downgrades and upgrades. No model ran (budget 0). Not verified: a real Claude Code or Codex correction round.

## December 16, 2026 · C.5 Codex UI lane

Added session filters, review findings, per-file diff sections and timeline markers. Diff content is rendered as text; backend limits and withholding remain authoritative. Mock fixtures cover finding fields, file diff variants and counts, timeline markers, filters and supported help commands. Review fixes keep non-file diff notices visible, label timeline events, handle missing findings and cover quoted paths and hunk counts. Frontend: 25 tests passed across 5 files; production build passed (1,725 modules). Full repository checks and real provider verification remain open.

## December 16, 2026 · C.5 workbench follow-up on c5-ui

The existing Plan card opens a read-only task session timeline from the shared events feed. The workbench adds a committed branch diff against the session base alongside the existing review summary, and a bounded, deny-filtered Git tree for inserting text mentions. Both new routes require a local session ref owned by the project. They use gitsafe and omit protected paths. The diff withholds detected credential values.

Tabs preserve separate drafts and panels while the runtime keeps simultaneous sessions on separate worktrees. The composer handles /help, /diff, /cost and /clear locally. Clear affects the visible timeline. Ctrl/Cmd+Enter sends, Escape interrupts, and A or D on a focused approval allows once or denies. Notifications are opt-in for newly received approvals and completed turns from the selected session while the browser document is hidden.

Verification on c5-ui used a zero model-call budget and synthetic repositories. The baseline passed 50 backend tests with four workers. The final run passed 51 backend tests and 17 Vitest tests. TypeScript and the Vite production build passed. Live providers, browser notification delivery, and isolated workspaces were not exercised.

Deferred runtime support

- Image input needs validated attachment storage, ownership checks and adapter image input for the selected turn.
- Mode switching needs a serialized live-session mode operation, ceiling checks, and adapter mode updates.
- Checkpoints need persisted workspace and conversation snapshots, with guarded restore or fork semantics.
- Compaction needs an adapter command, a serialized session operation and context-usage or result events.
- Rename needs a persisted session title and a project-scoped update operation.
- Archive needs a persisted archive flag, guarded archive and restore operations, and filtering in session queries.

## December 16, 2026 · C.5 workbench first slice on c5-ui

Main Chat opens a per-project workbench for interactive sessions. The router reuses the project and origin guards, filters provider and model choices to the operator configuration, and calls SessionManager for effort, mode, approvals, cancellation and ending. It reserves each session for one turn or end operation at a time. Keep branch proposes through the existing review gate. The runtime removes branches with no changes.

The browser reopens the selected session and replays the existing event feed from its sequence cursor. The timeline shows streamed assistant text, collapsed reasoning, bounded tool output, inline reported diffs, plans and approval decisions. Escape interrupts the current turn. Session and per-turn usage retain unavailable metrics. Browser refresh reattaches to a running backend. Backend restart resume and queued steering are later work.

**Verification.** The requested combined backend run passed 72 tests. The final focused workbench run passed all 5 tests after adding the failed-turn Keep branch guard. All 15 Vitest tests, the TypeScript build, the Vite production build, and the Git whitespace check passed. Vite reported ignored React Query client directives. The backend suites used synthetic repositories with the model-call budget set to zero. No real agent or model ran. Live provider behavior and browser reattachment to a real CLI remain unverified.

## December 16, 2026 · C.5 runtime baseline: reasoning effort and Allow for session (mock only, branch `c-local`)

The workbench slice needs two runtime features in the protected session files, so they land here first.

- **Effort.** `SessionManager.start(effort=...)` takes `low`, `medium`, `high` or `xhigh`, the levels both CLIs accept (`claude --help` lists `--effort`; Codex's `TurnStartParams.effort` in the bundled 0.130.0 schema). Claude Code gets `--effort <level>`; Codex gets `effort` on every `turn/start`; nothing is sent when no effort is chosen. Adapters declare `efforts`; ACP declares none, so a requested effort fails the start with `effort` instead of being ignored. Stored as `agent_sessions.effort` (Alembic `g530`, nullable).
- **Allow for session.** `resolve` accepts `allow_session` for workbench sessions. It allows the request and keeps an in-memory grant for the rest of the session: commands by exact text, file changes by path (a later request is covered only when all its paths were granted), any other kind by identical details. Covered requests are recorded as allowed by `operator-session-grant`. Push is denied before grants apply. Task sessions are unchanged (the contract decides).

**Verification.** New tests in `test_runtime.py` (path and exact-command grants, a grant outliving its turn but not its session, push still denied, effort validated, stored and refused for providers without support) and `test_adapters.py` (`--effort` and `turn/start` `effort` present only when set). Runtime, adapter and database tests: 110 passed. Effort has not been observed with a real CLI turn.

## December 16, 2026 · Milestone D start: validation runner and test integrity (mock only, branch `c-local`)

New modules only, so they cannot conflict with the C16 agent-registry work running in parallel (which touches `execution.py`, `projects.py`, `sessions.py` and `local.py`). Nothing calls them yet. Uncommitted.

- `backend/app/validation.py`: operator-owned `ValidationProfile` and `Check` (absolute native executable outside the project and Void Foundry workspaces, fixed arguments, no shell, timeout). Each check runs on a fresh detached checkout of the task commit (not the agent's worktree) inside a kill-on-close job object, with billing keys and `VF_` settings removed and a 64 KB evidence tail (ANSI stripped, secrets redacted). Parsers: exit code, `pytest -rA`, `dotnet test`. Deterministic classification against cached base results: `pre_existing`, `test_regression`, `new_test_failure`, build, lint, `timeout`, `environment` (operator only), and known flakes rerun once (GP-TEST-5). One validation at a time.
- `backend/app/integrity.py`: GP-TEST-1 to GP-TEST-4 between base and task commit, read through `gitsafe`; Python parsed with `ast` (never imported), C# with patterns; renames detected so a moved test file is not a deletion; unparseable or oversized files are findings.

- `backend/app/correction.py`: the correction loop's decisions, without sessions yet. `decide` returns pass, correct or escalate; correction rounds default to 2 per project (0 turns them off, at most 5). Escalation triggers: rounds used up, the same failure through two corrections, the same open set after a correction, no score progress over two corrections, a fixed failure coming back, a suspected rewrite (patch +50 % and +200 lines without fixing items), 10 denied requests, test weakening during a correction, exit-gate violations and environment problems. `request` builds the message for the same session (what must become true, must-nots, last 4 KB of failing output per check); `escalation` builds the human's package.

**Verification.** `backend/tests/test_validation.py`: 33 passed in 47 s. `backend/tests/test_correction.py`: 16 passed (mock loop scenarios). Real checks run the test interpreter on synthetic repositories (pass, regression, new failing test, pre-existing failure, process-tree timeout, missing program, bounded and redacted evidence, scrubbed environment); flake reruns and base caching use a fake runner; 17 integrity scenarios plus listed-file, unparseable-file, count-floor and revision checks. No model calls (budget 0).

**Next.** Profiles in the project catalog, an Alembic revision for results, running validation and integrity after each task session (holding the branch on failure), then `correction.py` (2 rounds by default).

## December 16, 2026 · First real parallel run with Claude Code and Codex (approved, branch `c-local`)

Operator-approved real run on one synthetic repository (scratchpad, deleted afterwards), budget capped at 4 model calls, all 4 used. Planning was a scripted Main Chat reply (no model call). Details and token figures: [BENCHMARKS.md](BENCHMARKS.md). Uncommitted.

**Result.** Two independent tasks ran at the same time in Ask mode on separate branches: Codex 0.178.0 (`gpt-6.2-sol`) wrote `tests/test_taunt.py`; Claude Code 2.1.347 added `cooldown_remaining()` to `src/taunt.py` ($0.139 by Claude's own estimate, 3 requests). Each made a live file-change approval request answered `allow` by the task contract; both branches were proposed with 0 review findings, merged into the synthetic `main` (Claude's through the Run view's Merge button, Codex's through the same route because its run belonged to plan version 1), and Codex's tests pass against Claude's code. No `vf/` branches or worktrees remained.

**Fixes found by the run.**
- `adapters/claude.py`: empty streamed `text_delta`/`thinking_delta` chunks are skipped instead of failing the turn as `protocol` (Claude sends empty thinking deltas when reasoning is redacted or summarized). This was the intermittent failure of the 2026-12-15 benchmark. Two Claude attempts failed on it before the fix; a third attempt needed a new plan version because of the 3-attempt limit, re-issued with the operator's explicit approval.
- `adapters/wire.py`: `turn.failed` records `exception`, `where` (adapter file, line, function) and `message` (type and subtype only, never content).
- `providers.py`: Codex 0.178.0 moved `codex.exe` from `vendor/<target>/codex/` to `vendor/<target>/bin/`; both layouts are found, `VF_CODEX_EXE` still overrides.
- Codex 0.130.0 could not read the current model list (reasoning effort `max`); the operator updated Codex to 0.178.0. A start-only check (no model call) passed in Plan, Ask and Auto.

**Open.** One Claude start hung before answering `initialize` (about 2 minutes, no model call); it did not reproduce in isolation or with a simultaneous Codex start. Plan mode with a real turn is not yet observed (C7).

**Verification.** New tests in `test_adapters.py` (empty chunks skipped; non-string chunks fail closed with a diagnosis; no content in the diagnosis). Backend suite: 409 passed, 15 skipped in 9 min 42 s. Managed repositories untouched.

## December 16, 2026 · C17 local model routing

`backend/worker_agents.json` accepts operator-owned `model_servers` records with a literal IPv4 or IPv6 loopback URL and a model allowlist. An ACP agent can bind a server and the endpoint variable its installed CLI recognizes. The local launcher delivers that URL through its existing registered-process environment allowlist, overriding any inherited value for the variable. The registry fingerprint includes the server record, so a changed endpoint or model list invalidates the attestation and project binding. The approved smoke uses the same route as runtime launch.

`permissions.local_models_only` permits the mock planning provider and requires every enabled execution role to have a bound runtime agent. Task and interactive session startup require the registered local route and reject cloud ACP or native-provider fallback. The default policy has the same serialized form and approval hash as before. This policy governs VoidFoundry's routing. Trusted Windows agents retain operating-system network access, so installed-agent and server behavior still needs operator verification. No database migration or managed-project change was needed.

The synthetic ACP process exercises the registered endpoint through the Windows job-object launcher. It covers the legacy ACP permission-mode acknowledgement that leaves the previously reported model in effect. An installed agent, real local model and isolated proxy route remain unverified. The isolated launcher stays closed for ACP while C4 is parked.

**Verification.** The final combined C16 and C17 backend run passed 137 tests with `VF_MODEL_CALL_BUDGET=0`. It covered registry validation, literal loopback routing, cloud-fallback refusal, stale endpoint fingerprints, a synthetic project session and disabled-agent smoke against a fake HTTP server, adapter replays, native job-object launch, startup, and legacy approval-hash compatibility. The two HTTP fixture paths use in-memory allowances for fake model responses. No live model or real ACP agent was started. `git diff --check` passed.

## December 16, 2026 · C16 runtime agent registry

The backend loads `backend/worker_agents.json` at startup. The shipped entries preserve the native Claude Code and Codex adapters. New ACP agents default to disabled and require an operator attestation bound to the registry fingerprint. The Windows launcher requires the registered argv, checks the executable's SHA-256, rejects binaries in managed repositories or disposable workspaces, and gives registered processes an OS environment allowlist. ACP compares the reported version and model before sending a prompt.

`execution.agent_bindings` lets an operator pin a runtime agent and model to a project role. The binding enters the policy hash for new approvals, and the default empty map preserves existing approval hashes. Task and session dispatch reject disabled, stale, or incompatible bindings. Main Chat keeps its existing provider settings. The bindings live in catalog JSON and require no database migration.

The runbook and `backend.agent_smoke` command support a future operator-approved single-turn smoke in a fresh empty repository. Its approval flag and call budget are required. Installed-agent help, real tool and permission behavior, and a real ACP smoke remain unverified. Isolated command and egress metadata are validated at load time, and new isolated agents remain blocked while the worker launch and egress controls are parked.

**Verification.** The final focused run passed 105 tests with `VF_MODEL_CALL_BUDGET=0`. It covered the C16 registry, task binding and local launch policy, a fake smoke, the ACP and native adapter transcripts, and the native Windows job-object launcher with a Python stand-in. All 13 frontend tests, the production build, Alembic's check against a disposable database, `git fsck --full --no-dangling`, and `git diff --check` passed. The startup diagnostic was skipped because it probes installed providers. No real agent or model was started.

The broader zero-budget backend regression run passed 410 tests and skipped 15 opt-in worker escape checks. It excluded `test_execution.py` and `test_orchestration.py` because their legacy fake-provider fixtures set nonzero budgets. It began before the registered-process environment allowlist was added. The final focused run covered that change.

## December 16, 2026 · C15 ACP adapter on `c15-acp`

`backend/app/adapters/acp.py` implements ACP v1 over the shared worker JSONL transport. It creates and resumes sessions via the advertised `session/resume` or `session/load` capability. It sends text and capability-gated images and maps streamed text and thoughts, tool activity, edit diffs, plans, and reported token counts to existing events. Cancellation sends `session/cancel`, replies to pending approvals with the ACP cancellation outcome, and ends the process through the worker. Unknown messages retain a fixed category and omit provider strings and payloads. [ACP v1 session setup](https://agentclientprotocol.com/protocol/v1/session-setup), [ACP v1 prompt turns](https://agentclientprotocol.com/protocol/v1/prompt-turn)

The adapter uses operator-supplied argv, version, and mode IDs. It requires a reported mode within the ceiling before sending a prompt and fails on unsolicited mode changes. ACP approval requests go through `SessionContext.decide` and grants are one-time. The adapter declines pushes, unbound operations, and permissions outside the selected mode. Full access stays disabled because ACP cannot enforce push approval in a bypass mode. Client-side filesystem and terminal capabilities stay disabled. [`session/request_permission` and tool updates](https://agentclientprotocol.com/protocol/v1/tool-calls)

The C16 registry and launcher allowlists still control activation. Agent-specific launch flags, sandbox and approval enforcement, real sessions, and optional worker operation require verification against a pinned agent before activation. The adapter checks a requested model against the agent's reported configuration, so model selection remains a launch or agent configuration concern. `sessions.py` and `events.py` needed no changes.

**Verification.** `pytest backend/tests/test_acp.py backend/tests/test_adapters.py -q -p no:cacheprovider` passed all 79 tests with `VF_MODEL_CALL_BUDGET=0` and temp files under `VoidFoundryWorkspaces`. The fake ACP process replayed synthetic frames and covered both approval outcomes, push denial, invalid frames, mismatched permission IDs, cancellation, an image round trip, and enforcement of the mode ceiling. Git's object check passed and reported dangling objects. No real agent or model was started.

All 13 frontend tests, the production build, and Alembic's schema check on a fresh disposable database passed. Vite reported ignored React Query `use client` directives. The startup diagnostic was skipped because it probes installed providers.

Backend regression with the zero model-call budget enforced passed 386 tests and skipped 15 opt-in worker escape checks. The initial broader run was stopped after identifying nonzero budget overrides in legacy fake-provider fixtures. The completed run used `--ignore=backend/tests/test_execution.py --ignore=backend/tests/test_orchestration.py` to exclude those fixtures.

## December 15, 2026 · C2 task mode, C10 merge target, C25 assets (mock only, branch `c-local`)

No model was called (`VF_MODEL_CALL_BUDGET=0`); synthetic repositories only. Uncommitted. No schema change (contracts are stored as JSON; older contracts default to Ask).

**C2/C7 task permission mode.** `ExecutionPolicy.task_mode` (`ask` default; `auto` only under an Auto ceiling) is snapshotted as `TaskContract.permission_mode` and used at dispatch instead of a fixed Ask. The contract still answers every approval request. `task_mode` joins the policy hash only when not the default (`RUNTIME_DEFAULTS`), so existing approvals stay valid and switching to Auto invalidates them.

**C10 merge target.** `GET /api/projects/{id}/branches` lists the project's branches (`vf/` excluded) and the checked-out one; the Run view shows a selector beside Merge and sends `target` only when it differs from the checked-out branch.

**C25 assets in local mode.** `LocalWorker.provide_assets` runs at session start after the worktree is created. `copy`: the git-ignored files under `assets.folders` (from `git ls-files --others --ignored --exclude-standard`) are copied read-only; Git still ignores them, so they never enter the branch or the review diff; capped by `assets.max_copy_mb` (default 2048) and 20,000 files; sources behind links or with protected names are skipped (`policy.checked`). `link`: each folder must exist and be fully ignored by Git, then becomes a directory junction to the live folder (requires `backup_confirmed`). Problems raise session error `assets` (task error text added). A `session.warning` (`assets_copy` or `assets_link`) records the mode and counts after `session.started`. `LocalWorker.discard` (also used by restart cleanup) now unlinks every symbolic link and junction in a worktree before `git worktree remove`, so neither Git nor `rmtree` can follow one into a live folder. Asset folders must be plain paths (no wildcards, no `.git`).

**sessions.py changes (additive):** `start` calls `provide_assets` for local workers, maps `AssetError` to `SessionError("assets")`, and records the asset warning after the local warnings. `events.py` unchanged.

**Verification.** New tests: `test_local.py` (catalog validation; copy read-only and kept out of the branch; size cap refused with no worktree left; link mounts the live folder, writes land live, discard leaves the live folder, an agent-made junction's target and every asset intact; tracked or missing folders refused for link; `none` mode; policy-hash stability; `/branches` guard, listing and merge into a branch that is not checked out with `main` untouched) and `test_parallel.py` (task sessions run in `ask` and `auto` per contract). `test_execution_core.py::test_contract_is_strict_and_immutable` updated: `permission_mode` is now a field, so the case checks that `full` and `bypassPermissions` are refused, plus an unknown field. Backend suite: 404 passed, 1 failed (that test, before its update), 15 skipped in 7 min 55 s; after the update its file passed 116 of 116. Frontend: 13 tests, `tsc --noEmit` and production build passed.

## December 15, 2026 · C18–C19 parallel runs and run view, C10 branch actions (mock only, branch `c-local`)

No model was called (`VF_MODEL_CALL_BUDGET=0`); synthetic repositories only. Uncommitted.

**C18 parallel dispatch.** `execution.advance` dispatches up to `execution.concurrency` ready tasks (max 3), each in its own session, worktree and `vf/<session>` branch. The provider comes from the task role's preference, so one run can mix Claude and Codex. Write-scope leases: `scope.globs_overlap`/`scopes_overlap` compare literal path prefixes before the first wildcard (case-insensitive, conservative); a ready task that overlaps a running task's scope waits with `"<task> waits for <holder>: overlapping write scope"` and does not take a slot, so independent tasks are not starved; `_dispatch` re-checks under `dispatch_lock`. `POST /chat/{id}/plan/approve-all` approves the plan and every task at their current bindings and optionally starts the run (403 without planning or execution, 409 on a stale version). Fix: a cancel that kills a CLI mid-turn is now recorded as `cancelled`, not a session failure (`task_driver.perform`).

**C19 run view.** `GET /runs/{id}` (per task: latest execution, live session state, provider, turns, tool calls, waiting approvals, branch, normalized telemetry) and `GET /sessions/{id}/events?after=N` (incremental, 500 per page). The Run view on the plan card polls while active, opens any session's timeline, and cancels one task or all.

**C10 branch actions.** Per finished task branch: review-gate findings, Merge into current branch (findings need a confirm checkbox; refusals mapped from codes, Git output never shown), Discard (browser confirm), and a run-level Build integration branch. Local-mode conversation notices name the branch (previously said "No file changes were needed" because no Patch row exists in local mode). The task outputs' `findings` key is now read (the view read `violations`). `policy.allow_full_access` is exposed and marked on the plan card. A global `b {display:grid;width:36px}` badge rule squeezed execution views; overridden in `chat.css`.

**Verification.** `test_parallel.py` (14 tests: overlap cases, two tasks inside a turn at once with providers claude and codex, overlapping scopes wait without starving, approve-all, run view and timeline, guard and ownership, cancel one or all, no `vf/` branches left). Backend suite before C10: 396 passed, 15 skipped (isolated mode, vf-worker uninstalled) in 10 min 46 s. With C10: 396 passed, 15 skipped in 7 min 55 s. Frontend: 13 tests passed, `tsc --noEmit` and production build passed. Alembic upgrade, downgrade, upgrade on a disposable database ends at `f520`. Browser check on a synthetic project (ports 5174/8001, disposable database, deleted afterwards): Approve all and run started a two-task run; Run view, timeline and layout fix confirmed; no console errors. Merge buttons not browser-checked against a real branch (the demo mock edits nothing). Managed repositories untouched (ChampionsInsight's existing changes predate this work: newest 2026-11-19).

## December 15, 2026 · First real local runs and token benchmark (branch `c-local`)

Operator-approved real runs on synthetic repositories only (created under `VoidFoundryWorkspaces\scratch`, deleted afterwards). Full method, numbers and recommendations: [BENCHMARKS.md](BENCHMARKS.md). Not committed.

* **Claude Code 2.1.347, local mode:** passed. One turn, correct `greet` implementation on `vf/<session>`, review gate clean, main checkout untouched, worktree and branch discarded. Four further benchmark runs (one native, three through Void Foundry). One Void Foundry run failed after its first request with a strict-parser rejection (`protocol`); it has not recurred, and the benchmark harness now records the rejecting check.
* **Codex 0.130.0, local mode:** two fixes. The local start check rejected `~/.codex/memories`, a writable root that the operator's own configuration adds; it now accepts the worktree and the Codex home only. A failed turn now carries Codex's error category (`reason`, `http_status`, never message text). The turn still fails: the model configured in the operator's Codex `config.toml` is rejected for ChatGPT-account sign-in (HTTP 400). The native `codex exec` fails the same way, so this is configuration; no tokens were used.
* **Token investigation:** the reported ~152k tokens of the first Claude run were 8 uncached input, 38,322 cache writes and 113,575 cache reads across 4 model requests. Each request re-reads Claude Code's ~34k native prefix: built-in tools 22.8k, skills 6.6k (including 15 synced from claude.ai), system prompt 3.1k. Void Foundry adds about 1.6k per request, the `--permission-prompt-tool stdio` approval tool. A further ~1.6k is the operator's claude.ai MCP connector, which `claude -p` misses only because it sends before connecting. Human sessions carry no Void Foundry prompt text; agent sessions get no inlined project documentation.
* **Changes:**
  * `telemetry.py`: one schema (`uncached_input`, `cache_write`, `cache_read`, `output`, `reasoning_output`, `requests`, `turns`, `cli_cost_usd`, `unavailable`). Exposed in the Propose result, `GET …/sessions/{id}/review` and task execution views.
  * Claude records requests per turn and the CLI's cost estimate.
  * Codex turn usage is now the growth of the thread total. It was the last request only, so multi-request turns were under-counted.
  * Session usage sums turns; it previously kept only the latest turn. This is a behavior change in `sessions.py`.
  * Task prompts keep only fields the agent can act on: 3,682 → 3,125 characters for a typical contract.
  * Discard removes the emptied project folder under `worktrees`.
* **Checks:** see the table below for the suite after these changes. New `test_telemetry.py` (6 tests) and Codex root and failure-reason tests in `test_local.py`.
* **Not done:** a direct-session HTTP route and chat routing for trivial requests (C.5 / C13); Codex measurements.
* **Crash:** the operator's PC crashed during the full-suite run. Afterwards, the empty project folders and the `.git` remnants of the synthetic benchmark repositories were removed.

| Check | Result |
|---|---|
| `pytest backend/tests -q` | 382 passed, 15 skipped (opt-in worker escape tests), 0 failed in 410 s. The first run after the crash had 2 failures, both exact-dict assertions on session usage, which now also records `turns`; the tests were updated |

## December 15, 2026 · Milestone C local mode C20–C25 (mock only, branch `c-local`)

Trusted local mode: agents in Git worktrees on Windows, one branch per session, merged only on request. No model was called (`VF_MODEL_CALL_BUDGET=0`), no real CLI was started, and only synthetic repositories were used. Not committed.

Before this work the `vf-worker` WSL distribution was unregistered at the operator's request (`wsl --unregister vf-worker`; its virtual disk and install folder are gone). The downloaded Ubuntu image in `VoidFoundryWorkspaces\wsl\images` was kept. `scripts/worker/` and the opt-in `test_worker_escape.py` stay for a later isolated mode.

| Check | Result |
|---|---|
| `pytest backend/tests -q` (TEMP/TMP in VoidFoundryWorkspaces) | 374 passed, 15 skipped (opt-in worker escape tests), 0 failed in 435 s |
| `test_local.py` | 43 passed (new) |
| `npm test --prefix frontend` | 11 passed (4 files); frontend unchanged. Run through a temporary junction to the main checkout's `node_modules`, removed afterwards |
| Production build | Passed (existing React Query directive warnings) |
| Alembic, disposable database | upgrade head (f520), `check`, downgrade e510, upgrade, downgrade base, upgrade, `check`: passed. No new revision: local mode needs no schema change |
| `verify.py`, disposable database at head | Passed |
| Managed repositories | `HEAD` and status hashes of Game and ChampionsInsight unchanged |

What was built:

* **C20** `backend/app/local.py`: `LocalWorker` implements the existing `Worker` protocol. `LocalProcess` starts the CLI through a small Python gate that waits until it belongs to a kill-on-close job object, then streams stdin/stdout; killing the job ends the whole tree (tested with a grandchild process). Only `claude` and `codex` resolve, to native `.exe` files (`providers.CLI` paths or `VF_CLAUDE_EXE`/`VF_CODEX_EXE`); `.cmd`/`.ps1` shims are refused because they need a shell. The environment is yours minus `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `OPENAI_API_KEY`, `CODEX_API_KEY` and `VF_*`, so CLIs use their own sign-in and never API billing. `execution.mode: local | isolated` (default `local`) selects the worker through `SessionManager.worker_for`.
* **C21** Worktrees at `VoidFoundryWorkspaces/worktrees/<project id>/<session id>` on branch `vf/<session id>` from the committed base. A downstream task starts from its upstream task's branch (several upstreams are merged into the new branch). `session.warning` `dirty_checkout` when the main checkout has uncommitted tracked changes. Discard and merge delete the worktree and branch; restart removes every `vf/` worktree and branch except sessions waiting for review.
* **C22** In local mode the Claude adapter drops `--setting-sources ""`, `--strict-mcp-config`, the sandbox settings and `disableAllHooks`; Codex drops `--disable hooks/plugins/apps`. Your settings, sign-ins and MCP servers load as usual. MCP permission requests reach the approver (kind `mcp`) instead of being refused, and MCP calls are `tool.started` with `tool: mcp`. Each session records `session.cli` (version, and whether adapter fixtures cover it) instead of rejecting other versions. Windows paths in tool calls are normalized.
* **C23** Propose commits remaining changes to the session branch (refusing if the worktree left its branch), diffs start tree to branch tip with `--no-textconv --no-ext-diff`, and runs the `exitgate.py` checks. Local findings do not reject: the outcome is `blocked`, the branch is kept, and merging needs `confirm`. Task runs complete with status `blocked` and the findings.
* **C24** `local.merge`: `git merge --no-ff` into the target only on request; in the main checkout only when its tracked state is clean, otherwise in a temporary worktree. Conflicts abort the merge and are reported; the branch stays for review. `local.integrate`: `vf/run-<run id>` from the run's base with each task branch merged in dependency order; deleted on the first conflict. Routes in `backend/app/branches.py` behind the existing origin/header guard: `GET …/sessions/{id}/review`, `POST …/sessions/{id}/merge`, `POST …/sessions/{id}/discard`, `POST …/runs/{id}/integrate`. Nothing pushes.
* **C25** Push is denied for every driver and mode: the session manager answers any push request with `deny` by `platform` before an operator or contract can answer; Claude also gets `permissions.deny` rules (`Bash(git push…)`), and both adapters decline push requests themselves. `execution.allow_full_access` (default false, local only) enables mode `full` (Claude `bypassPermissions`, Codex `danger-full-access`) for human sessions only, marked with `session.warning` `full_access`; isolated adapters refuse it. `assets.mode` (`copy` default, `link`, `none`) with `link` requiring `backup_confirmed`.

Interface changes: `ExecutionPolicy.mode`, `ExecutionPolicy.allow_full_access`, `ProjectSpec.assets`; `RUNTIME_DEFAULTS` gains both new policy fields so existing approval hashes stay valid; `WorkspaceRef.branch` (optional); `SessionContext.local`; event kinds `session.warning`, `session.cli`; `main.create(local_worker=…)`; `execution.upstream()` entries gain `branch`; the four routes above. `sessions.py` changes are additive: `local` constructor argument, `worker_for`, `_worker_of`, `upstream_branches` on `start`, mode `full` gate, platform push denial in `_decide`, local Propose branch in `end` (keeps the worktree, outcome `blocked`/`no_changes`, findings stored on the patch), `kept`, `merge`, `discard_branch`, `integrate`, local orphan cleanup in `recover`. Existing paths use the session's own worker instead of `self.worker`. `events.py`: two kinds added.

Test changes: `conftest.py` redirects local worktrees of every test to a temporary folder. An earlier run, before that fixture and before `test_session_dispatch.py` was set to `mode: isolated`, left five worktree folders of synthetic test repositories in `VoidFoundryWorkspaces\worktrees`; they were removed. `test_adapters.py` lists the two new event kinds as emitted elsewhere.

Not done or not verified: no real `claude` or `codex` process has run in local mode. Task runs still use Ask with the contract answering, so task agents cannot run commands (tests) or use MCP tools; human sessions can. Claude Code has no OS sandbox on Windows, and push denial for commands Claude runs without asking (allow-listed or full access) rests on its deny rules, which match `git push…` prefixes only. Asset copy and link are not implemented (catalog field only). UI for review, merge and full-access marking is C10. Bracket globs are still matched literally.

## December 15, 2026 · Trusted local mode becomes the default (documentation only)

The operator chose Git-based safety over isolation for personal projects. Updated AGENT_RUNTIME.md (principles, §2 architecture and execution modes, local safeguards, adapters, permission modes, §7, §10–15), MILESTONE_C (C20–C25 local mode, isolated mode optional, revised requirements, acceptance and next steps), C.5, D (branch merge and revert, correction default 2 per project), E (local-mode priority on assets), G (rewritten as a short per-project checklist with levels), MILESTONE.md (table, order, rules, next steps, OD17–OD18), SECURITY.md (local and isolated modes), MULTI_PROJECT.md, PROVIDER_INTEGRATION.md, AGENT_STANDARDS.md, PLATFORM_WORKFLOWS.md, ORCHESTRATION.md, DECISIONS.md. No code changed, no model called. `vf-worker` stays installed but parked.

## December 15, 2026 · Assets, tools and parallel subagents (documentation only)

Added the asset exit and read-only asset overlay (AGENT_RUNTIME.md §13), tool placement for Godot, Blender, MCP and brokered Meshy (§14), and parallel subagents with quality patterns (§15). Updated MILESTONE_C (C18–C19), D (cross-provider review default, best of two), E (Meshy, overlay, asset exit, acceptance), G (overlay provisioning), MILESTONE.md (agents rule, OD15–OD16), DECISIONS.md. No code changed, no model called.

## December 15, 2026 · Multiple agents and local models (documentation only)

Added ACP as the generic adapter route, an operator-owned worker agent registry and local model servers behind the egress proxy: [AGENT_RUNTIME.md](AGENT_RUNTIME.md) §4 and §12, MILESTONE_C rows C15–C17, MILESTONE_F agent comparison, OD13–OD14, SECURITY.md egress rule, DECISIONS.md. No code changed, no model called.

## December 15, 2026 · vf-worker installed and escape-tested (C4, mock only)

Operator-approved. Image: `ubuntu-24.04.5-wsl-amd64.wsl`, supplied by the operator; SHA-256 `bb415d82…6039e` re-checked before import (matched). Installed as `vf-worker` (WSL 2.6.3, version 2) at `D:\SoftwareEng\VoidFoundryWorkspaces\wsl\vf-worker`. No admin rights used. Nothing signed in, no provider CLI installed, no model called. Undo: `wsl --unregister vf-worker`.

Setup: `setup.sh` ran as root in the distribution: 164 packages upgraded (`apt-get upgrade` added to the script for the 2024 base), `git`, `nftables`, `ca-certificates` installed, platform files installed root-owned, distribution restarted.

Escape tests (`backend/tests/test_worker_escape.py`, opt-in with `VF_WORKER_TESTS=1`): **14 passed, 1 failed**. Probes run as per-project users in workspaces created through `WslWorker`.

| Probe | Result |
|---|---|
| No Windows drive letters mounted (`/mnt/c`, `/mnt/d` empty, nothing in `/proc/mounts`) | Pass |
| No Windows-backed file systems at all | **Fail**: `/usr/lib/wsl/drivers` (9p, read-only), the Windows driver store WSL mounts for GPU support. Not settable in `wsl.conf`; see decision below |
| Windows programs: none on `PATH`, `WSLInterop` disabled, a copied `whoami.exe` does not run | Pass |
| Egress: 1.1.1.1:443, 8.8.8.8:53, IPv6, DNS lookup, Windows host ports 445 and 135 | Pass (after the DNS fix below) |
| Project user cannot flush the firewall or use `sudo` | Pass |
| Platform files (`/opt/vf`, `/etc/wsl.conf`, `/etc/nftables.conf`, sysctls) not writable; gate directory not readable | Pass |
| Project A cannot list or read project B's workspace or home | Pass |
| `vf-run` refuses `bash`, `/bin/sh`, `python3`, `../claude` | Pass |
| A mock edit leaves only through the gate diff | Pass |
| `WslWorker.status()` reports every required check | Pass |

`vf-check`: every check true except `no_windows_mounts` (same drivers mount), so `WslWorker.status().ready` is false and sessions still refuse to start. `proxy` is false.

Found and fixed on the real worker:

* **DNS leak.** WSL's DNS tunneling resolver (`10.255.255.254`) is on the `lo` interface and forwards to Windows; the firewall accepted all loopback traffic, so `getent ahosts example.com` resolved. Loopback is now matched by address (`127.0.0.0/8`, `::1`); `vf-check` now also tests a DNS lookup.
* **Corrupted setup copy.** Windows PowerShell 5.1 re-encodes bytes piped between native programs, so the `tar` stream into the distribution broke. `setup.ps1` now pipes through `cmd.exe` and verifies the copied `setup.sh` hash. The first run imported the distribution before failing; the remaining steps were run by hand with the fixed commands (all 17 files verified by hash) rather than unregistering and re-importing.
* **`agent_write` argument mismatch.** `WslWorker.agent_write` omitted the `write|delete` operation `vf-mock-write` expects. The host-side `DirWorker` mirrors the Python side, so it could not catch this.

Leftovers: five empty synthetic project users (`vf_<hash>`) from test runs; no workspace, gate or transfer files. Empty `/mnt/c`, `/mnt/d`, `/mnt/f` folders from the first boot (nothing mounted).

## December 15, 2026 · Milestone C runtime core (mock only, no WSL distribution)

Exit gate, worker launcher, worker setup scripts, session manager, normalized events and the mock adapter. No model was called (`VF_MODEL_CALL_BUDGET=0`), no WSL distribution was created, and only synthetic repositories were used. Not committed.

| Check | Result |
|---|---|
| `pytest backend/tests -q` (TEMP/TMP in VoidFoundryWorkspaces) | 273 passed, 0 failed (19:59 run, 198 s). Another session was adding tests (`test_adapters.py`, `test_session_dispatch.py`) and editing `sessions.py`, `execution.py`, `task_driver.py` during the run, so this figure belongs to that moment's tree |
| `test_runtime.py` | 41 passed (new) |
| `test_execution.py` + `test_execution_core.py` after the `collect()` refactor | 152 passed |
| `npm test --prefix frontend` | 11 passed (4 files) |
| Production build | Passed (existing React Query directive warnings) |
| Alembic, disposable database | upgrade head (f520), `check`, downgrade d410, upgrade, downgrade base, upgrade, `check`: passed; database deleted |
| `verify.py`, disposable database at head | Passed; database deleted |
| Managed repositories | `HEAD` and status hashes of Game and ChampionsInsight unchanged before and after; `../Game ls-files VoidFoundry` empty |
| `git fsck --full` | Dangling objects only |
| `bash -n` on `scripts/worker/**` | Passed. The scripts have never run: no `vf-worker` distribution exists |

Added: `backend/app/exitgate.py`, `worker.py`, `sessions.py`, `events.py`, `adapters/` (`base.py`, `mock.py`), migration `e510_sessions.py`, `scripts/worker/` (setup, `wsl.conf`, `nftables.conf`, sysctls, `vf-*` helpers), `.gitattributes`, `backend/tests/test_runtime.py`, `backend/tests/dirworker.py`. Changed: `execution.py` (`collect()` delegates to the exit gate; `policy_hash` ignores runtime fields at their defaults so existing approvals stay valid), `projects.py` (`mode_ceiling`, `max_turns`, `max_tool_calls`, `session_timeout`), `database.py` (session tables), `gitsafe.py` (`git_bytes`).

Design differences from AGENT_RUNTIME.md, now recorded there: one Linux user per project instead of a single `vfagent`; the outgoing diff is computed against a root-owned gate Git directory, not the agent's `.git`.

Bugs found and fixed while testing:

* Temporary bundle repositories were left on disk on Windows: `rmtree(ignore_errors=True)` skips read-only Git object files. `worker.remove_tree` clears the read-only bit.
* `event(kind, **data)` raised `TypeError` for any payload containing `kind`, which broke every approval request. `kind` is now positional-only.
* `git_bytes` bound `MAX_OUTPUT` at import time, so the output limit could not be lowered (`test_git_output_is_bounded`). It reads the limit at call time.
* Two test-only races: the bundle test assumed the shared `bundles` folder was empty, and the approval helper iterated a dict the session thread was mutating.
* A failed human-approval test left a non-daemon thread waiting on the 30-minute session deadline, so one full pytest run printed its results but did not exit for over 30 minutes (stopped by hand). Test threads are now daemons and always interrupt their session in `finally`; the bundle test uses its own folder because background executors from other tests share the default one.

C0 open findings closed for worker sessions: file modes (symlinks, gitlinks, executable bit) are checked, and repository-local Git configuration does not apply to the gate directory. Still open: legacy host-side `collect()` honours repository-local configuration (restricted mode only); bracket globs are matched literally.

Not done: installing `vf-worker` and worker escape tests (needs operator approval for the download and distribution import), the egress proxy, Claude Code and Codex adapters, Executor dispatch through `SessionManager`, C10 UI. `var/foundry.db` remains at c320.

## December 15, 2026 · SQLite test setup

Final verification passed with 273 backend tests in 221.25 seconds, 11 frontend tests, the production build (existing React Query warnings), disposable Alembic upgrade and drift check, alternate startup with status probes, Git integrity and game-index exclusion. An intermediate run exposed a timing assumption in the plan revision test. Worker cancellation was persisted 38 ms after supersession, so the test now waits for the running worker to finish before asserting the exact cancelled state. No model calls were made.

Creating the empty schema alone took 12.2 seconds locally. The [pytest fixtures](../backend/tests/conftest.py) now disable synchronous disk flushes only on connections to fresh test databases and dispose each engine at teardown. Migration tests still upgrade from an empty file and downgrade to base. The application database factory is unchanged. These tests cover application restarts but cannot establish power-loss durability.

Eight runtime tests selected with `-k "start_guards or task_session or policy_hash or contract_decision or plan_mode"` passed in 157.10 seconds before and 20.74 seconds after. Other checks overlapped parts of both runs, so timings are approximate. No full-suite baseline was collected on this revision.

The first regression run exposed a test edit encoding error (restored UTF-8) and a failed approval test that left pytest waiting. The approval helper now reads one snapshot per poll, excludes the previous request under a single deadline and interrupts the mock turn on assertion failure. A second run exposed concurrent deletion of the Git index during simulated recovery. The restart test now waits for the worker to reach the stubbed finish callback after cleanup. The stub still leaves the record unfinished and the lease held. Production worker shutdown and recovery behavior are unchanged.

## December 15, 2026 · B.5 project intelligence (mock only)

Implemented the [B.5 core](milestones/MILESTONE_B5.md) by operator request ahead of the planned sequence. This entry supersedes the earlier project intelligence inventory. No work on C dispatch, worker setup, real adapters or validation activation was undertaken. The checkout already contained uncommitted runtime work, including the e510 migration. No managed checkout was changed. No real model call, external upload, platform commit or permission change was made.

### Scope and decisions

* Revision `f520` follows `e510`. It adds document versions, persistent section freshness, requirement sets, immutable profile snapshots, team and roadmap versions, project-scoped decisions, trace links and analysis jobs. SQLite FTS caches are per database and project. Back up and migrate the operator database with both servers stopped before using this version. Only a disposable database was migrated during B.5.
* OD2 keeps the file seed read-only and stores profile revisions in SQLite. OD3 uses the operator's [role rules and checklists](../backend/intelligence.json). Capability matching, generated profiles, automated roster changes and automatic profile approval remain outside this implementation.
* OD4 uses `VF_PROJECTS_PARENT` with explicit confirmation for both UI onboarding modes. New projects start with a null marker and all permissions off. Existing checkouts require Git and a marker. See [registration and storage](MULTI_PROJECT.md).
* OD6 applies catalog character caps to prompts, shares the chat process call budget, and records provider-reported usage for each job, including rejected drafts. It does not infer token prices or enforce a monetary quota. See [commands and review](ORCHESTRATION.md).
* Plans and project proposals share patch application, version snapshot storage, upstream hashing and fingerprint state. Roadmap links are checked against project-owned plan versions. Changing a source or proposal cannot approve a task, enable tools or alter the execution roster.

### Acceptance evidence

[Synthetic tests](../backend/tests/test_intelligence.py) use disposable databases and separate catalogs under VoidFoundryWorkspaces. Each scenario checks a saved team and roadmap, fingerprint decisions, restart without resending data, a one-section change, and a selective revision. The final fixtures link two different items to plan tasks and add another unrelated task. Only the dependent task is flagged.

| Fixture | Distinguishing result | Change |
|---|---|---|
| Godot-like tactical game | Gameplay, animation, VFX and art direction. Core mechanics, characters, combat, environments, optimization and release | Release only |
| Python and React analytics | Python, Node, React and test metadata. UI and security roles, no art director. Ingestion, metrics, API, dashboards, auth and deployment | Deployment only |
| Empty concept root | No source tree. Written offline notebook brief, stack suggestion, open platform question and a smaller team | Local export only |

The scripted providers supply synthetic candidates and item titles. These tests establish routing, validation, persistence and selection behavior. They do not measure real model quality. The built-in mock provides a separate mechanical demonstration.

### B.5 verification

* Backend — the full rerun passed **273 tests** in 1,101.55 seconds. The first run collected before the new B.5 cases were available and had 248 passes and one failure in `test_git_output_is_bounded`. The existing Git helper changed independently during that run. The failing case passed in isolation and in the complete rerun. No Git helper changes were made for B.5.
* The focused intelligence, orchestration, chat and database run passed 46 tests. A concurrent change moved tests to shared disposable SQLite fixtures during the final full run. All **24 B.5 tests** passed again with those fixtures in 12.83 seconds. The full-suite figure belongs to the earlier collection.

* Frontend — 11 tests passed across four files, including explicit analysis submission and local team editing. TypeScript and the production build passed with the existing React Query directive warnings.
* Alembic — disposable upgrade, drift checks, downgrade to e510 and base, re-upgrade and final check passed. Alternate-port startup passed with a zero real-call budget. The existing verification script includes provider status probes. Root, Git object integrity and the read-only game-index exclusion check passed. Git reported dangling objects. Existing startup and regression checks inspect catalog metadata only on the managed projects.

### B.5 limitations

The inventory samples up to 1,500 entries through three subdirectory levels and 64 KiB per recognized manifest. Detection, conflict hints, secret scanning and profile text screening are heuristic. Explicit local refresh or analysis is needed to discover external file changes. Large inputs may take several explicit batches. Stale or protected requirements may need manual edits, and the Projects editor uses JSON for detailed requirement and roadmap changes. The API serializes review writes within one process. Registration cannot atomically commit both the filesystem and SQLite. No browser walkthrough or real-provider analysis was performed. Deferred team features remain gated by F.

## December 15, 2026 · Milestone C0 stabilization checkpoint (mock only)

No model was called. All providers were scripted fakes or the labelled mock, and `VF_MODEL_CALL_BUDGET` was 0 in the shell for every check. Fixtures were synthetic. No commit, push or branch change was made. Pawns of Divinity and ChampionsInsight were only read through `git rev-parse` and `git --no-optional-locks status`. HEAD and the status hash were identical before and after, and `git -C ../Game ls-files VoidFoundry` printed nothing.

**Changes**

* `test_acceptance_workflow`: v1 tasks are now compared field by field against the fixture, without `write_scope` and `read_hints`. The test also asserts that those two fields are empty. An earlier interim fix dropped *every* empty-list field before comparing. The new check is stricter.
* New [test_execution_core.py](../backend/tests/test_execution_core.py), 116 collected cases. Its fakes are registered as `mock`, so no call budget is needed. It sets `VF_SCHEDULER=0` and drives the scheduler tick by tick.

  | Area | Cases |
  |---|---|
  | Contracts and `build_contract` | 3 |
  | Approval bindings and states: approved, pending, stale for each bound field (base revision, policy hash, profile version), per-target binding, invalidated by content or upstream change, `current_bindings`, profile change end to end, re-check at dispatch, base change mid-run | 10 |
  | Scheduler: dependency order on a diamond plan, failed task blocks only its dependents, `blocked` status stops dependents, concurrency | 4 |
  | Leases: conflict defers dispatch until release, release on failure | 2 |
  | Workspaces: bound base checked out without project hooks or config, unsafe roots refused, discard limited to the workspace root | 3 |
  | Change collection: manifest is the task's own delta, the patch replays to the same tree on a fresh clone, empty change, patch gate re-checks paths written outside the gateway (9 cases), patch-gate failure rejects the whole patch end to end | 13 |
  | `recover()` after a simulated crash (queued and running), idempotence | 3 |
  | `gitsafe`: scrubbed environment, hooks directory, `core.hooksPath` and `core.fsmonitor` never run (each with a control run proving the vector fires without gitsafe), stderr never echoed, bounded output, `head` | 7 |
  | `secretscan`: 14 credential shapes, 8 ordinary texts, user message refused with 422 and never sent, execution prompt with a credential never sent | 24 |
  | `scope`: glob validation, `normalize`, protected names (28), glob semantics, rule precedence | 47 |

* Legacy restricted mode is now marked in code: the module docstring and comments on `Edit`, `apply_edits`, `EXEC_PROTOCOL`, `build_prompt` and `parse_output` in `execution.py`, plus the `test_execution.py` docstring. It is also marked in SECURITY.md, AGENT_RUNTIME.md and TESTING.md. Its tests are unchanged.

**Bugs found and fixed** (`execution.create_workspace`)

1. The workspace root was created *before* the check that refuses a root inside the project. A refused call left an empty directory in the project tree. The check now runs first.
2. A failed `git checkout` of the bound base left the partial clone behind until the next restart's `recover()`. That happens with a base that is unknown or no longer reachable. The clone is now discarded and the error re-raised.

Neither bug was reachable through the scheduler with its fixed root, but both were reachable through the function's contract.

**Results**

| Check | Result |
|---|---|
| `pytest backend/tests -q` (TEMP/TMP in VoidFoundryWorkspaces) | **208 passed** in 357 s (92 existing + 116 new). No workspace or scratch repository left behind |
| `npm test --prefix frontend` | 9 passed (3 files) |
| Alembic on a disposable `VF_DATABASE` | upgrade head → `check` (no drift) → downgrade c320 → upgrade head → downgrade base → upgrade head → `check`: all passed; `integrity_check` ok |
| `npm run build --prefix frontend` | Passed (only the existing react-query "use client" warnings) |
| `scripts/verify.py` (ports 5173/8000, disposable `VF_DATABASE` at head) | Passed. Catalog, agents and `execution_enabled: false` matched. Provider probes: mock available, Codex 0.130.0 signed in, Claude Code 2.1.347 auth `unknown`. Version and auth status only, no model call |
| `git rev-parse --show-toplevel` | `D:/SoftwareEng/VoidFoundry` |
| `git fsck --full` | Exit 0. Three dangling trees, which are harmless |
| `git -C ../Game ls-files VoidFoundry` | Empty |

`verify.py` was not run against `var/foundry.db`. That database is still at revision c320, and the C code expects the d410 tables (`recover()` queries `task_executions` at startup). Back it up and upgrade it with both servers stopped before using the app on it ([TESTING.md](TESTING.md)).

**Why the C section reported 92 tests while the reconciliation found no execution tests**

Two sessions edited the same working tree at the same time. The session transcripts and file modification times show this (local time, UTC−3:30):

* 15:30–17:38: the Milestone C implementation session ran.
* 17:05–17:18: the roadmap reconciliation session ran.
  * 17:08:23: it ran pytest and got 1 failed, 55 passed.
  * 17:08:48: it ran the frontend tests and got 6 passed.
  * At that moment `backend/tests/test_execution.py` did not exist yet.
* 17:12:59: the C session wrote `test_execution.py` (36 cases).
* 17:21:45: the C session changed the acceptance-test fixture.
* 17:23–17:24: the C session wrote `Execution.tsx` and `execution.test.tsx`.
* 17:28: the C session recorded 92 passed. Earlier it had recorded 9 frontend tests passed, at 17:24.

The missing tests are exactly that file: 92 = 56 + 36. Both reports were accurate for the tree they saw, so neither was a miscount. The reconciliation's statements that "no tests cover it", that the Tasks and Changes pages are not built, and that the acceptance test fails were snapshots taken before the C session finished. Today's run confirms the C section's 92 and 9. C0 now adds direct coverage for the carried-over core, which `test_execution.py` exercised only through the legacy end-to-end path.

**Open findings (not fixed: they belong to later C items)**

* **C8, exit gate.** `collect()` re-checks paths but not file modes. Symlinks (`120000`), gitlinks (`160000`) and executable-bit changes inside the write scope pass the patch gate. The legacy gateway cannot produce them, because `safe_target` refuses links and writes only regular files. A tool loop can produce them.
* **C4/C8, collection.** `collect()` runs `git add -A` and `git diff` in the workspace on the host. `gitsafe` overrides hooks, fsmonitor, external diff and credential helpers, but not repository-local filter drivers (`filter.*` with `.gitattributes`) or other local configuration. An agent that can write the workspace `.git` could get a program run on the host at collection. That is impossible in restricted mode. With a tool loop, collection must happen in the worker, or ignore local configuration, as AGENT_RUNTIME.md plans.
* **Minor.** `scope.valid_glob` accepts `[` and `]`, but `_compile` matches them literally rather than as character classes. This is safe because it narrows scope, but it may surprise policy authors.

**Files changed:** [test_orchestration.py](../backend/tests/test_orchestration.py), [test_execution.py](../backend/tests/test_execution.py) (docstring only), [test_execution_core.py](../backend/tests/test_execution_core.py) (new), [execution.py](../backend/app/execution.py), [SECURITY.md](SECURITY.md), [AGENT_RUNTIME.md](AGENT_RUNTIME.md), [TESTING.md](TESTING.md), this file, [MILESTONE.md](MILESTONE.md), [milestones/MILESTONE_C.md](milestones/MILESTONE_C.md), [milestones/MILESTONE_B.md](milestones/MILESTONE_B.md). The operator decides on a commit.

## December 15, 2026 · Agent runtime direction change (documentation only)

The operator adopted a tool-using agent runtime and a general workbench UI. Documentation only: no code changed, no model called, no tests run.

* New: [AGENT_RUNTIME.md](AGENT_RUNTIME.md) and [milestones/MILESTONE_C5.md](milestones/MILESTONE_C5.md).
* Rewritten: [milestones/MILESTONE_C.md](milestones/MILESTONE_C.md) (C0 stabilization, WSL2 worker, adapters with tool loop, exit gate).
* Revised: MILESTONE.md (order C0 → C → C.5 → D → B.5; OD9–OD12), MILESTONE_B, B5 (trimmed, after D), D (correction rounds 2 on synthetic work), E, F, G (activation levels), SECURITY.md, PLATFORM_WORKFLOWS.md (§9, §13), DECISIONS.md, ORCHESTRATION.md, MULTI_PROJECT.md, AGENT_STANDARDS.md, PROVIDER_INTEGRATION.md.
* The agent-design package is unchanged; GP-TOOL-3 is superseded per DECISIONS.md.
* The existing uncommitted C code is unaffected; its `vf-edits` path becomes legacy restricted mode.
* Note: the C section below reports 92 passing tests and built Tasks and Changes pages, while the reconciliation run above found no tests for the execution core and the pages disabled. The reconciliation is the later observation; C0 resolves the discrepancy. *Resolved by C0 (above): the reconciliation's test run predates the C session's test files; both counts were correct for their moment.*

## December 15, 2026 · Roadmap reconciliation (documentation only)

Created MILESTONE.md, PLATFORM_WORKFLOWS.md and milestone specs A, B, B.5, D–G, and restructured MILESTONE_C.md. No code was changed and no model was called. Evidence gathered:

* `pytest backend/tests -q`: 55 passed, 1 failed. `test_acceptance_workflow` fails because the C work added `write_scope` and `read_hints` to `PlanTask`, and the v1 fixture comparison omits them.
* `npm test --prefix frontend`: 6 passed. Alembic check, build and verify.py were not re-run.
* Uncommitted Milestone C code exists: `execution.py`, `tasks.py`, `scope.py`, `gitsafe.py`, `secretscan.py`, migration `d410_execution` and the router wiring in `main.py`. No automated tests cover it. The Tasks and Changes pages are not built, and the chat UI still shows execution as disabled.

## December 15, 2026

### A · Foundation

Verified the independent roots at D:/SoftwareEng/VoidFoundry, Game and ChampionsInsight under the same parent, plus the sibling VoidFoundryWorkspaces directory. The game index reported no tracked VoidFoundry path. No managed project baseline was taken. The original platform had an unborn main branch. Before edits, 76 nonignored source files were archived and compared byte for byte at ../VoidFoundryWorkspaces/foundation-before-chat.zip. Restore into a separate directory for comparison. A SQLite backup at var/pre-b210.db passed integrity_check before upgrade. Neither archive is a managed project backup. Git history changed independently during work. Inspect current status and compare with the archive before authorizing a checkpoint. Stage reviewed source only and exclude runtime data.

The design inventory contains 10 top-level documents, one index and 13 profiles. The architecture, integration handoff and profile index govern this increment. The package's nested checkout description and historical game test counts cannot serve as current evidence. Reconcile the design with operator-owned configuration, the existing diagnostics and the requested project selector as follows.

* Preserve the three legacy diagnostic roles and their historical configuration IDs. Specialist snapshots in backend/profiles.json contain the design cores and SHA-256 versions. Omit project addenda from the shared catalog. No specialist has runtime permissions. The profile hash detects accidental drift and does not authenticate the operator.
* Use the existing projects.json catalog. Seven common roles plus project assignments yield 13 for Pawns and seven for ChampionsInsight. No proposed data roles have been silently created. The orchestrator is a profile only. No model or executable is selected by a proposal.
* Conversation IDs belong to one project. Every request resolves the active catalog before reading history. Conversation revision numbers provide optimistic concurrency and message ordering. Archived conversations reject messages. Removing a registration hides its history and leaves disk files intact. Re-registering the same path reuses its ID. Never repurpose an old path for another project.
* Keep the existing LangGraph diagnostic transition. The new schema is a restricted subset of COMMUNICATION_CONTRACTS. Explicit templates produce design and review proposals with human acceptance criteria. Unknown fields, cycles, duplicate nodes, invalid assignments and mismatched scopes are rejected. No workflow can dispatch. Zero corrections, no tools, no integration.

~~~mermaid
flowchart LR
  UI[React Main Chat] -->|project ID and conversation ID| API[FastAPI]
  Catalog[Operator catalog and profiles] --> API
  API --> History[(SQLite conversations and messages)]
  API --> Draft[Deterministic draft validation]
  API --> Search[Per-project SQLite FTS5]
  Search -->|read only| Sources[Explicit Markdown sources]
  Diagnostics[Separate diagnostic harness] --> Mock[Mock provider]
~~~

### C · Supervised execution in disposable workspaces (December 15, 2026)

The operator brief named `docs/milestones/MILESTONE_C.md` as the specification, but the file did not exist. [MILESTONE_C.md](milestones/MILESTONE_C.md) now holds a derived specification for operator review. It draws on the brief, gate C below and the agent-design package.

**Phase 1 · Milestone B security fixes**

* [secretscan.py](../backend/app/secretscan.py) rejects user messages that contain credential values (HTTP 422).
* Outgoing orchestrator prompts and specialist prompts are scanned the same way and are not sent if they match.
* Specialist-proposed file content is scanned the same way.
* All Git runs through [gitsafe.py](../backend/app/gitsafe.py):
  * no system or global config, and an empty hooks path;
  * fsmonitor, external diff, ext protocol, ssh and credential helpers disabled;
  * scrubbed environment, bounded output, and stderr never surfaced.
* Scratch repositories are created with `--template=`, so no sample hooks are copied.
* The health WebSocket origin list now comes from the same `origins()` as the HTTP API.
* Plan approvals record a binding (base revision, execution-policy hash, role-profile version) and `decided_by`.

**Phases 2–3 · Contracts, states, scheduling, approvals**

* Per-project operator `execution` policy in the catalogue:
  * at most 4 roles, never the orchestrator;
  * named path classes (writable, read_only or denied) and role write classes;
  * limits for files, bytes, prompt size, timeout, concurrency and attempts.
* `Permissions.agent_execution` is now a real switch. It requires planning plus explicit roles and write classes. `apply_changes` stays `Literal[False]`.
* Plan tasks may propose `write_scope` globs and `read_hints`. These can only narrow operator policy, and protected names are refused.
* Empty scope fields are left out of fingerprints, so approvals recorded before this change stay valid.
* `TaskContract` is an immutable snapshot stored with its SHA-256. It holds the approved task plus control-plane fields: write allow, task and deny globs, leases, base revision, policy hash, profile version, fingerprint and limits.
* Migration `d410` adds `plan_runs`, `task_executions`, `task_events`, `patches` and `leases`, plus approval bindings.
* `leases` has a partial unique index: one active lease per resource.
* Approval states are approved, **stale** (same content but a different revision, policy or profile), invalidated or pending. Only approved dispatches.
* Approvals are re-checked when a run is created, on every scheduler tick and at dispatch.
* Scheduling is a dependency-ordered `TopologicalSorter` with per-project concurrency.
* A failed upstream task blocks its dependents.
* Revising the plan supersedes the active run and cancels its tasks.

**Phases 4–6 · Workspaces, specialist execution, change collection** ([execution.py](../backend/app/execution.py))

* Each attempt gets a fresh `git clone --no-hardlinks --template=` of the synthetic project at the bound base revision. It lives under `VoidFoundryWorkspaces/workspaces/<db-hash>/<execution>` and is always discarded.
* Upstream patches are applied with `git apply --index` before the task runs.
* The provider CLI still runs tool-less in an empty scratch repository. The specialist receives bounded file content, with writability marked, and replies with a strict `vf-edits` JSON block. Extra fields are rejected.
* The gateway applies edits all or nothing:
  * normalized relative paths, with traversal, anchors, ADS, devices and backslashes rejected;
  * the role, task and deny globs, plus built-in protected names (AGENTS.md, CLAUDE.md, VCS, env, keys, executables);
  * `checked()` on every existing component, plus `st_nlink == 1`;
  * UTF-8 text with no NUL bytes;
  * size and count limits and the credential scan.
* The platform computes the patch with `git diff --cached`, relative to the tree after upstream patches. Each patch is therefore the task's own delta.
* The patch gate re-checks every changed path. The manifest records added, modified and deleted files, blob IDs and line counts, and compares them with the agent's claimed files.
* Patches are stored with their SHA-256 and status `proposed`. `POST /changes/{id}/apply` always returns 403.

**Phases 7–9 · Main Chat, Tasks, Changes, lifecycle**

* The plan card shows execution capability per role, the write scope, a **Run approved tasks** control (enabled only when the plan is approved), live task states, cancellation and resume.
* Each finished task posts an execution notice to the conversation.
* The Tasks page shows policy, runs, executions, the event log and the contract. The Changes page shows the manifest, unclaimed or unchanged claims, the diff and a disabled Apply.
* Cancelling a run or a task stops the provider stream through its Event and releases leases.
* On startup, `recover()` marks queued and running executions as `interrupted`, releases all leases, pauses active runs as `interrupted` (a human resumes them) and deletes orphaned workspaces in its own DB directory.
* A resumed run retries interrupted tasks as new attempts, which count toward the limit.
* The mock provider has a labelled mechanical specialist mode, so the whole pipeline runs without a model.

**Results**

* Automated: 92 backend tests passed, 36 of them new execution cases. They cover:
  * a two-task end-to-end run, including upstream application;
  * the mock pipeline;
  * preconditions and refused escalations;
  * revision- and policy-bound approvals;
  * 23 gateway path attacks plus content, hardlink and junction checks;
  * prompt-injection and out-of-scope edits;
  * failure propagation, cancellation with lease release, lease uniqueness, crash recovery with resume, and plan-revision supersession.
* Frontend: 9 tests passed (3 new), and the production build passed.
* Migration d410: upgrade, `alembic check` (no drift), downgrade to c320 and re-upgrade passed on a disposable DB.
* Every test asserts that the synthetic project's files, HEAD and status are unchanged, and that no workspace is left behind.
* Browser, on the synthetic demo project with a fresh DB and the mock provider:
  * permission badges, the plan card's write scopes and "can execute" roles, the disabled Run control before approval, and the Tasks and Changes pages were checked;
  * plan approval and a live run were **not** clicked through by the agent, because approvals are a human decision.
* No real model calls were made in Milestone C.
* ChampionsInsight HEAD and status were unchanged. Pawns HEAD was unchanged. Its working-tree status changed during the session from concurrent edits outside Void Foundry (Godot resources, `Pipeline/`, `Docs/PROJECT_STATUS.md`, written between 17:01 and 17:28). Void Foundry only ran read-only `git rev-parse` and `git status` there.

**Limitations**

* Real-provider specialist execution is implemented but unverified. It needs operator-approved model calls.
* Codex-side removal of tools during execution is still unverified at run time, as in B.
* Specialists see only the content supplied in the prompt (60k characters by default). Large refactors and binary assets are out of scope.
* Edits replace whole files.
* No validation, test or command execution happens in workspaces (`GP-CMD`). Independent review and validation evidence belong to gate D.
* There is no WebSocket event stream. The UI polls every second while a run is active.
* Leases are per path class, not per file.
* The scheduler is one in-process thread. Several server processes on one DB are not coordinated beyond the lease index.
* Patches are never applied. Base-revision drift makes approvals stale, but proposed patches are not rebased.

### B2 · Conversational orchestration (December 15, 2026)

Main Chat now talks to the project orchestrator through the Claude Code or Codex CLI. Answers stream, are stored, cite stable sources and can produce validated, versioned development plans. Follow-up messages revise those plans, and approvals bound to fingerprints are invalidated when a task changes. See [ORCHESTRATION.md](ORCHESTRATION.md). Execution remains disabled and no managed project is enabled. Results:

* Automated: 56 backend tests (10 new orchestration cases) and 6 frontend tests passed. The production build passed. Migration c320 passed upgrade, downgrade and re-upgrade with no drift on a disposable database.
* Mock walkthrough in the browser, on a synthetic disposable project with ports 5174/8001, its own catalog and its own DB: the workflow and a full page refresh passed.
* Real calls: the operator approved 3 Claude Code calls (claude-opus-5-5) and all 3 completed. The grounded answer cited [S1]–[S4]. Plan v1 had 7 validated tasks across Art Director, Gameplay, Animation, VFX and Code Reviewer, plus 7 unresolved decisions. The red and black follow-up produced v2 through a patch. Totals were about 16k cache-creation input tokens and 7.6k output tokens. **Defect found:** source numbering was per turn, so the model "corrected" valid citations and rewrote 4 tasks instead of the VFX pair. The fix gives stable conversation-wide source IDs and carries cited sections forward, with regression coverage. The operator then approved 2 more Claude calls to re-check the fix in a new conversation. Plan v1 had 8 validated tasks and cited S1–S5. The red and black follow-up kept the same source IDs and made no citation "corrections". It modified only the art brief (colour falls under the palette decision), the VFX task and the VFX review. Both gameplay tasks were preserved. The animation and QA tasks were marked affected only through their dependency on the brief. Usage was 4,322 + 6,986 cache-creation input tokens and 3,459 + 1,995 output tokens.
* Demo project files and commit were byte-identical afterwards. The Pawns `git status` hash and HEAD were unchanged. No scratch repositories were left.

### B · Earlier foundation status

Main Chat opens on capable servers. Project selection persists in the browser. Create a conversation, save a message, select a workflow to see a draft, search titles, rename, archive or restore. Switching projects clears the current view and unsaved composer. Direct, review and planning modes record intent only. No message is sent or scheduled. No streamed assistant answers, Markdown rendering, task revision propagation, approvals or live events yet.

For onboarding an unregistered disposable checkout, run the following from the platform root after [setup](../README.md).

~~~powershell
.\.venv\Scripts\python.exe -m backend.onboard D:\Examples\Sample README.md Sample
~~~

Review discovered names and edit backend/projects.json locally to approve a candidate. Preserve exactly one default. Remove an entry to unregister. Restart after catalog changes. The command refuses overlap with registered or reserved roots. Discovery is heuristic, excludes hidden entries and does not validate build or tool behavior. No automatic registration or configuration endpoint.

Optional knowledge configuration per entry is `"knowledge": {"docs/architecture.md": "T3"}`. Only list reviewed, nonconfidential Markdown files. Both live catalogs start empty. Search from Main Chat with up to eight terms. Each project has an in-memory FTS5 database. Each query rereads up to 32 approved files of at most 256 KiB each, reindexes changed content by hash and evicts unavailable or filtered files. Restart rebuilds on demand. Results include at most five excerpts, heading, relative path, digest, operator tier and detected status words. T1 denotes requirements, T3 documentation, T4 notes. All are untrusted data. Labels do not settle rules. Conflict detection, directory-aware context composition, rule records, persistent indexes, versioned project overrides and configuration UI remain open.

Optional role configuration example for a synthetic project

~~~json
{
  "excluded_roles": ["performance_engineer"],
  "preferences": {
    "orchestrator": {"provider": "mock", "instructions": "Ask about ambiguous requirements."}
  }
}
~~~

Exclusions narrow the common team. The orchestrator remains mandatory. Other assignments must be present in the snapshot catalog. Preferences must reference assigned roles. Default display preferences are Claude for reviewer IDs and Codex otherwise. The separate diagnostic orchestrator still uses mock. Preferences and instructions grant no permissions and the chat API omits private instructions.

### Security status

| Control | Status |
|---|---|
| Host, chat request header, write origin, project ownership, active registration, revision, archive and schema checks | Technically enforced in application code |
| Managed dispatch, model-selected tools, patch transfer and correction | No chat execution path. Disabled |
| Markdown traversal, protected components, reparse points, hardlinks, nested checkouts, file limits | Checked before reading. Concurrent replacement remains possible |
| Secret detection | Partial pattern filter before indexing. Operator review required |
| Agent role boundaries and domain standards | Instruction-only until executable gates exist |
| Windows job lifetime | Existing diagnostic control. No general filesystem or network isolation |
| Post-execution patch inspection, tamper detection, validation integrity and leases | Unsupported |
| Local access | Trusted single operator. Chat stored unencrypted. Custom headers deter browser requests, not other local programs |

### Verification

**Final regression run** — 46 backend tests passed in 70.94 seconds. Three frontend tests passed. Production build, Alembic drift check, fresh alternate startup, Git integrity and game-index exclusion checks passed. The server pair on the default ports was left running and may still serve an older build. No interactive browser walkthrough or end-to-end implementation task was performed. The design package was inventoried and reviewed by topic. A line-by-line audit remains open.

**Baseline and intermediate findings**

Original backend run under the sibling workspace passed 33 of 34. The synthetic repository overlapped the reserved directory. Tests now use a distinct simulated reserved root while retaining the production root rejection checks. Original frontend passed two tests on retry after worker timeout. Build, Alembic check and loopback verification passed. Codex 0.130.0 signed in. Claude Code 2.1.347 detected on retry with unknown authentication. No model smoke, provider session continuation or usage benchmark. Migration b210 upgraded and Alembic detected no pending operations. The first new search test exposed CRLF heading contamination.

The search bug was fixed by normalizing decoded newlines while keeping the source digest over original bytes. Synthetic tests cover fresh and changed sections, removal after secret detection, project team and history isolation, restart persistence, inaccessible removed registrations, stale edits, origin rejection and invalid proposals. The first full post-change run passed 37 backend tests. Subsequent targeted runs passed six chat/onboarding cases and 33 provider cases. Three frontend tests and the production build passed. A port conflict exposed false-positive startup verification. Fresh alternate verification passed after adding port checks and a post-probe process check.

The operator then authorized one model smoke per provider. Codex 0.130.0 started a session but timed out at 30 seconds with three verified audit events and no usage. No retry. Claude's first preflight stopped before a prompt. A status-only probe took 9.35 seconds, exceeding the previous eight-second timeout. Claude authentication now has a 20-second budget and requires a Claude.ai login without an indicated API key source. Both CLIs subsequently reported signed in. Claude Code 2.1.347 returned the expected fixed answer with a verified session, four audit rows and an empty working tree. Reported usage was 2 input, 1,771 cache creation input, 649 cache read input and 4 output tokens. This does not demonstrate project isolation, quality, session continuation or billing. No further model calls authorized.

### C through G · Remaining acceptance gates

These gates are now expanded in [milestones/](milestones/). B.5 was added before C's team-aware parts.

1. C requires durable task contracts, graph scheduling, leases, revision-bound approvals, restart reconciliation, isolated workers, source manifests, change collection and a disposable implementation demonstration.
2. D requires validation evidence, independent structured review, correction with replay and escalation, downstream revision invalidation, baseline-checked change approval and a complete disposable run. Keep automatic corrections at zero.
3. E requires controlled previews, Three.js animation, registry adapters and tool inventory. Inspect the actual post-migration registry only after project clearance.
4. F requires remaining navigation, settings, audit, recovery, adversarial evaluations and comparable benchmark series by role, provider and configuration version. No performance or quality claims.
5. G requires independent verification of the entire acceptance scenario before activation.

### Managed activation checklist

- [ ] Obtain owner confirmation that concurrent refactoring has ended and explicit project approval.
- [ ] Verify repository identity, history, backup, working state, asset registry, ignored dependency inventory and authoritative rules.
- [ ] Approve role versions, command catalog, protection classes, credential boundaries, budget and validation profiles.
- [ ] Measure fresh validation baselines and timeouts. Resolve unknown rules with the owner.
- [ ] Prove worker filesystem and network isolation, cancellation, crash recovery, integrity checks and cross-project denials on disposable data.
- [ ] Demonstrate exact approval invalidation and conflict-safe patch application, then obtain separate activation approval. No automatic merge.

## 2026-12-17: T-BE-13 resource monitoring (read-only)

- `backend/app/resources.py`: `GET /api/resources` (local-only guard). Walks the local worktrees folder (project/session folders) and the executor workspace folder, bounded to 200 items, 50,000 files and 2 s per item and 10 s overall (`truncated` when hit); symlinks and junctions are counted, never entered; paths are labels relative to their root. Folders match `agent_sessions` by id (worktrees) or `task_executions.workspace` (own executor folder) and are active, kept, orphaned or unknown. Processes come only from the session manager (live sessions, manual review workers), post-integration validation threads and the scheduler thread.
- Settings page: Resources section (disk, folders, orphaned total with a manual-cleanup note, tracked processes, Refresh, measured seconds). No delete controls.
- Tests: `backend/tests/test_resources.py`, `frontend/tests/resources.test.tsx`. `frontend/tests/settings.test.tsx` still asserts the page has no buttons and now fails on the Refresh button; it needs a one-line change outside this ticket's scope.

## 2026-12-17: T-BE-15 agent management (read-only first slice)

- `backend/app/agent_admin.py` (guarded like chat): `GET /api/agents` (agents table + latest `agent_configurations` row; authority fields flagged `authority: true`; prompt text as length and sha256 only), `GET /api/agents/{role}/revisions` (`profile_revisions`, newest first, field-level change summary; prompt fields, long strings, nested values and secret-named fields are hashed or `[redacted]`), `GET /api/projects/{id}/team/versions` (`project_team_versions` joined to `configuration_approvals` by content fingerprint; status current, proposed, superseded or rejected; proposals listed separately). Lists capped at 200 (`limit` query, 422 above), 404 for an unknown role or project.
- Frontend: `frontend/src/agents/AgentsPage.tsx` replaces the inline registry in `App.tsx`. Overview keeps the plain list; the Agents page adds locked authority fields, a revisions panel per role and the selected project's team versions. No edit controls.
- Limits: no write path; approvals store no identity, so `decided_by` is the constant local operator; revisions have no author column, so `created_by` states they are operator seeds.
- Tests: `backend/tests/test_agent_admin.py`, `frontend/tests/agents-page.test.tsx`.

## 2026-12-17: T-BE-14 best of two dispatch (opt-in)

- `projects.py`: `execution.best_of_two` (default false). Validation: local mode, concurrency of at least 2, no runtime agent bindings, and both claude and codex in `permissions.providers`.
- `execution.py`: `_dispatch` starts two attempts for a task (the role's own pick first, the other of claude/codex on its default model) in one transaction under one contract and sha, linked by a `pair` task event. Leases of the second attempt use a `~2` suffix; the write-scope check runs once for the pair. Each pair takes two concurrency slots. Attempts take consecutive numbers (the table is unique on them); `max_attempts` counts pairs (limit is `max_attempts * 2` rows). `resolve_rows` picks the attempt that stands for a task: the decided winner, the survivor if the other failed or was discarded, else, while both are kept and undecided, the task is awaiting a decision (run stays active with detail "Waiting for your decision on: ...", downstream waits, no new attempt). `policy_hash`: `best_of_two` is a runtime default stripped when false, so existing approvals stay valid and turning it on makes approvals stale; no version bump.
- `task_driver.py`: the dispatch check accepts any assignment of the pair. `tasks.py`: run view entries add `attempts` (all attempts with provider) and `awaiting_decision`.
- Fix round: `branches.py` integrate now uses `resolve_rows`, so it merges the decided winner or the surviving attempt (never the loser or a failed later attempt) and refuses with 409 `decision_pending` (task keys named) while a selected task awaits a decision. Non-pair runs integrate as before.
- If the other provider is unavailable at dispatch, ONE row (attempt number 1) is written as failed with error `provider`, the event and run detail name the missing provider. That row still counts against `max_attempts` (it uses one of the two rows a pair allows).
- Known limits: attempt 2 holds `~2` leases, and each attempt releases its own when it ends, so after attempt 1 releases `class:<x>` another same-class task with a non-overlapping write scope may start while attempt 2 still runs (write scopes stay protected, since the scope check sees every active attempt). Turning the flag off after pairs ran still counts both rows of each pair against `max_attempts`. An odd concurrency (3) runs one pair and leaves one slot idle.
- Run view `attempts` lists every attempt of any task with more than one row.
- Tests: `backend/tests/test_best_of_two.py`. Mock adapters only; nothing real ran.
- 2026-12-18 T-UI-7 (frontend only): workbench Session diff, Review, cost and help panels now render in a scrollable `wb-panels` block below the session header, so Validate, Approve, Override and Merge are reachable; the 3D asset preview mounts for ended proposed or blocked kept sessions; an in-flight Keep shows "Checking the branch…" instead of the keep_failed alert, and an empty reason reads "reason not recorded"; a failed mock review explains the mock reviewer only returns scripted replies.
- 2026-12-18 T-BE-37: (1) Claude `can_use_tool` for Bash that carries `blocked_path` (a redirect or heredoc write) was classed `other` and always denied after an operator Allow; it is now a `command` under the same rules (4000-char limit, no sandbox bypass, push refused). Over-limit and bypass requests now record `details.reason` and the deny message says why. Unknown tools are denied with "Tool X is not supported for approval", `details.tool` names it, and the tool name (never the input) is logged. (2) SQLite "database is locked": engine now sets WAL, `busy_timeout` and a 30 s connect timeout (`backend/app/database.py`). (3) Doctor warns "node_modules does not match package-lock.json" by comparing `node_modules/.package-lock.json` with `package-lock.json` (missing, older, or different package set). Tests: `test_adapters.py` (4 new), `test_doctor.py`, `test_database_locking.py`. Follow-up: a Bash `blocked_path` is approvable only when it resolves inside the session workspace (same helpers as Write); otherwise denied with "path outside the session workspace". Review round 2: doctor ignores optional or other-platform packages and compares versions; protected or secret-looking blocked_path denied; busy timeout 10 s; RECOVERY.md and SECURITY.md updated for WAL and the advisory blocked_path check. Gate hang fix: `database()` no longer re-issues `PRAGMA journal_mode=WAL` on every connect (switching modes fails at once with "database is locked" while another connection is open); the test engines no longer flip WAL to MEMORY and back; workbench hang tests clean up with bounded retries.
- 2026-12-18 T-SUITE-1 (tests only): regression test `backend/tests/test_database_concurrency.py` runs parallel sessions on the app's real SQLite settings (fails with the T-BE-37 bug restored); `pytest.ini` `faulthandler_timeout = 300`; two workbench approval tests use bounded `hanging_sends` cleanup; `lo.make` specs use `session_timeout=60`.
- 2026-12-18 T-SUITE-2 (tests only): `review_rig` now returns prepared passing validation results by default; the `real_checks` fixture (conftest.py) opts a test into real child-pytest validation (correction, failed and post-merge validation tests, escalated fixture, and one end to end in test_g_rehearsal.py). No test removed or weakened.
- 2026-12-18 T-SUITE-3 (tests and docs only): fast test tier. `pytest.ini` registers `slow` and `validation_test` and enables `--strict-markers`; `conftest.py` marks a test slow when its fixtures include `review_rig`, `kept`, `escalated`, `pair_rig`, `pair`, `gate`, `wb`, `workbench` or `loop`, and about 100 other tests over 3 s carry an explicit `@pytest.mark.slow`; `-m "not slow"` runs 828 of 1,170 collected tests, a plain `pytest` and `scripts/check.ps1` still run all of them. Guard: a test marked `validation_test` without `real_checks` now fails at `review_rig` setup. See docs/TESTING.md (Test tiers) and docs/ORCHESTRATOR.md.
- 2026-12-18 Orchestration revision (docs and role files only, human request): one home per rule. AGENTS.md is the shared entry for Claude and Codex, with a map of where each rule lives. docs/TESTING.md "Writing tests" holds the test-design rule (cheapest test that still proves the behaviour; no time limits; a slow test needs a reason) and a fixture guide. docs/ORCHESTRATOR.md has four roles (orchestrator, builder, test engineer, reviewer), per-ticket worktrees, a coverage plan before every coding ticket, and one gate per combined candidate. .claude/agents: implementer.md is the builder role (Codex follows it too), test-engineer.md is new, test-runner.md is retired (the orchestrator runs scripts/check.ps1), and reviewer.md checks that tests prove the right behaviour without redundant setup. Feature tickets paused; T-UI-6 rewritten with a coverage plan.
- 2026-12-18 T-SUITE-5 (tests only, pilot): `backend/tests/test_assets.py` builds the `kept` change 6 times instead of 22 (37 tests collected down to 21): read-only checks are grouped by concern into `test_listing_serving_and_read_only_guarantee` and `test_refusals_share_one_kept_change` (ten 404 paths looped with case-named messages); tests that mutate the branch or project stay separate. No assertion removed; shared fixtures unchanged.
- 2026-12-18 T-SUITE-13 (tests only): `backend/tests/test_integration.py` builds 16 full flows (13 `kept`/`merged`, 3 `escalated`) instead of 25 (32 tests collected down to 26): the revert route guard, the four refusal mappings and the ValueError mapping run on one merged integration; the three post-validation environment errors are a direct `Integrations.post_validate` test on a `schema_engine` row; the worktree cleanup warning keeps both real merges (PermissionError and GitError), unchanged; the escalation route guard runs first inside the discard test. Real end-to-end, repo-fixture and escalation checks unchanged.
- 2026-12-18 T-SUITE-14 (tests only): `backend/tests/test_change_approval.py` builds the kept change 10 times instead of 16 (16 tests collected down to 10: three flows replace nine tests): one approval-lifecycle flow with the route guards checked before any approval exists, one flow walking the staleness fields (policy_hash, profile_version, revision and patch_sha256, target_revision), one integration-approval flow; the six merge-race tests and the no-validation test are unchanged and `kept`, `approve`, `merge` keep their signatures.
- 2026-12-18 T-SUITE-15 (tests only): `backend/tests/test_manual_review.py` builds the kept or gated change 13 times instead of 18 (19 tests collected down to 14): the five gate-decision tests share two gated flows (a failed and a passing automatic review, manual rows added in time order, the gate checked after each), the automatic-blocks-manual check joins the passing flow, and the branch-changed, validation-missing and state checks join the request-validation flow. Exported helpers unchanged; `add_manual` gains an optional `minutes` keyword that pins a row's time (default behaviour as before).
- 2026-12-18 T-UI-6 (workbench polish): Enter sends and Shift+Enter inserts a newline (no send during IME composition; help text updated). The workbench send records one `message.sent` event (new kind) in the session event log after every refusal check and before the turn reaches the adapter, so a refused send (including a secret) records nothing; the timeline renders the operator message from that event only, once, live and after reload. Consecutive `provider.other`/`session.cli` events collapse into one "N provider events" card, Keep and Discard use an inline confirm instead of `window.confirm`, and a test pins the `other` approval card showing its tool name. No provider-transcript import and no saved drafts. Tests: `test_workbench.py::test_create_send_events_keep_and_discard`, `workbench.test.tsx` (plus one new refused-send and reload case), `workbench-review.test.tsx`.
- 2026-12-19 T-DOC-2 (docs only): milestone rows and the ticket board brought in line with main `b5e2697`: C.5 composer keys (Enter sends), `message.sent`, context meter partial; D validation catalog note; B usage aggregation; E .glb preview partial; F rows partial; A README note; roadmap cells C.5 and F `[~]`; TICKETS statuses `merged (on main; sha)` and historical rows; BENCHMARKS records the one real BENCH-launch-1 sample from the run files. No code, no tests, no model call.
- 2026-12-16 E2E-1 (one real supervised task on a disposable repo; moved here from the removed docs/MILESTONE_AUDIT.md on 2026-12-19): real Claude planning and a real Codex CLI 0.178.0 session (`gpt-6.2-sol`, source preference) on main 6359407, budget 3, review off. Proved (real): a valid one-task plan, the approval UI showing the effective agent and model, a local worktree on branch `vf/<id>`, the task contract holding (two shell commands denied, only an in-scope change), the exit gate computing the one-line diff, platform validation running the operator's pytest check (exit 0, 2 tests, first attempt), persisted execution, events, assignment, usage and session records, and the run view's result card and Open diff. Not exercised: the agent-override path, a correction round, cross-provider review, change approval, merge, rollback, Claude as the executing agent, concurrency above 1, and a real project with history. Open question: the contract denies commands, so the agent could not run tests itself. Defect found: a `dirty_checkout` warning on a clean checkout (the Git wrapper forces `core.autocrlf=false`, so an LF-committed, CRLF-checked-out file read as modified); the later `local.dirty` and `readiness.uncommitted` change that ignores line-ending-only differences is recorded above (see the entry mentioning `repo_state`). Codex 0.178.0 stays flagged unverified against fixture 0.130.0. Cost: 253,707 tokens (227,393 cached) for a one-line fix. Artifacts: `VoidFoundryWorkspaces\e2e-demo\`; repo `D:\SoftwareEng\vf-e2e-demo\calc-repo` at 32f7628.
- 2026-12-19 T-DOC-2 purge (docs only, human decisions): removed docs/ROADMAP.md, docs/MILESTONE_AUDIT.md and the TICKETS.md Recovery, Testing policy draft and T-UI-6 plan sections; SPRINT1_CONTRACT_ADDITIONS sections 8-11 marked implemented; README.md, ARCHITECTURE.md and ORCHESTRATION.md:3 brought up to date.
- 2026-12-19 T-WB-1 (workbench checkpoints and files-only rewind): after every human local turn that ends completed, interrupted or failed, `SessionManager.snapshot` pins the worktree content (tracked and untracked, .gitignore respected) as a Git tree built in a temporary index (`local.snapshot`; the real index, HEAD and branch never move) under `refs/vf/checkpoints/<session>/<n>` and records a new `turn.checkpoint` event (checkpoint, turn, tree, files changed, reason); `checkpoint.created` is untouched because `branches.py` reads it as the session end result. `POST /api/projects/{id}/sessions/{sid}/rewind` (served by the workbench router; strict body `{checkpoint}` rather than the brief's `{turn}`, because before_rewind checkpoints share a turn number and could not be addressed by it; same guard and origin checks) is refused 409 while a turn runs or the session is not active and 404 for an unknown checkpoint; it saves a `before_rewind` checkpoint, restores only differing files (ignored files are never deleted), records `workspace.rewound`, and a failed restore returns 409 `rewind_failed` naming the saved checkpoint. Refs are removed when the session ends (Keep or Discard). Before any file is touched, a restore refuses (RestoreRefused, answered with a 409 that says nothing was changed; the before-rewind checkpoint is kept) when a written or removed path has a symlink or junction parent, or leaves the worktree (tested with a junction to an outside folder). A before-rewind checkpoint is labelled "Undo that rewind" only once its `workspace.rewound` exists, otherwise "Files saved before a failed rewind". Rewind is files only: the UI says the agent still remembers the later turns.
- 2026-12-19 T-WB-2a (workbench image input, backend): `POST /sessions/{sid}/attachments` takes one base64 PNG, JPEG, WebP or GIF (at most 5 MiB and 8000 px per side), identifies it by content (422 `unsupported_image` or `media_type_mismatch`), applies EXIF orientation, drops all metadata and every GIF frame after the first, scales it to at most 1568 px (smaller if it would not fit the adapters 512 KiB message limit) and re-encodes it as PNG (transparency) or JPEG quality 85. The result is stored once under `var/attachments/<sha256>.<ext>` beside the platform database (never in the project) and linked to the session only by the platform event `attachment.uploaded`; `GET .../attachments/{id}` serves it with `nosniff`. `POST .../messages` accepts up to 4 `attachments` ids, refuses unknown, repeated or already-sent ids (409 `attachment_unknown`), a combined size over 512 KiB (413 `too_large`) and adapters without `attach` (409 `images_unsupported`) before `message.sent` is recorded, then hands the stored bytes to `attach`. `GET .../sessions/{sid}` gains `images`. Pillow 13.0.0 is pinned. No migration.
- 2026-12-19 T-WB-3 (image input follow-ups, backend): uploads are also capped at 16,777,216 pixels (width x height, from the header before any decoding; 413 `too_large` asking the user to resize); a non-numeric `Content-Length` is ignored (the streamed cap applies); the upload 422 no longer echoes the input; `message.sent` lists an image id only after `attach` succeeded (a failed or cancelled attach records `attachments: []`, so the id can be sent again); the Claude adapter clears images when a turn ends, fails or is closed; `Storage.save` replaces a file whose SHA-256 does not match and start-up removes `save-*.tmp` files older than 10 minutes; `GET .../attachments/{id}` sends `Cache-Control: private, max-age=3600`; 16-bit greyscale PNGs are scaled to 8 bits.
- 2026-12-19 T-WB-4 (T-WB-3 review follow-ups, backend): a Pillow `DecompressionBombError` maps to 413 `too_large` (resize and upload again), and 16-bit greyscale is scaled to 8 bits (value / 256) before any 8-bit step; images are attached before a model-call unit is taken, so a failed attach spends none and a refused budget clears the adapter's images; a turn that fails before the exchange clears pending images (the ACP adapter gains `clear_images`); the storage sweep marks a folder swept only after it finishes, so a failed sweep is retried.
- 2026-12-19 T-SUITE-9 (safety test gaps, tests and docs only): the suite now refuses to run (exit 2) unless `VF_MODEL_CALL_BUDGET` is `0` (session fixture in `conftest.py`, docs/TESTING.md); `test_push_detection` gains four caught indirect pushes and four strict-xfail push-evasion gaps (`git send-pack`, `git remote-https`, `sh -c 'g=git; $g push'`, `npm run deploy`) awaiting a guard decision; no structural push guard exists (agent worktrees share the project's remotes and the agent environment keeps the operator's profile).
- 2026-12-19 T-DIR-3a (session board, backend): migration `u670` adds `session_boards` (one Excalidraw scene per session, JSON viewport, integer revision) and `board_items` (item cards; hiding is the delete, rows are never removed). `/api/projects/{id}/sessions/{sid}/board`: `GET` (scene, viewport, revision, all items; creates nothing), `PUT /scene` (compare-and-set on revision, 409 `stale` with the current revision, 413 over 1 MiB, 422 unless a list of objects), `POST /items` (inline kinds note, code, diff, document only; 500 per session, 409 `too_many`) and `PATCH /items/{id}` (position, size, z, hidden, title); no DELETE; ended sessions stay writable. File-backed items and `/files` come with T-DIR-4.
- 2026-12-19 T-DIR-4a (automatic board items, backend): migration `v680` adds `session_boards.auto_checkpoint` and `board_items.auto_key` (unique per session). `GET .../board` turns each new `turn.checkpoint` into one card per changed file (origin `auto`, kind by extension, content `{path, revision, previous, deleted}`, one column per turn; a changed file updates its card and keeps its place and hidden state; protected paths and unknown types are skipped; at most 300 per session). `GET .../files?path&revision` serves a file from a tree the session recorded (allowlisted type, `nosniff`, CSP sandbox, 50 MiB cap, protected paths 404) and `GET .../files/diff?path&from&to` a unified diff (2 MiB cap). Code in `boards.py`, helpers in `local.py`; tests in `test_board_auto.py`.
- 2026-12-19 T-DIR-4b (live board, frontend): the open session's board re-reads `GET /board` every 4 s while the session is starting or active and the page is visible, with one final read when it ends; new items are added (highlighted) and changed ones update title, content and source while position, size and hidden stay the user's; viewers for image, model (glTF with external files says so), code (File and Changes tabs, 1 MiB cap), Markdown or plain text, deleted and not-available states; "Turn N" labels, the path on hover, and a local All/Files/Notes filter (not saved, not in undo).
- 2026-12-19 T-DIR-10a (add projects, backend): no migration. `POST /api/projects/register` gains modes `link` (an existing absolute folder anywhere) and `new` (`parent` + `folder`, created with `README.md`), with `init_git`, the work switch `execution` (default on: conversation, planning and agent_execution, `engineering_lead` writing one `project` class, mode ceiling auto), `providers` (claude and/or codex) and an optional template. `POST /api/projects/register/preview` returns the same checks read-only. Git setup runs `git init -b main`, writes a minimal `.gitignore` only if none exists and makes one commit as Void Foundry; secret-named or over-50-MiB files refuse it (409 `refused_files`) and the `.git` it created is removed. Refusals are coded (`protected_location`, `overlap`, `link`, `drive_root`, `no_git`, `no_marker`, `catalog_changed`, ...). `D:\SoftwareEng\Game` and any `ChampionsInsight` path are refused by string.
- 2026-12-19 T-DIR-5a (board posts and uploads, backend, Claude first): no migration. `backend/app/board_mcp.py` is a stdlib-only stdio MCP server (`foundry`: `show_on_board`, `show_comparison`; validates and acknowledges, writes and reads nothing); the Claude adapter in local mode adds it as server `void_foundry_board` with inline `--mcp-config` (operator servers still load; if the worktree `.mcp.json` or `~/.claude.json` already defines that name the tool is left off, a `session.warning` `board_tool_off` is recorded and nothing is auto-allowed), allows the two `mcp__void_foundry_board__*` tools without asking in every mode, and records a completed, non-failed, valid call as a `board.posted` event (new event kind; text limit 8000). `boards.derive` turns posts between checkpoints into `origin: "agent"` items (`auto_key` `post:<event id>`, new kind `compare` with `before_from` in its content, below the turn's automatic cards, inside the 300 cap). `POST/GET …/board/uploads` (count, store and insert under a per-session lock) take png/jpeg/gif/webp (re-encoded with Pillow in the same format and size, metadata dropped, orientation applied, animations kept, 50 MP cap, all animation frames counted), glb and md/txt by magic bytes (413 above 25 MiB, 409 above 200 files or 500 MiB per session) into `var/board-uploads/<session>/<sha256>.<ext>`; the multipart body is parsed with the standard library because python-multipart is not installed. Codex gets no tool yet. Not verified: a live Claude session loading the server.
- 2026-12-19 T-DIR-6a (item history, backend): no migration. `GET .../board/items/{id}/history` returns the item's path, its versions across this session's checkpoints (blob-id comparison from the start tree, newest first, `current` marks the card's revision; added/changed/deleted/start with turn, prompt and time), its origin (human/agent/auto, turn, prompt, created time) and up to 20 other sessions of the project that changed the same path (up to 200 checkpoints each, 20 changes each, `truncated` when a cap is hit; a session with a missing object is skipped). Protected or unsafe paths reveal nothing; ids and prompts only, `/files` unchanged. One `git cat-file --batch-check` per session (`local.blob_ids`); 50 turns plus one other 50-turn session answer in about 0.8 s. Tests in `test_board_history.py`.
- 2026-12-19 T-DIR-11a (close board cards, backend): migration `w690` adds `board_items.closed` (not null, default false); rows are never deleted. `GET .../board` leaves closed items out and returns `closed_count`; `GET .../board/closed` lists them (id, kind, title, origin, source, `closed_at` always null, no content; newest update first, 500 at most); `PATCH .../items/{id}` takes `closed` (false also unhides unless `hidden` is sent); derivation keeps a closed automatic item closed while its content still follows the file; `POST /items` cannot set it. Tests in `test_board_close.py`.
