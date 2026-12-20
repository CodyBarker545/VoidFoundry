# Activation rehearsal (historical)

> Use [Project setup and activation](MULTI_PROJECT.md) for current operator steps and [Security](SECURITY.md) for current authority rules. The rehearsal below records earlier behavior.

## Operator checklist for Milestone G: activating a real project

Derived from the rehearsal in `backend/tests/test_g_rehearsal.py` (T-BE-26, 2026-12-17). Human decision: real projects stay execution-disabled for now; supervised review, merge and rollback are proven on a disposable repository first; the first real project uses a separate clone and merging stays manual. Every claim cites code (file:line, as of this commit) or a test. Nothing here was run against a real project, a real provider or a real remote.

## 1. What was proven on a disposable repository

`test_supervised_review_merge_and_rollback_on_a_disposable_repo` walks one project through the real application (`main.create`, mock adapters registered as `mock` and `codex`, a synthetic Git repository in the test's temp folder, no remote, `VF_MODEL_CALL_BUDGET=0`). It asserts repository and database state at each step:

1. Chat plan, plan approval (two `plan.approve` audit rows), run, and a completed task whose branch is kept (`blocked`: the automatic cross-provider review failed on purpose) while the target branch is unchanged.
2. The gate refuses first: change approval returns 409 `cross_provider_review_required` and merge returns 409 `findings`; the target tip and file are unchanged.
3. A manual review on the other provider (`codex`, not the implementer) passes for the branch revision (`POST .../sessions/{id}/review`, polled to `passed`).
4. Change approval bound to the shown patch (`POST .../approval`), recorded by `local-operator`.
5. Merge (`POST .../sessions/{id}/merge`, `confirm=true`) creates a merge commit whose first parent is the previous target tip; the file contents are on the target checkout and in the commit; the checkout is clean.
6. Post-merge validation settles to `validated` with `can_revert` true.
7. Rollback through `POST .../integrations/{id}/revert`: a new commit on top of the merge commit whose tree equals the pre-merge tree; file contents return; the first-parent history is revert, merge, previous tip; the working tree is clean.
8. A second rollback of the same merge is refused with 409 `state` and changes nothing.
9. The audit chain lists exactly `plan.approve`, `plan.approve`, `run.create`, `review.request`, `change.approve`, `branch.merge`, `integration.revert` in order and `GET /api/audit/verify` is ok.
10. No command line containing `git ... push` was started (a spy on `subprocess.Popen`), no remote exists, and a sentinel folder beside the repository is byte-identical.

`test_a_project_without_agent_execution_cannot_run_dispatch_or_start_a_session` proves the execution-disabled refusals (section 4). `test_recover_continues_when_one_workspace_cannot_be_deleted` proves the startup fix (RECOVERY.md section 1).

Workbench branches (T-BE-34): with a `validation` section a workbench branch needs a passing validation of its exact commit, or an operator override bound to that commit (only for missing validation), plus any required cross-provider review and the change approval, before it merges. Use "Validate this branch" in the workbench approval panel; see SECURITY.md. Overrides expire when the branch changes. A failed run, including an environment error, blocks the override for that commit until a new run passes. After a server restart a validation that was running reads as missing. Projects without a validation profile still merge without this gate; Validate and the override both refuse with `no_profile`.

Findings from the rehearsal, not fixed here:
* Fixed by T-BE-27: the human revert (`integration.revert`), the automatic revert after failed post-merge validation (`integration.auto_revert`, actor `platform`), the manual review request (`review.request`) and run create, cancel, resume and reexecute (`run.create`, `run.cancel`, `run.resume`, `run.reexecute`) now write audit rows, with `audit_record_failed` on the response if the append fails after the action committed. `test_audit_coverage.py`. Still unaudited: task cancel and a refused action (nothing changed).
* Fixed by T-BE-27: `Executor._dispatch` now checks `permissions.agent_execution` first (`_execution_enabled`). A disabled project queues nothing; the run becomes `interrupted` with a visible detail and `resume` works once execution is re-enabled. Note `advance` already fails a run whose approvals went stale (the policy hash covers permissions), so the dispatch check covers the window between `advance` and dispatch; tested by calling `dispatch` directly.

## 2. Rules for the first real project

* Work on a separate clone of the real repository, registered as its own project, never the original working tree. Executor workspaces and session worktrees are created outside the project (`execution.py:296-313`, `local.py`), but the merge writes to the registered checkout.
* Execution stays off until the human enables it for that project in the catalog: `permissions.agent_execution` defaults to `false` (`projects.py:44`) and no route edits permissions (SECURITY.md B.5 update; readiness item text at `readiness.py:304-306`: "the operator turns it on there. Activation never does").
* Merging stays manual: every merge is a human click (`branches.py:257-277`), needs a current change approval and, when the project's review policy requires it, a passing cross-provider review (`sessions.py:794-798`).
* No pushes: agents are denied any push command (`sessions.py:379-380`, `local.py:53-58`); no platform code pushes. The operator pushes by hand, if ever. Configure no remote on the rehearsal clone, or accept that a remote makes the readiness check say "warning" only (`readiness.py:191-197`).
* Real model calls stay under the human's own decision and `VF_MODEL_CALL_BUDGET` (`evaluation.py:296`, `adapters/base.py:37`); this checklist needs none.

## 3. Steps and switches

Each step names the switch and where the code enforces it.

1. Make the clone and commit or stash anything uncommitted. Agents see only committed files. Check: `GET /api/projects/{id}/readiness` (`readiness.py:393-395`) reports repository, remote, instructions, assets, validation, switches and first task.
2. Edit the project's entry in the catalog file (`backend/projects.json`, or the file named by `VF_PROJECTS_FILE`: `projects.py:311-314`). Set `permissions.agent_execution: true` (requires `planning` and `conversation`: `projects.py:52-53`) and explicit `execution.roles` and `role_write` (`projects.py:271-272`). Keep `execution.mode: "local"` (`projects.py:94`), choose `mode_ceiling` `ask` (`projects.py:88`) and leave `allow_full_access: false` (`projects.py:97`). `apply_changes` is `Literal[False]` (`projects.py:45`). The route that merges or reverts requires agent execution and local mode (`branches.py:80-81`, `integration.py:341-342`).
3. Add a `validation` section with a profile and review policy so change approval and the cross-provider review apply (`test_g_rehearsal.py` uses `require_cross_provider`). Restart the server; the catalog is read at start.
4. Record the level 1 decision: `POST /api/projects/{id}/activation` with `level: 1` (`readiness.py:402-424`). It is refused with 409 `not_ready` while any item is missing or blocked, and it changes no switch.
5. Run one small task through chat plan, plan approval and run. Review the branch, run the manual review if the gate asks, approve the patch, merge it by hand, check the validation result, and revert it once (the rehearsal path). Only then treat the project as active (`readiness.py` reports active after a merged or validated integration).
6. To switch execution off again: set `agent_execution: false` and restart. Run creation, resume, re-execute, session start and branch actions refuse (section 4). Kept branches remain and can be discarded.

## 4. Execution-disabled refusal points (all tested)

| Entry | Refusal | Code |
|---|---|---|
| Create a run (`POST /runs`) | 409 "Agent execution is disabled for this project" | `execution.py:686-687`, `tasks.py:176-178` |
| Approve all and run | 403 | `chat.py:621-622` |
| Start a workbench session | 409 `disabled` | `workbench.py:155-156`, `sessions.py:243-244` |
| Resume, re-execute and its preview | 403 | `tasks.py:236-237,246-247` |
| Merge, discard, approve, review, integrate (branch actions) | 409 | `branches.py:80-81` |
| Revert an integration | 409 | `integration.py:341-342` |

Chat and planning still work for such a project; no run, execution, lease or session row is created, and a scheduler tick has nothing to dispatch (see the dispatch finding in section 1).

## 5. Not yet proven

A real provider, the real CLIs, a real project clone, a real remote, Windows file locks other than the monkeypatched case, and a rehearsal through the browser UI. The first real run is a supervised, human-launched step.
