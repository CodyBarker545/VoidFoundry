"""Effective review policy binds approvals and contracts for validated projects."""
import sys
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import execution, projects, readiness, task_driver, validation
from backend.app.sessions import SessionError
from backend.tests.test_execution_core import Fake, executions, plan_reply, rig, scoped, start  # noqa: F401
from backend.tests.test_plan_assignment import dispatched_but_not_started, session_rig


APPROVAL_REASON = "execution policy changed since the approval was recorded"
CONTRACT_REASON = "execution policy changed since the contract was bound"


def with_review(spec: projects.ProjectSpec, **review) -> projects.ProjectSpec:
    check = validation.Check(name="tests", kind="test", program=str(Path(sys.executable).resolve()))
    setup = projects.ValidationSetup(profile=validation.ValidationProfile(checks=(check,)),
                                     review=projects.ReviewPolicy(**review))
    return spec.model_copy(update=dict(validation=setup))


@pytest.fixture
def plain(tmp_path):
    return projects.ProjectSpec(name="Synthetic", root=tmp_path, marker=None)


def test_policy_hash_is_stable_for_same_spec(plain):
    spec = with_review(plain)
    assert execution.policy_hash(spec) == execution.policy_hash(spec.model_copy(deep=True))


def test_policy_hash_without_validation_ignores_review_defaults(plain, monkeypatch):
    spec = with_review(plain)
    plain_before = execution.policy_hash(plain)
    validated_before = execution.policy_hash(spec)
    monkeypatch.setattr(projects, "DEFAULT_CROSS_PROVIDER_PATHS",
                        (*projects.DEFAULT_CROSS_PROVIDER_PATHS, "private/**"))
    assert execution.policy_hash(plain) == plain_before
    assert execution.policy_hash(spec) != validated_before


@pytest.mark.parametrize("change", [
    pytest.param(dict(mode="off"), id="mode"),
    pytest.param(dict(require_cross_provider=("private/**",)), id="protected-glob"),
    pytest.param(dict(cross_provider_lines=100), id="line-threshold"),
])
def test_policy_hash_changes_with_effective_review_policy(plain, change):
    review = dict(mode="on", opt_out_reason="Synthetic review opt-out")
    assert execution.policy_hash(with_review(plain, **review)) != execution.policy_hash(
        with_review(plain, **(review | change)))


def test_policy_hash_version_binds_validated_projects(plain, monkeypatch):
    spec = with_review(plain)
    before = execution.policy_hash(spec)
    settings_before = readiness.settings_hash(spec)
    plain_before = execution.policy_hash(plain)
    assert execution.POLICY_HASH_VERSION == 2
    monkeypatch.setattr(execution, "POLICY_HASH_VERSION", 3)
    assert execution.policy_hash(spec) != before
    assert readiness.settings_hash(spec) != settings_before
    assert execution.policy_hash(plain) == plain_before


@pytest.fixture
def approved_run(rig):
    rig.state["spec"] = with_review(rig.make())
    fake = Fake(chat=[plan_reply(scoped("rules", "gameplay_engineer"))])
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        yield c, pid, f"{base}/{cid}", cid, run_id


def change_live_policy(c, pid):
    spec = with_review(c.app.state.active[pid], cross_provider_lines=100)
    c.app.state.active[pid] = spec
    return spec


@pytest.mark.slow
def test_review_policy_change_stales_plan_and_task_approvals(approved_run):
    c, pid, url, cid, run_id = approved_run
    runs = f"/api/projects/{pid}/runs"
    assert c.get(url).json()["plan"]["approvals"] == dict(plan="approved", rules="approved")
    assert c.post(f"{runs}/{run_id}/cancel").status_code == 200
    change_live_policy(c, pid)

    assert c.get(url).json()["plan"]["approvals"] == dict(plan="stale", rules="stale")
    result = c.post(runs, json=dict(conversation_id=cid, version=1))
    assert result.status_code == 409
    assert result.json()["detail"]["problems"] == [
        f"Plan v1 is stale, not approved: {APPROVAL_REASON}",
        f"rules: approval is stale: {APPROVAL_REASON}",
    ]
    renewed = c.post(f"{url}/plan/approve-all", json=dict(version=1))
    assert renewed.status_code == 200
    assert renewed.json()["plan"]["approvals"] == dict(plan="approved", rules="approved")


