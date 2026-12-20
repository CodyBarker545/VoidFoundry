> Historical record from revision `6e7e7ad`. See the [current index](../MILESTONE.md). Commands and status labels below are dated.

# Void Foundry master roadmap

Authoritative list of platform milestones. Each milestone has a detailed specification in [docs/milestones/](../milestones/). Verification evidence and dated progress live in [IMPLEMENTATION.md](../IMPLEMENTATION.md). Target architecture and diagrams live in [PLATFORM_WORKFLOWS.md](../PLATFORM_WORKFLOWS.md); the agent runtime and workbench design lives in [AGENT_RUNTIME.md](../AGENT_RUNTIME.md). ROADMAP.md (the original Phase 2 proposal) was removed on 2026-12-19; its history is recorded in [DECISIONS.md](../DECISIONS.md).

Last reconciled: 2026-12-19 (documentation only; no functionality changed; T-DOC-2): rows that were marked open or stale although their code is on main were corrected with file and line evidence: C.5 and F are now `[~]`, the C.5 composer keys (Enter sends), `message.sent` recording and the context meter are recorded, D's validation catalog note, B's usage aggregation, E's .glb preview slice and A's README note are updated. Previously reconciled: 2026-12-16 (documentation only; no functionality changed): C13 is now `[~]` (operator picks agent and model per task at approval, T-RT-1), D rows are labelled mock or real (real only for platform validation in E2E-1), and G records T-G-1 and that the first supervised task ran only up to validation in E2E-1. Previously reconciled: 2026-12-15 (documentation only; no functionality changed). Revised the same day: agents get a real tool loop inside an isolated worker, a new workbench milestone (C.5) adds a general Codex/Claude Code-style UI, and the order of work changed to build a thin end-to-end slice (C → C.5 → D) before project intelligence (B.5). Design: [AGENT_RUNTIME.md](../AGENT_RUNTIME.md). Revised again later that day: **trusted local mode** is the default (agents run on Windows in Git worktrees, one branch per agent, with the operator's own Claude Code, Codex and MCP setup); the WSL2 worker is an optional isolated mode; the goal is a web app that runs parallel subagents across Claude and OpenAI and gets the operator's own projects moving quickly.

## Vision

**Revised 2026-12-19 (the human's decision): see [DIRECTION.md](../DIRECTION.md).** Void Foundry is now a viewer and control surface around real Claude Code and Codex sessions: one screen with the project's sessions, the session chat mirrored exactly, and a per-session whiteboard of everything the session produced or changed. The orchestrator, specialist team and roadmap features described below are being archived (not deleted). The original vision is kept for history:

Void Foundry is a local-first AI development studio for Nullspace Studios, for games and general software. The user is the studio director: they provide vision, design documents, requirements, priorities and approvals. Void Foundry analyzes a project, assembles a project-specific specialist team, generates a project roadmap, decomposes it into tasks, runs authorized tasks through the right specialists, validates and reviews the result, and presents changes for approval. It supports existing repositories and new projects that start from a design document or a written concept. It is not built around any single project or around games.

## Two kinds of roadmap

| | Platform milestones (this file) | Managed project roadmaps |
|---|---|---|
| Describes | Building Void Foundry itself | Building one managed project |
| Defined by | This file and `docs/milestones/` | Generated per project from its requirements ([PLATFORM_WORKFLOWS.md §7](../PLATFORM_WORKFLOWS.md#7-managed-project-roadmaps)) |
| Example items | A–G below | Game: core mechanics, combat, multiplayer. Web app: ingestion, API, dashboards |
| Storage | Git (Markdown) | SQLite, versioned, fingerprinted, revisable in Main Chat |
| Changes | Edited by the operator | Requirement changes trigger selective impact analysis and a human-approved new version |

## Status legend

`[x]` completed and verified · `[ ]` pending · `[~]` partially implemented · `[!]` blocked · `[D]` deferred.
Verification is labelled **mock** (scripted or mock provider) or **real** (operator-approved provider calls). Nothing is `[x]` without code plus a recorded check.

## Milestones

| | Milestone | Status | Spec | Summary |
|---|---|---|---|---|
| A | Foundation and architecture | `[x]` with open items | [MILESTONE_A](../milestones/MILESTONE_A.md) | Independent repo, multi-project catalog, providers, SQLite + Alembic, security boundary, typed contracts, tests, docs. Codex real chat unverified. |
| B | Conversational AI and project context | `[~]` functionally complete; mock re-verification green (C0) | [MILESTONE_B](../milestones/MILESTONE_B.md) | Main Chat, streaming, routing, knowledge, context, plans, revisions, fingerprint approvals. Verified mock + real (Claude). Acceptance test fixed for the C plan-task fields and green again. |
| C | Agent runtime and parallel task execution | `[~]` all mock-testable rows done (runtime core, local mode C20–C25, parallel runs C18–C19, run controls and branch actions C10, assets C25); first real parallel run with Claude Code and Codex passed on 2026-12-16; E2E-1 (disposable repo) ran a real Codex session in local mode with scope enforced and a real exit-gate diff; C13 `[~]` (operator selection at approval, deterministic selector open); next C7 Plan mode with a real turn; optional `vf-worker` removed (isolated mode deferred) | [MILESTONE_C](../milestones/MILESTONE_C.md) | Claude Code and Codex with their real tool loop in local mode (own worktree and branch per agent, your MCP setup), review gate, merge, parallel subagent runs, run view; optional isolated mode in WSL2. |
| C.5 | Agent workbench | `[~]` first interactive slice built, mock only; image input, mode switch, checkpoints and rewind, `/compact`, terminal panel and web toggle open | [MILESTONE_C5](../milestones/MILESTONE_C5.md) | General UI with Claude Code/Codex features: image paste, live tool timeline and diffs, interrupt and steer, plan mode, approvals, sessions, checkpoints, slash commands. |
| D | Validation, review and correction | `[~]` real only for platform validation and its result (E2E-1); review, correction, change approval, merge and rollback mock only | [MILESTONE_D](../milestones/MILESTONE_D.md) | Independent validation, cross-provider review, failures fed back into the agent session (2 rounds by default), approval before merge, conflict-safe merge and revert. |
| B.5 | Project intelligence and teams | `[x]` core (mock, implemented ahead of D by request) | [MILESTONE_B5](../milestones/MILESTONE_B5.md) | Onboarding, requirements, stack detection, operator-chosen team with suggestions, project roadmaps, traceability. AI-proposed profiles and automatic team changes deferred until F measures them. |
| E | Asset studio and tool integration | `[ ]` pending; only the .glb preview on the Changes card (partial) and the .glb review flag (T-BE-36) exist | [MILESTONE_E](../milestones/MILESTONE_E.md) | Asset preview and approval (Blender, Meshy outputs), asset modes, Meshy cost tracking; tool control for isolated mode; previews for non-game projects too. |
| F | Operational completion and optimization | `[~]` read-only and first slices of configuration, resources, usage analytics, audit, recovery, workflows and templates (mock or synthetic); evaluation, benchmarks and the rest open | [MILESTONE_F](../milestones/MILESTONE_F.md) | Remaining pages, settings, usage analytics, evaluation and benchmarks, audit, recovery, templates, packaging. |
| G | Project activation | `[~]` backend and UI built, mock checks only; T-G-1 (line-ending-only diffs) and T-BE-1 (next level only) done; first supervised task exercised only up to validation (E2E-1) | [MILESTONE_G](../milestones/MILESTONE_G.md) | Short per-project checklist (committed, pushed, AGENTS.md, asset backup) to turn agents on for real projects in local mode; then validated, assets and isolated levels. |

## Dependency order

```mermaid
flowchart LR
  A --> B --> C0[C0 + runtime core + adapters: done]
  C0 --> CL[C local mode: C20-C25]
  CL --> G1[G level 1: your projects in local mode]
  CL --> CP[C parallel runs: C18-C19]
  CL --> C5[C.5 workbench]
  CP --> D[D: validation, cross-provider review]
  C5 --> D
  D --> E[E: assets and tools]
  E --> F
  D --> F
  B5[B.5 core: done] --> C2[C12-C14 team-aware]
  C0 -.optional.-> ISO[C4 isolated mode]
```

Build order: **C local mode (C20–C25) → G level 1 on a real project → parallel runs (C18–C19) and a basic workbench (C.5) → D → E**. Local mode lets agents work on the operator's projects as soon as it exists, with Git as the safety net. Isolated mode (C4) is optional and continues only if a project needs it.

## Cross-cutting rules

- **Security.** [SECURITY.md](../SECURITY.md) and [AGENT_STANDARDS.md](../AGENT_STANDARDS.md) bind every milestone. Model output never grants permissions, selects executables, widens scope, approves or schedules work. Agents never push or merge; merging into a real branch is a human click, available once G's checklist enables a project.
- **Real projects.** Pawns of Divinity and ChampionsInsight stay execution-disabled until the operator completes G's short checklist for each. Agents then work only on their own branches; the main branch changes only through the operator's merges.
- **Agent runtime.** Agents use their provider's real tool loop. Default trusted local mode: own Git worktree and branch per agent on Windows, the operator's own CLI and MCP setup, review gate, human merge. Optional isolated mode: the WSL2 worker with exit gate ([AGENT_RUNTIME.md](../AGENT_RUNTIME.md)). The planning orchestrator stays tool-less. Full-access modes only where a project's catalog allows them.
- **Agents.** Three levels: global registry, project team, task-level selection ([PLATFORM_WORKFLOWS.md §2](../PLATFORM_WORKFLOWS.md#2-three-level-agent-model)). The 13 profiles are the initial registry, not a ceiling. Each task gets one implementing agent; many tasks run in parallel as subagents with cross-provider review ([AGENT_RUNTIME.md §15](../AGENT_RUNTIME.md#15-subagents-and-parallel-work)). Extra patterns (best of two, AI-proposed profiles, automatic teams) stay opt-in until F shows they pay off. Profiles never carry permissions.
- **Token efficiency.** Deterministic code first; one agent when one suffices; references instead of documents; incremental analysis; budgets; measurement ([PLATFORM_WORKFLOWS.md §12](../PLATFORM_WORKFLOWS.md#12-token-efficiency-rules)). Each spec has its own section.
- **Complexity.** A new component, agent or model call needs a stated reason. From F onward, measured benefit is required before complexity becomes a default.
- **Process.** Typed contracts, small modules, Alembic revisions, synthetic fixtures, no model calls or commits without explicit authorization ([AGENTS.md](../../AGENTS.md), [TESTING.md](../TESTING.md)).

## Current verification snapshot (2026-12-15, after the C runtime core)

| Check | Result |
|---|---|
| `pytest backend/tests -q` | 273 passed, 0 failed (19:59 run, 198 s). Another session was adding tests (`test_adapters.py`, `test_session_dispatch.py`) and editing `sessions.py`, `execution.py`, `task_driver.py` during the run, so this figure belongs to that moment's tree |
| `npm test --prefix frontend` | 11 passed |
| Runtime core (`test_runtime.py`) | 41 cases: exit gate, worker launcher, sessions with the mock adapter and the test-only `DirWorker`. No WSL distribution involved |
| Tests covering `execution.py`, `scope.py`, `gitsafe.py`, `secretscan.py` | 36 legacy end-to-end cases (`test_execution.py`) + 116 core cases (`test_execution_core.py`); `tasks.py` routes are exercised through both |
| Alembic | upgrade to f520, `check`, downgrade (d410 and base), re-upgrade, `check` passed on a disposable database. `var/foundry.db` is still at c320 |
| Production build, `verify.py` | Passed (`verify.py` against a disposable database at head) |
| Earlier reconciliation figures (55 + 1 failed, 6, "no execution tests") | Taken before the concurrent C session wrote its tests; see IMPLEMENTATION.md, C0 |
| Real provider calls | Claude Code: smoke plus 5 approved chat calls. Codex: smoke timed out or failed with protocol error; no real chat call |

## Recommended next step

Done: C0, the runtime core, both adapters with session dispatch (mock), B.5 core. Optional `vf-worker` installed (14/15 escape tests), parked.

1. **C local mode (C20–C25)**: local launcher, worktree per session on branch `vf/<id>`, your own CLI and MCP configuration, review gate on branches, merge and discard, push denial. Then one approved real run per provider on a synthetic project.
2. **G level 1** on one real project: commit or stash the working tree, push, back up git-ignored assets, write `AGENTS.md`, enable agents. Start using it for real work.
3. **C18–C19 parallel runs and run view**, and a **basic C.5 workbench** (session view with timeline, approvals, image paste, diff and merge). Both can be built in parallel by two agents.
4. **D**: independent validation and cross-provider review before merge.
5. **E**: asset preview and approval for Blender and Meshy outputs. Then F.

## Outstanding architectural decisions

| # | Decision | Recommended default |
|---|---|---|
| OD1 | Execution attempts vs corrections: C allows up to 3 human-resumed attempts per task; D's correction rounds (validation evidence sent back into the session) default to 2, configurable per project. Confirm attempts are not corrections. | Keep both; document attempts as human-initiated |
| OD2 | Where profile revisions live once proposals exist: file (`profiles.json`) or database | Database table with the file as a read-only seed |
| OD3 | Capability tag vocabulary for matching profiles | Small fixed list owned by the operator, extended by approval |
| OD4 | Creating a new project root from the UI vs operator-only | Operator confirmation in UI, root under a configured projects parent only |
| OD5 | Conversation summarization vs current trimming | Defer until F measures context loss |
| OD6 | Token budgets per call, per task, per project | Add after per-call usage is recorded everywhere (B.5) |
| OD7 | Reviewer independence: different provider required or preferred | Preferred; required only for protected path classes |
| OD8 | Provider bindings per profile class (inherited from agent-design D2) | Project preference, operator default; per-session choice in the workbench |
| OD9 | Worker technology for the optional isolated mode | WSL2 distribution `vf-worker` (installed; parked until a project needs isolation) |
| OD17 | Default execution mode | **Decided 2026-12-15:** trusted local mode for the operator's own projects; isolated mode optional |
| OD18 | Driver-store mount in `vf-worker` (`/usr/lib/wsl/drivers`) | Deferred with isolated mode |
| OD10 | One worker distribution for all projects vs one per project | One distribution, per-project users and homes; per-project distributions if F or G finds cross-project risk |
| OD11 | Windows-only toolchains | Prefer Linux builds in the worker; add a Windows worker (Codex elevated sandbox or restricted local account) in E only when a project needs it |
| OD12 | Default web access in sessions | Off; per-session toggle through the proxy |
| OD13 | Which additional agents to support first through ACP (C15) | One local-model-capable agent (for example OpenCode or Goose) to prove C17; others only when a task type needs them |
| OD15 | Blender MCP in the worker vs Windows worker | Try the chosen Blender MCP against a background Blender in the worker first; fall back to fixed scripts, then the Windows worker |
| OD16 | Meshy budget and approval | Per-use approval with expected cost, per-project monthly cap set by the operator |
| OD14 | Where local model servers run | Windows host with GPU, loopback only, reached through the egress proxy; inside WSL2 only if the host option fails |
| Others | Agent-design decisions D3–D14 remain open | See `agent-design/INTEGRATION_HANDOFF.md` §10 |

## How to start a milestone

A short prompt is enough: "Implement Milestone X per docs/milestones/MILESTONE_X.md." The session should read, in order: [AGENTS.md](../../AGENTS.md), this file, the milestone spec, the documents listed under its *Prerequisites*, and the relevant [PLATFORM_WORKFLOWS.md](../PLATFORM_WORKFLOWS.md) section. The `docs/agent-design/` package is design input and is read only for the sections a spec cites. Where it conflicts with this roadmap or the security documents, they win.
