# Security boundary

## Local operator and project authority

Void Foundry is for a single trusted Windows operator on loopback. Host and origin checks, the local API header, and the WebSocket origin allowlist constrain access from other browser origins. Local processes can impersonate the operator. Keep the app off LAN interfaces and tunnels. Project data, transcripts and uploads are stored locally without additional encryption. Provider calls can send session context to the provider.

The operator controls the catalog, allowed providers and execution settings. Link/New registration is an operator-confirmed write and can grant conversation, planning and agent execution to a new project. The preview is read-only and binds the registration to the inspected settings and intended first-commit contents. Change an existing project's execution grant through the operator-owned catalog. Readiness reports checks and does not grant permissions. Model output has no authority to register projects, change permissions or grant review, merge or escalation approval. A nonzero model budget is needed for real calls. [Project setup](MULTI_PROJECT.md)

## Trusted local execution

Worktrees separate checkouts and give sessions their own branches. Windows paths outside the worktree, provider settings and plugins, sign-ins, Git configuration and linked assets remain part of the local trust boundary. Claude and Codex have different tool and sandbox behavior. Job objects limit process lifetime. The optional isolated worker is deferred for normal use. Its earlier test evidence and requirements are recorded separately. [Runtime contracts](AGENT_RUNTIME.md)

A push needs the operator. In a human-driven local session, a recognised push that asks for approval shows a card with the exact command, every time, and runs only on "Allow once"; no session grant answers it. Task, review and isolated sessions and unattended runs (benchmarks and comparisons) refuse pushes, as does a request whose Allow could not be honoured (Plan mode, over-long or secret-shaped command, wrong folder, wider permissions). The platform has no push action of its own.

Known limits. The card depends on the push being recognised and on the provider asking:

* Detection is by command text and is incomplete, as documented by strict expected failures in `backend/tests/test_local.py`. A push hidden in a script, or by the four tricks listed there, gets no push card. In Auto or Full it may run without asking, and in Ask it shows an ordinary command card if the provider asks. No structural guard is planned (human decision, 2026-12-21).
* Claude: in Plan, Ask and Auto, local sessions add `permissions.ask` rules for `git push` and `git -C <dir> push`, so the CLI asks even where your own rules allow the command. A recognised push written another way (a full path to Git, `git -c ...`) can still be allowed by your own allow rules without a card. Full mode keeps deny rules.
* Codex: Foundry can only show a card for a request Codex sends. Full mode sends none, so a push runs without asking. In Auto, Codex decides when to ask, so a push its sandbox and your Codex configuration permit may run without asking. A `prefix_rule` in your Codex rules (`~/.codex/rules`) that allows `git push` runs it outside the sandbox without asking in any mode, so no card appears. Remove such a rule to be asked.

Treat the checks as defense in depth and read the full command before granting any shell approval. A Claude `blocked_path` check covers the named path only.

Full-access modes require an explicit catalog grant and are marked in the UI. Link-mode assets require a backup confirmation because writes can affect shared files. A local-model-only project requires a verified loopback route for its runtime agent. The operating system and provider configuration remain responsible for network behavior.

## Board files and tools

Board reads are scoped to a project and session. Repository file views resolve known revisions and checked paths to Git blobs with size caps. Uploads are type-checked and bounded by per-file and per-board limits. The upload store uses content hashes, and serving an upload requires a reference from the requested board. Active formats are restricted. File responses use constrained content types and security headers, and the Word viewer sanitizes generated HTML.

The built-in Claude MCP and Codex client-owned tools can post output to their own session board. These tools grant no shell or repository permissions. Codex generic MCP elicitation requests are refused because the CLI does not identify the call item. See the [provider protocol and verification limits](PROVIDER_INTEGRATION.md#codex-board-tool-and-image-input). Keep in mind the open review findings in [TICKETS](TICKETS.md). Commands, file changes and other approvals follow the applicable session policy.

## Validation, review and integration

The exit gate checks branch changes for path scope, protected content, credentials, links and size. Binary content is generally refused. A valid local GLB up to 50 MiB can be held for explicit operator review, with approval bound to its blob ID.

Workbench merge gate (T-BE-34). For a project with a `validation` section, a workbench (human-driven) branch is change-approved and merged only with a passing validation of its exact current commit ("Validate this branch", `POST /sessions/{id}/validate`, stored in `validation_runs` with no execution) or, when validation is missing, an operator override recorded for that exact commit (`POST /sessions/{id}/validation-override`, table `validation_overrides`: session, commit, operator, reason of 1 to 500 characters screened for credentials, time). An override never replaces a failed or still-running validation, the cross-provider review that protected paths and large patches need (now enforced for workbench branches too), change approval or the merge. It is checked against the live branch tip at approval and at merge; any new commit voids it and the evidence (409 `validation_stale`). The audit log gets `branch.validate` and `merge.validation_override` (commit and reason length, not the reason). A failed run, including an environment error, blocks the override for that commit until a new run passes. After a server restart a validation that was running reads as missing. Projects without a `validation` profile still merge without this gate; Validate and the override both refuse with `no_profile`.

Change approval (Milestone D, local mode). A human approves a kept task or workbench branch through `POST /sessions/{id}/approval` behind the same header and origin guard. The request carries only the patch hash the operator was shown and an optional merge target. No route accepts provider output, and nothing a reviewer or agent writes can approve. The approval binds the branch tip, the sha256 of the branch diff against the session base, the base revision, the merge target and its tip, the policy hash and the profile version. Any change makes it stale, and the merge and integration flows re-check the applicable approval. Independent reviewers run in their own read-only Plan-mode worktree. Every request is denied, and the platform refuses the review if the worktree changed. Their output is schema-checked findings only, and any problem holds the branch. `apply_changes` stays `Literal[False]`. Merging remains the operator's explicit action. Merges and integration branches are written with compare-and-swap ref transactions on the approved commit and target tip. If another Git process moves the target, the write is refused and nothing changes. That holds for the ref transaction; if the target's checkout then cannot be updated (`read-tree` fails), the ref is put back by a second compare-and-swap, and if the target moved again in between, that swap-back is refused too and the error says the merge was not reverted (code `not_restored`). Rollback (`POST /integrations/{id}/revert`, same guard) builds `git revert -m 1` of the merge commit in a detached temporary worktree and moves the target the same way; it is refused, with the target unchanged, when the revert conflicts with later commits or the merge is no longer on the target. Automatic revert after a failed post-integration validation is an operator setting (`validation.revert_on_failure`, off by default). Escalations are resolved only by the operator (`POST /escalations/{id}/resolve`, same guard, a fixed decision set and an optional note that is refused if it contains a credential value); provider output cannot resolve one. Residual risk: blocking findings' evidence is another model's text and reaches the implementing agent. It is fenced, bounded and labelled as untrusted data, but that reduces prompt-injection exposure without preventing it. The write-scope, exit-gate, validation and integrity checks remain the enforcement.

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
