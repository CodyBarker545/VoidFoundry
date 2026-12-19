"""Operator messages from recorded provider failures, re-run checks and held task branches."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db, main
from backend.app.adapters.mock import MockAdapter
from backend.app.events import event
from backend.app.execution import RunProblem, reexecution_refusal
from backend.app.local import LocalWorker
from backend.app.providers import provider_failure_message
from backend.tests.test_execution import commit
from backend.tests.test_execution_core import Fake, drive, executions, plan_reply, rig, scoped, start  # noqa: F401
from backend.tests.test_manual_review import finish, kept, post
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_review import ADDED, finding, passing_checks, reply, review_rig  # noqa: F401
from backend.tests.test_validation_loop import edit, rows


USAGE = "Codex usage limit reached; try again later or assign another provider."
TASK_USAGE = f"The task session failed: {USAGE} No patch was accepted."
REVIEW_USAGE = f"the reviewer session failed: {USAGE}"
FAILED_TURN = [{"fail": "provider"}]


def report_provider_reason(monkeypatch, reason):
    turn = MockAdapter.turn

    def scripted(self, ctx, text):
        for ev in turn(self, ctx, text):
            if ev.kind == "turn.failed" and ev.data.get("error") == "provider":
                ev = event(ev.kind, **ev.data, reason=reason)
            yield ev

    monkeypatch.setattr(MockAdapter, "turn", scripted)


@pytest.mark.parametrize(("reason", "message"), [
    ("usageLimitExceeded", TASK_USAGE),
    ("unexpected provider reason with internal information", "The task session failed. No patch was accepted."),
], ids=["usage_limit", "unknown"])
@pytest.mark.slow
def test_task_session_failure_text(rig, monkeypatch, reason, message):
    report_provider_reason(monkeypatch, reason)
    spec = rig.make(mode_ceiling="ask")
    rig.state["spec"] = spec.model_copy(update={
        "permissions": spec.permissions.model_copy(update={"providers": ("mock", "codex")}),
    })
    fake = Fake([plan_reply(scoped("fix", "gameplay_engineer"))])
    app = main.create(rig.engine, {}, chat_providers={"mock": fake},
                      adapters={"codex": lambda: MockAdapter([FAILED_TURN])}, local_worker=LocalWorker())
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as c:
        pid, _, _, run_id = start(c, None)
        run = drive(c, run_id)
        assert (run.state, run.detail) == ("failed", "Did not complete: fix")
        [task] = executions(rig.engine)
        assert (task.state, task.error, task.provider) == ("failed", "session", "codex")
        url = f"/api/projects/{pid}"
        detail = c.get(f"{url}/tasks/{task.id}").json()
        listing = c.get(f"{url}/tasks").json()["executions"][0]
        run_task = c.get(f"{url}/runs/{run_id}").json()["entries"][0]["execution"]
        for view in (detail, listing, run_task):
            assert (view["error"], view["error_text"]) == ("session", message)
        assert detail["events"][-1]["summary"] == message
        [agent] = rows(rig.engine, db.AgentSession)
        assert (agent.outcome, agent.error) == ("discarded", "session")
        assert any(ev.kind == "turn.failed" and ev.data["reason"] == reason
                   for ev in rows(rig.engine, db.SessionEvent))
        assert not rows(rig.engine, db.Patch)


@pytest.mark.parametrize(("reason", "message"), [
    ("rate_limit_exceeded", USAGE),
    ("insufficient_quota", USAGE),
    ("authenticationRequired", "Codex needs you to sign in again."),
    ("login_required", "Codex needs you to sign in again."),
    ("contextWindowExceeded", "Codex ran out of context for this task."),
    ("context_length_exceeded", "Codex ran out of context for this task."),
    ("usageLimitExceeded: private provider text", None),
    ({"reason": "usageLimitExceeded"}, None),
])
def test_provider_failure_mapping(reason, message):
    assert provider_failure_message("codex", reason) == message


@pytest.mark.usefixtures("passing_checks")
def test_automatic_review_reports_provider_reason(review_rig, monkeypatch):
    report_provider_reason(monkeypatch, "usageLimitExceeded")
    r = review_rig.run([[edit("src/calc.py", ADDED)]], [FAILED_TURN])
    [review] = rows(review_rig.engine, db.ReviewRun)
    assert (review.status, review.reason) == ("failed", REVIEW_USAGE)
    assert REVIEW_USAGE in r["out"]["validation"]["escalation"]["reason"]


@pytest.mark.usefixtures("passing_checks")
def test_manual_review_reports_provider_reason(review_rig, monkeypatch):
    report_provider_reason(monkeypatch, "usageLimitExceeded")
    r = kept(review_rig, [FAILED_TURN])
    response = post(r)
    assert response.status_code == 202, response.text
    review = finish(r, response.json()["review_id"])
    assert (review["state"], review["reason"]) == ("failed", REVIEW_USAGE)


@pytest.mark.parametrize(("base_changed", "approval_removed", "limit", "message", "problems"), [
    (True, False, 3, "The base revision changed since this run.",
     ["Plan v1 is stale, not approved", "fix_pricing: approval is stale"]),
    (False, True, 3, "Approval for some tasks is no longer current.",
     ["fix_pricing: approval is pending"]),
    (False, False, 1, "The attempt limit for this plan version is reached for: fix_pricing.",
     ["fix_pricing: attempt limit reached for this plan version"]),
    (False, True, 1, "Some tasks cannot run again: fix_pricing: approval is pending; "
     "fix_pricing: attempt limit reached for this plan version",
     ["fix_pricing: approval is pending", "fix_pricing: attempt limit reached for this plan version"]),
], ids=["base_changed", "approval_only", "attempt_limit_only", "mixed"])
@pytest.mark.slow
def test_stale_run_detail_matches_preview_and_post(rig, base_changed, approval_removed, limit, message, problems):
    rig.state["spec"] = rig.make(max_attempts=limit)
    key = "fix_pricing"
    fake = Fake([plan_reply(scoped(key, "gameplay_engineer"))], respond=lambda _: "No edit payload")
    with rig.client(fake) as c:
        pid, _, _, run_id = start(c, None)
        run = drive(c, run_id)
        assert run.state == "failed"
        assert fake.executed == [key]
        if base_changed:
            (rig.root / "README.md").write_text("# New revision\n")
            commit(rig.root, "changed base")
        if approval_removed:
            with Session(rig.engine) as s, s.begin():
                s.delete(s.scalar(select(db.PlanApproval).filter_by(plan_id=run.plan_id, target=key)))
        url = f"/api/projects/{pid}/runs/{run_id}/reexecute"
        for response in (c.get(f"{url}-preview"), c.post(url)):
            assert response.status_code == 409, response.text
            assert response.json()["detail"] == dict(code="stale_run", detail=message, problems=problems)


def test_mixed_reexecution_detail_is_bounded():
    problems = [RunProblem("task: approval is stale", "approval"), RunProblem("x" * 500)]
    detail = reexecution_refusal(False, problems)
    assert detail == ("Some tasks cannot run again: task: approval is stale; " + "x" * 500)[:500]


@pytest.mark.usefixtures("passing_checks")
@pytest.mark.parametrize(("review_reply", "status", "message"), [
    (reply(finding()), "blocked", "Completed; waiting for your decision on: fix"),
    (reply(), "proposed", "All selected tasks completed"),
], ids=["held", "all_completed"])
def test_completed_run_summary(review_rig, review_reply, status, message):
    r = review_rig.run([[edit("src/calc.py", ADDED)]], [[review_reply]], rounds=0)
    assert r["out"]["status"] == status
    run = r["client"].get(f"/api/projects/{r['pid']}/runs/{r['run_id']}").json()
    assert (run["state"], run["detail"]) == ("completed", message)
