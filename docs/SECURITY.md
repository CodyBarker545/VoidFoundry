# Security boundary

**B.5 update** — The same local header and origin guard covers project registration, source approval, analysis, trace selection, edits and human decisions. Explicit registration may append a disabled catalog entry and create an empty child of an operator-configured parent. No route edits permissions. Approved text and extracted proposals are plaintext in platform storage. Analysis uses checked source reads, bounded manifest detection, credential filtering, scratch-only chat calls and strict proposal schemas. Model output cannot approve decisions or write catalog entries. The operator reviews claims, citations and addenda. Text screening is heuristic. See [MULTI_PROJECT.md](MULTI_PROJECT.md) for storage and [ORCHESTRATION.md](ORCHESTRATION.md) for the commands.

Main Chat persists plaintext messages in local SQLite. Omit secrets. The project chat API requires the X-Void-Foundry header with value local. Mutating requests and knowledge searches require the exact Vite loopback origin on port 5173, or on the additional port set by an operator in VF_UI_PORT. These checks protect against foreign browser origins. Other local clients can impersonate the operator. Only active registrations are accessible. Chat cannot dispatch tasks or alter project configuration.

When a project's catalog entry enables `permissions.conversation`, chat sends retrieved project text (approved Markdown, AGENTS.md and CLAUDE.md, recent history and plans) to the selected provider's service. For the planning chat, the CLI runs with no tools in an empty disposable repository and never receives a project path. Agent sessions and task runs are different: they run with tools, in trusted local mode or the optional isolated mode described below. Real calls also need a nonzero VF_MODEL_CALL_BUDGET. Model output can only produce a plan proposal. Strict schemas, the registered team and graph checks validate it, and it is never dispatched. `apply_changes` is typed `Literal[False]`. `agent_execution` became an operator boolean in Milestone C work (in progress, untested). It permits execution only in disposable workspace clones, and no catalog entry enables it. See [ORCHESTRATION.md](ORCHESTRATION.md) and [milestones/MILESTONE_C.md](milestones/MILESTONE_C.md). The secret filter covers knowledge and instruction files. C work also scans user messages and outgoing prompts (`chat.py`), but that scan has no tests yet. Codex's tool removal rests on help and feature-list evidence only. Claude's `--restricted --tools ""` was exercised in three approved chat calls. See [implementation status](IMPLEMENTATION.md) for knowledge limits and residual risks.

Single trusted Windows operator. Loopback only, trusted host filter, no CORS grants, WebSocket origin allowlist and no HTTP execution or configuration endpoints. Other local programs can read metadata. Never expose these development servers over a LAN or tunnel. React renders strings as text.

Pawns is registered for metadata only. The game index starts with selected sections and prunes VoidFoundry, dot directories and dependencies before descending. checked rejects anchored child paths, traversal, device names, streams, protected names, links and Windows reparse points. No game task can run or launch Void Foundry. Unknown tools, retry increases and relaxed approval settings fail validation. Do not grant execution by modifying prompts.

Native execution is an operator-only diagnostic in a freshly initialized empty D:/SoftwareEng/VoidFoundryWorkspaces/scratch/run-* Git repository. The application refuses existing game or app roots. No shell interpolation, inherited API keys or provider-generated flags. A gated isolated Python helper joins a Windows kill-on-close job before starting a CLI. Child output is bounded to 256 KiB per line and 2 MiB total. The consumer must drain or close the stream. Timeouts and cancellation are checked while consuming. Execution stderr is discarded. Probe output is reduced to version and auth state. Audit records omit message text, prompts and raw errors.

## Residual risks
Trusted binaries, local configuration, account state, Git templates, OS and PATH are part of the trust boundary. Job objects control lifetime, not file or network access. Read-only sandboxing can allow reads outside a working directory. Provider plugins, inherited policy, managed hooks and provider-owned session files need independent inspection before project use. No confidential content in smoke tests. A provider may send context to its service. No subscription or spend guarantee. Path checks cannot defeat concurrent replacement, hardlinks or all alternate aliases. Local database and logs have no extra encryption or tamper resistance. Keep project execution disabled until isolated workers, session ownership, durable approvals and credential boundaries are verified.

