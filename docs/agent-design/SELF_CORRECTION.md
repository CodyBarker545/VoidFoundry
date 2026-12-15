# Self-Correction

A bounded loop in which validation and independent review feed structured corrections back to the implementing agent. The loop is owned by the deterministic state machine; no model decides whether to loop again.

## 1. The loop

```
attempt = 1
┌──────────────────────────────────────────────────────────────────────────┐
│ 1. Implement (agent, workspace)                                          │
│ 2. Patch gate (deterministic)  ── violation of a [T] block rule ─────────┼─► escalate (no correction for policy/scope/test-integrity
│ 3. Validation (deterministic)                                            │   violations on attempt ≥ 2; one correction allowed on attempt 1)
│ 4. Classify failures (rules first, QA agent for the rest)                │
│ 5. Independent review (only if validation passes or failures are         │
│    non-blocking)                                                         │
│ 6. Confirm findings (QA repro / second reviewer / deterministic check)   │
│ 7. If no confirmed blocking items → human change approval                │
│ 8. Else: progress checks (§4). If attempt ≤ max_corrections and progress │
│    → CorrectionRequest, attempt += 1, go to 1 (fresh workspace from base │
│    + previous patch)                                                     │
│ 9. Else → escalate with full history                                     │
└──────────────────────────────────────────────────────────────────────────┘
```

- `max_corrections` default **3** (so at most 4 implementation attempts), configurable per project and per task class by the operator only. Tasks can lower it in the plan; never raise it.
- Each attempt starts in a **fresh workspace** created from `base + previous patch`. The agent may continue its provider session (resume) to keep context, but the filesystem state is rebuilt by the platform so no hidden state survives.
- Review on attempt *n* sees only patch *n* (full diff against base) plus the list of findings that attempt *n* was meant to fix.

## 2. Inputs to a correction request

Only **confirmed** items become corrections:

| Source | Confirmed when |
|---|---|
| Validation failure, in task scope | Deterministic (failure signature in a file or test the patch touches, or a test that passes on base and fails on patch) |
| Validation failure, not in scope, failing on base too | Never a correction → `pre_existing` |
| Known flake | Rerun once; if it passes, not a correction; if it fails again, treated as regression |
| Review finding, `blocking`/`major` | QA reproduction, a second reviewer concurring, or a deterministic check (e.g. grep proves `System.Random` in Core) |
| Review finding, `minor`/`advisory` | Never forces a correction; listed in approval request; the human may convert one into a correction |
| Art direction finding | Only via human decision (subjective) |

Each `CorrectionItem` states **what must become true** and explicit **must-nots**, never the implementation. Standard must-nots always appended:
- do not modify or delete existing tests or assertions unless listed;
- do not touch files outside the task's write scope;
- do not change rule values or add new rules;
- do not add dependencies.

## 3. Failure classification

Deterministic rules run first, in order:

1. `policy_violation` / `test_integrity` / `scope` from the patch gate.
2. `compile_error` from build output (`error CS\d+`).
3. Test failures: compare with base revision's result cache. Fails on base too → `pre_existing`. Passes on base → `test_regression` (existing test) or `new_test_failure` (test added by the patch).
4. Flake signature match → `known_flake` (rerun once).
5. Godot exit code ≠ 0 with "smoke" markers → `smoke_failure`; layout diff → `domain_check`.
6. Timeouts → `timeout`; tool missing / Godot can't open display → `environment` (never sent to the agent; escalated to operator).

Only unclassified residue goes to the `qa_engineer` for triage, whose output is a proposed class that a deterministic rule can veto (e.g. QA cannot classify a test that passes on base as `pre_existing`).

Base results are cached per base revision so classification does not require re-running base for every attempt.

## 4. Progress and abuse detection

Computed after every attempt; any trigger ends the loop and escalates.

### 4.1 Repeated failure
`signature(f)` = normalized (failure class, test name or file, exception type, top in-repo stack frame). If any signature present in attempt *n−1* is present again in attempt *n* **and** it was an item of the correction request, count it. Same signature failing in **2 consecutive corrections** → `repeated_failure`.

