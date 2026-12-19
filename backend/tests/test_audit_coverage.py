"""T-BE-27: audit rows for the revert, manual review and run operator actions, and the dispatch-time
execution check. Disposable SQLite databases and Git repositories; mock providers only, so no model runs
(VF_MODEL_CALL_BUDGET=0)."""
import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import audit, database as db
from backend.app import execution as ex
from backend.app.secretscan import find_secret
from backend.tests.test_change_approval import approve, kept, merge  # noqa: F401 (fixture)
from backend.tests.test_execution_core import (  # noqa: F401 (fixtures)
    DIAMOND, ROLES, Fake, active_leases, drive, executions, plan_reply, rig, run_row, scoped, start, writes_own_file)
from backend.tests.test_integration import move_target_with_guard, revert, settled
from backend.tests.test_manual_review import finish, gated, post
from backend.tests.test_review import passing_checks, reply, review_rig  # noqa: F401
from backend.tests.test_local import lo  # noqa: F401 (fixture used by gate)
from backend.tests.test_workbench_merge_gate import gate  # noqa: F401 (fixture)


def fail_audit_record(*args, **kwargs):
    raise RuntimeError("synthetic storage failure")


def rows_of(client, action):
    rows = client.get("/api/audit", params=dict(limit=500)).json()
    return [row for row in reversed(rows) if row["action"] == action]


def only(client, action):
    [row] = rows_of(client, action)
    assert row["actor"] == "local-operator" or action == "integration.auto_revert"
    assert not find_secret(json.dumps(row["data"]))
    rows = client.get("/api/audit", params=dict(limit=500)).json()
    assert client.get("/api/audit/verify").json() == dict(ok=True, rows=len(rows), first_bad_seq=None, reason=None)
    return row


# ---------------------------------------------------------------- integration.revert

def test_human_revert_writes_an_audit_row(kept, review_rig):
    r = kept()
    approve(r)
    merged = merge(r).json()
    settled(r, merged["integration_id"])
    out = revert(r, merged["integration_id"])
    assert out.status_code == 200 and "audit_record_failed" not in out.json()
    row = only(r["client"], "integration.revert")
    assert (row["project_id"], row["subject_type"], row["subject_id"]) == (r["pid"], "integration", merged["integration_id"])
    assert row["data"] == dict(integration_id=merged["integration_id"], kind="merge", merge_commit=merged["commit"],
                               revert_commit=out.json()["commit"], reason=None)
    assert revert(r, merged["integration_id"]).status_code == 409
    assert len(rows_of(r["client"], "integration.revert")) == 1  # a refused revert writes nothing


def test_revert_succeeds_and_flags_when_the_audit_fails(kept, review_rig, monkeypatch, caplog):
    r = kept()
    approve(r)
    merged = merge(r).json()
    settled(r, merged["integration_id"])
    monkeypatch.setattr(audit, "record", fail_audit_record)
    out = revert(r, merged["integration_id"])
    assert out.status_code == 200
    assert out.json()["reverted"] is True and out.json()["audit_record_failed"] is True
    assert out.json()["integration"]["state"] == "reverted"
    assert "synthetic storage failure" not in caplog.text
    monkeypatch.undo()
    assert rows_of(r["client"], "integration.revert") == []


@pytest.mark.validation_test
@pytest.mark.usefixtures("real_checks")
def test_automatic_revert_is_audited_with_the_platform_actor(kept, review_rig):
    r = kept()
    active = r["client"].app.state.active
    spec = active[r["pid"]]
    active[r["pid"]] = spec.model_copy(update=dict(validation=spec.validation.model_copy(
        update=dict(revert_on_failure=True))))
    move_target_with_guard(review_rig)
    approve(r)
    merged = merge(r).json()
    body = settled(r, merged["integration_id"])
    assert body["state"] == "reverted" and body["reverted_by"] == "platform"
    row = only(r["client"], "integration.auto_revert")
    assert row["actor"] == "platform" and row["subject_id"] == merged["integration_id"]
    assert row["data"]["merge_commit"] == merged["commit"] and row["data"]["revert_commit"] == body["revert_commit"]
    assert row["data"]["reason"] == "checks_failed"
    assert rows_of(r["client"], "integration.revert") == []


# ---------------------------------------------------------------- review.request

def test_manual_review_request_writes_an_audit_row(review_rig, passing_checks):
    r = gated(review_rig, [[{"fail": "provider"}], [reply()]])
    started = post(r)
    assert started.status_code == 202 and "audit_record_failed" not in started.json()
    finish(r, started.json()["review_id"])
    row = only(r["client"], "review.request")
    assert (row["project_id"], row["subject_type"], row["subject_id"]) == (r["pid"], "session", r["sid"])
    assert row["data"] == dict(review_id=started.json()["review_id"], revision=r["tip"],
                               reviewer_provider="codex", same_provider=False)
    assert post(r, revision="0" * 40).status_code == 409
    assert len(rows_of(r["client"], "review.request")) == 1  # a refused request writes nothing


def test_manual_review_is_accepted_and_flagged_when_the_audit_fails(review_rig, passing_checks, monkeypatch):
    r = gated(review_rig, [[{"fail": "provider"}], [reply()]])
    monkeypatch.setattr(audit, "record", fail_audit_record)
    started = post(r)
    assert started.status_code == 202 and started.json()["audit_record_failed"] is True
    assert finish(r, started.json()["review_id"])["state"] == "passed"
    monkeypatch.undo()
    assert rows_of(r["client"], "review.request") == []


# ---------------------------------------------------------------- run.*

