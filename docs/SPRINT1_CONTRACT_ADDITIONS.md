# Sprint 1 backend API contract additions
The original feature 1 section remains in VoidFoundryWorkspaces/sprint1-contract.md. Windows denied appends to that file and the escalation request failed.

## 2. Default cross-provider review (Milestone D)

Local task runs with a validation profile require cross-provider review for protected paths or more than 500 changed lines (added plus removed). Operator catalog settings add globs and may lower the threshold. A nonblank opt_out_reason lets the operator replace those defaults or turn review off. No new endpoint. Existing approval, merge and integration routes can return 409 {code:"cross_provider_review_required", detail:str} when a protected task branch lacks a passing cross-provider review of the current commit.


## 3. Project validation requirements (Milestone D)

GET /api/projects/{pid}/validation-requirements returns 200 {"proposals":[Proposal]}. POST /api/projects/{pid}/validation-requirements/discover (no body) returns the same shape after idempotently recording deterministic stack recommendations.
Proposal = {id:str, key:str, label:str, kind:"test"|"build", state:"proposed"|"approved"|"rejected", check_name:str|null, decided_by:"local-operator"|null, decided_at:datetime|null}.
POST /api/projects/{pid}/validation-requirements/{id}/decision accepts {"decision":"reject"} or {"decision":"approve","check":{"name":str,"kind":"test"|"build"|"lint","program":str,"args"?:[str],"parser"?:"exit_code"|"pytest"|"dotnet","timeout"?:int}} and returns 200 Proposal. The approved command comes from the operator and its kind must match the proposal. It enters the effective profile after approval, including after restart. 409 codes: already_decided, check_conflict, kind_mismatch, scan_unavailable. Standard 403, 404 and 422.

For projects with approved validation requirements, task branch approval and application return the existing 409 approval_stale code when the current commit lacks passing evidence for the effective validation profile.

## 4. Selective re-execution (Milestone D)

POST /api/projects/{pid}/runs/{run_id}/reexecute (no body) returns 201 Run with the new run ID, original base_revision and plan version, selected task keys in tasks, and source_run_id. GET run detail and task run listings include source_run_id (null for ordinary runs). Selection covers failed, cancelled or held attempts, tasks with recorded file overlap, and their transitive dependents among the source run's tasks. Unaffected branches are preserved. 409 codes: run_state, run_active, nothing_to_retry, stale_run (may include problems:[str]). Standard 403 and 404.

The existing run integration action also includes preserved, approved branches from the source run where available.

## 5. Regression baselines (Milestone D)

GET /api/projects/{pid}/validation-baselines returns 200 {"baselines":[Baseline]} newest first. POST to the same path, with no body, measures the project current target HEAD under its configured profile and returns 201 Baseline. Baseline = {id:str, revision:str, profile:str (profile digest), checks:[{name:str, passed:bool, total:int|null, seconds:float}], created_at:datetime}. 409 codes: no_profile, baseline_unavailable.
Each task validation attempt and integration validation run adds id:str and regression: null | {baseline_id:str, findings:[{check:str, kind:"new_failure"|"lost_tests"|"slower", baseline:float, actual:float}], accepted_by:"local-operator"|null, accepted_at:datetime|null}. Duration regressions exceed both 50% and 2 seconds over baseline. Comparison uses the latest baseline with the same profile. Post-integration regressions fail validation. For task validation, POST /api/projects/{pid}/validation-runs/{id}/accept-regressions takes no body and returns 200 Regression for a measured task attempt. Approval/merge requires current regression evidence when a compatible baseline exists and returns existing guarded 409 with code regression_review_required until the findings are accepted. Acceptance does not waive ordinary validation checks. 409 no_regressions when there is no task regression decision available. Standard 403 and 404.

## 6. Best-of-two comparison preview (Milestone D, first slice)

GET /api/projects/{pid}/tasks/{execution_id}/candidate-comparison?other_execution_id={id} returns 200 {"candidates":[Candidate,Candidate]} in requested order. Candidate = {execution_id:str, session_id:str, provider:str, branch:str, revision:str, patch_sha256:str, validation:"passed"|"failed"|"missing", review:"passed"|"findings"|"failed"|"missing"}. The two kept task attempts must belong to the same project, share the same contract hash and base, and use different providers. Validation and review are bound to each current branch tip. 409 incompatible_candidates or candidate_unavailable. Standard 403, 404 and 422. Parallel dispatch, winner selection, CAS discard and a reviewer recommendation are deferred.

## 7. Session counters and task policy

GET /api/projects/{pid}/sessions adds integer tool_calls and denials to each session. GET /api/projects/{pid}/tasks adds policy.validation_profile (profile name, default "default", or null), policy.correction_rounds (integer or null), and policy.review_policy (null without validation, otherwise {mode:"on"|"off", require_cross_provider:[str], cross_provider_lines:int, opt_out_reason:str|null, timeout:int, rules:{[id]:str}, review_all:bool}). These are effective after defaults. No request or error-code changes.

