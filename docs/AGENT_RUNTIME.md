# Agent runtime and workbench

Design for how Void Foundry runs coding agents. It covers interactive sessions in the general UI (the **workbench**, Milestone C.5) and approved plan tasks run headlessly (Milestone C). Both use one runtime. Security rules in [SECURITY.md](SECURITY.md) take precedence. Status lives in [MILESTONE.md](MILESTONE.md) and [IMPLEMENTATION.md](IMPLEMENTATION.md).

Adopted 2026-12-15. It replaces the earlier tool-less design, where the CLI had no tools, received bounded file content in the prompt and answered with a `vf-edits` JSON block. That path (`execution.build_prompt`, `parse_output`, `apply_edits`) is kept as legacy **restricted mode**: a fallback and test fixture that is not extended. See [DECISIONS.md](DECISIONS.md).

## 1. Principles

1. **Agents work like Claude Code and Codex do.** They have a real tool loop: they read files, search, edit, run commands and tests, look at the results and try again. A single-shot generator that never sees its own test output is not the target.
2. **The boundary is the worker, not the prompt.** The agent may do anything *inside* a disposable, isolated worker. It cannot reach the real project, other projects, the platform, the Windows host or the open network.
3. **The platform owns the exit.** Nothing leaves the worker except a diff that the platform computes, re-checks and stores as a hashed patch. Applying a patch to a real tree is a separate human decision (Milestone D, then G).
4. **One runtime, two drivers.** The workbench (a person drives the session) and the task runner (an approved task contract drives it) share workers, adapters, events, approvals and the exit gate.
5. **Model output never grants authority.** Permission modes, tool grants, network access, write scope and approvals come from operator policy and the human in the UI. An agent can *ask*: for example, Claude's request to leave plan mode or Codex's approval requests are shown to the human, never auto-accepted.

## 2. Architecture

```mermaid
flowchart LR
  subgraph Host[Windows host - Void Foundry]
    UI[React workbench<br/>and Main Chat] <-->|HTTP + NDJSON/WebSocket| API[FastAPI]
    API --> SM[Session manager]
    SM --> AD1[Claude adapter<br/>stream-json control protocol]
    SM --> AD2[Codex adapter<br/>app-server JSON-RPC]
    SM --> EV[(Event log, approvals,<br/>attachments, patches)]
    SM --> EG[Exit gate<br/>diff, scope, secrets, hash]
    PX[Egress proxy<br/>allowlist]
  end
  subgraph W[Worker - WSL2 distro vf-worker<br/>no Windows drives, no interop]
    CLI1[claude CLI<br/>native sandbox on]
    CLI2[codex app-server<br/>workspace-write sandbox]
    WS[Disposable workspace<br/>clone at base revision]
    CLI1 --> WS
    CLI2 --> WS
  end
  AD1 <-->|stdio via wsl.exe| CLI1
  AD2 <-->|stdio via wsl.exe| CLI2
  WS -->|git bundle in / diff out over stdio| EG
  W -->|all egress| PX
```

| Component | Responsibility |
|---|---|
| Session manager | Creates, resumes, forks, interrupts and ends sessions. Allocates a workspace and a lease. Applies the operator policy ceiling. Persists events. Enforces budgets. |
| Provider adapters | Translate between the normalized event model (§5) and each CLI's protocol. One adapter per provider; mock adapter for tests. |
| Worker | Linux environment where the CLIs and every command they start run. Holds the workspace. |
| Exit gate | Computes the diff against the base revision, re-checks every path, scans for secrets, enforces size and count limits, stores the patch with its SHA-256. Generalizes today's `execution.collect`. |
| Egress proxy | The worker's only route out. Allows provider endpoints always, package registries only when the session or task enables them, and nothing else. |

## 3. Worker isolation

Claude Code's built-in sandbox does not run on native Windows; it runs on macOS, Linux and WSL2. Codex has a native Windows sandbox. To give both providers the same, testable boundary, the default worker is a **dedicated WSL2 distribution** (`vf-worker`) owned by Void Foundry.

Required configuration (verified by tests in Milestone C):

