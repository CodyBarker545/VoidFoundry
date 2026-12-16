# Orchestrating VoidFoundry development

How one Claude Code session splits VoidFoundry work between Claude and Codex so both build at the same time. This is development tooling for this repository, not a VoidFoundry feature. VoidFoundry itself (planning, task contracts, validation) takes over this job once it is ready to build itself.

## Two lanes

Work runs in two lanes at once, one per provider. Each lane has its own worktree and branch and owns its own files, so the lanes never edit the same file.

| | Claude lane | Codex lane |
|---|---|---|
| Owns | Backend core and runtime: `sessions.py`, `task_driver.py`, `execution.py`, `validation*.py`, `integrity.py`, `correction.py`, adapters, database and migrations | Frontend and workbench: `frontend/src/**`, `frontend/tests/**`, `workbench.py` and its tests, UI-facing routes the brief assigns |
| Writes code as | implementer agent (Opus) | `codex exec -s workspace-write` |
| Reviewed by | Codex (`codex exec -s read-only`) | reviewer agent (Sonnet) |
| Fixes findings | the same implementer | the same Codex task, rerun with the findings |
| Worktree | `D:\SoftwareEng\VoidFoundry-local` | `D:\SoftwareEng\VoidFoundry-ui` |

Shared helpers used by both lanes:

| Agent | Model | Does |
|---|---|---|
| test-runner | Sonnet | Full checks on each branch before merge and on `main` after |
| explorer | Haiku | Cheap code search for writing briefs |

The orchestrator is the Claude Code session opened on `D:\SoftwareEng\VoidFoundry` (`main`). It writes briefs, routes reviews, and merges. It does not write feature code. Models are fixed in the agent files in `.claude/agents/`; change a model by editing the file.

The ownership table is the default. A brief can move a file to the other lane, but never to both at once. When a feature needs both lanes (a new API and its UI), the Claude lane builds the backend and route first with a typed response; the Codex lane builds the UI against that response, from the Claude branch once it is merged, or against the documented shape in parallel.

## Workflow

1. **Pick work.** Read docs/MILESTONE.md and the open rows of the current milestones. Use the explorer to locate the code involved.
2. **Split into lanes.** Fill both lanes when possible: one backend piece for Claude and one frontend or workbench piece for Codex. Check that the two briefs share no files. Shared docs (docs/IMPLEMENTATION.md, milestone files) are allowed: each lane adds its own dated entry and the orchestrator resolves the merge by keeping both.
3. **Brief.** Each brief states: worktree and branch, files in scope and files off limits (the other lane's), what done looks like, the tests to add, and the docs to update. Briefs follow AGENTS.md: no real model calls inside VoidFoundry tests, synthetic repos only, no commits.
4. **Run both lanes in parallel.** Start the implementer for the Claude brief and `codex exec` for the Codex brief in the background (commands below). Starting Codex needs the human's yes, since it uses the Codex plan.
5. **Cross-review.** When a lane reports done:
   - Claude's branch: Codex reviews it read-only.
   - Codex's branch: the reviewer agent reviews it.
   - Both: the test-runner runs the full checks on that worktree.
   The orchestrator does not trust a report it has not checked.
6. **Fix.** Send blocking findings back to the lane that wrote the code. At most two rounds, then stop and ask the human.
7. **Ask.** Report to the human per lane: what the branch changes, test results, review findings, what is unverified. Ask for a yes before each commit, merge into `main` and push.
8. **Merge.** On a yes: commit both branches, merge into `main` with `--no-ff` (backend lane first when the UI depends on it), keep both doc entries on conflict, run the test-runner on `main`, push only if asked. Then fast-forward both lane branches to `main` before the next round so neither starts stale.

## Commands

Fast-forward a lane to `main` before briefing it:

```powershell
git -C D:\SoftwareEng\VoidFoundry-local merge --ff-only main
```

```powershell
git -C D:\SoftwareEng\VoidFoundry-ui merge --ff-only main
```

Codex implements its lane (run in the background):

```powershell
codex exec -C D:\SoftwareEng\VoidFoundry-ui -s workspace-write -o D:\SoftwareEng\VoidFoundryWorkspaces\codex-task.md "<brief>" > D:\SoftwareEng\VoidFoundryWorkspaces\codex-task.log 2>&1
```

Codex reviews the Claude lane without editing:

```powershell
codex exec -C D:\SoftwareEng\VoidFoundry-local -s read-only -o D:\SoftwareEng\VoidFoundryWorkspaces\codex-review.md "<review brief>" > D:\SoftwareEng\VoidFoundryWorkspaces\codex-review.log 2>&1
```

- `-C` picks the worktree. `-s workspace-write` limits edits to it; `-s read-only` allows none.
- `-o` writes Codex's final report to a file. The orchestrator reads that report, never the raw stream: the log stays on disk and is not pasted into a conversation (AGENTS.md: no raw CLI streams).
- Add `-m <model>` only to override `%USERPROFILE%\.codex\config.toml`.
- Never pass `--dangerously-bypass-approvals-and-sandbox`.

A review brief names the base and branch (`git diff main...<branch>`), the original task brief, and asks for findings by file and line with severity (blocking, should-fix, nit), per docs/AGENT_STANDARDS.md.

A new worktree has no `frontend/node_modules`. For frontend checks, link the main checkout's folder temporarily, and remove the link afterwards:

```powershell
cmd /c mklink /J D:\SoftwareEng\VoidFoundry-ui\frontend\node_modules D:\SoftwareEng\VoidFoundry\frontend\node_modules
```

```powershell
cmd /c rmdir D:\SoftwareEng\VoidFoundry-ui\frontend\node_modules
```

## Limits

- Two writers at once: one per lane. D: is a spinning disk and the backend suite slows down with more.
- Codex usage runs out. If it does, the Codex lane pauses and its review falls back to the reviewer agent; say so in the report, since that review is then same-provider.
- Keep Opus for implementation; use Haiku for searches and Sonnet for reviews and tests.
- Nothing here commits, merges or pushes without the human's yes in the conversation.
