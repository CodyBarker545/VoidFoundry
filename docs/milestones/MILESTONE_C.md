# Milestone C — Sandboxed agent runtime and task execution

Status: `[~]` C0 and runtime core implemented. Both adapters and session dispatch implemented 2026-12-15 on `c-adapters` with synthetic replay and mock verification. Real runs remain disabled pending worker isolation and proxy verification. Uncommitted. [Master roadmap](../MILESTONE.md). Design: [AGENT_RUNTIME.md](../AGENT_RUNTIME.md). Architecture: [PLATFORM_WORKFLOWS.md §8–9](../PLATFORM_WORKFLOWS.md).

> History: the first version ran the CLI with no tools in an empty scratch repository, sent bounded file content in the prompt and accepted a `vf-edits` JSON block through an edit gateway. On 2026-12-15 the operator adopted a real agent loop instead (see [DECISIONS.md](../DECISIONS.md)): agents need to read, edit, run tests and iterate to produce good work. The safety boundary moves from "no tools" to an isolated worker plus a platform-owned exit gate. Worker isolation, previously a G prerequisite, is now part of C. Contracts, approvals, scheduling, leases, workspaces, change collection and recovery carry over unchanged.

## Purpose
Run a coding agent (Claude Code or Codex) with its full tool loop inside a disposable, isolated worker, for both interactive workbench sessions (C.5) and approved plan tasks, and return a hashed patch with a manifest. Nothing is written to the real project tree. Applying patches is Milestone D.

