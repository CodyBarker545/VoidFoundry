# Milestone C — Agent runtime and parallel task execution

Status: `[~]` Runtime core and trusted local mode done. Done (2026-12-15/16): C1, C2, C3, C5, C6, C8, C9, C10, C11, C15 (synthetic replay), C18, C19, C20, C21, C22, C23, C24, C25. First real parallel run with Claude Code and Codex passed on 2026-12-16 ([BENCHMARKS.md](../BENCHMARKS.md)). Real evidence also from E2E-1 (2026-12-16, disposable repo, main 6359407): a real Codex 0.178.0 session in local mode on branch `vf/<id>` with the approved model, task contract scope enforced (two shell commands denied, only in-scope change), exit gate computed the one-line diff, platform validation passed. Concurrency 1; Claude was not the executing agent. C13 is `[~]` (operator selection at approval). C16 agent registry and C17 local model routing pass with mock and synthetic agents (`6ae99f7`); live-agent verification and isolated-worker proxy routing remain open. Open: C7 (Plan mode with a real turn), C12–C14, C16–C17 live verification; isolated mode (C4) only when a project needs it. [Master roadmap](../MILESTONE.md). Design: [AGENT_RUNTIME.md](../AGENT_RUNTIME.md). Architecture: [PLATFORM_WORKFLOWS.md §8–9](../PLATFORM_WORKFLOWS.md).

> Revised 2026-12-15 (later): the default is now **trusted local mode**: agents run directly on Windows in Git worktrees, one branch per agent, using the operator's own Claude Code and Codex setup including MCP servers. The `vf-worker` isolation is kept as an **optional isolated mode** (C4), not a prerequisite. See [AGENT_RUNTIME.md §2](../AGENT_RUNTIME.md#2-architecture-and-execution-modes) and [DECISIONS.md](../DECISIONS.md).

> History: the first version ran the CLI with no tools in an empty scratch repository, sent bounded file content in the prompt and accepted a `vf-edits` JSON block through an edit gateway. On 2026-12-15 the operator adopted a real agent loop instead (see [DECISIONS.md](../DECISIONS.md)): agents need to read, edit, run tests and iterate to produce good work. The safety boundary moves from "no tools" to an isolated worker plus a platform-owned exit gate. Worker isolation, previously a G prerequisite, is now part of C. Contracts, approvals, scheduling, leases, workspaces, change collection and recovery carry over unchanged.

## Purpose
Run coding agents (Claude Code, Codex, later others) with their full tool loop, each in its own Git worktree and branch, for both interactive workbench sessions (C.5) and approved plan tasks running in parallel as subagents. Results come back as branches with a reviewed diff; you merge. An optional isolated mode runs the same sessions inside the `vf-worker` WSL2 distribution and returns patches.

## Expected user experience
You describe work in Main Chat, approve the plan with one action, and press Run. Independent tasks start at the same time, each as an agent session on its own branch (`vf/<id>`) in its own worktree. A run view shows all of them live; you can open any session and watch it read files, run commands and tests, and edit, or cancel it. Each finished task shows its branch diff and review-gate findings on the Changes page. You merge the ones you want (or an integration branch for the whole run) and delete the rest. After a restart, interrupted runs wait for you to resume.

## Prerequisites
B. Team-aware items (C11–C13) also need B.5. Read [AGENT_RUNTIME.md](../AGENT_RUNTIME.md), [SECURITY.md](../SECURITY.md), [ORCHESTRATION.md](../ORCHESTRATION.md), `agent-design/GUARDRAIL_POLICIES.md` §2, §4–6, §13–14 and `agent-design/COMMUNICATION_CONTRACTS.md` §4–6. GP-TOOL-3 (provider tools disabled) is superseded by this milestone.

## Functional requirements

### C0 · Stabilization checkpoint (do first)

