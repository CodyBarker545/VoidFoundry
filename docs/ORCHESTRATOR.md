# Orchestrating VoidFoundry development

How one Claude Code session (the orchestrator) runs VoidFoundry development with two builders working in parallel. This is development tooling for this repository, not a VoidFoundry feature. It was set by the human on 2026-12-16 and replaces the earlier per-round and sprint workflows. Do not redesign it or widen a sprint without the human.

Sources of truth: docs/MILESTONE.md and the milestone files for what to build, docs/IMPLEMENTATION.md for what was built, [docs/TICKETS.md](TICKETS.md) for the ticket board, and the runner's run records for job status. Chat summaries are not a source of truth.

## Roles

| Role | Who | Does |
|---|---|---|
| Orchestrator | The main Claude Code session | Splits milestones into tickets, settles shared interfaces, starts jobs, verifies diffs and checks, commits lane work, reports, asks the human before any merge or push. Writes no feature code. |
| Claude lane builder | Claude Code `implementer` agent, one at a time | Builds one ticket in the Claude lane worktree and runs that ticket's checks. |
| Codex lane builder | Codex, `codex exec -m gpt-6.2-sol -s workspace-write -c model_reasoning_effort=medium` | Builds one ticket in the Codex lane worktree and runs that ticket's checks. |
| Test runner | `test-runner` agent or `scripts/check.ps1`, never a builder | Runs the full validation once on the combined candidate. |
| Reviewer | `reviewer` agent, read-only | Only for risky tickets (below). Never automatic. |

No nested agents: builders do not start agents. No automatic reviewer and no automatic retries.

## Lanes

Two implementation lanes, each with its own worktree, branch and builder. Each builder has **one active ticket at a time** (not one active ticket for the whole project).

| Lane | Builder | Worktree | Branch |
|---|---|---|---|
| Claude lane | Claude Code | `D:\SoftwareEng\VoidFoundry-local` | `c-local` |
| Codex lane | Codex | `D:\SoftwareEng\VoidFoundry-ui` | `c5-ui` |

Tickets decide which files a lane touches; the lane name is not a file boundary. A third worktree (`D:\SoftwareEng\VoidFoundry-tools`, `c-tools`) holds tooling and docs tickets and is used only when a ticket is assigned there. A second builder works in parallel only on an independent ticket with separate files and a separate worktree.

## Tickets

Every unit of work is a ticket on [docs/TICKETS.md](TICKETS.md) with:

- **ID and milestone row** it advances (one unfinished item per ticket).
- **Owner**: Claude or Codex.
- **Allowed files**: the only files the builder may change. Two active tickets never share a file.
- **Dependencies**: tickets or interfaces that must exist first.
- **Check**: the exact command(s) and expected result that prove the ticket works (focused tests, a route call, a build).
- **Test cost**: builders run only the test file next to what they changed while iterating, run the ticket's focused command once at the end with `-q --tb=short`, and read only the summary and failures. No full suite in a ticket. Codex briefs ask only for the ticket's own test file (and the build when it changes imports); the orchestrator reruns the frontend suite before committing.
- **Status**: `ready`, `active`, `verify`, `done`, `blocked` or `failed`, with the run ID and candidate commit.

Rules:

- Start independent tickets together, one per builder.
- **Settle shared interfaces first.** When both lanes will depend on an API, a contract ticket defines the request and response shapes (in the ticket or a contract file the backend owns) before either lane builds on it. A builder never builds against an interface that is not written down.
- When a ticket finishes, the orchestrator verifies its diff (only allowed files touched) and reruns its check itself on the exact tree, commits it on the lane branch, marks it `done`, and the same builder pulls its next `ready` ticket.
- Fix work for a ticket goes back to the builder who wrote it, resumed with only the findings.
- **Land one ticket at a time on shared files.** A ticket that changes shared backend code (execution, sessions, validation, review, local worker, database) is verified on its own fixed commit before the next ticket touching those files starts. Never batch several features into one unverified change.
- **Handoff when a builder cannot run the check** (Codex cannot run pytest in its sandbox on this machine): the builder stops at an exact tree, the orchestrator commits it on the lane branch as-is and runs the ticket's focused command through the runner on that commit. Until the runner reports back, the ticket is `implemented, unverified`, never `done`. The builder may take an unrelated ticket with separate files, but nothing more is stacked on the same shared files while validation is pending.
- **A red gate stays red.** A later green rerun does not erase a failed check. A failure that is not reproduced or explained is recorded as `UNRESOLVED`. Each intermittent failure gets its own ticket; two failures are never merged into one because they look alike.
- **Diagnose before fixing.** For an intermittent failure, follow the missing value to the last place it existed. If the logs cannot tell, add one narrow diagnostic at that boundary. Retries and sleeps are not fixes.

