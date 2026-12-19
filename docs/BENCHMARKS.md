# Token benchmarks

Token efficiency is an architectural requirement: Void Foundry should add as little as possible on top of the native coding agents. This file records measurements, the method behind them, and what changed as a result. Raw prompts, model output and CLI streams are never recorded here.

## Supervised native vs Foundry comparison

One small synthetic task (`backend/benchmarks/compare-task.json`, the evaluation suite format, one task), one exact model, one starting commit, two separate disposable copies: Claude Code run natively in copy A, then the same task through Foundry's single-agent session in copy B. Operator command only (`python -m backend.app.compare`), no route. Written by T-BE-24; `prepare` never calls a model. 2026-12-19 correction: it **has been run once against a real model** (see "Result: one sample" below); the earlier text here, "not yet run against a real model", was out of date.

**Result: one sample (BENCH-prepare-1, BENCH-launch-1, BENCH-clean-1).** Recorded 2026-12-19 from the run files in `VoidFoundryWorkspaces\runs\BENCH-*.json/.log/.err` only. This is one sample on one tiny task; **no conclusion is drawn from it**.

| Item | What the run files show |
|---|---|
| Date | `prepare` 2026-12-17 22:16:35 to 22:16:48 (exit 0). `launch` 2026-12-17 22:18:17 to 22:18:48 (exit 0, one launch, no retry). `clean` 2026-12-18 13:55:43 to 13:55:46 (exit 0). The real run was on 2026-12-17, not 2026-12-18 |
| Provider and model | Claude Code 2.1.347 (adapter-verified), model `claude-sonnet-5-5` |
| Limits | `--max-turns 20` on both sides; Foundry budget 20 units; 900 s timeout per side; the launch deadline field was 40 minutes |
| Task | `fix_slugify` (hash `8eb9faa7bf9ad9cd`), start commit `4a5d238351bc8ec6056e3f89f7d9f082930d7281`, plan `compare-be2b9ffe` |
| Native result | verified, total 14.661 s, stop completed, 1 file changed |
| Foundry result | verified, total 14.079 s, stop completed, 1 file changed |
| Cost, turns or requests, tokens, gate findings, diffs | not recorded in the surviving run files. `launch` printed only the two result lines and the report path; `report.md` and `report.json` were deleted when `clean` removed the plan folder on 2026-12-18. `TICKETS.md` (Benchmark plan row) quotes figures (cli cost 0.156 and 0.171 USD, 3 turns or requests each, output 431 and 704 tokens, 0 gate findings) that came from that report; they cannot be re-checked from the files |
| Errors | `BENCH-*.err` files are all empty (0 bytes) |

Method notes that apply to this sample: the two sides are not identical (see the asymmetries above), the times include start-up and the check scripts, and the real-call check was supervised by the human.

**Prepare** (calls no model):

    python -m backend.app.compare prepare --task backend/benchmarks/compare-task.json --model <exact model id> --max-model-calls N --timeout-seconds S [--database PATH]

It builds the repository once with a fixed identity and date (the same files always give the same commit sha), makes two clones without a remote under `VoidFoundryWorkspaces\benchmarks\compare-<random>`, resolves the Claude Code executable Foundry's worker uses (`local.resolve_cli`: `VF_CLAUDE_EXE`, else `tools/node_modules`) and its `--version`, refuses unless that is the adapter's verified version (2.1.347), creates a migrated database inside the plan folder (unless you name one; the app database is refused) and writes `plan.json`.

**What the human must approve before launch** (all printed by `prepare`): model id; call limit (`--max-turns N` on both sides, plus Foundry's budget of N units); timeout per side; the `VF_MODEL_CALL_BUDGET` needed; CLI path and version; auth source (the operator's own Claude login and settings, billing keys and `VF_*` removed from both processes); both full command lines; the permission statement; the asymmetries; the database path; the plan hash; both copy paths; the start commit; what `clean` leaves behind; no retries; one sample. Nothing launches without `--confirm <plan hash>`.

**Launch** (the first and only real step):

    set VF_MODEL_CALL_BUDGET=<at least the call limit>
    python -m backend.app.compare launch --plan PLAN.json --confirm <plan hash> --allow-real

It refuses a wrong hash or an edited plan, a missing or malformed plan field, a missing `--allow-real`, a budget below the plan's limit, command lines that do not match the plan's model, limit and CLI path, a changed executable or version, a changed task file, the app database, an existing `launched.lock` or report, or either copy changed since prepare (head, working tree, refs). It creates `launched.lock` exclusively before anything runs, so a crashed launch or two launches at once cannot run again. It runs native first, then Foundry, each exactly once with no automatic retry; a failure is recorded as that side's result.

