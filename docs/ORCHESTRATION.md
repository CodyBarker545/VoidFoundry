# Conversational orchestration (Main Chat)

> Historical record. See [the documentation index](README.md) for current guidance.

Main Chat sends project questions and development requests to the selected project's orchestrator and streams the answer back. Plans are structured, validated and versioned. Chat itself dispatches nothing. Milestone C trusted local mode is built and mock-verified (see [milestones/MILESTONE_C.md](milestones/MILESTONE_C.md)): the operator can enable execution of approved tasks for a project, each in its own Git worktree and branch. Applying changes to a project is disabled.

This document covers the **planning orchestrator**, which stays tool-less on purpose: it is the cheap, safe path for questions and plans. Hands-on work happens in **agent sessions** (Milestones C and C.5), which run Claude Code or Codex with their real tool loop, each on its own Git branch and worktree (or in the optional isolated worker), and appear in Main Chat next to planning conversations. See [AGENT_RUNTIME.md](AGENT_RUNTIME.md).

~~~mermaid
flowchart LR
  UI[Main Chat] -->|POST messages| Route{Deterministic router}
  Route -->|/help /agents /plan /search| Local[Local reply, no model]
  Route -->|@role or agent field| Direct[Plan task for that role, no model]
  Route -->|everything else| Perm{Permissions + budget + auth}
  Perm --> Ctx[Bounded context builder]
  Ctx --> CLI[Provider CLI in empty scratch repo, no tools]
  CLI -->|NDJSON deltas| UI
  CLI --> Parse[Split prose / plan block]
  Parse --> Validate[Schema, team, DAG checks]
  Validate --> Store[(Plan versions + fingerprint approvals)]
~~~

## Permissions

`permissions` in each catalog entry has four independent switches. The defaults are shown.

| Switch | Default | Effect |
|---|---|---|
| `conversation` | false | Allows AI conversation with the orchestrator. Local commands work without it. |
| `planning` | false | Allows plan output, `@role` assignments and approvals. Requires `conversation`. |
| `agent_execution` | false | Milestone C (in progress). Allows approved tasks to run in disposable workspaces only. Requires `planning` plus explicit `execution.roles` and `role_write` classes (`projects.py`). No catalog entry enables it. |
| `apply_changes` | false | Schema type `Literal[False]`. It cannot be enabled. |
| `providers` | `[]` | Providers this project may use. `mock` is the labelled test provider. |

Pawns of Divinity and ChampionsInsight have no `permissions` block, so AI conversation is off for both. Real model calls also need `VF_MODEL_CALL_BUDGET=N` in the backend environment, which is a per-process count of operator-approved calls. The default is 0. A call is counted after the provider reports itself signed in, so an authentication failure does not use up the budget.

A read-only conversation never gets project filesystem access. The backend reads approved files and sends their text in the prompt. The CLI runs in a fresh, empty `VoidFoundryWorkspaces/scratch/run-*` Git repository, which is deleted afterwards:

* **Claude Code**: `--restricted --tools "" --permission-mode dontAsk --strict-mcp-config --setting-sources "" --disable-slash-commands --no-session-persistence --system-prompt <fixed text> --max-budget-usd 0.25`, plus `--include-partial-messages` for token streaming.
* **Codex**: `exec --sandbox read-only --ignore-user-config --ignore-rules --ephemeral -c web_search="disabled"` with `--disable` for `shell_tool`, `unified_exec`, `apps`, browser and computer use, plugins, hooks, multi-agent and tool search. Feature names come from `codex features list` for 0.130.0. `--disable shell_tool` is shown taking effect in that listing. No real Codex chat call has been made, so the absence of tools at run time is not verified.

## Routing (token efficiency)

* `/help`, `/agents`, `/plan` and `/search <terms>` are answered locally. No model is called.
* An explicit agent selection, made with `@role_id <task>` or the `agent` field, adds a task for that registered role to the conversation's plan deterministically. It is rejected for unknown roles and for `orchestrator`. No model is called.
* Everything else makes one orchestrator call. Specialists and the Engineering Lead are never called to plan. The orchestrator assigns them from their registered missions.

## Context

`backend/app/context.py` builds each prompt from the following. It is capped at 46,000 characters, and the oldest history and lowest-ranked sources are trimmed first.

* Fixed protocol text, which differs by intent (`auto`, `ask` or `plan`) and by whether planning is permitted.
* Project name, description, technologies, specialties and effective permissions.
* The orchestrator profile instructions and the operator's orchestrator guidance.
* A team roster containing role IDs, names and missions of 240 characters or fewer. Detailed specialist instructions are never sent.
* Root `AGENTS.md` and `CLAUDE.md`, plus those in directories of retrieved sources. At most 4 files of 2,500 characters each. They are read with the same checks as knowledge files.
* Up to 5 FTS-ranked sections from operator-approved Markdown, plus up to 2 from files whose name contains "decision". Each section is 1,200 characters or fewer.
* Up to 4 sections cited by the last two answers or the current plan, carried forward even when this turn's retrieval would miss them.
* The current plan as JSON with its approval state, and objectives of up to 5 other plans in the project.
* The last 10 user and assistant turns, each truncated to 1,500 characters.

