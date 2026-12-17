# Milestone audit — 2026-12-16 (main 6359407)

Sources: `docs/MILESTONE.md` and `docs/milestones/*` on main, `docs/TICKETS.md` on c-tools, the branches below, and recorded runs in `D:\SoftwareEng\VoidFoundryWorkspaces\runs\`.

**Labels.** *Verified* means code on main plus a recorded check (mock unless marked real). *Built, unverified* means code exists, but there's no recorded check, it's not on main, or the check was mock only for a behaviour that needs a real run. *Not started* means no code.

## Milestones

| | Milestone | Rows (x / ~ / open / deferred) | Audit |
|---|---|---|---|
| A | Foundation | 11 / 1 / 0 / 0 | **Verified (mock)**. One partial row. |
| B | Conversation and context | 12 / 2 / 0 / 1 | **Verified (mock)**. **Real:** planning chat (Claude, claude-sonnet-5-5) produced a valid one-task plan in E2E-1. |
| B.5 | Project intelligence | 24 / 0 / 0 / 8 | **Verified (mock)** core. 8 rows deferred. |
| C | Agent runtime | 23 / 5 / 3 / 0 | **Verified (mock).** **Real:** parallel run 2026-12-16 (doc) and E2E-1 (a Codex session in local mode). Built, unverified: C4 isolated mode, C7 Plan/Ask modes in a real turn, C16 and C17 ACP and local models. Not started: C12, C14. **C13 is partly built:** the operator picks the agent and model at approval (T-RT-1), but the deterministic selector is not built and the row is still `[ ]` on main. |
| C.5 | Agent workbench | 7 / 10 / 7 / 0 | **Built, unverified.** 10 rows are mock only. Not started: image input, mode switch, checkpoints and rewind, context meter, `/review`, terminal panel, web toggle. |
| D | Validation, review, correction | 9 / 8 / 0 / 0 | **Verified (mock)**, with the Sprint 1 gates S1-validate-2f29765 and CR-validate-6359407. **Real in E2E-1:** platform validation and its result. **Built, unverified for real:** cross-provider review, correction round, change approval, merge, rollback, best-of-two (only a first slice exists), baselines and re-execution. |
| E | Asset studio | 1 / 0 / 22 / 0 | **Not started** on main. The T-AR-2 3D preview slice is built and focused-verified, but only on c5-ui. |
| F | Operational completion | 1 / 0 / 22 / 0 | **Not started.** |
| G | Project activation | 0 / 9 / 2 / 0 | **Built, unverified.** All 9 rows are backend or UI with mock checks. Not started: the isolated-mode level and a level-specific requirement. **Defect found:** repository-state detection reports false uncommitted files on CRLF repos (see E2E-1). |

## Branches not on main

| Branch | Content | Audit |
|---|---|---|
| c-tools (5 commits) | runner, check.ps1 with exit codes and -Trace, orchestrator process, test-cost rule; the board is uncommitted | Built, checks rerun by the orchestrator. Not merged. |
| c5-ui (fd5e05e) | T-AR-2 3D preview slice and the `three` dependency | Focused-verified (3 + 137 tests, build, browser preview). Based on older 8ff682c. Not merged. |
| c-local (dirty tree) | old sprint copy plus T-BE-5 retries | Superseded by main. Retries were rejected as unverified. Snapshot kept at `refs/snapshots/c-local-20261216-pre-separation`. |
| t-rt-1, t-fe-3, t-fe-4, chat-result-candidate, sprint1-merge-candidate, t-tool-2-settle-budget | | Merged into main. |

## Ticket board

- **Done and verified:** T-TOOL-1, T-TOOL-3, T-FE-1, T-AR-2 (on c5-ui), T-FE-3, T-FE-4, T-RT-1.
- **Open, unresolved:** T-TOOL-2. The slow correction path is not profiled; 4 waits exceeded the old 20 s in the last gate.
- **Inconclusive:** T-BE-6 (empty output).
- **Failed:** T-BE-0, T-BE-5.
- **Not started, ready:** T-BE-1, T-BE-2, T-BE-3, T-CT-1.
- **Blocked:** T-BE-4, T-FE-2 (on T-CT-1).
- **Not started:** T-AR-1, T-AR-3.
- **Unresolved red runs reported by the T-RT-1 builder:** one WinError 32 and one test_review failure, test names not captured.

## E2E-1: what the disposable-repo demo proved and didn't

Run on main 6359407 with real models, budget 3, review off. Artifacts are in `VoidFoundryWorkspaces\e2e-demo\` (catalog, database, scripts, execution.json) and the repo at `D:\SoftwareEng\vf-e2e-demo\calc-repo` @32f7628, kept intact.

**Proved (real):**
- **Planning:** chat produced a valid one-task plan.
- **Approval UI:** showed the effective agent and model (`codex / gpt-6.2-sol`, source preference).
- **Execution:** approve-all-and-run launched a real Codex CLI session (0.178.0) with that model in a local worktree, on branch `vf/<id>`.
- **Scope:** the task contract held; Codex's two shell commands were denied, and the only change was in scope.
- **Diff:** the exit gate computed the real one-line diff.
- **Validation:** platform validation ran the operator's pytest check (exit 0, 2 tests, first attempt).
- **Records:** execution, events, assignment, usage and the session record are persisted.
- **UI:** the run view's result card and "Open diff" show the assignment, diff and verdict.

**Not proved:**
- **Not exercised:** the agent-override path (the plan kept the preference), the correction round (passed first time), cross-provider review (off), change approval, merge into the target, rollback, Claude as the executing agent, concurrency above 1, and a real project with existing history.
- **Policy question:** the agent could not run tests itself during the session, because the contract denies commands.
- **Defect found:** a `dirty_checkout` warning fired on a clean checkout. Reproduced: Foundry's Git wrapper forces `core.autocrlf=false`, so an LF-committed, CRLF-checked-out file reads as modified when Git re-checks its contents (`local.py:81` `dirty()`; `readiness.py` `uncommitted()` uses the same hardened environment).
- **Not verified for that CLI:** Codex CLI 0.178.0 is flagged unverified against fixture 0.130.0.
- **Cost:** 253,707 tokens (227,393 cached) for a one-line fix.
