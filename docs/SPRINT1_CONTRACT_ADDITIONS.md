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
