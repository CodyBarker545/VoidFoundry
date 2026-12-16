# Orchestrating VoidFoundry development

How one Claude Code session runs a team of agents on VoidFoundry so several lanes build at the same time. This is development tooling for this repository, not a VoidFoundry feature. VoidFoundry itself (planning, task contracts, validation) takes over this job once it is ready to build itself.

**Current setup (2026-12-16).** Codex is paused until its credit returns, so Claude agents fill every lane. The Codex section below describes how it rejoins; nothing else in this document needs Codex.

## Roles

| Role | Model | Does |
|---|---|---|
| Lead engineer / orchestrator | Opus 5.5, the main Claude Code session on `D:\SoftwareEng\VoidFoundry` (`main`) | Plans, writes briefs, routes reviews, commits lanes, asks the human before merging into `main`. Does not write feature code. |
| Backend developer | `implementer` agent, Opus 5.5 | Session lifecycle, runtime, adapters, database and migrations. |
| Frontend developer | `implementer` agent run with model sonnet | Workbench UI and the UI-facing routes the brief assigns. |
| Tooling developer | `implementer` agent run with model sonnet | Tests, scripts, docs and agent definitions. |
| Reviewer | `reviewer` agent, Sonnet 5.5, read-only | Independent review of a branch against its brief and AGENT_STANDARDS. |
| QA / test-runner | `test-runner` agent, Sonnet 5.5 | Runs the full checks on a candidate and investigates failures. It does not babysit green runs. |
| Explorer | `explorer` agent, Haiku | Cheap code search for writing briefs. |

Models are set in `.claude/agents/`. The `implementer` file pins Opus, so the orchestrator passes `model: sonnet` when it starts a frontend or tooling developer. Change a default by editing the file.

## Lanes and worktrees

Each lane has its own worktree and branch and owns its own files, so lanes never edit the same file.

| Lane | Worktree | Branch | Owns |
|---|---|---|---|
| Backend | `D:\SoftwareEng\VoidFoundry-local` | `c-local` | `backend/app/**` (`sessions.py`, `task_driver.py`, `execution.py`, `validation*.py`, `integrity.py`, `correction.py`, adapters, database), `backend/migrations/**`, and their tests |
| Frontend | `D:\SoftwareEng\VoidFoundry-ui` | `c5-ui` | `frontend/src/**`, `frontend/tests/**`, `workbench.py` and its tests, UI-facing routes the brief assigns |
| Tooling and docs | `D:\SoftwareEng\VoidFoundry-tools` | `c-tools` | `backend/tests/conftest.py`, `pytest.ini`, `scripts/**`, `.claude/agents/**`, `docs/TESTING.md`, `docs/ORCHESTRATOR.md`, other docs outside the milestone files |

Rules:

- Shared docs (`docs/IMPLEMENTATION.md`, milestone files) may be edited by every lane: each lane adds its own dated entry and the orchestrator keeps both on merge. Milestone rows belong to the lane that does the work.
- A brief can move a file to another lane, but never to two lanes at once. When a feature needs two lanes (a new API and its UI), the backend lane builds the route first with a typed response; the frontend lane builds against the documented shape in parallel, or from the merged backend branch.
- Briefs state worktree and branch, files in scope and off limits, what done looks like, tests to add and docs to update. They follow AGENTS.md: no real model calls in tests, synthetic repositories only, no commits.
- Lanes share one machine's disk and CPU, so timings taken during a run are noisy; say so in reports.

## When Codex is available again

The human says so; the orchestrator then adds Codex without changing the lane layout.

- Codex builder: GPT-6.2 Sol, run as `codex exec -m gpt-6.2-sol -s workspace-write`. It takes a lane (usually frontend) against an agreed API.
- Cross-review: GPT-6.2 Sol reviews Claude's backend read-only (`-s read-only`); a Sonnet reviewer reviews Codex's UI. Each builder fixes its own findings.
- No silent fallback: if a pinned model is unavailable, stop and report; do not switch models. GPT-6.3 Astra is used for a hard integration task only after the local Codex accepts it.
- Starting Codex uses the human's Codex plan, so it needs the human's yes.

Codex runs:

- The brief starts with the worktree authorization. Codex otherwise stops because AGENTS.md names the main root.
- Run it in a visible Terminal tab.
- Read only the `-o` report. The log stays on disk and is never pasted into a conversation (AGENTS.md: no raw CLI streams).
- Never pass `--dangerously-bypass-approvals-and-sandbox`.

```powershell
codex exec -m gpt-6.2-sol -C D:\SoftwareEng\VoidFoundry-ui -s workspace-write -o D:\SoftwareEng\VoidFoundryWorkspaces\codex-task.md "<brief>" > D:\SoftwareEng\VoidFoundryWorkspaces\codex-task.log 2>&1
```

```powershell
codex exec -m gpt-6.2-sol -C D:\SoftwareEng\VoidFoundry-local -s read-only -o D:\SoftwareEng\VoidFoundryWorkspaces\codex-review.md "<review brief>" > D:\SoftwareEng\VoidFoundryWorkspaces\codex-review.log 2>&1
```

## Workflow

1. **Pick work.** Read docs/MILESTONE.md and the open rows. Use the explorer to locate the code involved.
2. **Split into lanes.** Fill as many lanes as there is independent work. Check that briefs share no files.
3. **Brief and run in parallel.** Start one implementer per lane in the background, each in its own worktree.
4. **Verify (below).** The orchestrator does not trust a report it has not checked.
5. **Fix.** Send blocking findings back to the developer who wrote the code. At most two rounds, then ask the human.
6. **Report.** Per lane: what the branch changes, test results, review findings, what is unverified.
7. **Integrate.** Lanes stack work on their branches and merge into `main` only at integration points, with the human's yes for each commit, merge and push. Merge with `--no-ff` (backend first when the UI depends on it), keep both doc entries on conflict, run the test-runner on `main`, then fast-forward the lane branches to `main`.

```powershell
git -C D:\SoftwareEng\VoidFoundry-local merge --ff-only main
```

## Verification

- Builders run the tests closest to the change and exercise the flow they touched. They do not run the full suite after every edit.
- One full suite runs in the background per candidate, on the fast-disk setup in docs/TESTING.md. The test-runner investigates failures; a green run needs no further attention.
- A second review is for broad or risky changes only: session execution, permissions, approvals, merge, scheduling and migrations. A small, well-tested change gets one review at most.
- Green checks must be for the exact version merged. If a review fix changes the branch, the earlier pass no longer counts.
- Reviews follow docs/AGENT_STANDARDS.md: findings by file and line with severity (blocking, should-fix, nit), against `git diff main...<branch>`.

A new worktree has no `frontend/node_modules`. For frontend checks, link the main checkout's folder temporarily and remove the link afterwards:

```powershell
cmd /c mklink /J D:\SoftwareEng\VoidFoundry-ui\frontend\node_modules D:\SoftwareEng\VoidFoundry\frontend\node_modules
```

```powershell
cmd /c rmdir D:\SoftwareEng\VoidFoundry-ui\frontend\node_modules
```

## Limits

- One writer per lane. Full suites from several lanes at once run slower than alone.
- Nothing here commits, merges or pushes without the human's yes in the conversation.
- Never touch managed projects (Pawns of Divinity, ChampionsInsight).