* Native: `claude -p --output-format stream-json --verbose --model <id> --permission-mode acceptEdits --max-turns <N> --settings {"permissions":{"deny":[git push rules]}}`, task prompt on standard input, copy A as working folder, output kept in `native-stream.jsonl` (never printed).
* Foundry: `claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages --permission-prompt-tool stdio --permission-mode acceptEdits --settings ... --model <id> --session-id <uuid> --max-turns <N>`: the adapter's own argv plus `--max-turns` from `CappedClaudeAdapter` in `compare.py` (a test checks the plan's template against the adapter). One human-driven auto-mode session; `SupervisedSessionManager` in `evaluation.py` allows edit requests and denies every other request at once.
* Permission statement (both sides): edits accepted; requests the CLI does not auto-allow are denied; the CLI may auto-allow read-only tools and any allow rules in the operator's `~/.claude` settings. Git push is denied on both.
* `--max-turns` counts agentic turns, not API requests, and does not cover auxiliary small-model calls. It is the same value on both sides.
* Not identical: Foundry also has a Budget of one unit per turn sent (this run sends one turn); Foundry applies an exit gate (edits outside `src/**` are findings), native has none; Foundry's time includes worktree creation, propose and the gate, native's includes its commit; native can show verified after a timeout because the checks run on what it had changed when it was killed (the report says so).

