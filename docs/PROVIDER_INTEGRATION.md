# Provider integration

## Installed environment
Windows x64. Python 3.13.7 via python (the py launcher failed discovery), uv 0.13.1, Node 20.17.0, npm 11.10.1, Git 2.46.2, .NET 10.0.402, ripgrep 15.2.0. The installed Codex npm shim resolves to a native CLI. Claude Desktop was present but no Claude Code CLI was on PATH. The pinned project installation supplies it.

## Manual Claude sign-in
From the VoidFoundry root run the following yourself and complete the browser flow. Keep all codes and account information private.

~~~powershell
.\tools\node_modules\.bin\claude.cmd auth login
~~~

Return to Foundry and refresh provider status after signing in. If Codex later reports signed out, run codex login manually. Account access, API entitlements, limits and charges are independent questions. No API key configuration is required by this application.

## Evidence and protocol
- Codex CLI 0.130.0 returned a valid version and positive login status. Inspected exec and exec resume help, including parent flags with resume. Use stdin, JSONL, read-only sandbox and ignore-user-config. Normalize thread.started, agent_message item completion, turn completion and errors. The last message supplies the final text. Explicit UUID continuation only.
- Claude Code 2.1.347 reported an authenticated Claude.ai subscription and no API key source at verification. Inspected --help and auth status --help. Use print mode, verbose stream-json, restricted mode, empty tools, dontAsk, strict MCP, disabled slash commands and empty setting sources. Normalize system init, assistant text, and success or error result. Resume by explicit UUID. The CLI budget option is an additional limit, not a billing guarantee.
- Available means the executable reported a recognized version. Auth is reduced to a category. Capabilities describe the adapter contract. Live session continuation remains unverified. Real output can differ. Missing usage stays absent. Unknown typed notifications are ignored. Malformed JSON, missing terminal events and nonzero exits fail closed.
- Mock always runs locally. No fabricated session or token counts.

Only explicitly approved disposable diagnostics can use the real entry point. See TESTING.md. Review installed help after upgrades. References include [OpenAI non-interactive mode](https://developers.openai.com/codex/noninteractive/) and [Anthropic CLI reference](https://code.claude.com/docs/en/cli-reference).

Codex 0.178 is installed but the adapter is verified only against 0.130.0. Help-only evidence, what happens at startup and the human-approved re-verification command (`python -m backend.app.codex_reverify prepare` then `record`, one real session, no retries) are in [CODEX_0178_NOTES.md](CODEX_0178_NOTES.md).


## Phase 1 live verification, 2026-12-15

Both account probes indicated subscription login. Codex reported ChatGPT login and Claude reported Claude.ai login with subscription metadata. The subprocess environment excludes API key variables. This verifies account selection, not billing, quota or charges.

Claude Code returned OK within the 30-second deadline. The audit contained started, session, message and completed, plus a UUID matching the provider session and reported usage. The working tree remained empty.

Codex startup was denied by the enclosing Windows sandbox three times before a session was emitted, including attempts with ephemeral sessions and narrower writable runtime paths. Once the CLI could initialize its normal home, a 30-second run emitted started, session and timed_out. A separate one-off 60-second diagnostic emitted started, session and failed with the protocol category. Both session UUIDs matched the corresponding execution records. Neither produced a verified message. No raw output or credentials were retained. The category alone cannot distinguish malformed data from unexpected event ordering or a missing terminal frame. Keep real project dispatch disabled. Next diagnostic should record bounded, allowlisted frame types and parse failure reasons without raw content, then add fixtures before another authorized model call.

Automated verification passed 33 backend and 2 frontend tests. Migration check and production build passed. Controlled local child processes covered timeout, cancellation and descendant cleanup. No game task, model-driven tool grant or session continuation was requested.


## Session protocols

Adopted 2026-12-15 ([AGENT_RUNTIME.md §4](AGENT_RUNTIME.md#4-provider-adapters)). In trusted local mode (default) the adapters drive your installed Windows CLIs with your own sign-ins, settings and MCP servers, one process per session with the session's worktree as working directory. In the optional isolated mode, pinned copies inside `vf-worker` are used, signed in there by the operator.

- **Claude Code**: `claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages`, using the Agent SDK control protocol for interrupt, permission prompts and mode or model changes. Streaming input is how images are attached. Since June 15, 2026, Agent SDK and `claude -p` usage on subscription plans draws from a separate monthly Agent SDK credit. Native sandbox enabled with `failIfUnavailable`.
- **Codex**: `codex app-server` over stdio JSONL (JSON-RPC 2.0 without the header), with server-to-client approval requests for commands and file changes. Generate the schema for the pinned version with `codex app-server generate-json-schema` and keep it with the adapter fixtures. Sandbox `workspace-write`.
- The current flags above (tool-less `-p` and `exec --json`) remain for the planning chat and diagnostics.

## Codex board tool and image input

Evidence (no model call): `codex --version` -> `codex-cli 0.178.0`; `codex app-server generate-json-schema --out <dir under VoidFoundryWorkspaces>`.

- **Registration.** Local Codex CLI 0.178.0 sessions register `show_on_board` and `show_comparison` as client-owned dynamic tools under `void_foundry_board`. The experimental interface is enabled at initialize. New threads carry the registration, and resume restores it on this CLI. Start a new session to use these tools if the original thread was created before registration.
- **Request handling.** Foundry checks the active thread and turn, namespace, tool name, call ID and validated arguments before acknowledging a dynamic call. Generic MCP elicitation remains refused. Claude Code continues to use its existing board MCP route.
- **Recording.** Foundry emits `board.posted` after a matching successful completion. Invalid, cancelled, duplicated or mismatched calls produce no card. Automatic checkpoint cards use their existing pipeline.
- **Images.** `UserInput` offers `image` (`url` or `fileId`) and `localImage` (`path`). `CodexAdapter.attach` has Claude's limits (png/jpeg/webp/gif, 4 images, 512 KiB total) and each image goes in `turn/start` `input` as `{"type":"image","url":"data:<type>;base64,..."}`. No file is written, so there is no temp directory to clean up and no path is passed. Images are cleared when the turn ends, fails or is closed. The Codex adapter checks the serialized request size before taking a model call from the budget.
- **Live evidence.** Codex CLI 0.178.0 and gpt-6.2-sol completed two approved synthetic turns in Plan mode. The first emitted the expected note. After resume on the same thread, the second emitted the expected comparison. Adapters still use the 0.130.0 baseline fixtures for the general protocol.
