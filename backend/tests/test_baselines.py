from datetime import UTC, datetime

from sqlalchemy.orm import Session

from backend.app import baselines, database as db, projects, validation
from backend.tests.test_execution_core import Fake, rig  # noqa: F401
from backend.tests.test_validation_loop import TESTS


def test_baseline_comparison_reports_failures_counts_and_duration():
    baseline = baselines.Baseline(id="baseline", revision="a" * 40, profile="profile",
                                  checks=[dict(name="tests", passed=True, total=10, seconds=4.0)],
                                  created_at=datetime.now(UTC))
    result = baselines.compare(baseline, [baselines.Measurement(name="tests", passed=False, total=8, seconds=6.1)])
    assert [item.kind for item in result.findings] == ["new_failure", "lost_tests", "slower"]
    assert result.accepted_by is None
    assert not baselines.compare(baseline, [baselines.Measurement(name="tests", passed=True, total=10,
                                                                seconds=6.0)]).findings


def test_capture_baseline_is_guarded_and_keeps_only_measurements(rig, monkeypatch):
    profile = validation.ValidationProfile(checks=(TESTS,))
    spec = rig.state["spec"]
    rig.state["spec"] = spec.model_copy(update=dict(validation=projects.ValidationSetup(profile=profile)))
    calls = []

    def validate(root, revision, configured):
        calls.append((root, revision, configured))
        return validation.Report(revision=revision, base_revision=None, profile=configured.digest(), seconds=2.0,
                                 checks=(validation.CheckRun(name=TESTS.name, kind="test", exit_code=0,
                                                            seconds=1.5, parsed=validation.Parsed(total=11),
                                                            output="synthetic evidence"),), failures=())

    monkeypatch.setattr(validation, "validate", validate)
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        url = f"/api/projects/{pid}/validation-baselines"
        assert client.post(url, headers={"Origin": "https://example.test"}).status_code == 403
        assert not calls
        created = client.post(url)
        assert created.status_code == 201
        baseline = created.json()
        assert calls == [(rig.root, baseline["revision"], profile)]
        assert baseline["checks"] == [dict(name=TESTS.name, passed=True, seconds=1.5, total=11, failed=[])]
        assert client.get(url).json() == {"baselines": [baseline]}


def test_acceptance_only_unblocks_matching_current_measurement(rig):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        profile, revision = "profile", "a" * 40
        with Session(rig.engine) as session, session.begin():
            conversation = db.Conversation(project_id=pid, title="Synthetic")
            measured = db.ValidationBaseline(project_id=pid, revision=revision, profile=profile, checks=[])
            session.add_all([conversation, measured])
            session.flush()
            plan = db.Plan(project_id=pid, conversation_id=conversation.id, current_version=1)
            session.add(plan)
            session.flush()
            run = db.PlanRun(project_id=pid, plan_id=plan.id, plan_version=1, state="completed",
                             selection={}, requested_by="local-operator")
            session.add(run)
            session.flush()
            execution = db.TaskExecution(run_id=run.id, project_id=pid, plan_id=plan.id, plan_version=1,
                                         task_key="test", attempt=1, state="completed", contract={},
                                         contract_sha="contract", provider="mock")
            agent = db.AgentSession(project_id=pid, driver="task", provider="mock", mode="ask", state="ended",
                                    base_revision=revision, policy_hash="policy")
            session.add_all([execution, agent])
            session.flush()
            regression = baselines.Regression(baseline_id=measured.id, findings=[
                baselines.Finding(check="tests", kind="new_failure", baseline=1, actual=0, test="test_b")])
            record = db.ValidationRun(execution_id=execution.id, session_id=agent.id, attempt=1, revision=revision,
                                      base_revision=revision, profile=profile, passed=True, checks=[], failures=[],
                                      integrity=[], gate=[], patch_lines=1, seconds=4,
                                      regression=regression.model_dump(mode="json"))
            session.add(record)
            session.flush()
            record_id, sid = record.id, agent.id
        url = f"/api/projects/{pid}/validation-runs/{record_id}/accept-regressions"
        with Session(rig.engine) as session:
            assert baselines.acceptance_required(session, pid, sid, revision, profile)
        note = {"note": "  Slower on purpose: new fixtures.  "}
        assert client.post(url, json=note, headers={"Origin": "https://example.test"}).status_code == 403
        assert client.post(url).status_code == 422
        for bad in ({"note": ""}, {"note": "  \n "}, {"note": "x" * 501}, {"note": "password = hunter2hunter2"},
                    {"note": "ok", "extra": 1}, {}):
            assert client.post(url, json=bad).status_code == 422, bad
        with Session(rig.engine) as session:
            assert session.get(db.ValidationRun, record_id).regression["accepted_by"] is None
        accepted = client.post(url, json=note)
        assert accepted.status_code == 200 and accepted.json()["accepted_by"] == "local-operator"
        assert accepted.json()["accepted_note"] == "Slower on purpose: new fixtures."
        again = client.post(url, json={"note": "A different note"})
        assert again.status_code == 200 and again.json() == accepted.json()
        with Session(rig.engine) as session, session.begin():
            assert not baselines.acceptance_required(session, pid, sid, revision, profile)
            assert baselines.acceptance_required(session, pid, sid, "b" * 40, profile)
            session.add(db.ValidationBaseline(project_id=pid, revision=revision, profile=profile, checks=[]))
        with Session(rig.engine) as session:
            assert baselines.acceptance_required(session, pid, sid, revision, profile)