def make_run(rig, plan, respond=None):
    fake = Fake([plan_reply(*plan)], respond=respond or (lambda k: writes_own_file(k, ROLES.get(k, "gameplay_engineer"))))
    return fake


def test_run_create_cancel_and_resume_write_audit_rows(rig):
    fake = make_run(rig, [scoped("rules", "gameplay_engineer")])
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        created = only(c, "run.create")
        assert (created["project_id"], created["subject_type"], created["subject_id"]) == (pid, "run", run_id)
        assert created["data"] == dict(run_id=run_id, plan_version=1, task_count=1, conversation_id=cid)
        cancelled = c.post(f"/api/projects/{pid}/runs/{run_id}/cancel")
        assert cancelled.status_code == 200 and "audit_record_failed" not in cancelled.json()
        assert only(c, "run.cancel")["data"] == dict(run_id=run_id, plan_version=1)
        assert c.post(f"/api/projects/{pid}/runs/{run_id}/cancel").status_code == 409
        assert len(rows_of(c, "run.cancel")) == 1 and rows_of(c, "run.resume") == []


def test_run_create_succeeds_and_flags_when_the_audit_fails(rig, monkeypatch):
    fake = make_run(rig, [scoped("rules", "gameplay_engineer")])
    with rig.client(fake) as c:
        pid = c.get("/api/workspace").json()["projects"][0]["id"]
        base = f"/api/projects/{pid}/chat"
        cid = c.post(base, json={}).json()["id"]
        from backend.tests.test_execution import approve_all
        from backend.tests.test_orchestration import send
        send(c, base, cid, "Plan it", intent="plan", provider="mock")
        approve_all(c, base, cid)
        monkeypatch.setattr(audit, "record", fail_audit_record)
        created = c.post(f"/api/projects/{pid}/runs", json=dict(conversation_id=cid, version=1))
        assert created.status_code == 201 and created.json()["audit_record_failed"] is True
        assert run_row(rig.engine, created.json()["id"]).state == "active"
        monkeypatch.undo()
        assert rows_of(c, "run.create") == []


@pytest.mark.slow
def test_run_reexecute_writes_an_audit_row(rig):
    fake = make_run(rig, DIAMOND, respond=lambda k: "no edit block" if k == "checks" else writes_own_file(k, ROLES[k]))
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        assert drive(c, run_id).state == "failed"
        retried = c.post(f"/api/projects/{pid}/runs/{run_id}/reexecute")
        assert retried.status_code == 201, retried.text
        row = only(c, "run.reexecute")
        assert row["subject_id"] == retried.json()["id"]
        assert row["data"]["source_run_id"] == run_id and row["data"]["plan_version"] == 1
        assert row["data"]["task_count"] == len(retried.json()["tasks"])


# ---------------------------------------------------------------- dispatch execution check (T-BE-28)

@pytest.mark.slow
def test_dispatch_refuses_when_execution_was_disabled_and_resumes_after_re_enabling(rig):
    fake = make_run(rig, [scoped("rules", "gameplay_engineer")])
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)  # created while enabled
        spec = c.app.state.active[pid]
        perms = spec.permissions.model_copy(update=dict(agent_execution=False))
        c.app.state.active[pid] = spec.model_copy(update=dict(permissions=perms))
        # advance() already fails a run whose approvals went stale (the policy hash covers permissions), so
        # the window this guard closes is a change between advance() choosing a task and dispatching it.
        c.app.state.executor.dispatch(run_id, "rules")
        run = run_row(rig.engine, run_id)
        assert (run.state, run.detail) == ("interrupted", ex.DISPATCH_DISABLED)
        assert executions(rig.engine) == [] and fake.executed == [] and active_leases(rig.engine) == []
        shown = c.get(f"/api/projects/{pid}/runs/{run_id}").json()
        assert shown["state"] == "interrupted" and shown["detail"] == ex.DISPATCH_DISABLED
        assert c.post(f"/api/projects/{pid}/runs/{run_id}/resume").status_code == 403  # still disabled
        c.app.state.active[pid] = spec  # re-enabled
        resumed = c.post(f"/api/projects/{pid}/runs/{run_id}/resume")
        assert resumed.status_code == 200 and resumed.json()["state"] == "active"
        assert "audit_record_failed" not in resumed.json()
        assert only(c, "run.resume")["data"] == dict(run_id=run_id, plan_version=1)
        assert drive(c, run_id).state == "completed"
        assert fake.executed == ["rules"]


# ---------------------------------------------------------------- branch.validate, merge.validation_override (T-BE-34)

def test_workbench_validation_actions_write_audit_rows(gate):
    w = gate.start()
    assert w.validate().status_code == 202
    w.settle()
    assert w.override(reason="by hand, no check available").status_code == 201
    row = only(w.client, "merge.validation_override")
    assert row["data"]["reason_length"] == len("by hand, no check available") and "by hand" not in json.dumps(row["data"])
    assert (row["subject_type"], row["subject_id"]) == ("session", w.sid)
    assert only(w.client, "branch.validate")["data"] == dict(revision=w.tip())
    assert w.validate("0" * 40).status_code == 409
    assert len(rows_of(w.client, "branch.validate")) == 1  # a refused request writes nothing


def test_workbench_override_is_accepted_and_flagged_when_the_audit_fails(gate, monkeypatch):
    w = gate.start()
    monkeypatch.setattr(audit, "record", fail_audit_record)
    made = w.override()
    assert made.status_code == 201 and made.json()["audit_record_failed"] is True
    monkeypatch.undo()
    assert rows_of(w.client, "merge.validation_override") == []
