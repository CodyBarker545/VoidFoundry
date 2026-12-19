# Orchestrating VoidFoundry development

How the orchestrator runs VoidFoundry development with builders working in parallel. This is development tooling for this repository, not a VoidFoundry feature: it is not the design of the agents inside the app (`docs/agent-design/`, `backend/profiles.json`).
- Set by the human on 2026-12-16.
- Revised on 2026-12-18 (coverage plans, one home per rule).
- Revised on 2026-12-19: one orchestrator and four roles, the brief, parallel builders, dispatch.
- Revised on 2026-12-19: light merge checks, one full gate before each push.

Don't redesign it or widen a sprint without the human.

**Sources of truth:**
- docs/MILESTONE.md and the milestone files: what to build;
- docs/IMPLEMENTATION.md: what was built;
- [docs/TICKETS.md](TICKETS.md): the ticket board;
- the runner's run records: job status.

Chat summaries are not a source of truth.

**This file holds** delegation, tickets, briefs, dispatch and gates. Test-design rules live in [docs/TESTING.md](TESTING.md) ("Writing tests"). Role responsibilities live in the agent files in `.claude/agents/`. Project rules that Claude and Codex share live in [AGENTS.md](../AGENTS.md).

## Roles

Either Claude Code or Codex can be the orchestrator. Both read AGENTS.md, which leads here, so the same rules apply whichever leads. The orchestrator is the main session; the roles below run as its builders and reviewers. Each role file is followed by Claude and Codex alike: a Codex brief tells it which file to act on.

| Role | Owns | Role file | Default provider and model |
|---|---|---|---|
| Orchestrator | Turns milestone rows into tickets. Writes briefs. Chooses and dispatches roles. Verifies each result, runs the merge checks, and runs the full gate before each push. Reports, and asks the human before any merge or push. Writes no feature code. | this file | the main session |
| Backend builder | API routes, persistence and migrations, adapters and runtime, and the backend tests for its ticket. | `.claude/agents/backend-builder.md` | Claude Sonnet 5.5 (`claude-sonnet-5-5`), or Codex `gpt-6.2-sol` (effort medium) |
| Frontend builder | The workbench and other UI, and their frontend tests, built against the brief's API contract. | `.claude/agents/frontend-builder.md` | Claude Sonnet 5.5 (`claude-sonnet-5-5`), or Codex `gpt-6.2-sol` (effort medium) |
| Test engineer | Shared fixtures, the test runner, test-suite refactors, reliability investigations. | `.claude/agents/test-engineer.md` | Claude Sonnet 5.5 (`claude-sonnet-5-5`) |
| Reviewer | Inspects one exact revision and its evidence. Reports findings; the builder owns the fixes. | `.claude/agents/reviewer.md` | Claude Sonnet 5.5 (`claude-sonnet-5-5`), or Codex `gpt-6.2-sol` where a review must be cross-provider (Reviews) |

The `explorer` agent (`.claude/agents/explorer.md`, Claude Haiku) is a helper, not a role. It does cheap read-only searches while the orchestrator writes a brief.

**When to call the test engineer:** only when a ticket changes shared test setup (conftest, a fixture several files use, `pytest.ini`, `scripts/check.ps1`), when the test suite itself is the task, or for a dedicated reliability investigation. Never to write the tests for a builder's ticket: builders test their own work.

**When to call the reviewer:** for the risky tickets listed under Reviews, and for test-suite refactors. Not for every ticket.

No nested agents: builders and reviewers don't start agents. No automatic reviewer and no automatic retries.

## Tickets

Every unit of work is a ticket on [docs/TICKETS.md](TICKETS.md). It has:
- **ID and milestone row**: one unfinished item per ticket.
- **Owner**: one role and one provider.
- **Outcome**: what is true when it is done, in one sentence the human can check.
- **Allowed files**: the only files the owner may change. Two active tickets never share a file.
- **Dependencies**: the tickets, API contracts or decisions that must exist first.
- **Proof of completion**: the exact check(s), with expected result, that the orchestrator reruns. Add the review, if the ticket gets one.
- **Status**: `ready`, `active`, `verify`, `done`, `blocked` or `failed`, with the run id and the revision.

A ticket is `ready` only when its dependencies are met, and its decisions and API contract are written down.

## The brief

**No ticket goes to a builder or test engineer without a brief.** If the orchestrator can't fill a section, it inspects the code and tests (or asks the `explorer`) first. A long brief goes in the "Coverage plans" section of docs/TICKETS.md or in `D:\SoftwareEng\VoidFoundryWorkspaces\ticket-<ID>.md`; the ticket row points to it.