## Running jobs

Every builder job and test run goes through the runner and is tracked there, not in chat and not by polling.

- Each job has a **run ID, status, log path, deadline and exit code**, recorded in `D:\SoftwareEng\VoidFoundryWorkspaces\runs\<run-id>.json` by the runner, `scripts/run-job.ps1 -RunId <id> -Ticket <id> -Minutes <n> -Command <exe> [-Arguments <string>] [-StdinFile <path>] [-WorkingDirectory <path>] [-RunsDir <path>]`. Status is `running`, `passed`, `failed`, `timeout` or `launch_failed`; the record never contains environment values. The runner resolves `.cmd` and `.ps1` shims (such as `npm` and `codex`), kills the whole process tree at the deadline, refuses a RunId that already has a record (exit 125), and exits with the job's exit code (124 on timeout, 126 if the job could not be launched).
- A job runs with a deadline. Wait for the job's own exit (a background process with a timeout), never an unbounded loop on a `.done` file. A `.done` file, a commit or an agent's summary is not proof of success or failure; the exit code and the rerun check are.
- **On failure, timeout or budget limit:** stop that lane, mark the ticket `failed` or `blocked` with the reason, and report it. Do not relaunch. Unrelated work in the other lane continues.
- Codex specifics: the brief starts with a worktree-authorization block; the run is visible in a Terminal tab; read only the `-o` report, never the raw log; never pass `--dangerously-bypass-approvals-and-sandbox`. Codex cannot run pytest or `git commit` in its sandbox on this machine, so the orchestrator runs its backend checks and commits.

## Reviews

An independent reviewer is used only for risky tickets: session execution, permissions and approvals, merge and rollback, scheduling, migrations, and anything that moves branch refs or touches secrets. The ticket says whether it gets a review. Findings go back to the ticket's builder. Everything else is proven by its check.

## Verification and merging

1. Builders run only the affected checks for their ticket.
2. The orchestrator reruns the ticket's check on the exact tree before committing it.
2a. Per-ticket checks use the fast test tier: `python -m pytest -m "not slow" backend/tests -q -n 4` plus the slow test files the ticket touched, run in full. The full suite (`scripts/check.ps1`) is unchanged and runs once per combined candidate (see [Verification](TESTING.md), Test tiers).
3. When a set of tickets forms a candidate, merge the lanes into a combined candidate and run the **full suite once** with the test runner (backend suite, Alembic single head, frontend tests and build). The one command is `scripts/check.ps1 -Path <worktree>`, started through `scripts/run-job.ps1`; it prints the tree fingerprint and writes one summary file next to the run records (see [Verification](TESTING.md)). A green run must be for the exact commit to be merged; any later change invalidates it.
4. Report: candidate commit, diff summary, exact checks and outcomes, anything unverified.
5. **Merge into `main` and push only with the human's explicit yes**, each time. Then fast-forward the lane branches to `main`.

## Checkpoint reports

When asked to reconcile, use only commits, diffs, run records, logs and test result files. Do not launch agents, edit files or rerun tests. Report each lane as `running`, `passed`, `failed` or `unknown`, with the candidate commit, what actually passed and the next action.

## Standing rules

- No real model calls in VoidFoundry tests (`VF_MODEL_CALL_BUDGET=0`); synthetic repositories only.
- Never touch Pawns of Divinity or ChampionsInsight.
- No commits on `main`, no merges, no pushes without the human's yes. Commits on lane branches are allowed once a ticket's check passes.
- Pinned models; no silent fallback. If a pinned model or a builder's budget is unavailable, stop that lane and report.
- Test environment: `TEMP`/`TMP` inside `D:\SoftwareEng\VoidFoundryWorkspaces` (or the `VF_TEST_WORKSPACES` root in docs/TESTING.md), `-n 4`.

A new worktree has no `frontend/node_modules`. For frontend checks, link the main checkout's folder temporarily and remove the link afterwards:

```powershell
cmd /c mklink /J D:\SoftwareEng\VoidFoundry-ui\frontend\node_modules D:\SoftwareEng\VoidFoundry\frontend\node_modules
```
