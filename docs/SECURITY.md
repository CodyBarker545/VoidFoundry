# Security boundary

**B.5 update** — The same local header and origin guard covers project registration, source approval, analysis, trace selection, edits and human decisions. Explicit registration may append a disabled catalog entry and create an empty child of an operator-configured parent. No route edits permissions. Approved text and extracted proposals are plaintext in platform storage. Analysis uses checked source reads, bounded manifest detection, credential filtering, scratch-only chat calls and strict proposal schemas. Model output cannot approve decisions or write catalog entries. The operator reviews claims, citations and addenda. Text screening is heuristic. See [MULTI_PROJECT.md](MULTI_PROJECT.md) for storage and [ORCHESTRATION.md](ORCHESTRATION.md) for the commands.

Main Chat persists plaintext messages in local SQLite. Omit secrets. The project chat API requires the X-Void-Foundry header with value local. Mutating requests and knowledge searches require the exact Vite loopback origin on port 5173, or on the additional port set by an operator in VF_UI_PORT. These checks protect against foreign browser origins. Other local clients can impersonate the operator. Only active registrations are accessible. Chat cannot dispatch tasks or alter project configuration.

When a project's catalog entry enables `permissions.conversation`, chat sends retrieved project text (approved Markdown, AGENTS.md and CLAUDE.md, recent history and plans) to the selected provider's service. For the planning chat, the CLI runs with no tools in an empty disposable repository and never receives a project path. Agent sessions and task runs are different: they run with tools inside the isolated worker described below. Real calls also need a nonzero VF_MODEL_CALL_BUDGET. Model output can only produce a plan proposal. Strict schemas, the registered team and graph checks validate it, and it is never dispatched. `apply_changes` is typed `Literal[False]`. `agent_execution` became an operator boolean in Milestone C work (in progress, untested). It permits execution only in disposable workspace clones, and no catalog entry enables it. See [ORCHESTRATION.md](ORCHESTRATION.md) and [milestones/MILESTONE_C.md](milestones/MILESTONE_C.md). The secret filter covers knowledge and instruction files. C work also scans user messages and outgoing prompts (`chat.py`), but that scan has no tests yet. Codex's tool removal rests on help and feature-list evidence only. Claude's `--restricted --tools ""` was exercised in three approved chat calls. See [implementation status](IMPLEMENTATION.md) for knowledge limits and residual risks.

Single trusted Windows operator. Loopback only, trusted host filter, no CORS grants, WebSocket origin allowlist and no HTTP execution or configuration endpoints. Other local programs can read metadata. Never expose these development servers over a LAN or tunnel. React renders strings as text.

Pawns is registered for metadata only. The game index starts with selected sections and prunes VoidFoundry, dot directories and dependencies before descending. checked rejects anchored child paths, traversal, device names, streams, protected names, links and Windows reparse points. No game task can run or launch Void Foundry. Unknown tools, retry increases and relaxed approval settings fail validation. Do not grant execution by modifying prompts.

Native execution is an operator-only diagnostic in a freshly initialized empty D:/SoftwareEng/VoidFoundryWorkspaces/scratch/run-* Git repository. The application refuses existing game or app roots. No shell interpolation, inherited API keys or provider-generated flags. A gated isolated Python helper joins a Windows kill-on-close job before starting a CLI. Child output is bounded to 256 KiB per line and 2 MiB total. The consumer must drain or close the stream. Timeouts and cancellation are checked while consuming. Execution stderr is discarded. Probe output is reduced to version and auth state. Audit records omit message text, prompts and raw errors.

## Residual risks
Trusted binaries, local configuration, account state, Git templates, OS and PATH are part of the trust boundary. Job objects control lifetime, not file or network access. Read-only sandboxing can allow reads outside a working directory. Provider plugins, inherited policy, managed hooks and provider-owned session files need independent inspection before project use. No confidential content in smoke tests. A provider may send context to its service. No subscription or spend guarantee. Path checks cannot defeat concurrent replacement, hardlinks or all alternate aliases. Local database and logs have no extra encryption or tamper resistance. Keep project execution disabled until isolated workers, session ownership, durable approvals and credential boundaries are verified.