1. **Intended behaviour:** each behaviour the ticket adds or changes, in one line each, with the human's decisions quoted where they bind.
2. **Files and boundaries:** the allowed files, and what is out of scope.
3. **API contract** (when a backend and a frontend ticket run in parallel, or a ticket builds on an interface): the route, method, request body, response, error codes and events, written in the brief. Both builders build exactly this. A change to it goes back to the orchestrator and both briefs.
4. **Existing tests and fixtures:** by file and test name. Say what each already proves.
5. **Still needs proof:** what no existing test proves.
6. **Decision per behaviour:** one of these:
   - extend an existing case (name it);
   - add a cheap case (name the fixture);
   - keep or add a real integration check (say which interaction can break);
   - already covered, so no new test.

   Real Git, model or validation workflows are used only where that interaction is what the test proves (TESTING.md, "Writing tests").
7. **Focused check:** the exact command(s) the builder runs once at the end, and the orchestrator reruns.
8. **Worktree and branch, setup, and the binding rules.**

A builder that finds the brief wrong reports it rather than working around it.

## The builder's report

Every builder and test engineer ends with:
- **the exact revision** (full commit sha) on its ticket branch, and the changed files;
- **what changed,** per behaviour;
- **coverage:** the existing tests reused or extended, by name; what was added, and why no existing test covered it; any slow test, with the interaction it proves;
- **checks run:** each command with its last line and its pass and fail counts, and every red run, even if a later run passed;
- **what remains unverified,** and every deviation from the brief.

Don't claim a check you didn't run.

## Parallel work and dispatch

**Two builders by default.** Add more (of either kind) when each one has:
- an independent outcome;
- separate ownership: its own files and worktree;
- a settled contract: no open design, decision or API contract it waits on;
- someone assigned to verify the combined result.

Two is the starting point, not a ceiling. A free slot alone is no reason to add a builder.

**A backend and a frontend builder can run in parallel on one feature** once the API contract is in both briefs. The frontend builds against the contract with a faked server; the backend builds exactly the contract.

**Before dispatch, the orchestrator shows the human:**
- **each assignment:** ticket, role, worktree and branch, and the **exact provider and model**:
  - for Claude, the model id, for example `claude-sonnet-5-5`;
  - for Codex, the model and effort, for example `gpt-6.2-sol`, effort medium, via `codex exec -m gpt-6.2-sol -s workspace-write -c model_reasoning_effort=medium`;
  - where both providers are possible (backend and frontend builders), say which one was chosen;
- **its dependencies;**
- **who verifies the combined result.** Usually the orchestrator: it combines the branches, reruns each focused check, then runs the merge checks (Verification and merging).

**Don't silently substitute a provider or model.** If the chosen one isn't available (a limit, a budget, an outage), stop that dispatch and say so.

Fix work goes back to the builder who wrote the ticket, resumed with only the findings.

**Land one ticket at a time on shared files.** A ticket that changes shared backend code (execution, sessions, validation, review, local worker, database) is verified on its own fixed commit before the next ticket touching those files starts. Never batch several features into one unverified change.

**Handoff when a builder can't run the check** (Codex can't run pytest in its sandbox on this machine): the builder stops at an exact tree, and the orchestrator commits it on the ticket branch as-is and runs the focused check through the runner. Until then, the ticket is `implemented, unverified`, never `done`.

**A red gate stays red.** A later green rerun doesn't erase a failed check. A failure that isn't reproduced or explained is recorded as `UNRESOLVED`. Each intermittent failure gets its own ticket.

**Diagnose before fixing.** For an intermittent failure, follow the missing value to the last place it existed. If the logs can't tell, add one narrow diagnostic at that boundary. Retries and sleeps are not fixes.

## Worktrees

