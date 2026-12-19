# Agent contracts

The orchestrator proposes dependencies and plans. The developer proposes implementations and tests. The reviewer inspects the result independently and cites regressions and gaps. Only the mock diagnostic executes through the orchestration layer.

Registry settings describe intent. Effective permissions come from deterministic code. Scope is scratch only, tools empty, approval mandatory, corrections zero, timeout 1–60 seconds. Provider defaults choose models for diagnostics. Knowledge entries and instructions are metadata. Disabled roles cannot run a diagnostic.

Treat model text as untrusted. Never parse prose into permission changes. A future validated task must include immutable scope, independent test evidence, review disposition and a human decision when required. Record failures, cancellations and timeouts separately from quality metrics.

Specialist profiles (global registry, project addenda, AI-proposed profiles) are instruction text only. A profile can never grant itself permissions, enable tools, name executables or providers, or bypass a platform check. Proposed profiles have no authority fields, need human approval bound to their hash, and stay inactive until an approved task contract selects them. Prefer reusing a profile, then customizing it with an addendum, and propose a new one only for a capability gap. Milestone C task execution uses separate limits from diagnostics (`ExecutionPolicy` in `projects.py`). The 1–60 second diagnostic limits above still apply to diagnostics.

Agent sessions and task runs (Milestones C and C.5) are not diagnostics. The agent uses its provider's real tools in its own Git worktree and branch (trusted local mode) or inside the isolated worker (optional isolated mode), within a permission mode the human chooses under an operator ceiling. It may commit to its own branch; it never pushes or merges. Its own test runs are working steps, not evidence: D validates independently. Merging is the human's action after the review gate (and, from Milestone D, independent validation). See [AGENT_RUNTIME.md](AGENT_RUNTIME.md).

## Tests: what earns a place in the suite

Adopted 2026-12-18 (T-SUITE-POLICY). Fixture choices are in [TESTING.md](TESTING.md#which-fixture-to-use).

1. **Every test protects a behaviour someone relies on.** Name the behaviour in the test name or docstring. It can be a safety promise or a user-visible rule.
   - Safety promises: no push, exact-commit approval, protected paths, secrets, keep never loses work, merge and revert, the model-call budget.
   - No tests of wording alone, internal call order alone, or mock calls alone.
2. **Use the cheapest test that proves it.** Prefer a unit test on the function. Then use the light fixtures in Part B. A full flow (plan → run → validation → review → merge) is allowed **once per feature**. Other cases of that feature test their branch directly.
3. **Merge before you add.** If a new check fits an existing test of the same flow (for example, an audit row written during a merge), add the assertion there instead of rebuilding the flow.
4. **Parametrize only for genuinely different code paths.** Ten 404 checks on one route are one test with a loop, not ten tests with ten setups.
5. **Per-ticket budget**: at most **+15 tests** and **+20 s of summed test time** (setup + call + teardown, from `--durations`). Going over is allowed with a one-line reason in the report, if the reviewer agrees.
6. **Time per test**: aim for under **1 s**. Over **5 s**, the test must be marked `slow` and justified. Over **15 s** is refused, unless it is the single end-to-end test of its feature.
7. **No real child test runs and no real models.**
   - Review-flow tests get prepared validation results by default.
   - A test that asserts about validation itself carries `@pytest.mark.validation_test` and `@pytest.mark.usefixtures("real_checks")`. The guard fails at setup if the second is missing.
   - Never call a real model (`VF_MODEL_CALL_BUDGET=0`).
8. **No sleeps as waits.** Wait on a signal: a join, an event, or a poll with a deadline of at most 60 s.
9. **Every thread, executor or background turn a test starts is stopped in `finally`** (interrupt, deny or cancel) with a bounded wait. Never let a `with ThreadPoolExecutor` block wait on a turn that might not end. Use `hanging_sends` in `test_workbench.py` for scripted turns.
10. **Shared fixtures live in `backend/tests/conftest.py`** (or `backend/tests/support/`, once T-SUITE-6 lands). Don't copy a rig into a new file. Don't add new imports of fixtures from another `test_*.py` file; extend the shared one.
11. **Assert codes and states, not copy.** Check `detail.code`, states and roles. Check exact text only when the wording is the requirement.