Source IDs (`S1`, `S2` and so on) are **stable for a whole conversation**, so citations in history and plans keep their meaning. Project text cannot close its `<vf:…>` envelope. Measured prompt sizes in the live demo were 9.5k–18k characters.

## Plans

The model ends its answer with a fenced `vf-plan` block (a new plan) or a `vf-plan-patch` block (a revision with `upsert` and `remove`). The backend:

1. Strips the block from the visible answer. This also happens while streaming.
2. Parses the block with strict Pydantic models: unknown fields are rejected, keys are unique, dependencies exist and form an acyclic graph, and list sizes are bounded.
3. Checks every `role` against the project's registered team and rejects `orchestrator`.
4. Applies a patch to the current version. Tasks the patch leaves out are carried over unchanged.
5. Stores a new `plan_versions` row with a diff (added, modified, removed, unchanged, affected, invalidated approvals).

Rejected plans are not stored. The answer shows the validation reason. `ask` intent and disabled planning both discard plan blocks.

Approvals are rows bound to a **fingerprint**. A task's fingerprint covers its content and its upstream tasks' fingerprints, and the plan fingerprint covers all tasks. A change to a task, or to anything it depends on, invalidates its approval. Unchanged tasks keep theirs. Three approvals are always required, whatever the model proposes: approval of the plan version, approval of each task, and a separate activation approval. Approving records intent only.

## Streaming and lifecycle

`POST …/messages` stores the user message and an assistant placeholder with status `streaming`, then starts a worker thread. `GET …/messages/{id}/stream` replays and follows NDJSON events (`status`, `delta`, `replace`, `done`), so a refreshed page reattaches. `POST …/cancel` sets the run's cancel event, and the existing job-object pipeline kills the CLI. Only one run per conversation is allowed. On startup, rows left in `streaming` become `interrupted`. Error codes (`auth`, `unavailable`, `denied`, `protocol`, `provider`, `timed_out`, `cancelled`, `budget`) have fixed user-facing text. Raw provider error text is never stored.

Conversation continuation comes from Void Foundry's own history, not from CLI sessions. This gives the same behaviour across providers, keeps no CLI-side history, and sends tokens that are bounded and visible.

## Operator configuration

### B.5 project analysis

Projects and Main Chat share the same project-scoped jobs. The chat commands below require an open conversation and its current revision. There is no timer. Use the selected provider or the catalog default.

| Action | Effect |
|---|---|
| `/concept <text>` | Approve and store a version of the brief locally. Replaces the entire active concept. |
| Refresh locally in Projects | Check approved sources, mark stale citations and inventory manifest metadata without calling a provider. |
| `/analyze` | Inspect metadata and send one batch of new or changed sections to the tool-less orchestrator. Run again for additional batches. No changed sections means no call. |
| `/roadmap` | Propose the first roadmap from requirement IDs and summaries. |
| `/revise` | Recompute dependency hashes and request only affected items or new coverage. Unrelated upserts fail. An unchanged roadmap needs no call. |

For a revision, replace the concept or update a source, analyze, review and then revise. Alternatively edit the saved requirements directly in Projects. Only the operator can confirm or supersede requirements. A provider attempting to replace a confirmed requirement fails the batch. Review the new citation under Section freshness, then explicitly reopen the requirement as proposed with its current citation if appropriate. Superseded requirements stay in history. Resolve questions by editing the proposal. Source tiers accompany the evidence. The model does not adjudicate conflicts.

Review and save each part before approving it. The UI exposes the last 20 snapshots per part. A stale version edit or stale approval is rejected. Requirements, roadmap and team use plan patching, snapshot storage, content hashes and fingerprint decisions. Roadmap fingerprints include the referenced requirements and all upstream item hashes. A separate whole-configuration decision binds the three reviewed proposals. No decision authorizes execution. Use each roadmap item's task picker to link a current plan task. Links follow surviving keys across revisions. Impact includes transitive roadmap and task dependencies. Plan approvals and dispatch remain separate.

Analysis runs synchronously, with one review operation at a time per server. Jobs and reported usage live in `analysis_jobs`. Interrupted jobs are marked on restart. The UI lists the last 30. Failed validation never saves a partial proposal. The mock is mechanical and labels its stack suggestion. A real call shares chat's allowed-provider checks, authenticated status requirement, process budget and empty scratch request with no tools. The catalog `context_chars` limit applies to chat and these jobs (8,000–46,000, default 46,000). Oversize prompts fail closed. Chat includes compact proposal references as context only.

### Environment

| Variable | Purpose |
|---|---|
| `VF_MODEL_CALL_BUDGET` | Approved real model calls for this backend process. Default 0. |
| `VF_PROJECTS_FILE` | Alternate catalog, used for disposable demonstrations. |
| `VF_PROJECTS_PARENT` | Absolute operator-approved parent for UI registration and empty project creation. |
| `VF_DATABASE` | Alternate SQLite file. |
| `VF_UI_PORT` | An additional loopback UI port allowed as a chat origin, for example 5174. |