## 8. Per-change review trigger (Milestone D) - Agreed 2026-12-17, not implemented

Decision 2026-12-17 (human): each manual review request has its own review id, is linked to the exact revision and the validation attempt it reviews, and never takes or changes a correction-loop attempt number. The POST returns 202 with the review id; the UI polls that specific review until it reaches passed, findings or failed. This replaces the earlier "attempt = highest + 1" and `review_pending` text below wherever they conflict.

Builds on: review.py:186 run() and :137 select(); validation_loop.py:90 (the only current caller, automatic) and :167 _record_review; branches.py:108 GET sessions/{sid}/review (returns `reviews`); sessions.py:596 kept(); database.py:318 ReviewRun, unique (execution_id, attempt).

POST /api/projects/{pid}/sessions/{session_id}/review (same path as the existing GET, different method) takes {"revision": str (40 hex)} and returns 202 {session_id:str, revision:str, state:"running"}. The server reviews that commit of the kept task branch in the background with review.run, then records a ReviewRun (attempt = highest existing attempt of the execution + 1). The result appears in GET .../review `reviews` as today. GET .../review adds `review_pending: str|null` (revision under review, null when none) so the UI can poll; no other change to that response.
Preconditions, checked in order: kept task branch (else existing 409 state); revision equals the current branch tip; the same revision has a passing validation run when the project has a validation profile; no review of this session is running; no completed review of this revision with status passed or findings. A failed review of the revision may be retried. No provider override: select() picks the reviewer as it does for automatic review.
409 codes {code, detail}: state (not kept), branch_changed (revision is not the tip; detail carries no Git output), validation_missing, review_active, already_reviewed (a passed or findings review exists for this revision), no_other_provider (policy needs cross-provider review for this change and select() would return same_provider). Standard 403, 404, 422 (malformed revision). Requires agent_execution in local mode like the other branch actions (branches.py:55).
A review that cannot run (reviewer session failure, oversize diff) is not an HTTP error: it records a ReviewRun with status "failed" and a reason, as automatic review does.
Agreed responses (2026-12-17, these supersede the shapes above):
- POST .../sessions/{session_id}/review → 202 {review_id:str, session_id:str, revision:str, validation_attempt:int, trigger:"manual", state:"running"}. The review record exists from this moment (state "running"); validation_attempt is the attempt whose passing validation of this revision satisfied the precondition (null only when the project has no validation profile). Storage is the backend's choice (a new table or new ReviewRun columns with an Alembic revision), but a manual review must not occupy or renumber the (execution_id, attempt) slots that validation_loop.py uses.
- GET /api/projects/{pid}/sessions/{session_id}/reviews/{review_id} → 200 {review_id, session_id, revision, validation_attempt, trigger:"manual"|"automatic", state:"running"|"passed"|"findings"|"failed", reason:str|null, findings:[Finding], provider:str|null, started_at:datetime, finished_at:datetime|null}. 404 for an unknown id or one belonging to another session. The UI polls this until state is not "running"; "failed" is a terminal state shown with its reason, not an HTTP error.
- GET .../review `reviews` also lists manual reviews, each with review_id, trigger and validation_attempt; `review_pending` is not added. review_active (409) means a review of this session is in state "running".

## 9. Re-run selection preview (Milestone D) - Agreed 2026-12-17, not implemented

Decision 2026-12-17 (human): selection_hash stays optional on POST reexecute for compatibility. The UI always sends the hash of the preview the operator saw; on 409 selection_stale it re-fetches the preview, shows the new selection and waits for the operator to confirm again (it never re-submits on its own).

Builds on: tasks.py:225 POST runs/{run_id}/reexecute (no body today); execution.py:613 reexecute_run, which selects at :634-645 and creates the run at :659; reexecution.py:14 affected() (failed seeds, overlap, transitive dependents).

GET /api/projects/{pid}/runs/{run_id}/reexecute-preview returns 200 {run_id:str, plan_version:int, base_revision:str, selection_hash:str (64 hex), tasks:[{key:str, reason:"failed"|"path_overlap"|"dependent", because:[str]}], retained:[str]}. tasks is in plan order. reason "failed" is a seed (failed, cancelled or held attempt; because is []). "path_overlap" means the task has a recorded file overlap with a seed's paths (because lists seed keys it overlaps). "dependent" means it depends, directly or transitively, on a selected task (because lists its selected direct dependencies). A task that is both takes "failed" first, then "dependent", then "path_overlap". retained lists keys whose approved branches are preserved. The call writes nothing and queues nothing; it shares the selection and precondition code of reexecute (the code at execution.py:619-646 moves into one function both routes call).
selection_hash = sha256 of canonical JSON of {source_run_id, plan_version, base_revision, tasks (ordered keys), contract_hashes (key to hash, as pinned at execution.py:647)}.
POST .../reexecute accepts an optional body {"selection_hash": str}. When present and different from the hash recomputed under the dispatch lock, it returns 409 {code:"selection_stale", detail} and creates nothing. Absent body keeps today's behavior (section 4). The 201 response is unchanged.
409 codes of the preview: run_state, run_active, nothing_to_retry, stale_run (may include problems:[str]), the same as section 4. Standard 403 and 404. No new route collides: only reexecute exists under runs/{run_id} for this purpose.

