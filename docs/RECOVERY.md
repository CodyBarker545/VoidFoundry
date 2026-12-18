# Recovery runbook

Operator procedures for failures this application can actually hit. Each section gives the symptoms, what the application does by itself, and the steps you take. Claims point to code (file:line, source notes at the end) and to the test that proves them: `backend/tests/test_recovery.py` (written for this runbook) or an existing test cited by file and line. Anything the code does not do is listed under "Known gaps" in the section and again at the end.

Conventions. The database is `var/foundry.db` under the application folder, or the file named by `VF_DATABASE` (`database.py:602-612`). Commands run from `D:\SoftwareEng\VoidFoundry` with `.\.venv\Scripts\python.exe`. Servers are started by `scripts\backend.ps1`, which runs `alembic upgrade head` first (`scripts/backend.ps1:3`). All routes below are local-only (guarded) and need the same local origin the UI uses. No step in this runbook needs a model call.

## 1. Server crash or restart in the middle of a run

Symptoms: after restart the Tasks page shows executions `interrupted` and the run `interrupted` ("Server restarted. Resume to continue."); a session you left open is `interrupted`; a manual review shows `failed` with reason `interrupted`; a chat reply that was streaming shows as interrupted; an analysis job shows `interrupted`.

What the application does at every start (it runs in the server's startup, before it serves requests: `main.py:80-105`):
* Chat messages still `streaming` become `interrupted` (`main.py:88`). Test: `test_orchestration.py:312`.
* Analysis jobs still `running` become `interrupted` (`main.py:80`). Test: `test_recovery.py::test_restart_reconciles_sessions_reviews_and_analysis_jobs`.
* `Executor.recover()` (`execution.py:612-627`): sessions in `starting` or `active` become `interrupted` and their workspaces are removed (`sessions.py:1062`); a running manual review becomes `failed` / `interrupted` (`sessions.py:1069`); task executions in a live state become `interrupted` with an `interrupted` event and their workspace folder is deleted; every unreleased lease is released; every active plan run becomes `interrupted`; then every folder left in this database's own workspace root is deleted. Tests: `test_execution_core.py:672` (executions, leases, runs, orphan folder, and another database's folder untouched), `test_execution_core.py:720` (running it twice is harmless), `test_runtime.py:621` (sessions and worker workspaces), `test_manual_review.py:194` (manual review), `test_execution.py:451` (restart then resume end to end).
* Local mode: every session worktree and `vf/<session id>` branch whose session is not a kept branch (`proposed` or `blocked`) is removed (`local.py:393-409`, called from `sessions.py:1076-1082`). Branches waiting for review are kept. Test: `test_local.py:357`; through the full application startup, including a worktree whose folder was deleted by hand: `test_recovery.py::test_restart_removes_orphan_worktrees_and_branches_but_keeps_branches_awaiting_review`.
* Nothing restarts by itself. Interrupted attempts count toward the attempt limit. Test: `test_execution_core.py:672`.

Operator steps:
1. Start the server again (`scripts\backend.ps1`). Do not delete anything first; recovery does it.
2. Open Tasks. For each interrupted run, check the attempts and press Resume (`POST /api/projects/{project_id}/runs/{run_id}/resume`, `tasks.py:258`). It returns 409 unless the run is `interrupted` and no other run of the same plan is active (`execution.py:1347-1357`). Test: `test_execution.py:451`.
3. An interrupted session cannot be resumed. A kept branch is unaffected (it is never a live session); to redo the work start a new task or session.
4. Open Settings, Resources and press Refresh: it should list no `orphaned` item (section 2).