## Storage
Application source, npm installs, Python environment, SQLite and runtime artifacts live under VoidFoundry. var, dist, caches and dependencies are ignored. CLI-owned authentication, histories and configuration remain in the user profile under .codex, .claude and OS credential storage. Python and npm may use system temp and package caches. Initial installation used disposable Codex workspace caches. No runtime configuration points there. Never check in credentials or dump provider config.

Keep managed repositories disjoint from the platform and workspace root. See MULTI_PROJECT.md for project boundaries. Execution stays denied for all projects.


## Agent sessions and task execution (Milestones C and C.5)

Design in [AGENT_RUNTIME.md](AGENT_RUNTIME.md). Revised 2026-12-15: the operator's projects are personal, so there are two execution modes per project (`execution.mode`).

### Trusted local mode (default)

The operator accepts that agents run on Windows with their own tools and the operator's own Claude Code and Codex configuration, MCP servers and sign-ins. The protection is Git and human review, not isolation:

* Each session or task works in its own `git worktree` on its own branch (`vf/<id>`), created from a committed base, outside the repository folder. Parallel agents never share a checkout.
* Agents may commit to their own branch but never push; `git push` is denied in Claude Code permission rules and needs approval in Codex. Merging into a real branch is a human click or a manual merge.
* Bash `blocked_path` (T-BE-37): the Claude adapter allows a shell command that carries `blocked_path` only when that one path resolves inside the session workspace and is not protected or secret-looking. The check is advisory: it names one path, not everything the command touches, so the operator must read the whole command before allowing it.
* Codex runs with its native Windows `workspace-write` sandbox rooted at the worktree. Claude Code has no OS sandbox on native Windows; its commands follow permission prompts and the project's allow-list.
* Full-access modes (`bypassPermissions`, `danger-full-access`) exist only when the project catalog sets `allow_full_access: true`, and those sessions are marked.
* The review gate checks every branch diff (scope, protected files, credentials, size, links) and shows its findings before merge.
* Binary files (T-BE-36): the gate refuses binary content (`GP-FS-6 binary content`). The one exception, in local mode only, is a `.glb` that is a valid glTF 2.0 binary within 50 MiB (`assets.MAX_ASSET_BYTES`): it is kept as the finding `GP-ASSET-1 binary 3D asset: review required`, so the branch is `blocked` and merging needs the operator's `confirm`. A `.glb` with a bad header, a wrong declared length or over 50 MiB is refused with the reason (`GP-FS-6 invalid 3D asset: ...`). Path, protected-path, mode, symlink and file-count rules still apply to an accepted `.glb`; the text size limit does not. The gate diff, the patch hash and the change approval carry the full blob id of the file, never its bytes, so approval binds the exact content and a one-byte change makes it stale. A reviewer from another provider receives the path, size and blob id of a binary file, not its content.
* With `permissions.local_models_only`, VoidFoundry rejects cloud chat and analysis providers at catalog validation and requires a verified loopback route for runtime agents. The URL accepts only a literal loopback address and explicit port. The policy governs provider selection and launch configuration. Windows network access remains part of the trusted local boundary, so the operator verifies the agent's fallback behavior and the model server's configuration.
* Not protected: files outside the repository, git-ignored assets when `assets.mode` is `link`, uncommitted work in other checkouts, and anything the provider services receive. The Projects page says so, and link mode requires an asset-backup confirmation.

### Isolated mode (optional)

For untrusted code or content, or when nothing may leave the machine except provider traffic. Runtime core implemented and tested; `vf-worker` installed and passing 14 of 15 escape tests, parked until a project chooses this mode.

Agent execution is per-project and off by default. It needs `permissions.agent_execution` plus an operator `execution` policy listing at most 4 roles and their writable path classes. Plans and sessions can only narrow that scope.

In isolated mode the agent has its provider's real tools (read, search, edit, shell, tests), and the boundary is the worker, not the absence of tools:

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