| Status | Requirement |
|---|---|
| `[x]` | Fix `test_acceptance_workflow` for the new plan-task fields (`write_scope`, `read_hints`): compares v1 tasks without the two defaulted fields and asserts they are empty |
| `[x]` | Mock tests for the code that carries over: contracts and bindings, approval states, scheduler, leases, workspace creation, change collection, recovery, `gitsafe`, `secretscan`, `scope` (`test_execution_core.py`, 116 cases) |
| `[x]` | Mark the `vf-edits` path (`build_prompt`, `parse_output`, `apply_edits`) as legacy "restricted mode"; keep its tests, do not extend it (code comments, SECURITY.md, AGENT_RUNTIME.md, TESTING.md) |
| `[x]` | Full [TESTING.md](../TESTING.md) run recorded in IMPLEMENTATION.md (208 backend, 9 frontend, Alembic round trip, build, verify.py); operator decides on a commit (pending) |

### Execution core (does not need B.5)

| Status | ID | Requirement | Code |
|---|---|---|---|
| `[x]` | C1 | Milestone B security fixes: secret scan on outgoing prompts and user messages; scratch repos without Git templates or hooks; approvals record `decided_by` and binding | `chat.py` (secret scan on messages and prompts), `gitsafe.py` (empty hooks dir, no templates); `decided_by` in `test_runtime.py` |
| `[x]` | C2 | Typed task contracts: immutable snapshot of the approved task plus control-plane fields (write scope, read set, budgets, base revision, policy hash, profile version, permission mode, allowed network groups) | `execution.py` `TaskContract`, `build_contract`. Missing: per-task permission mode (dispatch always uses Ask) and allowed network groups (isolated-mode egress) 2026-12-15: per-task permission mode done: `ExecutionPolicy.task_mode` (`ask` default, `auto` only under an Auto ceiling) is snapshotted as `TaskContract.permission_mode` and used at dispatch (`task_driver.perform`); joins the policy hash only when not the default, so existing approvals stay valid and switching it invalidates them. Allowed network groups apply to isolated mode only (C4). Tests: `test_parallel.py`, `test_local.py` |
| `[x]` | C3 | Dependency scheduling and version-bound approvals; any bound change invalidates | `execution.py` `current_bindings`, `valid_approvals`, `Executor.advance` |
| `[~]` | C4 | **Optional isolated mode** (not required for local mode) — worker isolation: dedicated WSL2 distribution `vf-worker` with Windows drives and interop disabled, one unprivileged user per project (`vf_<hash>`), default-deny egress through the platform allowlist proxy, resource limits, per-project homes and session stores ([AGENT_RUNTIME.md §3](../AGENT_RUNTIME.md#3-worker-isolation)) | `worker.py`, `scripts/worker/`. Installed and run once on 2026-12-15 (14 of 15 escape tests), then removed at the operator's request; deferred until a project chooses isolated mode |
| `[x]` | C5 | Disposable workspaces: bundle of the bound base revision streamed into the worker, upstream patches applied, one workspace per session or attempt, deleted afterwards | `sessions.start`, `worker.py`, `task_driver.py` (upstream patches and cleanup tested with DirWorker). Local mode uses worktrees instead (C21); a real worker run is part of isolated mode (C4) |
| `[x]` | C6 | **Provider adapters with a real tool loop**: Claude Code via the stream-json control protocol, Codex via `app-server`; native CLI sandbox on; platform-only CLI settings; normalized event model ([AGENT_RUNTIME.md §4–5](../AGENT_RUNTIME.md#4-provider-adapters)) | `adapters/codex.py` (0.130.0), `adapters/claude.py` (2.1.347), `adapters/wire.py`, [fixtures](../../backend/tests/fixtures/README.md). Real local run: Claude Code passed; Codex starts, but its turn is blocked by the configured model. Codex real turn pending 2026-12-16: approved real parallel run in local mode: a Codex 0.178.0 task and a Claude Code 2.1.347 task each completed a real tool loop (edit approved by the contract, branch proposed, 0 findings) at the same time. Fixed: empty Claude `thinking_delta` chunks killed turns as `protocol`; Codex 0.178.0's moved executable. `turn.failed` records where a message was rejected ([BENCHMARKS.md](../BENCHMARKS.md)) |
| `[~]` | C7 | Permission modes and approvals: operator ceiling, Plan / Ask / Auto-in-sandbox; in task runs the contract answers approval requests and unknown requests are denied ([AGENT_RUNTIME.md §6](../AGENT_RUNTIME.md#6-permission-modes-and-approvals)) | `sessions.py`, `task_driver.py` and adapter approval handlers. Task dispatch uses Ask even under Auto and refuses Plan-only projects. Real runs exercised Auto (Claude `acceptEdits`); live approval requests and Plan/Ask with real CLIs not yet observed 2026-12-15: task sessions now run in the contract's mode (Ask or Auto); the contract still answers every approval request. Remaining: Plan/Ask and live approval requests observed with real CLIs (needs approved real runs) 2026-12-16: Ask mode observed with both real CLIs: each made a live file-change approval request, answered `allow` by the task contract. Plan mode with real turns not yet observed (Codex 0.178.0 starts in Plan, Ask and Auto) |
| `[x]` | C8 | Exit gate: diff and manifest computed by the platform from the worker, every changed path re-checked against write scope and protected classes, secret scan, size and count limits, binary and symlink rules, patch hashed and stored; out-of-scope changes reject the patch | `exitgate.py`, used by `execution.collect` and `sessions.end`; adversarial cases in `test_runtime.py`; review gate of the real local run |
| `[x]` | C9 | Lifecycle: cancellation of sessions, executions and runs (process tree killed in the worker); leases on write scope; budgets (turns, tool calls, wall clock, call budget); restart marks running executions interrupted, releases leases, removes orphaned workspaces; runs wait for resume | `Executor`, `SessionManager.send_task`, `task_driver.py`, worker process status and shutdown. Mock cancellation covered; local job-object kill of the whole process tree and restart orphan cleanup in `test_local.py`. WSL process-tree checks belong to isolated mode (C4) |
| `[x]` | C10 | Run controls on plan cards, outcomes posted to the conversation, Tasks page and Changes page (Apply disabled) | `Chat.tsx`, `App.tsx`, `tasks.py`. 2026-12-15 (mock): Run view on the plan card shows review-gate findings per task branch, Merge into current branch (findings need an explicit confirm; conflicts and refusals shown by code, Git output never echoed), Discard (confirmed), and Build integration branch `vf/run-<id>`; local-mode outcomes in the conversation name the branch instead of a patch; full-access allowance marked on the plan card (C25 UI). Tests: `execution.test.tsx`, `test_parallel.py`. Target branch picker done 2026-12-15: `GET /branches` (project branches, `vf/` excluded) and a selector beside Merge; merging into a branch that is not checked out uses a temporary worktree. Merge buttons are covered by component tests and the C24 Git tests, not yet clicked in the browser against a real branch |
| `[x]` | C11 | Testing: adapter fixtures, worker escape tests, exit-gate adversarial cases, lifecycle, end-to-end with the mock adapter | `test_runtime.py`, `test_adapters.py`, `test_session_dispatch.py`. Synthetic protocol replay and mock plan through exit gate covered. `test_local.py`, `test_telemetry.py`. Worker escape tests written (`test_worker_escape.py`, opt-in), run once with 14 of 15 passing; part of isolated mode (C4) |

Trusted local mode (default; see [AGENT_RUNTIME.md §2](../AGENT_RUNTIME.md#2-architecture-and-execution-modes)):

| Status | ID | Requirement |
|---|---|---|
| `[x]` | C20 | Local launcher: start `claude` and `codex app-server` on Windows with the session's worktree as working directory, under job-object process control; same adapters as isolated mode; `execution.mode` (`local` or `isolated`) per project, default `local` — `local.LocalWorker`/`LocalProcess` (kill-on-close job object, native `.exe` only, model API keys removed from the environment), `SessionManager.worker_for`. Real runs 2026-12-15: Claude Code session completed; Codex app-server started and passed the local start checks (its turn then failed on the configured model, see [BENCHMARKS.md](../BENCHMARKS.md)) |
| `[x]` | C21 | Worktree workspaces: `git worktree add` under `VoidFoundryWorkspaces/worktrees/<project>/<id>` on branch `vf/<id>` from a committed base; downstream tasks branch from their upstream task's branch; cleanup on discard or merge; orphan cleanup on restart; warning when the main checkout has uncommitted changes — `local.py`, `task_driver.py`; `test_local.py` |
| `[x]` | C22 | Your own CLI configuration: local sessions load your Claude Code and Codex settings, sign-ins and MCP servers (Blender, Godot); MCP tool calls appear in the timeline; recorded CLI version per session with a warning for versions not covered by adapter fixtures — adapters drop platform-only flags in local mode, MCP requests reach the approver, `session.cli` event records the version. Real Claude Code runs passed with the operator's configuration (version recorded, claude.ai MCP connector loaded); Codex pending a supported model. Token telemetry per session (`telemetry.py`) 2026-12-16: Codex 0.178.0 ran with the operator's configuration (model `gpt-6.2-sol`, sign-in, MCP servers; an MCP tool call appeared in the timeline); version recorded and flagged as not covered by the 0.130.0 fixtures |
| `[x]` | C23 | Review gate on branches: diff against base through `exitgate.py` checks (scope, protected files, secrets, size, links); findings shown before merge; out-of-scope or protected changes need explicit confirmation — `sessions.end` (outcome `blocked`), `GET …/sessions/{id}/review`; UI display is C10 |
| `[x]` | C24 | Merge and discard: merge a session or task branch into the target branch on your click (`git merge --no-ff`, refuse on conflicts and show them), or assemble an integration branch for a run in dependency order; discard deletes worktree and branch; agents never push — `local.merge`/`integrate`, `branches.py` routes behind the origin/header guard. Buttons are C10 |
| `[x]` | C25 | Local safeguards: push denied in Claude permission rules and approval-gated in Codex; full-access modes only with `allow_full_access: true` in the catalog and marked in the UI; asset backup confirmation before `assets.mode: link` — push denied by the platform for every driver and mode; `allow_full_access` and `assets` in the catalog. UI marking is C10; asset copy/link not implemented (field only) 2026-12-15: assets done for local mode (`LocalWorker.provide_assets`): `copy` puts the folders' git-ignored files into each worktree read-only (still ignored by Git, so never in the branch or review diff; capped by `assets.max_copy_mb` and 20,000 files; links and protected names on the way are skipped); `link` mounts each fully ignored folder as a directory junction to the live folder (needs `backup_confirmed`; tracked or missing folders refused); `none` provides nothing. A `session.warning` reports the mode and counts. Discard and restart cleanup unlink every link or junction in a worktree before deleting it, so live folders are never followed. Folders are plain paths. Asset exit (`vf-out/assets/`, preview, placement) is Milestone E; Git LFS files travel through Git's own filter when installed. Tests: `test_local.py` |

Additional agents and local models (after C0–C11 are verified with Claude Code and Codex; see [AGENT_RUNTIME.md §4 and §12](../AGENT_RUNTIME.md#12-adding-agents-and-local-models)):

| Status | ID | Requirement |
|---|---|---|
| `[x]` mock | C15 | Generic ACP v1 adapter (`adapters/acp.py`) maps sessions, text and image prompts, streamed updates, tools, edits, plans, permissions, usage, and cancellation to existing events. The requested ACP, Claude, and Codex replay suites passed (79 tests). Real agent verification and activation remain with C16. |
| `[~]` mock | C16 | Operator-owned registry, pinned local ACP launch, project role bindings, and documented enablement with an approval-gated smoke command. New agents default to disabled. Installed-agent evidence, a real smoke, and isolated worker launch and egress verification remain open. |
| `[~]` mock | C17 | Operator-registered loopback endpoints, verified registry bindings for Windows ACP launches, and a project policy that rejects cloud provider fallback. A synthetic ACP process exercises the local route against a fake server. Installed-agent/model verification and isolated proxy routing remain open. |

Parallel subagents ([AGENT_RUNTIME.md §15](../AGENT_RUNTIME.md#15-subagents-and-parallel-work)):

| Status | ID | Requirement |
|---|---|---|
| `[x]` | C18 | Parallel dispatch: independent tasks of an approved plan run at the same time in separate sessions, provider chosen per task, leases prevent overlapping writes; one approval action can cover plan, tasks and run. Done 2026-12-15 (mock): up to `execution.concurrency` (max 3) tasks dispatch at once, each in its own worktree and `vf/<session>` branch; provider comes from the task role's preference (`provider_for`), so tasks in one run can use different providers; a ready task whose write scope overlaps a running task's (`scope.scopes_overlap`, conservative glob prefix check) waits with a named reason and does not take a slot, so independent tasks are not starved; `POST /chat/{id}/plan/approve-all` approves plan and every task and can start the run in one action. Per-task provider override in the plan is C13. Tests: `test_parallel.py` |
| `[x]` | C19 | Run view in Main Chat: all parallel sessions of a run with live state, open any session, cancel one or all. Done 2026-12-15 (mock): `GET /runs/{id}` (per task: execution, live session state, provider, turns, tool calls, waiting approvals, branch, tokens) and `GET /sessions/{id}/events?after=N` (incremental timeline); Run view in the plan card polls while the run is active, opens any session's timeline, cancels one task or all. Checked in the browser on a synthetic project. Tests: `test_parallel.py`, `execution.test.tsx`, `chat.test.tsx` |

Team-aware (needs B.5):

| Status | ID | Requirement |
|---|---|---|
| `[~]` | C12 | Contracts reference the approved project team version and profile revision hash, not only the catalog. `TaskContract.team_version` (newest operator-approved `project_team_versions`, `None` if none) and `profile_hash` (sha256 of the whole profile snapshot; `profile_version` stays the instructions hash); old contracts load with `None`; end-to-end dispatch with an approved team version not yet exercised (T-BE-32, 2026-12-18) |
| `[~]` | C13 | Task-level agent selection per [PLATFORM_WORKFLOWS.md §8](../PLATFORM_WORKFLOWS.md#8-task-level-agent-selection): deterministic selector, orchestrator only for ambiguity, one specialist by default | 2026-12-16 (mock, partial): the operator chooses agent and model per task at plan approval (T-RT-1): `select_assignment` in `execution.py` is the one selection function for the plan view and execution, the choice is stored in the approval binding, and `task_driver.perform()` re-derives it from the stored approval and rejects a mismatch before any adapter launches. Still open: the deterministic selector and orchestrator-only-for-ambiguity. E2E-1 showed the approval UI with the effective agent and model (`codex / gpt-6.2-sol`, source preference); the override path was not exercised. |
| `[~]` | C14 | Contracts carry requirement and roadmap item IDs for traceability. `PlanTask.requirement_ids` / `roadmap_ids` (capped 24), checked against the project's current requirement and roadmap versions when a plan version is saved; empty fields are omitted from task content so existing fingerprints are unchanged; templates cannot set them (refused at load as authority fields) and a rejected plan from a workflow returns 422; end-to-end dispatch carrying the IDs not yet exercised (T-BE-32, 2026-12-18) |

## Technical requirements
- Session manager shared with C.5; the task runner is a driver that starts sessions from contracts, in parallel up to `execution.concurrency`, and answers approval requests from the contract.
- Launchers: local (Windows process with job object, working directory = worktree) and isolated (`wsl.exe -d vf-worker` with fixed arguments). No shell interpolation and no provider-generated flags in either.
- All platform Git through `gitsafe.git` with hooks disabled. Worktrees are created and removed only by the platform.
- Codex schema generated for the installed version and checked into test fixtures; Claude fixtures from the SDK message types.
- Graph order via `graphlib.TopologicalSorter`; concurrency from `execution.concurrency` (default 3, raise per project as rate limits allow).

## Security requirements
- Trusted local mode is for the operator's own projects. Its protection is Git: every agent on its own branch and worktree, no pushes, human merge. It does not protect files outside the repository or git-ignored assets in link mode; the Projects page states this.
- Execution needs `permissions.agent_execution` (requires `planning`) plus explicit `execution.roles`. The orchestrator never executes.
- Agents never push, force-push or merge. Merging is a human action, performed by Void Foundry only on an explicit click.
- Full-access modes only with `allow_full_access: true` in the project catalog (local mode only); isolated mode never offers them.
- Model output never grants permissions, selects executables, widens scope, changes the permission mode, approves or schedules work.
- Isolated mode keeps every requirement from [AGENT_RUNTIME.md §3](../AGENT_RUNTIME.md#3-worker-isolation): no Windows drives or interop, allowlisted egress, platform-only CLI configuration, tested escape properties.
- Pawns of Divinity and ChampionsInsight stay execution-disabled until the operator enables them through G's short local-mode checklist.

## Backend deliverables
`worker.py` (setup check, launch, transfer, cleanup), `sessions.py` (session manager, policy ceiling, event persistence), `adapters/` (claude, codex, mock), generalized `execution.py` exit gate, `tasks.py`; existing `scope.py`, `gitsafe.py`, `secretscan.py`; migration adding `agent_sessions`, `session_events`, `session_approvals` alongside `d410_execution`. Worker setup script under `scripts/` with a verification command.

## Frontend deliverables
Run and cancel controls and live state on plan cards; "open session" from a task to the C.5 session view (read-only while a task runs); Tasks page; Changes page with diff viewer and disabled Apply.

## Database requirements
`d410_execution` plus session tables. Verify upgrade, downgrade and re-upgrade with `alembic check` on a disposable database.

## Agent responsibilities
One implementing agent per task, from `execution.roles`, with the provider's own tools (and, in local mode, the operator's MCP servers). Many tasks run in parallel. No reviewer in C (D adds cross-provider review). The orchestrator plans only and stays tool-less.

## Provider requirements
Your installed Claude Code (stream-json control protocol) and Codex (`app-server`) in local mode; pinned copies in the worker in isolated mode. Further agents through ACP (C15) from the agent registry (C16); local model servers (C17). Mock adapter for all tests. Real calls only with operator approval and `VF_MODEL_CALL_BUDGET`. Usage recorded per turn.

## Token efficiency considerations
- Specialists receive the contract, compact upstream patch summaries and the workspace; never the conversation. They read files on demand instead of receiving them in the prompt.
- No orchestrator call at dispatch; scheduling is deterministic.
- Turn, tool-call and time caps per task; usage per turn recorded so F can compare cost per verified task with the old tool-less mode.

## Automated testing requirements
- Contracts and bindings: approval invalidated by each bound field.
- Local mode: worktree creation, branch naming, base-commit warning, push denial, parallel sessions in separate worktrees, merge with and without conflicts, integration branch order, discard cleanup, orphan cleanup after restart.
- Isolated mode: no `/mnt/*` drives, interop blocked, egress denied except the proxy, cross-project workspace and session-store access denied, process tree killed on cancel, orphan cleanup after crash.
- Adapters: every event type from fixtures, approval round-trip, interrupt, malformed and truncated streams, unknown events, missing terminal event.
- Exit gate adversarial cases: traversal, absolute paths, protected names, device names, NUL, oversize, too many files, secrets, hardlinks, symlinks, writes outside scope, changes to `.git`, CLI settings or hooks.
- Scheduler: dependency order, blocked downstream on failure, lease conflicts.
- End-to-end with the mock adapter on a synthetic repository; project tree byte-identical afterwards.

## Acceptance scenarios
On a synthetic project with `agent_execution` enabled in a disposable catalog, local mode: approve a 3-task plan with one action and run it; two independent tasks run in parallel on separate branches; open a session and watch tool calls live; one agent runs the tests and fixes its own failure; a task that touches a protected file shows a review-gate block; cancel one task and resume; restart mid-run and resume; merge one branch, merge the run's integration branch, discard another; the main branch changed only through those merges. Then one approved real run per provider. Isolated mode: the same plan through `vf-worker` after its escape tests pass.

## Definition of done
C0–C11 and C20–C25 `[x]` with tests, C18–C19 for parallel runs (C12–C14 after B.5; C4 and isolated-mode tests only when a project uses isolated mode); full [TESTING.md](../TESTING.md) suite green; IMPLEMENTATION.md updated with mock and approved real evidence for both providers in local mode.

## Dependencies on other milestones
B for C0–C11. B.5 for C12–C14. C.5 and D build on it.

## Current implementation status
About 1,200 lines of backend code in the working tree implement contracts, bindings, scheduling, leases, host-side workspaces, the `vf-edits` gateway (legacy restricted mode), change collection and recovery. After C0 they are covered by 36 legacy end-to-end cases (`test_execution.py`) and 116 core cases (`test_execution_core.py`); the reconciliation's "no tests" observation predated the test file (see IMPLEMENTATION.md, C0). Not committed. Two `create_workspace` bugs were fixed in C0.

Runtime core (2026-12-15, uncommitted, 41 tests in `test_runtime.py`):

* `exitgate.py`: one review for every change set. Adds the C0 open findings: symbolic links, gitlinks (nested repositories) and new executable or special modes are refused; binary and NUL content, per-file size, file count, credentials in added lines and diff sections not matching a listed file are refused.
* `worker.py`: `wsl.exe --exec` with fixed argv and no shell; root may run only `/opt/vf/bin/vf-*`, project users only `claude`, `codex` or `vf-run`. One Linux user per project, `vf_<sha256(project_id)[:12]>`. Workspaces enter as a Git bundle of the bound base. The diff is computed against a root-owned gate Git directory per session, so the agent's own `.git` cannot change what the gate sees. Status fails closed unless every isolation check passes.
* `scripts/worker/`: `setup.ps1`, `setup.sh`, `wsl.conf` (no automount, no interop), `nftables.conf` (default-deny), sysctls and the `vf-*` helpers. Syntax-checked only; never run.
* `sessions.py`, `events.py`, `adapters/`: mode ceiling (bypass modes do not exist), task contract answers approvals and denies anything uncovered, operator approvals for human sessions, turn, tool-call, wall-clock, denial and call-budget limits, bounded and redacted events, discard or propose through the exit gate, restart recovery. Migration `e510` adds `agent_sessions`, `session_events`, `session_approvals`.

Host-side `collect()` (legacy restricted mode) still honours repository-local Git configuration; worker sessions do not, because of the gate directory.

## Remaining work
Next: a real Plan-mode turn (closes C7), the open Claude start hang (one occurrence, not reproduced), and the full acceptance scenario. Isolated mode (proxy, driver-store mount decision, remaining escape test) only when a project needs it. C12–C14 after B.5.

## Known blockers
Codex real runs work since 2026-12-16 (Codex 0.178.0, model `gpt-6.2-sol`; 0.130.0 could not read the current model list). One Claude start hung once before answering `initialize` (not reproduced). The Claude executable is resolved from `tools/node_modules` (present in the main checkout only) or `VF_CLAUDE_EXE`. Isolated mode: the `vf-worker` distribution was removed on 2026-12-15 at the operator's request (isolated mode is not being pursued now); `scripts/worker/` and `test_worker_escape.py` remain for later. `var/foundry.db` needs a backed-up upgrade to head before the app runs on it.

