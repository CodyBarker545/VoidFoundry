# Milestone C adapter fixtures

Both session.jsonl files are hand-authored synthetic messages. No provider transcript, project content, account, or model call was used. Replay supplies the worker status separately and inspects client writes. The startup checks below describe the installed Windows tools on 2026-12-15. Worker versions still require independent verification.

## Codex 0.130.0

Installed help for `codex app-server` lists stdio transport and schema generation. The feature list includes hooks, plugins and apps, which the adapter disables. Ran `codex app-server generate-json-schema --out backend/tests/fixtures/codex-0.130.0` and retained the aggregate `codex_app_server_protocol.schemas.json` (SHA-256 `c20155abe4e7b0e8c9f82665280ec6020ec16cddf0c105ad06bbb89b036f7cb8`). It includes both the protocol envelopes and v2 definitions. See the [app-server protocol](https://developers.openai.com/codex/app-server/).

Replay checks the method variants and required keys for both directions. The fixture covers a command decline and a single-item file approval after a patch update. File paths come from the correlated change list, including move destinations. Absent paths and broader grants are declined. The platform computes its own diff.

## Claude Code 2.1.347

Installed help lists `-p`, stream-json input and output, verbose and partial messages, permission prompt tool, permission mode, settings and setting sources, strict MCP config, model, session ID, resume and fork. Control messages travel over stdio through the worker. No SDK spawn path runs on the host.

The synthetic stream follows AssistantMessage, ToolUseBlock, StreamEvent, ResultMessage and the SDK control request and response types. References read on 2026-12-15 with SHA-256 for reproducibility

* [Message types](https://github.com/anthropics/claude-agent-sdk-python/blob/main/src/claude_agent_sdk/types.py) — `839283ee700a41a7597e9d5f23b195ec57fd7672fac15a4a4169e424b120d81f`
* [Control requests](https://github.com/anthropics/claude-agent-sdk-python/blob/main/src/claude_agent_sdk/_internal/query.py) — `fc45629f985bed62457d37c5a90d0483f1256fc21a7447db0bf447d7f1827e77`
* [Permission replies](https://github.com/anthropics/claude-agent-sdk-python/blob/main/src/claude_agent_sdk/_internal/permissions.py) — `1b9b5e87e0531e7011716cb44c3b1f6d5fcce89f77aa07ee76e313990c46c8c1`
* [Subprocess transport](https://github.com/anthropics/claude-agent-sdk-python/blob/main/src/claude_agent_sdk/_internal/transport/subprocess_cli.py) — `4a624ffbb8e4540482c5c8150af59d31a01981dee7d7c34c485c2dc71d743ae8`

## Verification boundary

Run `python -m pytest backend/tests/test_adapters.py backend/tests/test_session_dispatch.py -q` with the repository test settings. Approval audit events, checkpoints and session end belong to SessionManager. Its mock integration covers them. Only Claude accepts prevalidated image blocks here. Real launch requires worker isolation, root-verified sandbox and platform settings, escape checks, proxy and matching CLI version. Repeat help, schema and replay checks on version changes before a separately approved worker smoke.
