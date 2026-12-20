# Codex CLI 0.178 groundwork

> Historical record. See [the documentation index](README.md) for current guidance.

Written 2026-12-17 (T-BE-31). Nothing here called a model. The only Codex commands run were `codex --version`, `codex --help`, `codex app-server --help`, `codex features --help` and `codex exec --help`. The adapter (`backend/app/adapters/codex.py`) is unchanged and still verified only against 0.130.0 (`version = "0.130.0"`, `codex.py:72`).

## Which Codex the application resolves

`local.resolve_cli("codex")` (`backend/app/local.py:120-132`, which asks `providers.CLI` at `providers.py:183-201`) resolves to:

`C:\Users\<user>\AppData\Roaming\npm\node_modules\@openai\codex\node_modules\@openai\codex-win32-x64\vendor\x86_64-pc-windows-msvc\bin\codex.exe`

`--version` prints `codex-cli 0.178.0`. The npm package moved its executable from `vendor/<target>/codex/` (0.130) to `vendor/<target>/bin/` (0.178); `providers.py:193-199` already looks in both places, newest layout first, and `VF_CODEX_EXE` overrides it. The version line matches the pattern `providers.py` uses (`codex-cli X.Y.Z`).

## What the adapter uses, and what 0.178 help says

Only the first row applies in local mode (the mode Foundry uses on Windows). The `--disable` flags are added only for isolated (non-local) sessions (`codex.py:113-115`).

| Adapter use | Where | 0.178 help | Status |
|---|---|---|---|
| `codex app-server` subcommand | `codex.py:112` | `app-server  [experimental] Run the app server or related tooling` (listed under Commands of `codex --help`) | present, still marked experimental |
| `--listen stdio://` | `codex.py:112` | `--listen <URL>  Transport endpoint URL. Supported values: `stdio://` (default), `unix://`, `unix://PATH`, `ws://IP:PORT`, `off`  [default: stdio://]` and `--stdio  Use stdio as the transport (equivalent to `--listen stdio://`)` | present; `stdio://` is now also the default |
| `--disable <FEATURE>` (isolated mode: `hooks`, `plugins`, `apps`) | `codex.py:115` | `--disable <FEATURE>  Disable a feature (repeatable)` on `codex`, `codex app-server`, `codex exec` and `codex features` | flag present; the help does not list feature names, so `hooks`, `plugins` and `apps` still being valid feature names is unverified (see below) |

Nothing the adapter uses is gone or renamed, so there is no adapter blocker from help evidence.

### Exact help excerpts

`codex app-server --help` (usage, commands and the two transport flags; the rest is WebSocket auth, startup and analytics options the adapter does not use):

