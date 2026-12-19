# Orchestrating VoidFoundry development

How one Claude Code session (the orchestrator) runs VoidFoundry development with builders working in parallel. This is development tooling for this repository, not a VoidFoundry feature. It was set by the human on 2026-12-16 and revised on 2026-12-18 (four roles, coverage plans, one home per rule). Do not redesign it or widen a sprint without the human.

Sources of truth: docs/MILESTONE.md and the milestone files for what to build, docs/IMPLEMENTATION.md for what was built, [docs/TICKETS.md](TICKETS.md) for the ticket board, and the runner's run records for job status. Chat summaries are not a source of truth.

This file holds delegation, tickets and gates only. Test-design rules live in [docs/TESTING.md](TESTING.md) ("Writing tests"); role responsibilities live in the agent files in `.claude/agents/`. Project rules that Claude and Codex share live in [AGENTS.md](../AGENTS.md).

## Roles

| Role | Who | Owns | Agent file |
|---|---|---|---|
| Orchestrator | The main Claude Code session | The plan, ticket scope, coverage plans, dependencies, the final gate and reports. Asks the human before any merge or push. Writes no feature code. | this file |
| Builder | Claude `implementer` agent or Codex (`codex exec -m gpt-6.2-sol -s workspace-write -c model_reasoning_effort=medium`) | One ticket in its own worktree: reads the named tests first, implements, runs the focused check, reports coverage. | `.claude/agents/implementer.md` (Codex briefs point to it) |
| Test engineer | `implementer` agent briefed as test engineer | Shared fixtures, the test runner and test-suite refactors. | `.claude/agents/test-engineer.md` |
| Reviewer | `reviewer` agent, read-only | Risky changes, and whether the tests prove the right behaviour without redundant setup. | `.claude/agents/reviewer.md` |

**When to call the extra roles.**
- Call the test engineer only when a ticket needs a shared-setup change (conftest, a fixture several files use, `pytest.ini`, `scripts/check.ps1`), or when the test suite is itself the task.
- Call the reviewer only for risky changes (Reviews, below).
- Don't launch either for every small ticket.

No nested agents: builders do not start agents. No automatic reviewer and no automatic retries. The `explorer` agent may be used for cheap read-only searches while writing a coverage plan.

## Worktrees