## 10. Accept-regression note (Milestone D) - Agreed 2026-12-17, not implemented

Decision 2026-12-17 (human): the note is required and must be nonblank after stripping. Callers checked on main c59214b before agreeing: the only client is frontend/src/validation/ValidationPanel.tsx:41 (plus backend/tests/test_baselines.py:80 and frontend/tests/sprint-validation.test.tsx:108-120, which change with it); no script or other caller exists. The breaking change below therefore ships together with the UI change.

Builds on: baselines.py:136 POST validation-runs/{id}/accept-regressions (no body, :136-150); baselines.py:31 Regression; projects.py:170 and :180-183 (opt_out_reason: stripped, 1 to 500 characters, find_secret check); candidates.py:51 (reads regression.accepted_by).

POST /api/projects/{pid}/validation-runs/{id}/accept-regressions now requires {"note": str}. note is whitespace-stripped, 1 to 500 characters, and rejected with 422 when secretscan.find_secret matches (same rules and validator style as opt_out_reason; Strict forbids extra fields). Response is 200 Regression with the new field accepted_note:str|null (null until accepted, and null for runs accepted before this change). Acceptance stays idempotent: a second call returns the stored Regression unchanged, keeping the first note and time; its note is ignored. 409 no_regressions and standard 403 and 404 are unchanged.
Storage: inside the existing ValidationRun.regression JSON (database.py:287), so no Alembic revision. Returned everywhere Regression already appears (task validation attempts and the accept response). No request change for integration validation runs, which are not acceptable.
Breaking for clients: a body-less call now returns 422. The frontend must send the note; the backend may not keep a body-less fallback.

## 11. Best of two: pick and discard (Milestone D) - Agreed 2026-12-17, not implemented

Decision 2026-12-17 (human), superseding the request and failure rules below where they conflict:
- The body also requires "expected_winner_revision": str (40 hex, the winner's Candidate.revision the operator saw).
- Both expected revisions are checked, under the same lock, before anything is deleted or recorded. If either branch tip differs, the call returns 409 {code:"stale_revision", detail, changed:["winner"|"loser", ...]} and leaves both branches, both worktrees, both sessions and candidate_decisions untouched.
- The loser branch is then deleted by compare-and-swap. Only after that delete succeeds is the loser's session outcome set to "discarded" (as discard_branch does) and the decision row written. If the compare-and-swap fails (the tip moved in between), the result is the same 409 stale_revision with nothing changed.
- Removing the loser's worktree after a successful delete is cleanup: failure there is recorded as a session.warning worktree_cleanup_failed (as T-FLAKE-4 does after a merge), not an error; the 200 response is returned.

Builds on: candidates.py:17 Candidate, :32 compatible(), :38 candidate(), :61 GET candidate-comparison; local.py:499 _update_refs (atomic update-ref --stdin with verify/delete, the CAS primitive); local.py:329 discard (today `branch -D`, unconditional, so a CAS variant is new); sessions.py:838 discard_branch; sessions.py:596 kept().

POST /api/projects/{pid}/tasks/{execution_id}/candidate-decision takes {"other_execution_id": str, "winner_execution_id": str (one of the two ids), "expected_loser_revision": str (40 hex, the Candidate.revision the operator saw)} and returns 200 {winner:Candidate, loser:{execution_id:str, session_id:str, branch:str, revision:str, outcome:"discarded"}, decided_by:"local-operator", decided_at:datetime}. The two attempts must pass the section 6 compatibility checks. Both candidates must have validation "passed" and review not "failed" at their current tips. The loser branch is deleted with `git update-ref -d refs/heads/<branch> <expected_loser_revision>` (CAS) and its worktree removed; the winner branch is untouched and still merges through the existing approval and merge routes. The decision is recorded in a new table candidate_decisions (project_id, winner_execution_id, loser_execution_id, loser_revision, decided_by, decided_at; unique on each execution id) with an Alembic revision.
GET candidate-comparison adds decision: null | {winner_execution_id:str, decided_at:datetime}.
409 codes {code, detail}: incompatible_candidates and candidate_unavailable (as section 6), candidate_not_validated (either side lacks passing validation or has a failed review, or has unaccepted regressions), stale_revision (loser tip differs from expected_loser_revision, nothing deleted), already_decided (either execution is in candidate_decisions; a repeat of the identical decision returns 200 with the stored result). Standard 403, 404 and 422 (winner not one of the pair, malformed revision). The route sits beside tasks.py `/tasks/{execution_id}` and `/tasks/{execution_id}/cancel`; no existing route has the name candidate-decision.