```
[experimental] Run the app server or related tooling

Usage: codex app-server [OPTIONS] [COMMAND]

Commands:
  daemon                Manage the local app-server daemon
  proxy                 Proxy stdio bytes to the running app-server control socket
  generate-ts           [experimental] Generate TypeScript bindings for the app server protocol
  generate-json-schema  [experimental] Generate JSON Schema for the app server protocol
  help                  Print this message or the help of the given subcommand(s)

Options:
      --enable <FEATURE>
          Enable a feature (repeatable)
      --disable <FEATURE>
          Disable a feature (repeatable)
      --listen <URL>
          Transport endpoint URL. Supported values: `stdio://` (default), `unix://`, `unix://PATH`,
          `ws://IP:PORT`, `off`
          [default: stdio://]
      --stdio
          Use stdio as the transport (equivalent to `--listen stdio://`)
```

`codex features --help` lists `list`, `enable`, `disable` subcommands ("List known features with their stage and effective state") but no feature names. `codex exec --help` and `codex --help` show `-c/--config` as "Deprecated. Override a legacy configuration key", `-s/--sandbox`, `-a/--ask-for-approval` (`on-request`, `never`), `--strict-config`, `-m/--model`. The adapter passes none of these on the command line; sandbox, approval policy and model travel in the `thread/start` request.

## What changed in 0.178 that touches us

* New in `app-server`: `daemon`, `proxy`, `--startup-sign-out`, `--startup-oauth`, `--print-startup-config`, WebSocket auth flags, `--code-mode-host`, `--analytics-default-enabled`. The adapter uses none of them. `--print-startup-config` ("Validate configuration and print requirements as JSON without starting the app server") looks like a no-model way to validate a configuration; it was not run (only `--help` flags were allowed).
* `-c/--config` is now documented as deprecated. The adapter does not use it.
* `--approve-for-me` and `--dangerously-bypass-hook-trust` exist on the interactive command. Not used, and nothing here enables them.
* `codex app-server generate-json-schema` and `generate-ts` still exist. They are offline commands, not model calls. The repository's fixture schema is from 0.130.0 (`backend/tests/fixtures/codex-0.130.0/`); regenerating the schema from 0.178 into a scratch folder and diffing it against that file is the cheapest way to see protocol changes before any session. This was not run (outside the allowed flags); it needs the human's yes and a scratch output folder, never the fixtures folder.

## What the help cannot tell us (unknown until a real session)

1. The app-server JSON-RPC protocol itself: the `initialize`, `thread/start`, `turn/start` request and reply shapes; the notification names and fields (`turn/started`, `turn/completed`, `item/*`, `thread/tokenUsage/updated`, `error` with `willRetry`); the approval request shapes (`item/commandExecution/requestApproval`, `item/fileChange/requestApproval`); the `thread/fork` and `thread/resume` methods; the `codexErrorInfo` error shape.
2. The fields the adapter requires in the `thread/start` reply (`codex.py:122-134`): `reply["sandbox"]`, `reply["thread"]["cliVersion"]`, `cwd`, `approvalPolicy`, `approvalsReviewer`, `sandbox.type`, `sandbox.writableRoots`, `model`, `thread.id`. A missing or renamed field raises, which aborts the session (`codex.py:144-146`).
3. Whether `hooks`, `plugins` and `apps` are still valid feature names for `--disable` in 0.178 (isolated mode only). `codex features list` would show them but was not run. It matters only for the isolated worker path, which also requires the worker's recorded version to equal the adapter's (see below).
4. Whether `thread/start` with `approvalsReviewer: "user"` and `config: {"web_search": "disabled"}` is still accepted.

## What happens today when 0.178 starts (code reading only)

* Local mode (Foundry on Windows; `ctx.local` true). The adapter does not refuse. `wire.py:115-119` only requires a local worker. `codex.py:125-130` checks the reply fields listed above but does not compare the version: "Your installed Codex: network is normal, the version is recorded, not pinned". After a good reply it emits `session.cli` with `version=0.178.0`, `verified=False`, `fixture_version=0.130.0` (`codex.py:141-143`). If the 0.178 protocol or reply shape differs from what the adapter expects, `require(...)`, a `KeyError` or a `TypeError` is raised inside `start`, the process is aborted (`codex.py:144-146`) and the session ends in an error before any turn runs. The failure shows as an error, not a clear version message.
* Isolated mode (`ctx.local` false). The adapter refuses twice: `wire.py:120-123` raises `WorkerUnavailable("provider isolation or version unverified")` unless the worker status reports `versions["codex"] == "0.130.0"` and the isolation checks pass, and `codex.py:132` requires `cliVersion == "0.130.0"` in the reply.
* Doctor and Settings. `doctor.py:187-189` reports a WARN "codex 0.178.0, adapter verified 0.130.0" with the fix "install the verified version or re-verify the adapter". `providers.py:222-228` records the version and treats `codex-cli 0.178.0` as available. Nothing blocks.
* Net: the human decision is whether to let a local-mode session run against an unverified 0.178 (it records `verified=False` and works only if the protocol still matches), or to run the re-verification below first.

## What the real run does and does not protect (read before approving)

* "workspace-write + on-request" still lets sandboxed commands run without approval. They can read the whole disk; writes are limited to the repo, CODEX_HOME and temp roots.
* Local mode loads your own Codex configuration, so MCP servers, hooks and plugins may start. The reverify command does not pass `--disable` (the adapter does not either in local mode).
* The 0.178 Windows sandbox is unverified. Before sending any turn, `record` checks the `thread/start` reply the way the adapter does in local mode (`codex.py:125-130`): `cwd` is the repository, `approvalPolicy` is `on-request`, `approvalsReviewer` is `user`, `sandbox.type` is `workspaceWrite`, and every `writableRoots` entry is the repository or inside CODEX_HOME. A mismatch or a missing field stops the run with `stop_reason: settings_mismatch`, sends no `turn/start` (so no model call), and still writes the candidate, the client writes and `result.json`. This catches a sandbox downgrade, not a bug inside the sandbox.
* The Codex process is started with `local.LocalProcess` (the helper Foundry's local worker uses, `local.py:135-165`): a Windows job object with KILL_ON_JOB_CLOSE, so closing it kills the CLI and anything it started. The CLI environment is `local_env()` (billing keys and `VF_*` removed).
* The candidate, the client writes and `result.json` are written in `finally` blocks, so an unexpected exception keeps what was streamed (`stop_reason: unexpected_error`).
* After the run the candidate is scanned with `secretscan.find_secret`. If anything matches, `result.json` records `secret_scan` (a line count, never the match) and `secret_warning`, and the command prints "secret-like content found; redact before sharing". A clean scan is not proof that the candidate is safe to share.

## Re-verification procedure (needs the human's yes; not run)

`backend/app/codex_reverify.py` is the operator command. Modeled on `compare.py`.

1. `python -m backend.app.codex_reverify prepare --model <id> --timeout-seconds <s>` (no model call). It builds a disposable synthetic repository under `VoidFoundryWorkspaces\benchmarks\codex-reverify-<random>` with a fixed identity and dates, resolves the Codex executable Foundry uses, runs `--version` only, and writes `plan.json`. It prints the model id, the call limit (always 1: one session, one turn), the timeout, the CLI path and version (and whether it equals the adapter's verified version), the exact argv (`... app-server --listen stdio://`, as `codex.py:112` builds it in local mode), the JSON-RPC requests it will send, the prompt, the output files and the plan hash.
2. Review the plan. Set `VF_MODEL_CALL_BUDGET=1` in that shell only.
3. `python -m backend.app.codex_reverify record --plan <plan.json> --confirm <hash> --allow-real`. It refuses unless the plan still matches its hash, `--confirm` equals the hash, `--allow-real` is given, `VF_MODEL_CALL_BUDGET` is at least the call limit, the repository fingerprint, argv, requests and CLI path/version are unchanged, and `record.lock` (created exclusively) does not exist. It then runs one app-server session with one turn, declines every server request (it never approves work), and does not retry. The raw server stream goes to `fixture-candidate.jsonl` and the client writes to `client-writes.jsonl` in the plan folder; `result.json` holds only counts, method names, the stop reason and the thread's `cliVersion`. Nothing is written under `backend/tests/fixtures`.
4. A human reviews the candidate (it may contain local paths and the account's `userAgent`), redacts it, and decides whether to add `backend/tests/fixtures/codex-0.178.0/` and bump `CodexAdapter.version` in a separate, reviewed change.
5. `python -m backend.app.codex_reverify clean --plan <plan.json>` removes the plan folder (marker-guarded).

Tests use a fake `.py` CLI only (`backend/tests/test_codex_reverify.py`); the real CLI is never started by tests.
