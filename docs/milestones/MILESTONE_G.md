# Milestone G — Project activation

Status: `[~]` backend and UI built, mock checks only (nine rows `[~]`; matches the roadmap cell). Revised 2026-12-15 for trusted local mode. [Master roadmap](../MILESTONE.md). Design: [AGENT_RUNTIME.md §2](../AGENT_RUNTIME.md#2-architecture-and-execution-modes).

## Purpose
Turn agent work on for a real project (Pawns of Divinity, ChampionsInsight or any new one), one project at a time, with a short checklist that makes sure Git and backups can undo anything an agent does.

## Expected user experience
The Projects page shows a readiness checklist per project. The studio director ticks it off, picks the execution mode and asset mode, and switches agent execution on. From then on the project works in the workbench and in parallel plan runs. Wider levels are separate switches.

| Level | What it allows | Needs |
|---|---|---|
| 1 · Local, supervised | Workbench sessions and parallel plan runs in local mode; every change is a branch you merge | C local mode (C20–C25); the checklist below |
| 2 · Validated | D's validation, cross-provider review and correction rounds before merge | D |
| 3 · Assets and tools | Asset previews and approval, Meshy cost tracking, asset placement modes | E |
| 4 · Isolated | The project runs in `vf-worker` instead of local mode | C4 and isolated-mode tests for this project |

## Prerequisites
For level 1: C local mode (C20–C25) verified on a synthetic project. Read [SECURITY.md](../SECURITY.md), [MULTI_PROJECT.md](../MULTI_PROJECT.md) and, for Pawns of Divinity, [PAWNS.md](../PAWNS.md).

## Functional requirements
| Status | Requirement |
|---|---|
| `[~]` | Readiness checklist per project on the Projects page, with automatic checks where possible | 2026-12-16: Backend GET implemented. Cross-lane frontend integration and focused verification pending. |
| `[~]` | Repository state: clean or committed main branch; warning listing uncommitted files that agents will not see | 2026-12-16: The backend reports dirty paths, detached or non-main HEAD, and missing commits. T-G-1 (mock): a tracked file that differs from the index only by line endings (LF committed, CRLF checked out) is no longer reported as uncommitted; a changed final newline, staged, deleted, renamed and untracked entries still are (`repo_state.py`, shared by `local.dirty` and `readiness.uncommitted`). Found by E2E-1 (false `dirty_checkout` on a clean checkout); not re-run against a real repo. |
| `[~]` | Remote configured and main pushed (warning if missing) | 2026-12-16: The backend compares the current HEAD with local remote-tracking refs, without fetching. |
| `[~]` | `AGENTS.md` (and `CLAUDE.md`) present with build, test and run instructions and files not to touch; Void Foundry offers a draft from repository analysis (B.5) | 2026-12-16: The backend checks committed nonempty instruction files and reports local-only copies. Draft generation was outside this backend slice. |
| `[~]` | Asset storage identified (Git, LFS, git-ignored folders); `assets.mode` chosen (`copy`, `link`, `none`); backup confirmation required for `link` | 2026-12-16: The backend reports Git LFS, uncovered ignored folders, configured asset mode and link-backup status. |
| `[~]` | Validation commands recorded (build, tests, Godot headless checks) for D | 2026-12-16: The backend reports whether an effective profile is configured and names its checks. |
| `[~]` | Execution switches: `agent_execution`, roles, concurrency, `execution.mode`, optional `allow_full_access`; recorded with who and when | 2026-12-16: The backend reports catalog settings and records a guarded operator decision at the observed settings hash. The shipped execution settings stay disabled. |
| `[~]` | First supervised task: one small task run, reviewed and merged, then the project is marked active | 2026-12-16: The backend reports active after a merged or validated integration recorded after level 1. E2E-1 (real, 2026-12-16, disposable repo) exercised this only up to validation: one real task ran and platform validation passed; no review, no merge, no activation record. 2026-12-17 (T-BE-26, mock adapters, disposable repo): the full supervised path chat plan, approval, run, cross-provider manual review, change approval, merge, validation and revert is proven in `test_g_rehearsal.py`; real projects stay execution-disabled (refusals tested) and no activation was recorded. |
| `[~]` | Level switches (2–4) as separate, recorded decisions | 2026-12-16: The guarded API records each level once, only as the next level after the highest recorded (409 `not_next_level` otherwise; unique index via Alembic `o610`, race tested). Level-specific requirements beyond the checklist and predecessor record remain open. Evidence: mock (`test_readiness.py`, including the simulated race and migration round trip). |
| `[ ]` | Isolated mode for a project (level 4): C's escape tests re-run with the project's dependencies and toolchain |

## Technical requirements
Checks are deterministic (Git status, remote, file presence, catalog fields). Activation records store project, level, settings hash, who and when.

## Security requirements
Execution switches stay operator catalog settings, never model output. Agents never push. Merges are human clicks. The Projects page states what local mode does not protect (files outside the repository, git-ignored assets in link mode). Pawns of Divinity and ChampionsInsight stay execution-disabled until the operator completes this checklist for each.

## Backend deliverables
Readiness checks, activation records, catalog editing for execution settings behind the operator workflow.

## Frontend deliverables
Readiness checklist and activation controls on the Projects page.

Sprint 1 adds the per-project checklist, manual refresh and activation history. The level 1 record requires confirmation and a clear checklist. Projects displays the catalog execution state and the limits of local mode. It shows active after the API reports the first supervised task complete. Levels 2–4 are shown as later decisions. Verified with mocked responses.

## Database requirements
`activations` (project, level, settings hash, approver, time).

## Agent responsibilities
As configured for the project; no new authority.

## Provider requirements
The operator accepts that project content is sent to the chosen providers (agent-design R7).

## Token efficiency considerations
Checks are deterministic. The first supervised task is small.

## Automated testing requirements
Checklist checks on synthetic repositories (dirty tree, no remote, missing AGENTS.md, ignored assets), activation records, switches enforced by the executor.

## Acceptance scenarios
On a copy of a project: complete the checklist, run one small task, merge it, revert the merge. Then the same on the real project.

## Definition of done
Per project: checklist complete and an activation record by the operator.

## Dependencies on other milestones
C local mode for level 1; D, E and C4 for levels 2–4.

## Current implementation status
2026-12-17 (T-BE-26): the supervised review, merge and rollback path is rehearsed on a disposable repository with mock adapters (`test_g_rehearsal.py`, operator checklist in [ACTIVATION.md](../ACTIVATION.md)); both real projects stay execution-disabled and no real project, provider or remote was used. Both managed projects are metadata-only with no `permissions` block.

## Remaining work
All.

## Known blockers
Pawns of Divinity: large uncommitted working tree and git-ignored assets (agent-design R1, R2). Commit or stash the working tree and set up an asset backup before level 1.