## Storage
Application source, npm installs, Python environment, SQLite and runtime artifacts live under VoidFoundry. var, dist, caches and dependencies are ignored. CLI-owned authentication, histories and configuration remain in the user profile under .codex, .claude and OS credential storage. Python and npm may use system temp and package caches. Initial installation used disposable Codex workspace caches. No runtime configuration points there. Never check in credentials or dump provider config.

Keep managed repositories disjoint from the platform and workspace root. See MULTI_PROJECT.md for project boundaries. Execution stays denied for all projects.


## Agent sessions and task execution (Milestones C and C.5)

Target model adopted 2026-12-15; design in [AGENT_RUNTIME.md](AGENT_RUNTIME.md). Runtime core implemented and tested with a host-side test worker (exit gate, session manager, mode ceiling, contract-answered approvals); the `vf-worker` distribution is not installed. Until the worker exists and its escape tests pass, no agent may run with tools.

Agent execution is per-project and off by default. It needs `permissions.agent_execution` plus an operator `execution` policy listing at most 4 roles and their writable path classes. Plans and sessions can only narrow that scope.

The agent has its provider's real tools (read, search, edit, shell, tests). The boundary is the worker, not the absence of tools:

* Agents run in a dedicated WSL2 distribution (`vf-worker`) as an unprivileged user. Windows drives are not mounted and Windows interop is disabled, so the worker cannot see the platform, other projects or the user profile, or start Windows programs.
* The workspace is a disposable clone at the bound base revision, transferred in and out over stdio as a Git bundle and a diff. No shared folder.
* All egress goes through a platform allowlist proxy: provider endpoints always, package registries only when enabled, operator-registered local model servers (loopback on the host, forwarded by the proxy), nothing else. Additional agents come only from the operator-owned worker agent registry, start disabled, and are pinned and escape-tested before use.
* The CLI's own sandbox stays on as a second layer. A session does not start if it is unavailable. `bypassPermissions`, `danger-full-access` and equivalents are never used.
* Only platform-written CLI settings load. Project CLI settings, hooks and MCP declarations are data. `CLAUDE.md` and `AGENTS.md` are loaded as instructions.
* Permission modes (Plan, Ask, Auto in sandbox) are chosen by the human within an operator ceiling. Approval requests from the agent go to the human in the workbench, or are answered by the task contract in task runs, where anything not covered is denied.

The platform, not the agent, computes the patch and its manifest at the exit gate and re-checks every changed path: path normalization, protected names, role/task/deny globs, links, size and count limits and the credential scan. A patch with any out-of-scope or protected change is rejected as a whole.

Approvals are bound to task content, base revision, policy hash and profile version, and are re-checked at dispatch.

Credential values are refused in user messages, attachments and every outgoing prompt. Pasted images are validated by content, re-encoded to strip metadata and stored in platform storage, never in a project.

Applying patches is impossible until Milestone D. The route returns 403 and the schema has no enabled state.

The legacy tool-less mode (whole-file `vf-edits` proposals through the edit gateway: `execution.build_prompt`, `parse_output`, `apply_edits`) is called **restricted mode**. It remains as a restricted fallback and for tests, is marked as legacy in code, and is not extended (Milestone C0).

### Residual risks of the agent runtime

* CLI sign-in tokens live inside the worker so the CLIs can run there. A process in the worker could read them; egress through the allowlist limits where they could be sent. Use a provider account appropriate for this risk.
* The worker shares the host kernel through WSL2. A WSL or kernel escape is outside what Void Foundry can test.
* Content the agent reads (project files, web pages if enabled, attachments) can contain prompt injection. The boundary limits the damage to the disposable workspace, a rejected patch and data sent to the provider.
* Provider CLIs change between versions. Versions are pinned in the worker and re-tested on upgrade.