| Control | Setting |
|---|---|
| Windows drives | `automount` disabled; no `/mnt/c` or `/mnt/d`. The worker cannot see the platform, other projects or the user profile. |
| Windows interop | Disabled, so the worker cannot launch Windows executables (`cmd.exe`, `powershell.exe`). |
| Users | CLIs run as an unprivileged user per project, `vf_<first 12 hex of sha256(project id)>`, so one project's agent cannot read another's workspaces or session store. Setup, helpers (`/opt/vf/bin`) and network rules are root-owned and not writable by project users. |
| Workspace transfer | In: the platform creates a `git bundle` at the bound base revision and streams it in over stdio. Out: the platform computes the diff in the worker against a root-owned gate Git directory (the agent's own `.git` is never consulted) and streams it back. No shared folder. |
| Workspaces | One directory per session or task attempt under `/work/<project user>/<session-id>`, deleted when the session ends or is discarded. |
| Network | Default-deny egress except to the platform proxy. The proxy allowlist is operator-owned. Provider endpoints are always allowed; package registries per task or session; operator-registered local model servers (§12) through the proxy; arbitrary hosts never. |
| CLI sandbox | Enabled as defence in depth: Claude Code sandbox with `failIfUnavailable`, Codex `workspace-write`. Never `bypassPermissions` or `danger-full-access`. |
| CLI configuration | Platform-written settings only. Project `.claude/settings*.json`, `.codex/config.toml`, project hooks and project `.mcp.json` are not loaded as configuration (they stay data). `CLAUDE.md` and `AGENTS.md` are loaded as instructions, which is intended. |
| Resources | CPU, memory and disk limits per worker; wall-clock limit per session and per task. |
| Lifetime | Every CLI process is tracked; cancel and shutdown kill the process tree in the worker. Startup reconciliation removes orphaned workspaces. |

Per-project isolation: one Linux user, home and session store per project, and at most one project per running CLI process. A stronger option, one WSL2 distribution per project, is open decision OD10.

Windows-only toolchains (for example a Windows-only build or export step) cannot run in `vf-worker`. They are handled later by a Windows worker: Codex's elevated Windows sandbox or a dedicated restricted local account (Milestones E and G, OD11).

**Credentials.** Each CLI is signed in *inside* the worker by the operator (`claude auth login`, `codex login`). The token files are therefore reachable from the worker. Mitigations: credential paths denied to sandboxed commands where the CLI supports it, network egress only through the allowlist proxy, no other secrets in the worker, and a scrubbed environment. This is a residual risk recorded in SECURITY.md.

**Billing.** Since June 15, 2026, Agent SDK and `claude -p` use on subscription plans draws from a separate monthly Agent SDK credit, not the interactive limits. Usage is recorded per turn (§8) so the operator can see consumption.

## 4. Provider adapters

### Claude Code

* Launch: `wsl.exe -d vf-worker -u vfagent --cd <workspace> -- claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages` plus platform flags (model, permission mode, strict MCP config, platform settings source).
* Protocol: the Agent SDK wire protocol. User messages, including image content blocks, go in on stdin as NDJSON. Control requests handle interrupt, permission-mode change, model change and tool permission prompts (`can_use_tool`). Prefer the official `claude-agent-sdk` Python package if it can launch through the worker launcher; otherwise implement the protocol in `adapters/claude.py` against recorded, sanitized fixtures.
* Streaming input keeps one CLI process per live session, so the user can send follow-ups, attach images, interrupt and steer without restarting.
* Sessions persist in the worker (`vfagent` home, per project). Resume and fork use the session ID. This replaces `--no-session-persistence` for workbench and task sessions; the tool-less planning chat keeps it.

### Codex

* Launch: `wsl.exe -d vf-worker -u vfagent --cd <workspace> -- codex app-server` (stdio JSONL, JSON-RPC 2.0 without the `jsonrpc` header).
* Protocol: thread and turn requests, streamed notifications, and server-to-client approval requests for command execution and file changes. Generate the schema for the pinned version (`codex app-server generate-json-schema`) and test the adapter against it and against recorded fixtures.
* This replaces `codex exec --json`, whose real-call protocol failure is still undiagnosed ([PROVIDER_INTEGRATION.md](PROVIDER_INTEGRATION.md)).

### Other agents through ACP

Any further agent (for example Gemini CLI, OpenCode, Goose, Qwen Code, OpenHands) is added through one generic adapter for the [Agent Client Protocol](https://agentclientprotocol.com/) (ACP), an open JSON-RPC protocol between clients and coding agents. Many agents speak it natively, and adapters exist for Claude Code and Codex. Void Foundry is the ACP client; the agent runs in the worker exactly like the CLIs above.

* `adapters/acp.py` maps ACP sessions, prompts (text and images), streamed updates, tool calls, file edits, plans, permission requests and cancellation onto the normalized events (§5).
* The direct Claude Code and Codex adapters stay, because they expose features ACP may not (Claude control requests, Codex `app-server` threads). If ACP later covers what the workbench needs, they can be retired in favour of it; F measures this.
* Features an agent does not report are hidden in the UI, never faked (C.5 rule).

### Common rules

* CLI versions are pinned inside the worker. Upgrading is an operator step followed by the adapter fixture tests and one approved smoke.
* Unknown events are kept as `provider.other` (bounded, sanitized) and never interpreted as approvals or permissions.
* A missing terminal event, malformed frame or nonzero exit ends the turn as an error and fails closed.
* `VF_MODEL_CALL_BUDGET` counts turns for real providers. Each session and task also has turn, time and tool-call caps.

## 5. Normalized event model

Every adapter emits these events. They are stored in order (bounded sizes, secrets redacted) so the UI can reattach after a refresh and the task runner can audit a run.

| Event | Payload (summary) |
|---|---|
| `session.started` / `session.resumed` / `session.ended` | provider, model, session ID, workspace, policy hash |
| `turn.started` / `turn.completed` / `turn.interrupted` / `turn.failed` | turn ID, stop reason, error category |
| `message.delta` / `message.completed` | assistant text |
| `reasoning.delta` | reasoning summary, when the provider exposes one; shown collapsed |
| `tool.started` / `tool.output` / `tool.completed` | kind (`shell`, `read`, `search`, `edit`, `write`, `web`, `mcp`, `todo`, `subagent`, `other`), summary, bounded output, exit code, duration |
| `file.changed` | path, change type, diff hunk, in-scope flag |
| `approval.requested` / `approval.resolved` | request ID, kind (command, file change, network, mode change, MCP), details, decision, decided_by |
| `plan.updated` | the agent's todo list or plan (Claude TodoWrite, Codex plan updates) |
| `context.usage` | tokens used vs window, compaction events |
| `usage` | provider-reported tokens per turn; missing usage stays absent |
| `attachment.added` | attachment ID, type, hash |
| `checkpoint.created` | turn ID, workspace tree hash |

## 6. Permission modes and approvals

The operator sets a **ceiling** per project. The human chooses a **mode** per session in the UI, at or below the ceiling. The agent can only request changes.

| Mode | Behaviour | Claude Code | Codex |
|---|---|---|---|
| Plan | Read and search only. Produces a plan. | `plan` | read-only sandbox, approvals on request |
| Ask | Every edit and command asks the human. | `default` + permission prompts | `workspace-write`, approval `untrusted` |
| Auto in sandbox | Edits and commands inside the workspace run without asking. Network beyond the allowlist, out-of-scope writes and mode changes still ask. | `acceptEdits` + sandboxed Bash auto-allow | `workspace-write`, approval `on-request` |

Never offered: Claude `bypassPermissions`, Codex `danger-full-access` or approval `never` combined with full access.

Approval requests appear inline in the session with Allow once, Allow for this session (same command prefix or path pattern) and Deny. Decisions are stored with `decided_by`. In task runs there is no human in the loop, so the task contract's policy answers every request, and anything it does not cover is denied and recorded.

Write scope: inside the worker the agent can write anywhere in its workspace. `file.changed` events are checked against the task's write scope and protected path classes as they happen, so the UI and the agent see violations early. The exit gate is the enforcement point: a patch with an out-of-scope or protected change is rejected as a whole, and the session is told why.

## 7. Workbench feature parity

The workbench is a general UI for any project (games and ordinary software). Target: everything a developer relies on in Claude Code and Codex, with the provider chosen per session.

| Feature | How Void Foundry provides it | Milestone |
|---|---|---|
| Real agent loop (read, edit, run, test, iterate) | Provider CLI with its own tools in the worker | C |
| Streaming text and reasoning | `message.delta`, `reasoning.delta` | C.5 |
| Tool timeline: commands with output, file reads, searches, edits with inline diffs | `tool.*`, `file.changed` | C.5 |
| Paste, drag-and-drop or attach images (screenshots, mockups, diagrams) | Attachment upload, validation, image content to provider (§9) | C.5 |
| Attach text files and @-mention workspace files and folders | File picker over the workspace tree; mentions resolved by the platform | C.5 |
| Interrupt (Esc) and steer mid-turn | Interrupt control request; queued follow-up messages | C.5 |
| Plan mode and permission modes | §6, mode switch in the composer | C.5 |
| Inline approvals | `approval.*` | C.5 |
| Agent todo list | `plan.updated` panel | C.5 |
| Model, reasoning effort and provider selection | Per session, within operator allowlist | C.5 |
| Session list, resume, rename, archive, fork | Session store + provider session IDs | C.5 |
| Checkpoints and rewind | Platform snapshot of the workspace tree each turn; rewind restores workspace and forks the conversation | C.5 |
| Context meter and compaction (`/compact`) | `context.usage`; provider compaction | C.5 |
| Slash commands | Platform commands (`/help`, `/model`, `/mode`, `/compact`, `/clear`, `/review`, `/diff`, `/cost`) plus approved project commands and skills as data | C.5 |
| Project memory (`CLAUDE.md`, `AGENTS.md`) | Loaded by the CLI from the workspace | C |
| Diff view of all session changes, accept or discard | Exit gate patch, then Changes page | C.5, D |
| Code review of a diff | `/review` runs a read-only review session; D adds independent review | C.5, D |
| Terminal panel (user-run commands in the workspace) | Operator-allowed commands executed in the worker by the platform | C.5 |
| Parallel sessions | One workspace per session; concurrency from policy | C.5 |
| Done and needs-approval notifications | Browser notifications | C.5 |
| Web search and fetch | Off by default; per-session toggle through the proxy; content marked untrusted | C.5 |
| Subagents (Claude) | Allowed inside the same worker and policy; shown nested in the timeline | C.5 |
| MCP servers | Platform-launched, granted per tool | E |
| Hooks | Operator-owned only; project hooks are data | E |
| Commit message, branch, PR | Agent may draft; commits, merges and pushes are human actions after D/G | D, G |
| Usage and cost display | `usage` per turn and session; analytics in F | C.5, F |

## 8. Budgets and token efficiency

Agent loops use more tokens than single calls. Controls: per-session and per-task turn caps, wall-clock limits, tool-call caps (default 400, from GP-TOOL-2), repeated-denial stop (10 denials ends a task run), the context meter, compaction, and `usage` recorded per turn. Plan mode is the cheap default for questions. The tool-less planning chat (Main Chat orchestrator) stays the cheapest way to plan, and F measures what the loop costs per verified task.

## 9. Attachments

* Accepted: PNG, JPEG, WebP and GIF images, identified by content, not file name; UTF-8 text files.
* Limits: size and pixel-dimension caps in operator settings; count per message.
* Images are re-encoded to strip metadata. Text attachments go through the secret scan.
* Stored under platform storage keyed by SHA-256 and linked to the session. Never written into the project.
* Sent to the provider as image content (Claude) or image input (Codex). The UI states that attachments are sent to the provider's service.

## 10. Exit and hand-off

A session or task ends with one of: **Discard** (workspace deleted), **Keep working** (workspace kept, lease held, time limit applies) or **Propose changes**. Propose runs the exit gate and creates a patch with manifest and hash, which goes to the Changes page and, from Milestone D, to validation, review and human change approval. The agent may draft a commit message; it never commits, merges or pushes in a real repository.

## 11. Verification

* Adapters: fixture tests for every event type, approval round-trips, interrupt, malformed and truncated streams, unknown events.
* Worker: escape tests (no Windows drives, no interop, no egress except the proxy, no access to another project's workspace or session store), process cleanup on cancel and crash, orphan cleanup.
* Exit gate: the C adversarial cases (traversal, protected names, hardlinks, symlinks, oversize, secrets, out-of-scope writes, binary files).
* End to end: mock adapter on a synthetic repository; real provider runs only with operator approval and a call budget.

## 12. Adding agents and local models

The worker boundary does not depend on the agent, so more agents add capability without adding trust. Each agent is still another program to install, sign in, pin and re-test, so the default stays one agent plus an independent reviewer; extra agents earn a place through F's measurements.

### Agent registry

Agents are operator-owned entries in a worker agent registry (`backend/worker_agents.json`), never profile fields or model output:

| Field | Meaning |
|---|---|
| `id`, `name` | Stable ID and display name |
| `adapter` | `claude`, `codex` or `acp` |
| `command` | Fixed command and arguments inside the worker, version-pinned (package name, version and hash) |
| `models` | Allowed models; for local models the registered model server and model names |
| `sandbox` | Whether the agent has its own sandbox. Agents without one still run only inside the worker, and their commands are confined by worker users and the egress rules |
| `features` | Capabilities the adapter verified (images, interrupt, plan mode, approvals, reasoning, todo list, sessions) so the UI shows only what works |
| `egress` | Provider endpoints or local model server IDs it may reach |
| `enabled` | Operator switch; new entries start disabled |

Adding an agent: install the pinned version in the worker, sign it in if it needs a cloud account, add the registry entry disabled, run the adapter fixture tests and the worker escape tests with it, make one operator-approved smoke, then enable it. Removing it is disabling the entry and uninstalling it from the worker.

### Local models

* **Model server.** Ollama, LM Studio, vLLM or any OpenAI-compatible server runs on the Windows host (where the GPU and its drivers are) or inside WSL2 with GPU support. It listens on loopback only.
* **Reaching it.** The worker never talks to the host directly. The platform egress proxy forwards requests for a registered local model server to its loopback address. Each server is an operator-registered endpoint with an ID, URL and allowed model names.
* **Agents.** Agents that can point at a local OpenAI-compatible server run in the same worker, with the same boundary, permission modes, events and exit gate.
* **Privacy.** A session or task that uses only local models sends no project content to a cloud provider. Projects can be restricted to local-only agents in the catalog (`permissions.providers`), which is useful for sensitive or managed projects.
* **Quality.** Local models are usually weaker over long agent loops. D's independent validation applies unchanged, and F reports cost and verified-task rate per agent and model before a local agent becomes a default for any task type.
