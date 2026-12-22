# Agent runtime and workbench

Design for how Void Foundry runs coding agents. It covers interactive sessions in the general UI (the **workbench**, Milestone C.5) and approved plan tasks run as parallel subagents (Milestone C). Both use one runtime. Security rules in [SECURITY.md](SECURITY.md) take precedence. Status lives in [MILESTONE.md](MILESTONE.md) and [IMPLEMENTATION.md](IMPLEMENTATION.md).

Adopted 2026-12-15 and revised the same day. The operator's projects are personal, so the default is **trusted local mode**: agents run directly on Windows in Git worktrees, one branch per agent, and Git is the safety net. The isolated WSL2 worker (§3) is kept as an optional mode, not a requirement. The earlier tool-less path (`execution.build_prompt`, `parse_output`, `apply_edits`) remains as legacy **restricted mode**: a fallback and test fixture that is not extended. See [DECISIONS.md](DECISIONS.md).

## 1. Principles

1. **Agents work like Claude Code and Codex do.** They have a real tool loop: they read files, search, edit, run commands and tests, look at the results and try again.
2. **Every agent gets its own branch.** Each session or task works in its own Git worktree on its own branch (`vf/<session-or-task-id>`), created from a committed base. Parallel agents never share a checkout, and every change is visible, reviewable and disposable as a branch.
3. **Nothing reaches your main branch without you.** Void Foundry shows the diff, runs checks and reviews, and you merge. No automatic merge, push or force-push.
4. **One runtime, two drivers.** The workbench (a person drives the session) and the task runner (an approved plan drives many sessions in parallel) share adapters, events, approvals and the review gate.
5. **Model output never grants authority.** Permission modes, tool grants and approvals come from operator settings and the human in the UI. Interactive approvals use the session policy. The built-in board tool has a narrow local Codex exception described in [Provider integration](PROVIDER_INTEGRATION.md#codex-board-tool-and-image-input).
6. **Isolation is a dial, not a wall.** Trusted local mode protects against mistakes on your main branch and agents clobbering each other. The isolated mode (§3) adds protection against damage outside the repository and data leaving the machine, for code or content you don't trust. Projects choose per catalog entry.

## 2. Architecture and execution modes

```mermaid
flowchart LR
  UI[Sessions UI] <-->|HTTP + NDJSON/WebSocket| API[FastAPI]
  API --> SM[Session manager]
  SM --> AD1[Claude adapter<br/>stream-json control protocol]
  SM --> AD2[Codex adapter<br/>app-server JSON-RPC]
  SM --> EV[(Event log, approvals,<br/>attachments, results)]
  SM --> RG[Review gate<br/>diff, checks, hash]
  AD1 <-->|stdio| CLI1[claude CLI]
  AD2 <-->|stdio| CLI2[codex app-server]
  CLI1 --> WT[Git worktree<br/>branch vf/id]
  CLI2 --> WT
  WT --> RG
  RG --> You[You review and merge]
```

| Component | Responsibility |
|---|---|
| Session manager | Creates, resumes, forks, interrupts and ends sessions. Allocates a workspace (worktree) and a write-scope lease. Applies the project's permission ceiling. Persists events. Enforces budgets. |
| Provider adapters | Translate between the normalized event model (§5) and each CLI's protocol. One adapter per provider; ACP for others; mock adapter for tests. |
| Launcher | Starts the CLI for a session: on Windows in the worktree (local mode) or through `wsl.exe` in the worker (isolated mode). Same adapters either way. |
| Review gate | Computes the branch diff against its base, checks paths against write scope and protected files, scans for secrets, enforces size limits, hashes the result. In local mode findings are warnings and blocks shown before merge; in isolated mode it is the only way out (the exit gate). Generalizes today's `exitgate.py` and `execution.collect`. |

### Execution modes

| | **Trusted local (default)** | **Isolated (optional)** |
|---|---|---|
| Where agents run | Windows, your installed `claude` and `codex` | WSL2 distribution `vf-worker` (§3) |
| Workspace | `git worktree` of the real repository under `VoidFoundryWorkspaces/worktrees/<project>/<id>`, branch `vf/<id>` from the chosen base commit | Bundle clone inside the worker |
| CLI configuration | Your own settings, sign-ins and MCP servers (Blender, Godot), plus the project's `CLAUDE.md` and `AGENTS.md` | Platform-written settings only |
| OS sandbox | Codex `workspace-write` (native Windows sandbox) rooted at the worktree; Claude Code has no OS sandbox on native Windows, so its commands follow permission prompts and allow-lists | Both CLI sandboxes inside the worker |
| Network | Normal | Allowlist proxy |
| Assets | Copy or link into the worktree (§13) | Read-only overlay (§13) |
| Result | The branch plus its diff; you merge | A patch through the exit gate |
| Protects against | Bad changes on your main branch, parallel agents overwriting each other, losing track of what changed | Also damage outside the repo, secrets or code leaving the machine |
| Does not protect | Files outside the repository, git-ignored assets in link mode, uncommitted work in other checkouts, pushes you allow | Kernel-level escapes |

The project catalog chooses the mode (`execution.mode: local | isolated`, default `local`).

### Local mode safeguards

These are cheap and checked by the platform; they turn most accidents into "delete the branch".

1. **Committed base.** A session starts from a commit. If your main checkout has uncommitted changes, Void Foundry warns that the agent will not see them.
2. **Own worktree per agent.** Never the main checkout. Worktrees live outside the repository folder and are removed when the session is discarded or merged.
3. **No unasked pushes.** A push gets its own approval card in human-driven local sessions and is refused elsewhere. See [Security](SECURITY.md#trusted-local-execution) for the policy, checks and their limits.
4. **Backups for things Git does not cover.** For projects whose assets are git-ignored, the Projects page asks you to confirm an asset backup (for example a scheduled copy to another drive) before link mode is allowed (§13). A configured remote is recommended and shown as a warning if missing.
5. **No full-access modes by default.** Claude `bypassPermissions` and Codex `danger-full-access` are available only if the project catalog sets `allow_full_access: true`, and the UI marks such sessions.

## 3. Worker isolation

**Optional isolated mode.** Not required for personal projects; trusted local mode (§2) is the default. The setup scripts exist (`scripts/worker/`) but nothing is installed until a project chooses `execution.mode: isolated`. Use it for code or content you don't trust, or when nothing may leave the machine except provider traffic.

Claude Code's built-in sandbox does not run on native Windows; it runs on macOS, Linux and WSL2. Codex has a native Windows sandbox. To give both providers the same, testable boundary, the default worker is a **dedicated WSL2 distribution** (`vf-worker`) owned by Void Foundry.

Required configuration (verified by tests in Milestone C):

| Control | Setting |
|---|---|
| Windows drives | `automount` disabled; no `/mnt/c` or `/mnt/d`. The worker cannot see the platform, other projects or the user profile. |
| Windows interop | Disabled, so the worker cannot launch Windows executables (`cmd.exe`, `powershell.exe`). |
| Users | CLIs run as an unprivileged user per project, `vf_<first 12 hex of sha256(project id)>`, so one project's agent cannot read another's workspaces or session store. Setup, helpers (`/opt/vf/bin`) and network rules are root-owned and not writable by project users. |
| Workspace transfer | In: the platform creates a `git bundle` at the bound base revision and streams it in over stdio. Out: the platform computes the diff in the worker against a root-owned gate Git directory (the agent's own `.git` is never consulted) and streams it back. No shared folder. |
| Workspaces | One directory per session or task attempt under `/work/<project user>/<session-id>`, deleted when the session ends or is discarded. |
| Network | Default-deny egress except to the platform proxy. The proxy allowlist is operator-owned. Provider endpoints are always allowed; package registries per task or session; operator-registered local model servers (§12) through the proxy; arbitrary hosts never.  Loopback is matched by address (127.0.0.0/8, ::1), because WSL's DNS tunneling resolver also sits on `lo` and forwards to Windows. |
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

* Launch (local mode): `claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages` started on Windows with the worktree as its working directory, under the existing job-object process control, using your normal settings and MCP servers.
* Launch (isolated mode): `wsl.exe -d vf-worker -u vfagent --cd <workspace> -- claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages` plus platform flags (model, permission mode, strict MCP config, platform settings source).
* Protocol: the Agent SDK wire protocol. User messages, including image content blocks, go in on stdin as NDJSON. Control requests handle interrupt, permission-mode change, model change and tool permission prompts (`can_use_tool`). Prefer the official `claude-agent-sdk` Python package if it can launch through the worker launcher; otherwise implement the protocol in `adapters/claude.py` against recorded, sanitized fixtures.
* Streaming input keeps one CLI process per live session, so the user can send follow-ups, attach images, interrupt and steer without restarting.
* Sessions persist in the CLI's own session store: your normal one in local mode (so you can also resume a session from the terminal), the per-project worker home in isolated mode. Resume and fork use the session ID. This replaces `--no-session-persistence` for workbench and task sessions; the tool-less planning chat keeps it.

### Codex

* Launch (local mode): `codex app-server` on Windows with the worktree as working directory and `workspace-write` sandbox rooted there, using your normal configuration and MCP servers.
* Launch (isolated mode): `wsl.exe -d vf-worker -u vfagent --cd <workspace> -- codex app-server` (stdio JSONL, JSON-RPC 2.0 without the `jsonrpc` header).
* Protocol: thread and turn requests, streamed notifications, and server-to-client approval requests for command execution and file changes. Generate the schema for the pinned version (`codex app-server generate-json-schema`) and test the adapter against it and against recorded fixtures.
* This replaces `codex exec --json`, whose real-call protocol failure is still undiagnosed ([PROVIDER_INTEGRATION.md](PROVIDER_INTEGRATION.md)).

### Other agents through ACP

Any further agent (for example Gemini CLI, OpenCode, Goose, Qwen Code, OpenHands) is added through one generic adapter for the [Agent Client Protocol](https://agentclientprotocol.com/) (ACP), an open JSON-RPC protocol between clients and coding agents. Many agents speak it natively, and adapters exist for Claude Code and Codex. Void Foundry is the ACP client; the agent runs in its worktree (or the worker) exactly like the CLIs above.

* `adapters/acp.py` maps ACP sessions, prompts (text and images), streamed updates, tool calls, file edits, plans, permission requests and cancellation onto the normalized events (§5).
* The direct Claude Code and Codex adapters stay, because they expose features ACP may not (Claude control requests, Codex `app-server` threads). If ACP later covers what the workbench needs, they can be retired in favour of it; F measures this.
* Features an agent does not report are hidden in the UI, never faked (C.5 rule).

### Common rules

* The CLI version is recorded on every session. In local mode you update your CLIs as usual and Void Foundry warns when a version has not passed the adapter fixture tests; in isolated mode versions are pinned inside the worker.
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
| Auto | Edits inside the worktree run without asking; commands on the project's allow-list run without asking (local mode) or everything inside the sandbox runs (isolated mode); mode changes and out-of-scope writes still ask; pushes as in [Security](SECURITY.md#trusted-local-execution) | `acceptEdits` + allow-listed commands (local) or sandboxed Bash (isolated) | `workspace-write`, approval `on-request` |
| Full access (opt-in) | Nothing asks | `bypassPermissions` | `danger-full-access` |

Full access exists only in local mode and only for projects whose catalog sets `allow_full_access: true`; the UI marks those sessions. Isolated mode never offers it.

Task sessions run in the project's `execution.task_mode`: `ask` (default) or `auto` (only under an Auto ceiling). The mode is part of the task contract and of the policy hash, so changing it invalidates existing approvals.

Approving Claude's plan (`ExitPlanMode`) records the decision at once, but the session moves to Ask only after the adapter has written the allow to the CLI; the approval then takes the project's current mode ceiling and allowed models. If a cancel turns the allow into a deny, the session stays in Plan (`workbench.plan_approve_failed`). If the write fails or the process is gone, what Claude received is unknown, so the session also takes no further turn. A `permissionMode` reported by the CLI (`system/init` or `system/status`, at any time) that differs from the session's mode stops the session (`workbench.mode_mismatch`); a report made while the session is starting fails the start. A `system/status` naming another session is kept as a notice and does not count either way. One exception: between an approved plan and the first report of the new mode (at most until that turn ends), a report that still says `plan` is accepted, but a report of the new mode must follow it: until one does, any permission request or result stops the session. No report at all after the approval is accepted. A stopped session takes no message, setting change, attachment or rewind, and its branch cannot be kept; it can be discarded or ended. A written allow is not itself proof that the CLI changed mode: that proof is only as good as these reports.

Approval requests appear inline in the session with Allow once, Allow for this session (same command prefix or path pattern) and Deny. Decisions are stored with `decided_by`. In task runs there is no human in the loop, so the task contract's policy answers every request, and anything it does not cover is denied and recorded.

Write scope: the agent can write anywhere in its worktree or workspace. `file.changed` events are checked against the task's write scope and protected path classes as they happen, so the UI and the agent see violations early. The review gate reports the final result: in local mode out-of-scope or protected changes block the merge button until you confirm them; in isolated mode the patch is rejected as a whole. Either way the session is told why.

## 7. Workbench feature parity

The workbench is a general UI for any project (games and ordinary software). Target: everything a developer relies on in Claude Code and Codex, with the provider chosen per session.

| Feature | How Void Foundry provides it | Milestone |
|---|---|---|
| Real agent loop (read, edit, run, test, iterate) | Provider CLI with its own tools in the worktree (or worker) | C |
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
| Diff view of all session changes, merge or discard | Branch diff through the review gate, then Changes page | C.5, D |
| Code review of a diff | `/review` runs a read-only review session; D adds independent review | C.5, D |
| Terminal panel (user-run commands in the workspace) | Commands run by the platform in the session's worktree | C.5 |
| Parallel sessions | One workspace per session; concurrency from policy | C.5 |
| Done and needs-approval notifications | Browser notifications | C.5 |
| Web search and fetch | Per-session toggle (through the proxy in isolated mode); content marked untrusted | C.5 |
| Subagents (Claude) | Allowed inside the same session and policy; shown nested in the timeline | C.5 |
| MCP servers | Local mode: your own MCP configuration (Blender, Godot) works as on the desktop, calls shown in the timeline. Isolated mode: platform-launched, granted per tool | C (local), E (isolated) |
| Hooks | Local mode: your own hooks. Isolated mode: operator-owned only | C, E |
| Commit, merge, PR | Agent may commit to its own branch and draft messages; merging and pushing are your actions (Void Foundry can merge on your click) | C, D |
| Usage and cost display | `usage` per turn and session; analytics in F | C.5, F |

## 8. Budgets and token efficiency

Agent loops use more tokens than single calls. Controls: per-session and per-task turn caps, wall-clock limits, tool-call caps (default 400, from GP-TOOL-2), repeated-denial stop (10 denials ends a task run), the context meter, compaction, and `usage` recorded per turn. Plan mode is the cheap default for questions. See [Benchmarks](BENCHMARKS.md) for dated cost measurements.

## 9. Attachments

* Accepted: PNG, JPEG, WebP and GIF images, identified by content, not file name; UTF-8 text files.
* Limits: size and pixel-dimension caps in operator settings; count per message.
* Images are re-encoded to strip metadata. Text attachments go through the secret scan.
* Stored under platform storage keyed by SHA-256 and linked to the session. Never written into the project.
* Sent to the provider as image content (Claude) or image input (Codex). The UI states that attachments are sent to the provider's service.

## 10. Exit and hand-off

Code and text come back as the session's branch (local mode) or a patch (isolated mode); binary assets (models, textures, audio) leave through the asset exit (§13). A session or task ends with one of: **Discard** (worktree and branch deleted), **Keep working** (worktree kept, lease held) or **Propose changes**. Propose commits any remaining changes to the session branch, runs the review gate and shows the result on the Changes page; from Milestone D it also gets independent validation and review. You then **merge** (Void Foundry runs `git merge --no-ff` into the target branch on your click, or you merge yourself) or discard. In isolated mode Propose produces a patch through the exit gate instead, applied the same way.

## 11. Verification

* Adapters: fixture tests for every event type, approval round-trips, interrupt, malformed and truncated streams, unknown events.
* Local mode: worktree creation and cleanup, branch naming, base-commit checks, push denial, parallel sessions in separate worktrees, process cleanup on cancel and crash, orphan worktree cleanup.
* Isolated mode (when used): worker escape tests (no Windows drives, no interop, no egress except the proxy, no access to another project's workspace or session store).
* Review and exit gate: the C adversarial cases (traversal, protected names, hardlinks, symlinks, oversize, secrets, out-of-scope writes, binary files).
* End to end: mock adapter on a synthetic repository; real provider runs only with operator approval and a call budget.

## 12. Adding agents and local models

Every agent runs the same way: in its own worktree and branch (local mode) or inside the worker (isolated mode), with the same events, approvals and review gate. Adding agents adds capability without changing how changes reach your main branch. Each agent is still another program to install, sign in, pin and re-test, so the default stays one agent plus an independent reviewer; extra agents earn a place through F's measurements.

### Agent registry

The backend loads the operator-owned `backend/worker_agents.json` at startup and fails closed on invalid entries. Specialist profiles and Main Chat use their own provider settings. The shipped Claude Code and Codex entries use the existing native adapter commands. Their registry switches control runtime availability.

| Field | Meaning |
|---|---|
| `id`, `name` | Stable ID and display name |
| `adapter` | `claude`, `codex` or `acp` |
| `local` | ACP `command` as an argv array starting with an absolute Windows `.exe`, the exact reported `version`, and the executable's `sha256` |
| `isolated` | Reserved ACP `command` under `/opt/vf/agents` and pinned `version` |
| `models` | Model IDs allowed for the ACP entry. Select one in the project binding and configure the agent to report it. Native adapters keep their project model preferences. |
| `sandbox` | Whether the agent has its own OS sandbox. In local mode, agents without one rely on permission prompts and their branch; projects can require isolated mode for them |
| `features` | Capabilities the adapter verified (images, interrupt, plan mode, approvals, reasoning, todo list, sessions) so the UI shows only what works |
| `mode_ids` | Agent-specific ACP IDs for Plan, Ask and Auto. Include only modes verified for the pinned installation. Plan is required for local smoke. |
| `model_server` | Optional local-model binding with `server` and `endpoint_env`. The server and its allowed models become part of the verified registry fingerprint. |
| `egress` | Isolated worker endpoint records in `host:port` format |
| `enabled` and `verification` | New entries default to disabled. Local ACP enablement requires an operator attestation tied to the exact registry fingerprint. |

1. Install the Windows agent outside managed projects and `VoidFoundryWorkspaces`. Review the installed CLI help for the ACP launch flags and permission settings. Record the version and SHA-256 of the executable (`Get-FileHash -Algorithm SHA256`). Add a disabled ACP entry with fixed argv, mode IDs and an allowlist of models. Start the installed agent in Plan mode for the smoke. Registered processes inherit an OS environment allowlist. Supply any required provider sign-in through the agent's normal local credential store.
2. Run the adapter and registry fixture tests. Include sanitized replay cases for the pinned agent's launch, capabilities, approval denial, cancellation and malformed responses. Verify that each claimed mode enforces its required restrictions and that pushes require a request the platform can deny. The generic fixtures exercise the platform side of these decisions.
3. With explicit operator approval for one model call, run the smoke in a separate shell. It uses an empty synthetic Git repository, sends one fixed Plan prompt, denies every permission request, checks the agent's reported version and model, and prints only the result and fingerprint. The following example assumes `example_agent` and `example_model` already exist in the disabled entry.

   ```powershell
   $env:VF_MODEL_CALL_BUDGET = '1'
   .\.venv\Scripts\python.exe -m backend.agent_smoke example_agent example_model --approve-model-use
   ```

4. Record the printed fingerprint in `verification.fingerprint` and set `help_reviewed`, `fixtures_passed`, and `smoke_passed` to `true` inside `verification`. Set `enabled` to `true` and restart VoidFoundry. The launch configuration, modes, models, and declared features all contribute to the fingerprint. Changes to those fields require fresh verification. Before each launch the local worker checks the exact argv and hashes the native executable again.
5. In an execution-enabled project's catalog entry, bind a role through `execution.agent_bindings.<role>` with `agent`, `model` and `fingerprint`. This binding takes precedence over the role's native provider preference for tasks. The approval policy hash includes the binding. An unavailable or stale binding blocks the task. Chat still uses the project's `permissions.providers` and `preferences`.

Disable the registry entry and restart to withdraw it. The isolated worker and its egress proxy remain parked. Registry records can describe isolated commands and endpoints, while new ACP launches in isolated mode fail closed pending worker-side allowlisting and verification.

### Local models

1. Add a `model_servers` record to `backend/worker_agents.json` with `id`, `base_url` and `models`. Use a literal `127.0.0.1` or `[::1]`, an explicit port, and the base path the installed server expects. URLs accept HTTP or HTTPS and omit credentials, query strings and fragments. The application loads the registry at startup without probing the server.
2. In a disabled ACP entry, set `model_server.server` to the server ID and `model_server.endpoint_env` to the endpoint variable supported by the installed agent. For example, a test agent can use `FIXTURE_BASE_URL`. The verified local executable receives only that registry-controlled endpoint value in addition to its existing OS environment allowlist. Configure the installed agent for a model listed by both the agent and the server. Confirm from its installed help and observed behavior that it uses the endpoint and has cloud fallback disabled.
3. Follow the approved smoke and enablement procedure above. The fingerprint includes the server URL and model allowlist. Changing the server record or endpoint binding requires fresh verification and an updated project binding. The same explicit call budget applies to local and remote models.
4. Set `permissions.local_models_only` to `true` for a local-only project. Its chat and analysis provider list can contain `mock`, and each enabled execution role needs an `execution.agent_bindings` entry tied to an enabled ACP agent with a registered model server. Task and human session startup refuse native and cloud ACP fallbacks. Local model inference is available through runtime agents, while Main Chat continues to use the existing planning providers.

The restriction controls what VoidFoundry selects and passes to the agent. Trusted Windows processes retain their normal network access, and the operator verifies the installed agent and server settings. Isolated model routing still needs the worker egress proxy to forward to the registered host endpoint. Isolated ACP launch stays closed while that infrastructure is parked.

## 13. Assets: in and out of the worker

Patches suit code and text. Models, textures, animations and audio are binary, often large, often git-ignored or in Git LFS, and are judged by looking at them. They get their own path.

### Local mode

A Git worktree contains only tracked files, so git-ignored assets are missing unless provided. Each project chooses `assets.mode`:

| Mode | What the agent sees | Where its outputs go | Undo |
|---|---|---|---|
| `copy` (default) | A snapshot copy of the approved asset folders in the worktree (cached per project; LFS files materialized) | `vf-out/assets/` with a manifest, then preview, approval and placement as in "Out" below | Discard the worktree |
| `link` | A directory link to your live asset folders | Straight into your real asset folders (Blender MCP and Meshy outputs land there directly) | Only your backups; requires the backup confirmation in §2 |
| `none` | Tracked files only | `vf-out/assets/` | Discard the worktree |

`assets.folders` are plain project-relative folders. Copy mode copies only their git-ignored files, read-only, up to `assets.max_copy_mb` (default 2048) and 20,000 files; link mode needs each folder to be fully ignored by Git. Before a worktree is deleted, every link or junction in it is unlinked first, so cleanup never reaches a live folder.

Assets tracked in Git or Git LFS travel with the branch like code and are reviewed in the diff, with previews for model and image files.

The sections below describe isolated mode in full; in local `copy` mode, "In" is the snapshot copy and "Out" is identical.

### In

* The worker's Git bundle contains only committed, tracked files. Uncommitted work and git-ignored assets are **not** included.
* Assets a task needs are provided as a **read-only asset overlay**: the platform copies the operator-approved asset folders (or the files a task's read set names) into the workspace, records their hashes and marks them read-only. Large overlays are cached per project and revision in the worker so they are not copied every time.
* Git LFS files are materialized into the overlay by the platform; the agent never needs LFS credentials.

Interim rule for local branches (T-BE-36, 2026-12-18): until the asset exit exists, an agent's branch may carry a `.glb` (valid glTF 2.0 binary, at most 50 MiB). The exit gate flags it as `GP-ASSET-1 binary 3D asset: review required` (outcome `blocked`, merge needs `confirm`); every other binary stays `GP-FS-6 binary content`, and a malformed or oversized `.glb` is `GP-FS-6 invalid 3D asset`. The branch diff is read without `--binary`, so it holds blob ids, not content, and stays under the Git output limit.

### Out (asset exit)

1. Agents write new or changed assets only under a declared output folder in the workspace (default `vf-out/assets/`, configurable per project), with the intended project destination in a small manifest (`vf-out/assets.json`: path, destination, source, tool used, prompt or script).
2. Changed files inside the read-only overlay are rejected. Assets written anywhere else are reported and ignored.
3. The platform copies the output folder out of the worker, checks each file (type by content against an allowlist such as `.glb`, `.gltf`, `.fbx`, `.obj`, `.blend`, `.png`, `.jpg`, `.ktx2`, `.wav`, `.ogg`; size caps; no executables or scripts disguised as assets), records SHA-256, size and provenance (session, agent, tool, Meshy job ID or Blender script hash), and stores it in platform storage.
4. The session board shows supported assets with a preview (Three.js for models, animation playback, image and audio previews) next to the source that produced it (Blender script, Meshy prompt).
5. The human approves or rejects each asset. Approval binds to the hash.
6. Approved assets are written into the project by the platform in the project's storage mode: committed files, Git LFS, or the git-ignored asset folder. The project's asset registry (for example the Pawns registry) is updated by its adapter. The human commits as usual. This uses the same apply, backup and rollback rules as patches (D), and the same activation rules for managed projects (G).

Engine import files that the engine generates (for example Godot `.import` metadata) are produced by running the engine's import headlessly in the worker after the asset is placed, and come back as part of the normal patch.

## 14. Tools: MCP, Blender, Godot, Meshy

The operator's current desktop setup is Codex with a Blender MCP, a Godot MCP in both clients, and the Meshy API.

**Local mode (default).** Agents use that setup as it is: the CLIs load your own MCP configuration, so Codex's Blender MCP talks to your desktop Blender and both clients use the Godot MCP. Void Foundry adds what the desktop lacks: tool calls in the timeline, asset previews and approval (§13), and a record of Meshy jobs and their cost when Meshy calls go through a Void Foundry tool. To give Claude Code the Blender MCP as well, add it to Claude Code's MCP configuration. Your Meshy key stays where you keep it today; keep it out of repositories.

**Isolated mode.** The same tools run under platform control (Milestone E):

| Tool | Where it runs | How the agent uses it | Controls |
|---|---|---|---|
| Godot (.NET build) | Linux build inside the worker, headless | Godot MCP server inside the worker, platform-launched; fixed CLI commands for import, build, tests and export | Version pinned; write tools only for roles and paths in scope |
| Blender | Linux build inside the worker, background mode | Fixed Blender Python scripts, and a Blender MCP server where it works against a platform-started Blender instance in the worker. If a chosen Blender MCP needs a desktop Blender, use the Windows worker (OD11) instead | Scripts and MCP tools allowlisted; outputs only through the asset exit |
| Meshy (paid API) | Meshy's cloud | A platform-owned MCP tool (`meshy.generate`, `meshy.status`) in the worker that calls Meshy through the egress proxy | The API key stays on the host: the proxy adds it only to granted requests to Meshy's API. Off by default, per-use approval showing the expected cost, per-project budget, results through the asset exit |
| Other MCP servers | Inside the worker | Platform-launched, vendored and hashed, via the CLI's strict MCP configuration | Granted per tool; project `.mcp.json` is data |

In isolated mode both Claude Code and Codex get the same tools in the worker, so any agent can do Blender, Godot or Meshy work.

## 15. Subagents and parallel work

The aim is faster and better output: several agents working at once, and agents checking each other. Two levels:

**Inside one session (provider subagents).** Claude Code's subagents and Codex's equivalents may run inside a session. They share the session's worktree, permission mode and budget, and appear nested in the timeline.

**Across sessions (Void Foundry subagents).** This is the main lever:

1. You describe the work in Main Chat. The tool-less orchestrator turns it into a plan: tasks, roles (the specialist profiles, such as gameplay, VFX, UI, QA), dependencies and write scopes.
2. You approve the plan (one action can approve the plan, all its tasks and the run together).
3. The executor starts every task whose dependencies are met **in parallel**, each in its own worktree, branch and session, with the provider chosen per task (for example Claude Code for gameplay code, Codex for Blender scripting). Write-scope leases stop two tasks editing the same files.
4. Each finished task goes through the review gate and D's independent validation. Downstream tasks branch from their upstream task's branch.
5. Results arrive as branches (and assets) for your approval. You merge task by task, or Void Foundry assembles an integration branch that merges the run's branches in dependency order for you to review and merge once.

Patterns that improve quality, all optional per task or project:

| Pattern | What it does | Default |
|---|---|---|
| Cross-provider review | A Codex session reviews Claude's branch, or the reverse, in Plan mode | On for protected paths and large patches |
| Best of two | The same task runs on Claude Code and Codex in parallel; D validates both; the reviewer or you pick one | Off; opt-in for hard tasks |
| Planner then implementer | A Plan-mode session writes a short plan the implementer follows | On for tasks over a size threshold |
| Test author separate from implementer | QA role writes tests in a separate task first | Opt-in |
| Specialist instructions | Role profiles give each subagent focused instructions and context | On |

Limits: parallelism is capped per project (`execution.concurrency`) and, in practice, by each provider plan's rate limits. Every pattern is measured in F (verified tasks per hour, tokens per verified task, review findings caught) so the defaults follow evidence.
