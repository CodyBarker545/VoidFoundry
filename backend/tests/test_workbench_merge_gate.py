"""T-BE-34: a workbench branch needs a passing validation of its exact commit to be change-approved
and merged, or an operator override bound to that commit. The override substitutes only for MISSING
validation: never for a failed or running one, a required cross-provider review, change approval or
the merge itself. Disposable repositories, scripted mock adapters and a fake check runner; no model
runs (VF_MODEL_CALL_BUDGET=0)."""
import sys
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import local as lm
from backend.app import main, projects, validation as v
from backend.app.adapters.mock import MockAdapter
from backend.app.gitsafe import git
from backend.tests.test_local import lo  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_review import finding, reply
from backend.tests.test_workbench_review import SimpleNS

WAIT = 60  # seconds, a bound on a real signal (thread join or event), never a pause
OFF = projects.ReviewPolicy(mode="off", opt_out_reason="the cross-provider rule is tested separately")
PROTECTED = projects.ReviewPolicy(require_cross_provider=("src/**",))
CHECK = v.Check(name="tests", kind="test", program=str(Path(sys.executable).resolve()), parser="exit_code", timeout=30,
                args=("-c", "pass"))


@pytest.fixture
def gate(lo, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(v, "VALIDATIONS", tmp_path / "validation")
    monkeypatch.setattr(v, "BASE_CACHE", tmp_path / "validation-cache")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("VF_SCHEDULER", "0")
    state = SimpleNS(exit=0, hold=None, ran=[], repo=lo.repo)
    real = v.validate

    def runner(check, cwd, roots):
        state.ran.append(check.name)
        if state.hold is not None:
            assert state.hold.wait(WAIT)
        return v.CheckRun(name=check.name, kind=check.kind, exit_code=state.exit, seconds=0.1)

    monkeypatch.setattr(v, "validate", lambda root, rev, profile, **kw: real(root, rev, profile, runner=runner, **kw))
    clients = []

    class Implementer(MockAdapter):
        script = ()

        def __init__(self):
            super().__init__(self.script)

    class Reviewer(MockAdapter):
        script = ()

        def __init__(self):
            super().__init__([list(self.script)])

    def start(review=OFF, edit="src/feature.py"):
        spec = lo.make(mode_ceiling="auto")
        spec = spec.model_copy(update=dict(
            permissions=spec.permissions.model_copy(update=dict(providers=("mock", "codex"))),
            validation=projects.ValidationSetup(profile=v.ValidationProfile(checks=(CHECK,)), review=review)))
        monkeypatch.setattr(main, "catalog", lambda: [spec])
        app = main.create(lo.engine, {}, adapters={"mock": Implementer, "codex": Reviewer}, local_worker=lo.local)
        client = TestClient(app, base_url="http://localhost", headers=HEADERS)
        client.__enter__()
        clients.append(client)
        Implementer.script = [[{"edit": edit, "content": "value = 1\n"}]]
        base = f"/api/projects/{lo.pid}/sessions"
        row = client.post(base, json={"provider": "mock", "mode": "auto"}).json()
        url = f"{base}/{row['id']}"
        assert client.post(url + "/messages", json={"text": "write one file"}).json()["outcome"] == "completed"
        assert client.post(url + "/end", json={"outcome": "keep"}).json()["outcome"] in ("proposed", "blocked")
        sid = row["id"]

        def tip():
            return git(["rev-parse", row["branch"]], cwd=lo.repo).strip()

        w = SimpleNS(client=client, url=url, sid=sid, tip=tip, Reviewer=Reviewer, manager=app.state.sessions)
        w.validate = lambda rev=None: client.post(url + "/validate", json=dict(revision=rev or tip()))
        w.override = lambda rev=None, reason="reviewed by hand": client.post(
            url + "/validation-override", json=dict(revision=rev or tip(), reason=reason))
        w.approve = lambda: client.post(url + "/approval", json=dict(
            patch_sha256=client.get(url + "/review").json()["approval"]["patch_sha256"]))
        w.merge = lambda: client.post(url + "/merge", json={})
        w.view = lambda: client.get(url + "/review").json()
        w.audit = lambda action: [r for r in client.get("/api/audit", params=dict(limit=500)).json()
                                  if r["action"] == action]

        def settle(rev=None):
            thread = w.manager.validating.get((sid, rev or tip()))
            if thread is not None:
                thread.join(WAIT)
                assert not thread.is_alive()

        def move(name="later.py"):
            with Session(lo.engine) as s:
                path = s.get(db.AgentSession, sid).workspace["path"]
            (Path(path) / name).write_text("X = 1\n")
            git(["add", "-A"], cwd=path)
            lm.lgit(["commit", "-q", "--no-verify", "-m", "later"], cwd=path)

        w.settle, w.move = settle, move
        return w

    state.start = start
    yield state
    for client in clients:
        client.__exit__(None, None, None)


def code(response, status=409):
    assert response.status_code == status, response.text
    return response.json()["detail"]


def validated(w):
    assert w.validate().status_code == 202
    w.settle()
    assert w.view()["workbench_validation"]["state"] == "passed"


def test_normal_validated_merge(gate):
    w = gate.start()
    tip = w.tip()
    assert w.view()["workbench_validation"]["state"] == "missing"
    started = w.validate()
    assert started.status_code == 202 and started.json()["state"] == "running"
    w.settle()
    assert w.view()["workbench_validation"]["state"] == "passed"
    with Session(lo_engine(w)) as s:
        [run] = s.scalars(select(db.ValidationRun)).all()
        assert (run.execution_id, run.session_id, run.integration_id, run.attempt, run.revision, run.passed) == (
            None, w.sid, None, 1, tip, True)
    assert w.approve().status_code == 200
    merged = w.merge()
    assert merged.status_code == 200 and merged.json()["merged"] is True and merged.json()["revision"] == tip
    git(["merge-base", "--is-ancestor", tip, "main"], cwd=gate.repo)
    [row] = w.audit("branch.validate")
    assert row["data"] == dict(revision=tip) and row["actor"] == "local-operator"


def lo_pid(w):
    with Session(w.manager.engine) as s:
        return s.get(db.AgentSession, w.sid).project_id


def lo_engine(w):
    return w.manager.engine


def test_audited_override_then_merge(gate):
    w = gate.start()
    tip = w.tip()
    assert code(w.approve())["code"] == "validation_missing"
    missing = code(w.approve())
    assert f"no passing validation for {tip[:12]}" in missing["detail"] and "record an override" in missing["detail"]
    made = w.override(reason="hand tested on the device")
    assert made.status_code == 201, made.text
    with Session(w.manager.engine) as s:
        [o] = s.scalars(select(db.ValidationOverride)).all()
        assert (o.session_id, o.revision, o.decided_by, o.reason) == (w.sid, tip, "local-operator", "hand tested on the device")
        assert o.created_at is not None
    assert w.view()["workbench_validation"]["state"] == "overridden"
    assert w.approve().status_code == 200
    assert w.merge().json()["merged"] is True
    [row] = w.audit("merge.validation_override")
    assert row["data"]["revision"] == tip and row["data"]["reason_length"] == len("hand tested on the device")
    assert "hand tested" not in str(row["data"]) and row["actor"] == "local-operator"


def test_merge_without_approval_is_refused_even_when_validated(gate):
    w = gate.start()
    validated(w)
    assert code(w.merge())["code"] == "approval_missing"
    w2 = gate.start()
    assert w2.override().status_code == 201
    assert code(w2.merge())["code"] == "approval_missing"


def test_commit_changed_after_validation(gate):
    w = gate.start()
    validated(w)
    w.approve()
    old = w.tip()
    w.move()
    new = w.tip()
    merge = code(w.merge())
    assert merge["code"] == "validation_stale" and old[:12] in merge["detail"] and new[:12] in merge["detail"]
    approve = code(w.approve())
    assert approve["code"] == "validation_stale" and f"now at {new[:12]}" in approve["detail"]
    assert w.view()["workbench_validation"]["state"] == "missing"


def test_commit_changed_after_override(gate):
    w = gate.start()
    assert w.override().status_code == 201
    w.approve()
    old = w.tip()
    w.move()
    merge = code(w.merge())
    assert merge["code"] == "validation_stale" and old[:12] in merge["detail"]
    assert code(w.approve())["code"] == "validation_stale"
    assert code(w.override(rev=old), 409)["code"] == "branch_changed"
    assert w.override().status_code == 201  # a new override for the new commit works
    assert w.approve().status_code == 200 and w.merge().json()["merged"] is True


def fail_the_new_tip(gate, w):
    """The base is measured once while the checks pass; the next commit then fails them."""
    validated(w)
    w.move()
    gate.exit = 1


def test_failed_validation_refuses_override_and_merge(gate):
    w = gate.start()
    fail_the_new_tip(gate, w)
    assert w.validate().status_code == 202
    w.settle()
    assert w.view()["workbench_validation"]["state"] == "failed"
    refused = code(w.override())
    assert refused["code"] == "validation_failed" and "cannot bypass a failed check" in refused["detail"]
    assert w.view()["workbench_validation"]["state"] == "failed"
    assert code(w.approve())["code"] == "validation_failed"
    assert code(w.merge())["code"] == "approval_missing"  # nothing could be approved; the merge-time case is below
    with Session(w.manager.engine) as s:
        assert not s.scalars(select(db.ValidationOverride)).all()
    assert w.audit("merge.validation_override") == []


def test_override_recorded_first_does_not_survive_a_failed_validation(gate):
    w = gate.start()
    fail_the_new_tip(gate, w)
    assert w.override().status_code == 201
    w.validate()
    w.settle()
    assert code(w.approve())["code"] == "validation_failed"


def test_running_validation_refuses_override_and_merge(gate):
    w = gate.start()
    gate.hold = threading.Event()
    assert w.validate().status_code == 202
    try:
        assert w.view()["workbench_validation"]["state"] == "running"
        running = code(w.override())
        assert running["code"] == "validation_running" and f"still running for {w.tip()[:12]}" in running["detail"]
        assert code(w.approve())["code"] == "validation_running"
        assert code(w.merge())["code"] == "approval_missing"
        assert code(w.validate())["code"] == "validation_running"
    finally:
        gate.hold.set()
        w.settle()
    assert w.view()["workbench_validation"]["state"] == "passed"


def test_protected_path_still_needs_a_passing_cross_provider_review(gate):
    w = gate.start(review=PROTECTED)
    assert w.override().status_code == 201
    assert code(w.approve())["code"] == "cross_provider_review_required"
    validated(w)
    assert code(w.approve())["code"] == "cross_provider_review_required"
    # A passing review by the other provider unlocks it, with the override or the validation.
    w.Reviewer.script = [reply()]
    started = w.client.post(w.url + "/review", json=dict(revision=w.tip()))
    assert started.status_code == 202, started.text
    worker = w.manager.manual_workers.get(started.json()["review_id"])
    if worker is not None:
        worker.join(WAIT)
    assert w.client.get(f"{w.url}/reviews/{started.json()['review_id']}").json()["state"] == "passed"
    assert w.approve().status_code == 200 and w.merge().json()["merged"] is True


def test_override_reason_with_a_secret_is_refused(gate):
    w = gate.start()
    secret = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"
    assert code(w.override(reason=f"token {secret}"))["code"] == "secret"
    assert w.override(reason="   ").status_code == 422
    assert w.override(reason="").status_code == 422
    assert w.override(reason="x" * 501).status_code == 422
    with Session(w.manager.engine) as s:
        assert not s.scalars(select(db.ValidationOverride)).all()
    assert w.audit("merge.validation_override") == []


def test_validation_routes_are_guarded_and_workbench_only(gate):
    w = gate.start()
    bare = TestClient(w.client.app, base_url="http://localhost")
    assert bare.post(w.url + "/validate", json=dict(revision=w.tip())).status_code == 403
    assert bare.post(w.url + "/validation-override", json=dict(revision=w.tip(), reason="x")).status_code == 403
    assert code(w.validate("0" * 40))["code"] == "branch_changed"


def test_merge_refused_when_the_same_commit_then_fails_validation(gate):
    for evidence in ("validation", "override"):
        w = gate.start()
        if evidence == "validation":
            validated(w)
        else:
            assert w.override().status_code == 201
        assert w.approve().status_code == 200
        gate.exit = 1
        assert w.validate().status_code == 202  # the same commit, validated again: now failing
        w.settle()
        assert code(w.merge())["code"] == "validation_failed", evidence
        gate.exit = 0


def test_merge_refused_while_the_same_commit_is_validating_again(gate):
    for evidence in ("validation", "override"):
        w = gate.start()
        if evidence == "validation":
            validated(w)
        else:
            assert w.override().status_code == 201
        assert w.approve().status_code == 200
        gate.hold = threading.Event()
        assert w.validate().status_code == 202
        try:
            refused = code(w.merge())
            assert refused["code"] == "validation_running" and w.tip()[:12] in refused["detail"], evidence
        finally:
            gate.hold.set()
            w.settle()
            gate.hold = None


def test_merge_refused_when_the_passing_review_no_longer_counts(gate):
    w = gate.start(review=PROTECTED)
    validated(w)
    w.Reviewer.script = [reply()]
    started = w.client.post(w.url + "/review", json=dict(revision=w.tip()))
    assert started.status_code == 202, started.text
    worker = w.manager.manual_workers.get(started.json()["review_id"])
    if worker is not None:
        worker.join(WAIT)
    assert w.approve().status_code == 200
    # The most recent completed review of the commit decides: a later failed one withdraws the pass.
    with Session(w.manager.engine) as s, s.begin():
        s.add(db.ManualReview(project_id=lo_pid(w), session_id=w.sid, revision=w.tip(), state="failed",
                              same_provider=False, findings=[], finished_at=db.now() + timedelta(seconds=5)))
    assert code(w.merge())["code"] == "cross_provider_review_required"