## Expected user experience
On an approved plan card the user presses Run for one task or the whole plan. Each task runs as an agent session in its own workspace: the user can open it and watch the agent read files, run commands and tests, and edit, live. Tasks start in dependency order, can be cancelled and post their outcome into the conversation. The Tasks page lists contracts, executions and events. The Changes page shows each patch, its manifest and diff, with Apply disabled until D. After a restart, interrupted runs wait for the user to resume.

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
| `[~]` | C1 | Milestone B security fixes: secret scan on outgoing prompts and user messages; scratch repos without Git templates or hooks; approvals record `decided_by` and binding | `chat.py`, `gitsafe.py` |
| `[~]` | C2 | Typed task contracts: immutable snapshot of the approved task plus control-plane fields (write scope, read set, budgets, base revision, policy hash, profile version, permission mode, allowed network groups) | `execution.py` `TaskContract`, `build_contract` |
| `[~]` | C3 | Dependency scheduling and version-bound approvals; any bound change invalidates | `execution.py` `current_bindings`, `valid_approvals`, `Executor.advance` |
| `[~]` | C4 | **Worker isolation**: dedicated WSL2 distribution `vf-worker` with Windows drives and interop disabled, one unprivileged user per project (`vf_<hash>`), default-deny egress through the platform allowlist proxy, resource limits, per-project homes and session stores ([AGENT_RUNTIME.md §3](../AGENT_RUNTIME.md#3-worker-isolation)) | `worker.py`, `scripts/worker/` (written, not yet run: no distribution) |
| `[~]` | C5 | Disposable workspaces: bundle of the bound base revision streamed into the worker, upstream patches applied, one workspace per session or attempt, deleted afterwards | `sessions.start`, `worker.py`, `task_driver.py` (upstream patches and cleanup tested with DirWorker) |
| `[~]` | C6 | **Provider adapters with a real tool loop**: Claude Code via the stream-json control protocol, Codex via `app-server`; native CLI sandbox on; platform-only CLI settings; normalized event model ([AGENT_RUNTIME.md §4–5](../AGENT_RUNTIME.md#4-provider-adapters)) | `adapters/codex.py` (0.130.0), `adapters/claude.py` (2.1.347), `adapters/wire.py`, [fixtures](../../backend/tests/fixtures/README.md). Worker verification and real smoke pending |
| `[~]` | C7 | Permission modes and approvals: operator ceiling, Plan / Ask / Auto-in-sandbox; in task runs the contract answers approval requests and unknown requests are denied ([AGENT_RUNTIME.md §6](../AGENT_RUNTIME.md#6-permission-modes-and-approvals)) | `sessions.py`, `task_driver.py` and adapter approval handlers. Task dispatch uses Ask even under Auto and refuses Plan-only projects. Live permission behavior unverified |
| `[~]` | C8 | Exit gate: diff and manifest computed by the platform from the worker, every changed path re-checked against write scope and protected classes, secret scan, size and count limits, binary and symlink rules, patch hashed and stored; out-of-scope changes reject the patch | `exitgate.py`, used by `execution.collect` and `sessions.end` |
| `[~]` | C9 | Lifecycle: cancellation of sessions, executions and runs (process tree killed in the worker); leases on write scope; budgets (turns, tool calls, wall clock, call budget); restart marks running executions interrupted, releases leases, removes orphaned workspaces; runs wait for resume | `Executor`, `SessionManager.send_task`, `task_driver.py`, worker process status and shutdown. Mock cancellation covered, WSL process-tree checks pending |
| `[ ]` | C10 | Run controls on plan cards, outcomes posted to the conversation, Tasks page and Changes page (Apply disabled) | `Chat.tsx`, `App.tsx`, `tasks.py` |
| `[~]` | C11 | Testing: adapter fixtures, worker escape tests, exit-gate adversarial cases, lifecycle, end-to-end with the mock adapter | `test_runtime.py`, `test_adapters.py`, `test_session_dispatch.py`. Synthetic protocol replay and mock plan through exit gate covered. Worker escape tests pending |

Additional agents and local models (after C0–C11 are verified with Claude Code and Codex; see [AGENT_RUNTIME.md §4 and §12](../AGENT_RUNTIME.md#12-adding-agents-and-local-models)):

| Status | ID | Requirement |
|---|---|---|
| `[ ]` | C15 | Generic ACP adapter (`adapters/acp.py`): sessions, prompts with images, streamed updates, tool calls, edits, plans, permission requests, cancellation mapped to normalized events; fixture tests |
| `[ ]` | C16 | Operator-owned worker agent registry (`backend/worker_agents.json`): adapter, pinned command, models, verified features, egress, enabled flag; new entries disabled; add/enable procedure with escape tests and one approved smoke |
| `[ ]` | C17 | Local model servers: operator-registered loopback endpoints reached only through the egress proxy; project restriction to local-only agents; one local agent demonstrated end to end on a synthetic project |

Team-aware (needs B.5):

| Status | ID | Requirement |
|---|---|---|
| `[ ]` | C12 | Contracts reference the approved project team version and profile revision hash, not only the catalog |
| `[ ]` | C13 | Task-level agent selection per [PLATFORM_WORKFLOWS.md §8](../PLATFORM_WORKFLOWS.md#8-task-level-agent-selection): deterministic selector, orchestrator only for ambiguity, one specialist by default |
| `[ ]` | C14 | Contracts carry requirement and roadmap item IDs for traceability |

## Technical requirements
- Session manager shared with C.5; the task runner is a driver that starts a session from a contract and answers its approval requests from the contract.
- Worker launch only through `wsl.exe -d vf-worker -u vfagent` with fixed arguments; no shell interpolation, no provider-generated flags.
- All platform Git through `gitsafe.git` (host) or a fixed worker command (worker) with hooks disabled.
- CLI versions pinned in the worker; Codex schema generated for the pinned version and checked into test fixtures.
- Graph order via `graphlib.TopologicalSorter`; concurrency from `execution.concurrency` (1–3).

## Security requirements
- `apply_changes` stays `Literal[False]`. No code path writes the real project tree.
- Execution needs `permissions.agent_execution` (requires `planning`) plus explicit `execution.roles` and `role_write` classes. The orchestrator never executes.
- The worker can reach no Windows drive, Windows executable, other project's workspace or session store, and no host except through the allowlist proxy. These properties are tested, not assumed.
- Never `bypassPermissions`, `danger-full-access` or equivalent. Native CLI sandbox must be active (`failIfUnavailable` or equivalent); if it is not, the session does not start.
- Project CLI settings, hooks and MCP declarations are data, never loaded as configuration.
- Model output never grants permissions, selects executables, widens scope, changes the permission mode, approves or schedules work.
- Pawns of Divinity and ChampionsInsight keep every permission off.
- Residual risk accepted for C: CLI credentials live in the worker (see [SECURITY.md](../SECURITY.md)).

## Backend deliverables
`worker.py` (setup check, launch, transfer, cleanup), `sessions.py` (session manager, policy ceiling, event persistence), `adapters/` (claude, codex, mock), generalized `execution.py` exit gate, `tasks.py`; existing `scope.py`, `gitsafe.py`, `secretscan.py`; migration adding `agent_sessions`, `session_events`, `session_approvals` alongside `d410_execution`. Worker setup script under `scripts/` with a verification command.

## Frontend deliverables
Run and cancel controls and live state on plan cards; "open session" from a task to the C.5 session view (read-only while a task runs); Tasks page; Changes page with diff viewer and disabled Apply.

## Database requirements
`d410_execution` plus session tables. Verify upgrade, downgrade and re-upgrade with `alembic check` on a disposable database.

## Agent responsibilities
One implementation specialist per task, from `execution.roles`, with the provider's own tools inside the worker. No reviewer in C (D). The orchestrator plans only and stays tool-less.

## Provider requirements
Claude Code stream-json control protocol and Codex `app-server`, versions pinned. Further agents through ACP (C15) from the worker agent registry (C16); local model servers through the proxy (C17). Mock adapter for all tests. Real calls only with `VF_MODEL_CALL_BUDGET` and operator approval. Usage recorded per turn.

## Token efficiency considerations
- Specialists receive the contract, compact upstream patch summaries and the workspace; never the conversation. They read files on demand instead of receiving them in the prompt.
- No orchestrator call at dispatch; scheduling is deterministic.
- Turn, tool-call and time caps per task; usage per turn recorded so F can compare cost per verified task with the old tool-less mode.

## Automated testing requirements
- Contracts and bindings: approval invalidated by each bound field.
- Worker: no `/mnt/*` drives, interop blocked, egress denied except the proxy, cross-project workspace and session-store access denied, process tree killed on cancel, orphan cleanup after crash.
- Adapters: every event type from fixtures, approval round-trip, interrupt, malformed and truncated streams, unknown events, missing terminal event.
- Exit gate adversarial cases: traversal, absolute paths, protected names, device names, NUL, oversize, too many files, secrets, hardlinks, symlinks, writes outside scope, changes to `.git`, CLI settings or hooks.
- Scheduler: dependency order, blocked downstream on failure, lease conflicts.
- End-to-end with the mock adapter on a synthetic repository; project tree byte-identical afterwards.

## Acceptance scenarios
On a synthetic project with `agent_execution` enabled in a disposable catalog: approve a 3-task plan and run it; open a task session and watch tool calls live; one task's agent runs the project's tests inside the worker and fixes its own failure; a task that writes outside its scope gets its patch rejected; cancel one run and resume; restart mid-run and resume; inspect patches on the Changes page; confirm the source tree is unchanged; run the worker escape tests.

## Definition of done
C0–C11 `[x]` with tests (C12–C14 after B.5); full [TESTING.md](../TESTING.md) suite green; worker escape tests green; IMPLEMENTATION.md updated with mock and (if approved) real evidence for both providers.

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
Install `vf-worker` only with operator approval. Implement the proxy, verify sandbox and platform-only configuration, pin both worker CLIs, extend `vf-check` with evidence and run escape tests before any separately approved provider smoke. C10 UI and C12–C14 remain outside this adapter pass.

## Known blockers
The `vf-worker` distribution does not exist (WSL 2.6.3 installed, no distributions); creating it needs operator approval. Until the egress proxy exists, only the mock adapter may run in the worker. `var/foundry.db` is still at c320 and needs a backed-up upgrade to head (f520) before the app runs on it. WSL2 must be available on the operator machine (OD9). C12–C14 wait on B.5.