Each ticket gets its own worktree and branch from `main` under `D:\SoftwareEng\` (for example `VoidFoundry-suite3`, branch `t-suite3`). Two active tickets never share a file. Each builder has one active ticket at a time. The orchestrator's tooling and board worktree is `D:\SoftwareEng\VoidFoundry-tools` (`c-tools`). The older lane worktrees `VoidFoundry-local` (`c-local`) and `VoidFoundry-ui` (`c5-ui`) hold unmerged earlier work and stay untouched. When a ticket lands, its clean, merged worktree and branch are removed (`git worktree remove`, then `git branch -d`).

## Tickets

Every unit of work is a ticket on [docs/TICKETS.md](TICKETS.md) with:

- **ID and milestone row** it advances (one unfinished item per ticket).
- **Owner**: Claude or Codex.
- **Allowed files**: the only files the builder may change. Two active tickets never share a file.
- **Dependencies**: tickets or interfaces that must exist first.
- **Coverage plan** (below): written before dispatch.
- **Check**: the exact command(s) and expected result that prove the ticket works (focused tests, a route call, a build).
- **Roles**: builder only, or with the test engineer or the reviewer, and why.
- **Status**: `ready`, `active`, `verify`, `done`, `blocked` or `failed`, with the run ID and candidate commit.

### Coverage plan

Before dispatching a coding ticket, the orchestrator writes a short coverage plan. If it can't name the coverage, it inspects the code and tests (or asks the `explorer`) before assigning the ticket.

- **Behaviour changing:** each behaviour the ticket changes, in one line.
- **Covered today by:** the existing test files and tests, by name, and the fixtures they use.
- **Still needs proof:** what no existing test proves.
- **Decision per behaviour:** one of these:
  - update an existing case (name it);
  - add a cheap case (name the fixture);
  - keep or add a real integration check (say which interaction can break);
  - already covered, so no new test.
- **Focused command:** the exact command the builder runs once at the end, and that the orchestrator reruns.

Long plans go in the "Coverage plans" section of docs/TICKETS.md, and the brief quotes the plan. A builder that finds the plan wrong reports it rather than writing around it.

Rules:

- Start independent tickets together, one per builder.
- **Settle shared interfaces first.** When two tickets will depend on an API, a contract ticket defines the request and response shapes (in the ticket or a contract file the backend owns) before either ticket builds on it. A builder never builds against an interface that is not written down.
- When a ticket finishes, the orchestrator verifies its diff (only allowed files touched) and reruns its check itself on the exact tree, marks it `done`, and the same builder pulls its next `ready` ticket.
- Fix work for a ticket goes back to the builder who wrote it, resumed with only the findings.
- **Land one ticket at a time on shared files.** A ticket that changes shared backend code (execution, sessions, validation, review, local worker, database) is verified on its own fixed commit before the next ticket touching those files starts. Never batch several features into one unverified change.
- **Handoff when a builder cannot run the check** (Codex cannot run pytest in its sandbox on this machine): the builder stops at an exact tree, the orchestrator commits it on the ticket branch as-is and runs the ticket's focused command through the runner on that commit. Until the runner reports back, the ticket is `implemented, unverified`, never `done`. The builder may take an unrelated ticket with separate files, but nothing more is stacked on the same shared files while validation is pending.
- **A red gate stays red.** A later green rerun does not erase a failed check. A failure that is not reproduced or explained is recorded as `UNRESOLVED`. Each intermittent failure gets its own ticket; two failures are never merged into one because they look alike.
- **Diagnose before fixing.** For an intermittent failure, follow the missing value to the last place it existed. If the logs cannot tell, add one narrow diagnostic at that boundary. Retries and sleeps are not fixes.

## Running jobs

Every builder job and test run goes through the runner and is tracked there, not in chat and not by polling.

- Each job has a **run ID, status, log path, deadline and exit code**, recorded in `D:\SoftwareEng\VoidFoundryWorkspaces\runs\<run-id>.json` by the runner, `scripts/run-job.ps1 -RunId <id> -Ticket <id> -Minutes <n> -Command <exe> [-Arguments <string>] [-StdinFile <path>] [-WorkingDirectory <path>] [-RunsDir <path>]`. Status is `running`, `passed`, `failed`, `timeout` or `launch_failed`; the record never contains environment values. The runner resolves `.cmd` and `.ps1` shims (such as `npm` and `codex`), kills the whole process tree at the deadline, refuses a RunId that already has a record (exit 125), and exits with the job's exit code (124 on timeout, 126 if the job could not be launched).
- A job runs with a deadline. Wait for the job's own exit (a background process with a timeout), never an unbounded loop on a `.done` file. A `.done` file, a commit or an agent's summary is not proof of success or failure; the exit code and the rerun check are.
- **On failure, timeout or budget limit:** stop that ticket, mark it `failed` or `blocked` with the reason, and report it. Do not relaunch. Unrelated tickets continue.
- Codex specifics: the brief starts with a worktree-authorization block and tells Codex to act as the builder in `.claude/agents/implementer.md` (Codex reads AGENTS.md itself); the run is visible in a Terminal tab; read only the `-o` report, never the raw log; never pass `--dangerously-bypass-approvals-and-sandbox`. Codex cannot run pytest or `git commit` in its sandbox on this machine, so the orchestrator runs its backend checks and commits.

## Reviews

An independent reviewer is used only for risky tickets: session execution, permissions and approvals, merge and rollback, scheduling, migrations, and anything that moves branch refs or touches secrets. It is also used for test-suite refactors that remove or merge tests, to confirm every behaviour is still proved. The ticket's Roles field says whether it gets a review. Findings go back to the ticket's builder. Everything else is proven by its check.

## Verification and merging

1. Builders iterate on the test file next to what they changed, and run the ticket's focused command once at the end. No full suite in a ticket.
2. The orchestrator reruns the ticket's check on the exact tree before committing it.
2a. A ticket's focused command is usually the fast tier, `python -m pytest -m "not slow" backend/tests -q -n 4`, plus the slow test files the ticket touched, run in full (tiers are defined in [TESTING.md](TESTING.md)).
3. When a set of tickets forms a candidate, merge the ticket branches into one combined candidate and run the **full suite once** (one gate per candidate, never one per builder) with the test runner (backend suite, Alembic single head, frontend tests and build). The one command is `scripts/check.ps1 -Path <worktree>`, started through `scripts/run-job.ps1`; it prints the tree fingerprint and writes one summary file next to the run records (see [Verification](TESTING.md)). A green run must be for the exact commit to be merged; any later change invalidates it.
4. Report: candidate commit, diff summary, exact checks and outcomes, the coverage each builder reused and added, anything unverified.
5. **Merge into `main` and push only with the human's explicit yes**, each time. Then fast-forward `c-tools` to `main`.

## Checkpoint reports

When asked to reconcile, use only commits, diffs, run records, logs and test result files. Do not launch agents, edit files or rerun tests. Report each active ticket as `running`, `passed`, `failed` or `unknown`, with the candidate commit, what actually passed and the next action.

## Standing rules

- No real model calls in VoidFoundry tests (`VF_MODEL_CALL_BUDGET=0`); synthetic repositories only.
- Never touch Pawns of Divinity or ChampionsInsight.
- No commits on `main`, no merges, no pushes without the human's yes. Builders commit on their own ticket branch.
- Pinned models; no silent fallback. If a pinned model or a builder's budget is unavailable, stop that builder and report.
- Test environment: as docs/TESTING.md says ("Test workspace root"), with `-n 4`.

A new worktree has no `frontend/node_modules`. Before frontend checks or the gate, run `npm.cmd ci --no-audit --no-fund` in its `frontend` folder with `npm_config_cache` set to `D:\SoftwareEng\VoidFoundryWorkspaces\npm-cache` (C: is nearly full).
