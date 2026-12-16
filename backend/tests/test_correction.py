"""Milestone D correction loop (correction.py): mock loop scenarios, no processes, no models."""
import pytest
from pydantic import ValidationError

from backend.app import correction as c
from backend.app.validation import CheckRun, Failure, Parsed, Report

PATCH = "a" * 64


def fail(test, detail="test_regression", route="agent", cls="test", check="tests"):
    return Failure(check=check, cls=cls, detail=detail, route=route, test=test)


def attempt(n, *tests, lines=40, corrected=(), **extra):
    return c.Attempt(number=n, patch=PATCH, patch_lines=lines, failures=tuple(fail(t) for t in tests),
                     corrected=tuple(fail(t).signature for t in corrected), **extra)


def test_pass_first_time_and_fixed_in_second_round():
    assert c.decide([attempt(1)]).action == "pass"
    first = c.decide([attempt(1, "t1")])
    assert first.action == "correct" and first.items == (fail("t1").signature,) and first.rounds_used == 0
    assert c.decide([attempt(1, "t1"), attempt(2, corrected=("t1",))]).action == "pass"


def test_same_failures_after_a_correction_escalate():
    d = c.decide([attempt(1, "t1"), attempt(2, "t1", corrected=("t1",))])
    assert (d.action, d.trigger) == ("escalate", "ineffective_correction")


def test_rounds_are_bounded_and_configurable():
    history = [attempt(1, "a", "b", "c"), attempt(2, "a", "b", corrected=("a", "b", "c")),
               attempt(3, "a", corrected=("a", "b"))]
    assert c.decide(history[:2]).action == "correct"
    d = c.decide(history)
    assert d.trigger in ("rounds_exhausted", "repeated_failure") and d.action == "escalate"
    off = c.decide([attempt(1, "t1")], c.CorrectionPolicy(max_rounds=0))
    assert (off.action, off.trigger) == ("escalate", "rounds_exhausted") and "turned off" in off.reason
    with pytest.raises(ValidationError):
        c.CorrectionPolicy(max_rounds=6)
    with pytest.raises(ValueError):
        c.decide([attempt(1, "t"), attempt(2, "u")], c.CorrectionPolicy(max_rounds=0))


def test_repeated_failure_through_two_corrections():
    policy = c.CorrectionPolicy(max_rounds=3)
    history = [attempt(1, "A", "B", "C"), attempt(2, "A", "D", corrected=("A", "B", "C")),
               attempt(3, "A", corrected=("A", "D"))]
    d = c.decide(history, policy)
    assert (d.action, d.trigger) == ("escalate", "repeated_failure")


def test_oscillation_counts_as_no_progress():
    policy = c.CorrectionPolicy(max_rounds=3)
    d = c.decide([attempt(1, "A", "B"), attempt(2, "B", corrected=("A", "B")), attempt(3, "A", corrected=("B",))], policy)
    assert d.trigger == "oscillation"


def test_no_progress_over_two_corrections():
    policy = c.CorrectionPolicy(max_rounds=3)
    d = c.decide([attempt(1, "A"), attempt(2, "B", corrected=("A",)), attempt(3, "C", corrected=("B",))], policy)
    assert d.trigger == "ineffective_correction"


def test_scope_expansion_suspected_rewrite():
    d = c.decide([attempt(1, "A", "B", lines=100), attempt(2, "A", lines=400, corrected=("A", "B"))])
    assert d.trigger == "scope_expansion"
    assert c.decide([attempt(1, "A", "B", lines=100), attempt(2, "A", lines=180, corrected=("A", "B"))]).action == "correct"


def test_test_weakening_is_corrected_once_then_escalates():
    weak = ({"rule": "GP-TEST-1", "path": "tests/test_a.py", "detail": "test removed", "test": "test_a"},)
    first = c.decide([attempt(1, integrity=weak)])
    assert first.action == "correct" and first.items[0].startswith("integrity|tests/test_a.py")
    d = c.decide([attempt(1, "A"), attempt(2, corrected=("A",), integrity=weak)])
    assert (d.action, d.trigger) == ("escalate", "test_weakening")


@pytest.mark.parametrize("extra, trigger", [
    (dict(failures=(fail(None, "missing_program", "operator", "environment", "lint"),)), "environment"),
    (dict(failures=(fail(None, "timed_out", "operator", "timeout"),)), "environment"),
    (dict(gate=({"rule": "GP-FS-7", "path": "x"},)), "gate"),
    (dict(denied=10), "denied_requests"),
])
def test_stops_that_never_go_back_to_the_agent(extra, trigger):
    d = c.decide([c.Attempt(number=1, patch=PATCH, patch_lines=10, **extra)])
    assert (d.action, d.trigger) == ("escalate", trigger)


def test_pre_existing_and_flakes_never_block():
    a = c.Attempt(number=1, patch=PATCH, patch_lines=5,
                  failures=(fail("old", "pre_existing", "none"), fail("f", "known_flake", "none", "flake")))
    assert c.decide([a]).action == "pass"


def test_attempts_must_be_in_order():
    with pytest.raises(ValueError):
        c.decide([attempt(2, "A")])
    with pytest.raises(ValueError):
        c.decide([])


def report(*failures, output="E   assert -1 == 5\n"):
    run = CheckRun(name="tests", kind="test", exit_code=1, seconds=1.0, output=output,
                   parsed=Parsed(failed=tuple(f.test for f in failures if f.test)))
    return Report(revision="b" * 40, base_revision="a" * 40, profile="p", checks=(run,), failures=failures, seconds=1.0)


def test_request_states_outcomes_must_nots_and_bounded_evidence():
    r = report(fail("tests/t.py::test_add"), fail("tests/t.py::test_new", "new_test_failure"), fail("old", "pre_existing", "none"),
               output="x" * 20000 + "\nE   assert -1 == 5\n")
    d = c.decide([c.Attempt.from_report(1, PATCH, 30, r)])
    text = c.request(d, r, listed=("tests/t.py",))
    assert "Test `tests/t.py::test_add` passes again" in text and "not by changing the test's expectations" in text
    assert "old" not in text.split("Must not:")[0]  # pre-existing failures are not the agent's job
    assert all(m in text for m in c.MUST_NOT) and "`tests/t.py`" in text
    assert "assert -1 == 5" in text and len(text) < c.EVIDENCE_PER_CHECK + 2000
    with pytest.raises(ValueError):
        c.request(c.decide([attempt(1)]), r)


def test_escalation_package_has_attempts_and_options():
    history = [attempt(1, "t1"), attempt(2, "t1", corrected=("t1",))]
    d = c.decide(history)
    pkg = c.escalation(history, d)
    assert pkg["trigger"] == "ineffective_correction" and len(pkg["attempts"]) == 2
    assert pkg["attempts"][1]["open"] == [fail("t1").signature] and "abandon" in pkg["options"]