Known gaps: sessions are terminal after a restart (no resume of the conversation); `discard_workspace` used to let an `shutil.rmtree` error escape, so a workspace file that Windows holds open (an editor, an indexer, antivirus) could abort `recover()` at startup. **Fixed 2026-12-17 (T-BE-26):** `discard_workspace` (`execution.py:318-332`) catches `OSError` per folder, logs a warning with the folder name and error code only, and leaves the folder for the Resources page to show as `orphaned`; `recover()` goes on with the other folders; the parent-equals-root guard is unchanged. Test: `test_g_rehearsal.py::test_recover_continues_when_one_workspace_cannot_be_deleted` (monkeypatched `rmtree` that raises for one folder; not reproduced with a real Windows file lock). A folder that stays orphaned is removed at the next start once nothing holds it, or you can delete that one folder by hand (it is under `VoidFoundryWorkspaces\workspaces\<12 hex>\`).

## 2. A stuck or orphaned worktree, branch or workspace folder

Symptoms: Settings, Resources (`GET /api/resources`, `resources.py:235-248`) lists items with state `orphaned`; the project repository shows `vf/<uuid>` branches nobody can find in the UI; `git worktree list` shows paths that no longer exist (marked `prunable`).

States: `active` (a live session or running execution), `kept` (a branch waiting for review), `orphaned` (a folder with no live or kept owner), `unknown` (not this database's: another database's workspace hash folder, or `_merge`). Only `orphaned` is a candidate for cleanup, and only when no server is running. Test: `test_resources.py` (states and labels), and `test_recovery.py::test_resources_page_shows_an_orphan_workspace_and_a_restart_removes_only_this_databases_folder`.

What the application does: the next start removes orphans it can attribute (section 1). It has no cleanup button and does not remove `unknown` items.

Operator steps, safest first:
1. Restart the server once (stop it first, then `scripts\backend.ps1`). Refresh Resources. Most orphans are gone. Stop here if the list is empty.
2. For an orphaned task worktree that remains (replace the paths by what Resources and `git` show; the project repository is the checkout in the project's own folder, never the platform folder):
   * stop the server;
   * `git -C <project repo> worktree list --porcelain` to see the folder and branch;
   * folder already deleted by hand: `git -C <project repo> worktree prune`;
   * folder present: `git -C <project repo> worktree remove --force <folder>`;
   * `git -C <project repo> branch -D vf/<uuid>`. Use `-D`: `-d` refuses a session branch that was never merged ("not fully merged"). First confirm the branch is not a kept branch whose work you still want: it is kept if Tasks or Changes still offers Merge or Discard for it.
   Test of the exact sequence: `test_recovery.py::test_manual_cleanup_of_an_orphan_worktree_with_git`.
3. For an orphaned `workspaces/<own hash>/<execution id>` folder with the server stopped: delete that single folder. Never delete a folder of another hash; it may belong to another database that is running.
4. Never use `git worktree remove` or `rm` on a folder that Resources shows as `active` or `kept`.

What lives in `D:\SoftwareEng\VoidFoundryWorkspaces` and what it is for (observed on 2026-12-17, with the code that owns each):

| Folder | Owner | Safe to lose? |
|---|---|---|
| `worktrees\<project id>\<session id>` | local-mode session worktrees (`local.py:39`) | `orphaned` yes; `kept` no (unmerged work) |
| `worktrees\_merge` | temporary merge and revert worktrees (`local.py:549`) | only when no merge is running |
| `workspaces\<12 hex>\<execution id>` | executor clones, one folder per database (`execution.py:47`, `:609`) | own hash: removed at start; other hash: not yours to delete |
| `scratch\run-*` | chat and analysis scratch repositories (`orchestration.py:206`) | yes when no chat turn is running |
| `validation`, `validation-cache` | validation runs and the base-revision cache (`validation.py:40-41`) | yes when no validation is running; rebuilt on demand |
| `bundles` | worker bundles (`worker.py:130`) | yes when no session is starting |
| `benchmarks\bench-*` | evaluation runs (`evaluation.py:165`, `:395`) | yes when no benchmark is running |
| `baselines`, `artifacts`, `snapshots` | baseline and report outputs (`MULTI_PROJECT.md`) | no: operator records |
| `pytest-of-<user>` | failed pytest folders kept by `pytest.ini` | yes (docs/TESTING.md says delete them by hand) |
| `e2e-demo`, `s3-demo`, `runs`, `diag`, ad hoc `tmp*`, `brief-*.md`, `*.db`, logs | operator demonstrations and hand-made working files | read before deleting; not created by the application |
| `.vf-empty-hooks` | empty Git hooks folder (`gitsafe.py:22`) | recreated, but leave it |

Never delete `VoidFoundryWorkspaces` as a whole, and never delete a folder in it that Resources does not call `orphaned` while a server is running. The folder is also the test workspace root (`policy.WORKSPACES`; `conftest.py` refuses a pytest temp folder outside it) and the guard that keeps agent runs away from real projects.

## 2a. A Keep that failed (outcome keep_failed)

If Keep errors (for example `git output limit`), the worktree and `vf/<id>` branch are kept and the session shows `keep_failed` with the reason. It cannot be approved or merged. Inspect the branch in Git if you want the work, then discard it from the session view. Startup recovery leaves it alone until you do. Settings, Resources lists it as `kept`.

## 3. A failed or half-done integration (merge) or revert

Symptoms and what the application does:
* Merge returned 409 with code `integration_record_failed`: the merge commit exists on the target branch but its record could not be saved (`sessions.py:961-977`). The response detail names the commit and the target. The session branch is kept and the session logs a `session.warning` with the same code. Consequence: no post-merge validation and no Revert button for this merge. Test: `test_integration.py:442` and `:460`.
* Merge succeeded but the response has `audit_record_failed: true`: the action completed, only the audit row is missing (`branches.py:64-73`; logged at ERROR). Test: `test_audit.py:226`.
* Integration state `validation_failed`: post-merge checks failed. The merge stays unless the project sets `revert_on_failure`, in which case the platform reverts it (`integration.py:253-257`). Tests: `test_integration.py:76`, `:89`.
* Integration state `revert_failed`, or `validation_failed` with a `revert_reason`: the revert was refused and changed nothing. Reasons: `moved` (the target moved while the revert was built), `not_restored` (the checkout could not follow the ref move), `target_checked_out`, `conflict`, `empty`, `not_a_merge`, `not_on_target`, `dirty_target`, `git` (`integration.py:261-303`, `local.py:631-665`). Tests: `test_integration.py:130` (conflict), `:359-381` (moved, dirty_target, target_checked_out, not_restored), `:382`, `:398`, `:418`, `:474-495`.

Operator steps:
1. `integration_record_failed`: do not merge again (it would conflict or duplicate). Read the commit from the 409 detail. If the merge is wrong, revert it with Git on the target branch yourself (`git revert -m 1 <commit>`; the application has no record to revert from). If it is right, leave it; the only loss is the validation and revert controls. Then discard the kept branch from Tasks. The most common cause is a locked database file; fix that (section 4) before the next merge.
2. `audit_record_failed`: nothing to redo. Note the action and time; the missing row is not recoverable (section 5).
3. `revert_failed` or `validation_failed`: read the reason on the integration. `moved` or `not_restored`: check `git status` of the project checkout, fix or stash local changes, and press Revert again (`POST /api/projects/{project_id}/integrations/{integration_id}/revert`, `integration.py:352`; allowed from `merged`, `validated`, `validation_failed`, `revert_failed`). `conflict`: later commits touch the same lines; revert by hand in Git (`git revert -m 1 <merge commit>` and resolve) or fix forward. `dirty_target`: commit or stash the uncommitted change in the target checkout, then retry. `target_checked_out`: the target branch is checked out in a worktree; move that checkout away.
4. Do not edit the `integrations` table by hand.

Known gap: if the server dies between the Git ref move and the integration record, the result is the same as `integration_record_failed` without the response; there is no startup check that reconciles merge commits against `integrations`. Not tested.

## 4. Database: backup, restore and migration failure

Where: `var/foundry.db` (or `VF_DATABASE`). The database runs in SQLite WAL mode with a 10 s busy timeout (`database.py`, T-BE-37), so while the server runs there are also `foundry.db-wal` and `foundry.db-shm` beside it, and a copy of `foundry.db` alone can miss committed data. A cleanly stopped server checkpoints and removes them; if they are still present the server did not stop cleanly: copy all three together, or start and stop the server once to let SQLite settle it. `test_recovery.py` proves no side file remains after a clean close.

Backup, with the server stopped (also before every upgrade, `docs/ARCHITECTURE.md:13`):
1. Stop both servers.
2. Copy `var\foundry.db` together with any `var\foundry.db-wal` and `var\foundry.db-shm` (for example `Copy-Item var\foundry.db* var\backup\`), name the main copy `foundry-<date>-<revision>.db`, and record the revision: `.\.venv\Scripts\python.exe -m alembic current`.

Restore, with the server stopped:
1. Move the damaged file aside (do not delete it): `Move-Item var\foundry.db var\foundry.db.bad`, and move any `-journal`, `-wal`, `-shm` file with it.
2. Remove any stale `var\foundry.db-wal` and `var\foundry.db-shm` left beside the target (they belong to the damaged file and would corrupt the restored one), then `Copy-Item <backup> var\foundry.db`.
3. `.\.venv\Scripts\python.exe -m alembic upgrade head` (a backup from an older build is migrated; one already at head is a no-op).
4. Start the server, then check `GET /api/health` and `GET /api/audit/verify`.
Test: `test_recovery.py::test_file_copy_backup_restores_migrates_to_head_and_audit_verifies` (copy while stopped, restore, upgrade from an older revision to head, data kept, audit chain verifies, the application starts on the restored file).

What a restore loses: everything written after the backup, including audit rows, chat, plans and integration records. The audit chain stays valid and does not show that rows are missing, because dropping the tail cannot be detected without an external copy of the chain head (`audit.py:110-116`). Test: same test (the chain verifies with 3 rows after 5 were written). The files on disk are not rolled back: worktrees, branches and merges made after the backup stay, and they will look orphaned or unrecorded. Run section 2 and section 3 checks after a restore.

Migration failure (`alembic upgrade head` prints an error, or `scripts\backend.ps1` throws "Migration failed"):
1. Do not start the server on a half-migrated file. Do not run `alembic stamp` to silence the error; it declares a schema that may not exist.
2. Read the error. A database stamped with a revision this build does not know (a backup taken from a newer checkout) is refused before any change: `Can't locate revision`. Fix by checking out the matching build, or restore an older backup. Test: `test_recovery.py::test_an_unknown_revision_stops_the_upgrade_and_leaves_the_data_alone`.
3. For any other failure, restore the backup taken before the upgrade (steps above) and report the error text. Run `alembic current` to see which revision the file claims.
4. Never run `alembic downgrade` on the real file unless a backup exists; downgrades can drop tables (`test_database.py:141`).

Known gaps: whether a migration that fails half way leaves the file at its old revision is not tested (SQLite DDL under Alembic is not guaranteed atomic), so the backup is the only dependable way back. There is no integrity command in the application; `PRAGMA integrity_check` through `sqlite3` on a copy is the only check.

## 5. Audit chain verify reports broken

`GET /api/audit/verify` (Settings, Audit log, Verify chain) returns `ok`, `rows`, `first_bad_seq` and `reason` (`audit.py:110-146`). Reasons: `sequence_gap` (a row is missing in the middle), `previous_hash_mismatch` (rows reordered or one replaced), `hash_mismatch` (a stored field changed), `invalid_payload` (unreadable stored data). Tests: `test_audit.py:106`, `:136`.

Meaning: the chain proves the rows at and before `first_bad_seq - 1` were intact when verified; it does not say who or why. Likely causes, in order: a restore of a different file than the one the chain was written in, a manual edit with a SQLite tool (the append-only triggers do not stop someone who owns the file), a disk fault.

Do:
1. Stop writing: no more merges or approvals until you know why. Copy the database file as it is (evidence) before anything else.
2. Compare with the most recent backup: verify that backup too (restore it to a scratch path with `VF_DATABASE`; section 4) to find the last good state and the rows between.
3. If a restore explains it, the break is expected; record that in `docs/IMPLEMENTATION.md`.

Do not: delete or "repair" rows, drop the triggers, renumber `seq`, or recompute hashes to make verify pass. That destroys the only evidence and makes the chain say something false.

Known gap: tail truncation and a full replacement by a consistent chain are not detected (no external anchor; Milestone F row for audit lists it as not done).

## 6. Provider failures: usage limit, sign-in

Symptoms and where they show (fixed operator sentences, `providers.py:110-133`, never raw provider text):
* "<Provider> usage limit reached; try again later or assign another provider." (task error, automatic or manual review reason, session text).
* "<Provider> needs you to sign in again."
* "<Provider> ran out of context for this task."
Chat refuses before spending a call when the provider is not `signed in` (`chat.py:466-469`). Settings, Providers (`GET /api/providers/overview`, `provider_admin.py:109-143`) shows status, CLI version check, the newest categorized failure in the last 7 days and the call budget. `GET /api/providers` is the raw status list.

Tests: `test_failure_reasons.py:43` (task session text), `:82` (mapping), `:87` and `:96` (reviews), `test_provider_admin.py:64`.

Steps:
1. Open Settings, Providers and read the newest failure and the status.
2. Sign in: run the provider's own CLI login in a terminal yourself (`claude` or `codex`), then Refresh the card. The application never handles credentials.
3. Usage limit: wait, or change the role's provider preference (a permission-gated Projects change), then resume the interrupted or failed run. A run that failed on a limit is not resumed automatically; use the run's Resume only when it is `interrupted`, otherwise re-run the task from Tasks.
4. Unknown reasons show category `other` with no message by design; read the session's events instead.

Known gap: no automatic retry or provider failover exists, by design.

## 7. Model-call budget exhausted

`VF_MODEL_CALL_BUDGET` is the number of real model calls one server process may make; the default is 0, which refuses every real call (`main.py:85`, `orchestration.py:189-201`). A mock adapter never spends it. Surfaces: a chat turn fails with error `budget` (`chat.py:472-473`, test `test_orchestration.py:278`); a session turn raises `budget` / "no approved model calls remain" (`sessions.py:454-455`, test `test_runtime.py:496`); Settings, Providers shows `limit`, `used`, `remaining` (`provider_admin.py:139-143`, test `test_provider_admin.py:64`).

Steps: the budget is per process and is not stored, so a restart resets `remaining` to the variable's value. Raise it deliberately: stop the server, set `VF_MODEL_CALL_BUDGET` to the number you approve, start the server. Do not set it high "to be safe". The evaluation command holds its own separate budget from the same variable (`IMPLEMENTATION.md` T-BE-20 entry). A restart with the same variable therefore grants the full amount again; track spend in the Providers overview and the Analytics usage page before restarting.

Known gap: because the budget resets on restart, it is not a hard spending cap across restarts.

## 8. VoidFoundryWorkspaces contents deleted by accident

What happened on 2026-12-17: an Explorer delete removed items from `D:\SoftwareEng\VoidFoundryWorkspaces`; they were restored from the Recycle Bin. If it happens again:
1. Stop the server immediately, and stop any test run. Do not empty the Recycle Bin. Restore the items to the same paths (Recycle Bin, Restore).
2. Check what is back: Resources should list no unexplained `orphaned` items; run `git -C <project repo> worktree list` and `git -C <project repo> branch --list "vf/*"`.
3. Items you cannot restore and what they cost:
   * Safe to lose: `scratch\run-*`, `validation`, `validation-cache`, `bundles`, `benchmarks\bench-*`, `workspaces\<hash>\*`, `pytest-of-<user>`, `.vf-empty-hooks`. They are recreated or rebuilt on demand.
   * Lost work: `worktrees\<project>\<session>` of a `kept` branch (unmerged agent work). The branch `vf/<session id>` still holds committed work in the project repository, so first check `git branch --list "vf/*"` before giving up; only uncommitted worktree changes are gone. If a worktree folder is gone but its branch remains, run `git worktree prune` and the next restart treats it as in section 1 (kept branches are not removed; discard from Tasks if you do not want it). Test: `test_recovery.py::test_restart_removes_orphan_worktrees_and_branches_but_keeps_branches_awaiting_review`.
   * Not safe to lose: `baselines`, `artifacts`, `snapshots` (operator records), the demo folders `e2e-demo`, `s3-demo` and files you wrote there. Restore from backup or the Recycle Bin only.
   * Never in this folder, so unaffected: `var\foundry.db` and the project repositories.
4. After restoring, restart the server and run section 2's check.

Known gap: the application does not detect a partially deleted workspace root; it reports only `orphaned` and `unknown` folders it finds.

## Known gaps (collected)
1. Fixed 2026-12-17 (T-BE-26): a locked file in a workspace no longer makes `recover()` raise at startup; `discard_workspace` (`execution.py:318-332`) logs and leaves the folder. Test: `test_g_rehearsal.py::test_recover_continues_when_one_workspace_cannot_be_deleted` (monkeypatched `rmtree`, not a real Windows lock).
2. No reconciliation of merge commits against `integrations` after a crash between ref move and record.
3. Interrupted sessions cannot be resumed; only plan runs can.
4. Migration atomicity on SQLite is not tested; backup is the recovery path. No application integrity check.
5. The audit chain does not detect tail truncation or a restore of an older file.
6. `VF_MODEL_CALL_BUDGET` resets on every restart.
7. There is no cleanup control in the UI for orphans, and `unknown` folders are never cleaned by the application.

## Source notes
Line numbers are from commit `1f55a76` plus this change. Re-check them when the files change.
* `backend/app/main.py:73` analysis jobs interrupted; `:85` budget; `:88` streaming messages interrupted; `:105` `executor.recover()`; `:106-107` scheduler start.
* `backend/app/execution.py:47` workspace root; `:609` per-database hash folder; `:612-627` `recover`; `:318-323` `discard_workspace`; `:1347-1357` `resume_run`.
* `backend/app/sessions.py:454-455` budget check; `:961-977` `_record_integration`; `:1062-1092` `recover`.
* `backend/app/local.py:39` worktree root; `:366-385` `discard`; `:393-409` `orphans`; `:631-665` `revert`.
* `backend/app/integration.py:38-39` states; `:253-303` revert; `:352-367` revert route.
* `backend/app/branches.py:64-73` `audit_record_failed`.
* `backend/app/audit.py:110-146` `verify`; `backend/app/resources.py:235-248` resources route; `backend/app/provider_admin.py:109-143`; `backend/app/providers.py:109-130`; `backend/app/chat.py:466-473`; `backend/app/database.py:602-612`; `backend/app/tasks.py:258`; `scripts/backend.ps1:3`.