Workbench merge gate (T-BE-34). For a project with a `validation` section, a workbench (human-driven) branch is change-approved and merged only with a passing validation of its exact current commit ("Validate this branch", `POST /sessions/{id}/validate`, stored in `validation_runs` with no execution) or, when validation is missing, an operator override recorded for that exact commit (`POST /sessions/{id}/validation-override`, table `validation_overrides`: session, commit, operator, reason of 1 to 500 characters screened for credentials, time). An override never replaces a failed or still-running validation, the cross-provider review that protected paths and large patches need (now enforced for workbench branches too), change approval or the merge. It is checked against the live branch tip at approval and at merge; any new commit voids it and the evidence (409 `validation_stale`). The audit log gets `branch.validate` and `merge.validation_override` (commit and reason length, not the reason). A failed run, including an environment error, blocks the override for that commit until a new run passes. After a server restart a validation that was running reads as missing. Projects without a `validation` profile still merge without this gate; Validate and the override both refuse with `no_profile`.

Change approval (Milestone D, local mode). A human approves a kept task or workbench branch through `POST /sessions/{id}/approval` behind the same header and origin guard. The request carries only the patch hash the operator was shown and an optional merge target. No route accepts provider output, and nothing a reviewer or agent writes can approve. The approval binds the branch tip, the sha256 of the branch diff against the session base, the base revision, the merge target and its tip, the policy hash and the profile version. Any change makes it stale, and merge and integration re-check it for projects with a `validation` section. Independent reviewers run in their own read-only Plan-mode worktree. Every request is denied, and the platform refuses the review if the worktree changed. Their output is schema-checked findings only, and any problem holds the branch. `apply_changes` stays `Literal[False]`. Merging remains the operator's explicit action. Merges and integration branches are written with compare-and-swap ref transactions on the approved commit and target tip. If another Git process moves the target, the write is refused and nothing changes. That holds for the ref transaction; if the target's checkout then cannot be updated (`read-tree` fails), the ref is put back by a second compare-and-swap, and if the target moved again in between, that swap-back is refused too and the error says the merge was not reverted (code `not_restored`). Rollback (`POST /integrations/{id}/revert`, same guard) builds `git revert -m 1` of the merge commit in a detached temporary worktree and moves the target the same way; it is refused, with the target unchanged, when the revert conflicts with later commits or the merge is no longer on the target. Automatic revert after a failed post-integration validation is an operator setting (`validation.revert_on_failure`, off by default). Escalations are resolved only by the operator (`POST /escalations/{id}/resolve`, same guard, a fixed decision set and an optional note that is refused if it contains a credential value); provider output cannot resolve one. Residual risk: blocking findings' evidence is another model's text and reaches the implementing agent. It is fenced, bounded and labelled as untrusted data, but that reduces prompt-injection exposure without preventing it. The write-scope, exit-gate, validation and integrity checks remain the enforcement.

The legacy tool-less mode (whole-file `vf-edits` proposals through the edit gateway: `execution.build_prompt`, `parse_output`, `apply_edits`) is called **restricted mode**. It remains as a restricted fallback and for tests, is marked as legacy in code, and is not extended (Milestone C0).

### Residual risks of isolated mode

* CLI sign-in tokens live inside the worker so the CLIs can run there. A process in the worker could read them; egress through the allowlist limits where they could be sent. Use a provider account appropriate for this risk.
* The worker shares the host kernel through WSL2. A WSL or kernel escape is outside what Void Foundry can test.
* Content the agent reads (project files, web pages if enabled, attachments) can contain prompt injection. The boundary limits the damage to the disposable workspace, a rejected patch and data sent to the provider.
* Provider CLIs change between versions. Versions are pinned in the worker and re-tested on upgrade.

## Dependency licence notes

`frontend/package-lock.json` carries no licence field for two packages, so their licence files were read in `node_modules` after `npm ci` (T-FIX-3, 2026-12-20). Both are permissive and need no action.

| Package | Version | Licence | Read from |
|---|---|---|---|
| `fuzzy` | 0.1.3 | MIT (Copyright (c) 2012 Matt York); `package.json` names no licence, the text is in the file | `node_modules/fuzzy/LICENSE-MIT` |
| `khroma` | 2.1.0 | MIT (Copyright (c) 2019-present Fabio Spampinato, Andrew Maney) | `node_modules/khroma/license` |