**Read the result**: `report.md` (short) and `report.json` next to the plan. Per side: verified or "not verified", seconds to a verified result (total, including start-up, propose and the check scripts), stop reason (Foundry: the failing reason), calls (native: the CLI's `num_turns`; Foundry: budget units), `--max-turns`, reported usage (absent stays "not reported", nothing is estimated), the diff against the start commit (capped at 60,000 characters) and the checks. Foundry also lists its exit-gate findings, with a note when it failed only on findings. The two diffs are compared for equality; "faster" is named only when both sides verified. One run is one sample: do not conclude from it.

**Clean**: `python -m backend.app.compare clean --plan PLAN.json` deletes only the plan's `compare-*` folder (both copies, source, stream, database if inside it, plan, report, lock) and only if it is a real folder under the workspaces folder holding the tool's marker file. It prints what it leaves: the Foundry worktree under the workspaces worktrees folder (use Foundry's Resources cleanup) and the session and project rows when the database was not inside the plan folder.

**Tests only**: `--test-fake` (prepare and launch) allows `--cli-path` to a fake `.py` script (an executable is refused) and runs the Foundry side on the mock adapter, which records the `--max-turns` the real adapter would append.

## 2026-12-16 · First real parallel run: Claude Code and Codex together (local mode)

Operator-approved, one synthetic repository, budget capped at 4 model calls (all 4 used). Planning was a scripted Main Chat reply (no model call). Two independent tasks, Ask mode, concurrency 2: `cooldown` (gameplay_engineer → Claude Code 2.1.347) adds `cooldown_remaining()` to `src/taunt.py`; `taunt_tests` (qa_engineer → Codex 0.178.0, `gpt-6.2-sol`) adds `tests/test_taunt.py`. Commands are denied in task runs; edits are answered by the task contract.

| Task | Provider | Outcome | Requests | Uncached in | Cache write | Cache read | Output | CLI cost |
|---|---|---|---|---|---|---|---|---|
| taunt_tests | Codex | proposed, 0 findings, 1 file | unavailable | 21,110 | unavailable | 77,255 | 705 (9 reasoning) | unavailable (ChatGPT plan) |
| cooldown (attempt 1) | Claude | failed at start: no reply to `initialize`, ~2 min, no model call | 0 | 0 | 0 | 0 | 0 | none |
| cooldown (attempt 2) | Claude | failed: empty `thinking_delta` rejected as `protocol` after its edit | not recorded | not recorded | not recorded | not recorded | not recorded | not recorded |
| cooldown (attempt 3) | Claude | failed: same cause, now diagnosed | not recorded | not recorded | not recorded | not recorded | not recorded | not recorded |
| cooldown (plan v2) | Claude | proposed, 0 findings, 1 file | 3 | 6 | 13,290 | 70,736 | 932 | $0.139 |

Both tasks ran at the same time on separate branches. Each made a live file-change approval request that the task contract allowed. Both branches were merged into the synthetic `main` (`--no-ff`, no conflicts; Claude's through the Run view's Merge button), and Codex's tests pass against Claude's code. Failed turns record no usage (the CLI reports it only in its final result), so the Claude spend on attempts 2 and 3 is unknown; Claude's own estimate for the successful turn was $0.139.

Findings: (1) Claude streams empty `thinking_delta` chunks when its reasoning is redacted or summarized; the adapter rejected empty strings and killed the turn. Fixed (empty stream chunks are skipped, non-strings still fail closed). This was the intermittent `protocol` failure of the 2026-12-15 benchmark. (2) `turn.failed` now records the exception type, the adapter file and line, and the message's type and subtype (never content). (3) One Claude start hung before answering `initialize`; it did not reproduce in isolation or with a simultaneous Codex start. Open. (4) Codex 0.178.0 moved its executable within the npm package; Void Foundry now finds both layouts.

## 2026-12-15 · Claude Code and Codex, native CLI vs Void Foundry local mode

### Method

* **Task:** "Implement greet(name) in src/greet.py so it returns 'Hello, <name>!'. Do not run any commands."
* **Repository:** a new synthetic Git repository per run: `AGENTS.md`, `src/greet.py` (stub), `tests/test_greet.py`. Created under `VoidFoundryWorkspaces\scratch`, deleted afterwards.
* **Executables:** the same Claude Code 2.1.347 (`tools/node_modules`) and Codex 0.130.0 for both routes.
* **Configuration:** the operator's own settings, sign-in, model and MCP servers for both routes, with the same environment (billing keys removed).
* **Permissions:** Claude `acceptEdits` plus the push deny rule on both routes. Codex native `exec --sandbox workspace-write` cannot ask for approval; through Void Foundry it is `workspace-write` with `on-request`, and the harness denied every request.
* **Void Foundry route:** a human-driven local session (`SessionManager`, `driver="human"`, mode `auto`) in a worktree, then Propose and discard.
* **Instruments:** harness `bench.py` (operator scratchpad, not in the repository) parses usage from the CLI's own output. Claude Code's local `/context` command, which makes no generation call, gave the prefix breakdown.
* **Sample size:** one run per cell. Prompt caching makes cache writes and reads depend on what ran in the minutes before, so compare *processed* tokens (uncached + cache write + cache read) across rows, not cost.

### Results

| Run | Duration | Requests | Tool calls | Uncached input | Cache write | Cache read | Output | Processed | CLI cost estimate | Correct |
|---|---|---|---|---|---|---|---|---|---|---|
| Claude native | 5.2 s | 3 | 2 | 6 | 36,243 | 70,009 | 345 | 106,258 | $0.311 | yes |
| Claude via VF (first smoke) | 16.4 s | 4 | 3 | 8 | 38,322 | 113,575 | 486 | 151,905 | not recorded | yes |
| Claude via VF (before) | 17.3 s | 3 | 2 | 6 | 13,390 | 100,533 | 432 | 113,929 | not recorded | yes |
| Claude via VF (after telemetry) | 18.2 s | 4 | 3 | 8 | 13,463 | 138,428 | 506 | 151,899 | $0.146 | yes |
| Codex native | 55.2 s | n/a | 0 | n/a | n/a | n/a | n/a | n/a | n/a | failed: HTTP 400 |
| Codex via VF | 63.9 s | n/a | 0 | n/a | n/a | n/a | n/a | n/a | n/a | failed: `reason: other` |

One further Claude via VF run failed after its first request with a strict-parser rejection (`protocol`) and is excluded. Its rerun passed. It has not recurred in two later runs; the harness now records the rejecting check's location.

Codex could not be measured. The model set in the operator's Codex `config.toml` (`gpt-6.3-astra`) is rejected for ChatGPT-account sign-ins with HTTP 400 ("model is not supported when using Codex with a ChatGPT account"). The native CLI fails identically, so this is configuration, not Void Foundry. The rejected requests used no tokens. Codex reports no cache writes, no request count from `exec`, and no cost; those cells stay n/a even after a successful run.

Duration through Void Foundry includes starting the CLI, worktree creation, Propose (commit, diff, review gate) and discard. API time for the native Claude run was 3.4 s of 5.2 s.

### Where the tokens go (root cause)

The "152,000 input tokens" of the first smoke run were 8 uncached input tokens, 38,322 cache writes and 113,575 cache reads, summed over 4 model requests. Each request re-sends Claude Code's fixed prefix (system prompt, tool definitions, skills), which is cached after the first.

| Request | Uncached | Cache write | Cache read |
|---|---|---|---|
| 1 → Glob | 2 | 37,761 | 0 |
| 2 → Read | 2 | 62 | 37,761 |
| 3 → Edit | 2 | 168 | 37,823 |
| 4 → answer | 2 | 331 | 37,991 |

Prefix breakdown from `/context` (plain repository, no generation):

| Category | Tokens | Source |
|---|---|---|
| Built-in tools | 22.8k | Claude Code |
| Skills (18 built-in, 15 synced from claude.ai) | 6.6k | operator configuration |
| System prompt | 3.1k | Claude Code |
| Messages | 1.5k | Claude Code session start |
| Memory files (`AGENTS.md`) | 26 | repository |
| **Total** | **34.1k** | identical in a plain repository and in a Void Foundry worktree |

Void Foundry's prefix was 37.76k on request 1. Accounted for:

| Addition | Tokens | Attribution |
|---|---|---|
| `--permission-prompt-tool stdio` | +1.6k | **Void Foundry.** The tool that routes approvals to the platform. Required for permission handling. |
| claude.ai "Claude Docs" MCP connector | +1.6k | **Operator configuration.** `claude -p` sends before the connector finishes connecting (native init showed 1 server, 0 MCP tools); Void Foundry sends after the session is up, so it loads. An interactive native session would load it too. |
| Remainder | ~0.5k | Not attributed |

Void Foundry adds no prompt text in human-driven sessions: the operator's message is sent as is. It does not inline `AGENTS.md`, `CLAUDE.md` or project documentation into agent sessions; the CLIs discover those natively. Planning chat calls are already lean (`--tools` restricted, `--strict-mcp-config`, `--disable-slash-commands`, `--setting-sources ""`, own short system prompt) and their context is ranked and bounded (`context.py`).

**Conclusion.** Almost all consumption is native: a ~34k prefix that the CLI re-reads on every model request, mostly from cache. Void Foundry's own overhead is about 1.6k tokens per request (~4.7%), for the approval tool. The real multiplier is the number of requests, which the model decides (3 or 4 here for the same task: whether it Globs before Reading).

### Changes made and their effect

| Change | Before | After |
|---|---|---|
| Claude turn telemetry: request count and the CLI's cost estimate | not recorded | `requests: 4`, `cli_cost_usd: 0.146` (verified against the real CLI) |
| Codex turn usage | the `last` field, i.e. only the final request of a turn | growth of the thread's cumulative `total`; per-request `last` in `context.usage`; correct first turn after resume |
| Session usage | the latest turn replaced earlier turns | summed over turns, with `turns`; CLI cost kept per turn because its per-turn vs per-process semantics are not established |
| Normalized telemetry (`telemetry.py`) | provider-specific raw fields only | `uncached_input`, `cache_write`, `cache_read`, `output`, `reasoning_output`, `requests`, `turns`, `cli_cost_usd`, plus `unavailable`. Exposed in the Propose result, `GET …/sessions/{id}/review` and task execution views |
| Task prompt (task-driven runs) | whole contract JSON including IDs, hashes, fingerprint, base revision, limits: 3,682 chars | only agent-relevant fields, empty ones omitted: 3,125 chars (−15%). Binding fields are still enforced from the stored contract |
| Codex local start check | refused your configuration's `~/.codex/memories` writable root | accepts the worktree and the Codex home only |
| Codex failure reason | `provider` only | plus Codex's error category (`reason`, `http_status`), never message text |

The human-session path had no Void Foundry prompt text to remove, so its token figures are unchanged by design (113.9k and 151.9k processed for 3 and 4 requests, against 106.3k native for 3).

### Recommendations, not implemented

1. **Route trivial requests to a direct session.** The runtime already supports it (`SessionManager.start` with `driver="human"`: no planning call, no added prompt text). Missing: an HTTP route and a chat selector that offers it for single-file, single-role requests. This belongs to C.5 session routes and C13 task-level agent selection.
2. **Fewer exploratory requests in task runs.** Each avoided request saves ~38k cached tokens. Put the files a task needs in `read_hints` from planning so the agent reads instead of searching. Measure in the first real task run.
3. **Reuse sessions for follow-ups.** A follow-up in the same session hits a warm cache; a new session pays the cache write again (~34–38k at 1.25× input price on Anthropic's published caching terms). Adapters support resume and fork.
4. **Optional lean profile, operator opt-in only.** Synced claude.ai skills (6.6k per request, including Word, PowerPoint and phone-widget skills) are rarely useful in a code worktree. Disabling them would change native capability, so it should be a per-project choice, never a default.
5. **Codex model.** Choose a model your ChatGPT plan supports for Codex (in `config.toml`, or per project in Void Foundry), then repeat the Codex rows.
6. **Repeat measurements.** Single runs vary by a whole request. Use 3–5 runs per cell for decisions.