def test_review_policy_change_stops_active_run(approved_run):
    c, pid, _, _, run_id = approved_run
    change_live_policy(c, pid)
    c.app.state.executor.advance(run_id)

    run = c.get(f"/api/projects/{pid}/runs/{run_id}").json()
    assert (run["state"], run["detail"]) == ("failed", APPROVAL_REASON)


def test_dispatch_reports_stale_policy_approval(approved_run, rig):
    c, pid, _, _, run_id = approved_run
    change_live_policy(c, pid)
    c.app.state.executor.dispatch(run_id, "rules")

    (row,) = executions(rig.engine)
    task = c.get(f"/api/projects/{pid}/tasks/{row.id}").json()
    assert (task["state"], task["error"]) == ("failed", "approval")
    assert task["events"][-1]["summary"] == APPROVAL_REASON


@pytest.fixture
def dispatched_task(rig, monkeypatch):
    c, pid, url, cid, made = session_rig(rig)
    with c:
        c.app.state.active[pid] = with_review(c.app.state.active[pid])
        response = c.post(f"{url}/plan/approve-all", json=dict(version=1))
        assert response.status_code == 200
        executor, (execution_id, cancel) = dispatched_but_not_started(c, rig, pid, cid, monkeypatch)
        yield c, pid, url, executor, execution_id, cancel, made


def test_task_driver_reports_stale_contract_policy(dispatched_task):
    c, pid, _, executor, execution_id, cancel, made = dispatched_task
    change_live_policy(c, pid)
    task_driver.run(executor, c.app.state.sessions, execution_id, cancel)

    task = c.get(f"/api/projects/{pid}/tasks/{execution_id}").json()
    assert (task["state"], task["error"]) == ("failed", "approval")
    assert task["events"][-1]["summary"] == CONTRACT_REASON
    assert made == []


@pytest.mark.parametrize("same_project", [True, False])
def test_review_session_reports_stale_contract_policy(dispatched_task, rig, same_project):
    c, pid, _, _, _, _, made = dispatched_task
    (row,) = executions(rig.engine)
    contract = execution.TaskContract.model_validate(row.contract)
    spec = change_live_policy(c, pid)

    with pytest.raises(SessionError) as caught:
        c.app.state.sessions.start(spec=spec, project_id=pid if same_project else "other",
                                   provider="mock", mode="plan", driver="review", contract=contract,
                                   upstream_branches=("vf/synthetic",))
    assert caught.value.code == "contract"
    expected = CONTRACT_REASON if same_project else "review sessions need the task's current contract"
    assert caught.value.detail == expected
    assert made == []


@pytest.mark.parametrize("policy_changed", [True, False])
@pytest.mark.slow
def test_reexecution_reports_when_original_contract_policy_changed(dispatched_task, rig, policy_changed):
    c, pid, url, _, execution_id, _, _ = dispatched_task
    with Session(rig.engine) as s, s.begin():
        row = s.get(db.TaskExecution, execution_id)
        run_id = row.run_id
        row.state = "failed"
        s.get(db.PlanRun, run_id).state = "failed"
        if not policy_changed:
            row.contract = dict(row.contract, title="Different contract title")
            row.contract_sha = execution.digest(row.contract)
    retry = f"/api/projects/{pid}/runs/{run_id}/reexecute"
    if policy_changed:
        change_live_policy(c, pid)
        stale = c.post(retry)
        assert stale.status_code == 409
        detail = stale.json()["detail"]
        assert detail["code"] == "stale_run"
        assert f"Plan v1 is stale, not approved: {APPROVAL_REASON}" in detail["problems"]
        assert c.post(f"{url}/plan/approve-all", json=dict(version=1)).status_code == 200

    result = c.post(retry)
    assert result.status_code == 409
    expected = CONTRACT_REASON if policy_changed else "The original task contract is no longer current"
    assert result.json()["detail"] == dict(code="stale_run", detail=expected)