def test_regression_stored_before_the_note_existed_loads_with_null_note():
    old = {"baseline_id": "b", "findings": [], "accepted_by": "local-operator",
           "accepted_at": "2026-01-01T00:00:00Z"}
    assert baselines.Regression.model_validate(old).accepted_note is None
    assert baselines.Regression.model_validate({"baseline_id": "b", "findings": []}).accepted_note is None


def _baseline(**check):
    return baselines.Baseline(id="baseline", revision="a" * 40, profile="profile", created_at=datetime.now(UTC),
                              checks=[dict(name="tests", total=None, seconds=1.0, **check)])


def _now(passed=False, failed=None, total=None):
    return [baselines.Measurement(name="tests", passed=passed, total=total, seconds=1.0, failed=failed)]


def _found(result):
    return [(f.check, f.kind, f.test) for f in result.findings]


def test_new_failing_test_is_a_finding_even_when_the_check_already_failed():
    old = _baseline(passed=False, failed=["test_a"])
    result = baselines.compare(old, _now(failed=["test_a", "test_b"]))
    assert _found(result) == [("tests", "new_failure", "test_b")]
    assert (result.findings[0].baseline, result.findings[0].actual) == (1, 0)
    assert not baselines.compare(old, _now(failed=["test_a"])).findings
    assert not baselines.compare(old, _now(passed=True, failed=[], total=3)).findings


def test_per_test_findings_replace_the_check_level_one_and_are_ordered():
    old = _baseline(passed=True, failed=[])
    assert _found(baselines.compare(old, _now(failed=["test_z", "test_b"]))) == [
        ("tests", "new_failure", "test_b"), ("tests", "new_failure", "test_z")]


def test_failure_without_parsed_tests_or_old_baseline_keeps_check_level_finding():
    assert _found(baselines.compare(_baseline(passed=True, failed=[]), _now(failed=None))) == [
        ("tests", "new_failure", None)]
    assert _found(baselines.compare(_baseline(passed=True), _now(failed=["test_a"]))) == [
        ("tests", "new_failure", None)]
    assert not baselines.compare(_baseline(passed=False), _now(failed=["test_a"])).findings
    old = baselines.Baseline.model_validate(
        dict(id="b", revision="a" * 40, profile="p", created_at=datetime.now(UTC),
             checks=[dict(name="tests", passed=True, total=None, seconds=1.0)]))
    assert old.checks[0].failed is None


def test_measurements_record_sorted_capped_failed_ids():
    def run(failed, total=None):
        check = validation.CheckRun(name="tests", kind="test", exit_code=1, seconds=1.0,
                                    parsed=validation.Parsed(failed=tuple(failed), total=total))
        return baselines.measurements(validation.Report(revision="a" * 40, base_revision=None, profile="p", failures=(),
                                                        seconds=1.0, checks=(check,)))[0].failed
    assert run(["b", "a"]) == ["a", "b"]
    assert run([]) is None and run([], total=2) == []
    assert run([f"t{i:04d}" for i in range(600)]) == [f"t{i:04d}" for i in range(500)]