**Each ticket gets its own worktree and branch** from `main` (or from the ticket it depends on) under `D:\SoftwareEng\`, for example `VoidFoundry-wb1` on branch `t-wb1`.
- The orchestrator's tooling and board worktree is `D:\SoftwareEng\VoidFoundry-tools` (`c-tools`).
- The older lane worktrees `VoidFoundry-local` (`c-local`) and `VoidFoundry-ui` (`c5-ui`) hold unmerged earlier work and stay untouched.
- When a ticket lands, its clean, merged worktree and branch are removed (`git worktree remove`, then `git branch -d`).

## Running jobs

Every builder job and test run goes through the runner and is tracked there, not in chat and not by polling.

**The runner** is `scripts/run-job.ps1 -RunId <id> -Ticket <id> -Minutes <n> -Command <exe> [-Arguments <string>] [-StdinFile <path>] [-WorkingDirectory <path>] [-RunsDir <path>]`.
- It records each job's run id, status, log path, deadline and exit code in `D:\SoftwareEng\VoidFoundryWorkspaces\runs\<run-id>.json`. It never records environment values.
- Status is `running`, `passed`, `failed`, `timeout` or `launch_failed`.
- It resolves `.cmd` and `.ps1` shims, kills the whole process tree at the deadline, refuses a RunId that already has a record (exit 125), and exits with the job's exit code (124 on timeout, 126 if the job could not be launched).

**Waiting:** wait for the job's own exit, never an unbounded loop. A `.done` file, a commit or an agent's summary is not proof; the exit code and the rerun check are.

**On failure, timeout or budget limit:** stop that ticket, mark it `failed` or `blocked` with the reason, and report it. Don't relaunch.

**Codex specifics:**
- The brief starts with a worktree-authorization block and names the role file to act on.
- The run is visible in a Terminal tab. Read only the `-o` report.
- Never pass `--dangerously-bypass-approvals-and-sandbox`.
- Codex can't run pytest or `git commit` in its sandbox on this machine, so the orchestrator runs its backend checks and commits.

## Reviews

**An independent review is required for risky tickets:**
- approvals and permissions;
- migrations;
- Git operations: merge, revert, rollback, anything that moves refs or deletes or overwrites files in a worktree;
- session execution and scheduling;
- anything that touches secrets;
- test-suite refactors that remove or merge tests.

The ticket's Proof field says whether it gets one.

**A different provider where required.** For approvals, migrations and Git operations, the reviewer runs on a different provider than the builder.
- **If that provider isn't available,** the orchestrator says so, and asks the human whether to wait or to grant a same-provider exception for that ticket. It never substitutes silently.
- **A same-provider exception is explicit and recorded.** It goes in the ticket row and the merge report with the human's words and the date. It never counts as satisfying the cross-provider check: that check stays recorded as `not done` until a different-provider review of the final revision is recorded.
- **Merging with that check `not done`** needs the human's yes for that merge, given with the gap stated.

**What is reviewed:** the ticket's final revision, the one that will be merged.
- When the builder fixes findings, the fixed revision is reviewed again as a whole diff against its base, not just the fix commit.
- A review of an earlier revision doesn't count for a later one.

The reviewer inspects that revision and the builder's evidence, and reports findings. The ticket's builder owns the fixes. A must-fix finding blocks the gate until it is fixed and the final revision is re-reviewed.

## Verification and merging

1. Builders iterate on focused checks next to what they changed, and run the brief's focused check once at the end. No full suite in a ticket.
2. The orchestrator checks the diff (only allowed files touched) and reruns the focused check on the exact revision.
3. A ticket's focused check is its own tests and the test files next to the code it changed (tiers are in [TESTING.md](TESTING.md)).
4. **Merge checks** (set by the human on 2026-12-19: check each merge lightly, run the full suite before each push). Before asking to merge a ticket or a combined candidate into local `main`, the orchestrator runs on the exact commit to be merged:
   - each ticket's focused check;
   - the fast backend tier `python -m pytest -m "not slow" backend/tests -q -n 4` when the change touches shared backend code (execution, sessions, workbench, validation, review, local worker, database);
   - the whole frontend suite and the build (`npm test --prefix frontend`, `npm run build --prefix frontend`) when the frontend changed;
   - `alembic heads` (exactly one head) when a migration changed.

   Local `main` may then hold merges that have not had the full suite. New ticket branches cut from it say so in their brief.
5. **Push gate: one full gate before each push.**
   - Run `scripts/check.ps1 -Path <tree> -Trace` on the exact commit to be pushed: backend suite, Alembic single head, frontend tests and build. It prints the tree fingerprint and writes one summary file next to the run records.
   - A green gate counts only for the exact commit pushed. Any later change invalidates it.
   - A red push gate blocks the push. Find the merge that broke it by testing the merges since the last push one at a time, not by guessing; the fix goes back to that ticket's builder.
   - Keep the number of merges between pushes moderate, so this stays cheap.
6. **Report:** the commit, the diff summary, the exact checks and outcomes, the coverage each builder reused and added, and anything unverified (including "full suite not yet run" for merges since the last push).
7. **Merge into `main` and push only with the human's explicit yes,** each time. Then fast-forward `c-tools` to `main`.

## Checkpoint reports

When asked to reconcile, use only commits, diffs, run records, logs and test result files. Don't launch agents, edit files or rerun tests. Report each active ticket as `running`, `passed`, `failed` or `unknown`, with its revision, what actually passed, and the next action.

## Standing rules

- No real model calls in VoidFoundry tests (`VF_MODEL_CALL_BUDGET=0`); synthetic repositories only.
- Never touch Pawns of Divinity or ChampionsInsight.
- No commits on `main`, no merges and no pushes without the human's yes. Builders commit on their own ticket branch.
- Test environment: as docs/TESTING.md says ("Test workspace root"), with `-n 4`.
- A new worktree has no `frontend/node_modules`. Before frontend checks or the gate, run `npm.cmd ci --no-audit --no-fund` in its `frontend` folder, with `npm_config_cache` set to `D:\SoftwareEng\VoidFoundryWorkspaces\npm-cache` (C: is nearly full).
