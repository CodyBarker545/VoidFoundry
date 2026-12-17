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
        assert baseline["checks"] == [dict(name=TESTS.name, passed=True, seconds=1.5, total=11)]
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
                baselines.Finding(check="tests", kind="slower", baseline=1.0, actual=4.0)])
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