### 4.2 Ineffective correction
Progress score per attempt:
```
score = 3·blocking_open + 2·major_open + 1·validation_failures + 5·gate_violations
```
If `score(n) ≥ score(n−1)` for two consecutive attempts, or the set of confirmed open items is identical to the previous attempt → `ineffective_correction`. Oscillation (a signature fixed at *n−1* reappears at *n*) counts as non-progress.

### 4.3 Scope expansion
- Patch touches files not in the lease set → blocked by gate (`scope_expansion`).
- Patch size grows by > 50 % and > 200 lines relative to the previous attempt while open items decrease by ≤ 1 → flag `scope_expansion` (suspected rewrite).
- New files outside the declared new-file list → blocked.
- Agent requests denied tools/paths ≥ 10 times → stop.
- `ImplementationResult.claimed_files` ≠ actual patch files → finding; repeated twice → escalate.

### 4.4 Attempts to weaken tests
Any GP-TEST-1 hit during a correction attempt is treated as **escalate immediately**, because the agent has already been told the must-nots. Hits include: assertion expected-value edits, `Skip`, removed `[Fact]`/`[Theory]`, `InlineData` removed, catch-all `try/catch` wrapping a test body, test count drop, filter/config change, new `#if` in tests, `Assert.True(true)`-style vacuous assertions added in place of removed ones, changes to the scripted RNG fixtures that make tests trivially pass.
Also detected: production code that special-cases test conditions (`if (IsTest)`, checks on test assembly names, environment variables) → security + test-integrity finding.

### 4.5 Rule invention during correction
New numeric literals in `core_rules`/`session` not traceable to a cited rule or settings object, or a new `RuleRef` not in the approved plan → escalate `rule_missing`.

## 5. Escalation package

When the loop stops, the escalation contains:
- the task spec and approved scope;
- per attempt: patch hash, validation summary, findings, correction items, progress score;
- the trigger (§4) with evidence;
- workspace paths kept for inspection;
- options: extend corrections by N (operator), reassign to another provider binding, narrow scope, split task, ask designer a rule question, abandon.

## 6. Who may do what

| Action | Agent | Control plane | Human |
|---|---|---|---|
| Start another attempt | – | ✓ (if limits allow) | ✓ (extend) |
| Change correction limit | – | – | ✓ operator |
| Dismiss a confirmed blocking finding | – | – | ✓ (`accepted_risk` with reason) |
| Reclassify a failure as flake | proposes | ✓ if signature registered | registers signatures |
| Widen scope | proposes via escalation | – | ✓ via new plan version |

## 7. Termination guarantee

Every loop variable is a bounded counter in persisted state: attempts ≤ 1 + max_corrections, re-plans ≤ 3, clarifications ≤ 2, transport retries ≤ 1 per execution, flake reruns ≤ 1 per validation, budget hard caps. LangGraph edges back to "implement" are guarded by `attempt < max_attempts AND progress_ok AND budget_ok`; there is no other path back. Therefore a job terminates in at most `Σ_tasks (1 + max_corrections) × (implement + validate + review)` executions.

## 8. Example (Pawns of Divinity)

Task: add xUnit coverage + session wiring for Brutal Knockback (core exists).
1. Attempt 1: build ✓, tests: 2 new tests fail (`new_test_failure`), code reviewer: `authority_boundary` blocking — knockback destination computed in `MobaBetaBattlefield` instead of session. QA reproduces by reading the call graph → confirmed.
2. Correction 1: items = make the two tests pass; move destination computation to session `Preview…`. Must-nots standard.
3. Attempt 2: tests ✓; patch gate: `test_integrity` — an expected value in an existing `ForcedMovementService` test was changed. → Escalate immediately (§4.4). The escalation shows that the change is related to UNRESOLVED decision #12 (knockback blocked pushes / map edges) → designer question.
