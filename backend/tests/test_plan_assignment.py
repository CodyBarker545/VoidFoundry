"""T-RT-1: the operator picks a task's agent and model when approving the plan.

Mock providers only (VF_MODEL_CALL_BUDGET stays 0); the repository is synthetic.
The preferred provider is a fake named "claude" that must never run when the operator
approves the mock adapter instead.
"""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import main, projects
from backend.tests.test_execution_core import (Fake, drive, executions, plan_reply, rig,  # noqa: F401
                                               scoped, writes_own_file)
from backend.tests.test_orchestration import send

TASKS = (scoped("cooldown", "gameplay_engineer"),)


def build(rig, **execution):
    """Project permitting claude and mock, with a claude preference for the gameplay role."""
    spec = projects.ProjectSpec(
        name="Synthetic", root=rig.root, marker="README.md", default=True, profiles=("gameplay_engineer",),
        permissions=dict(conversation=True, planning=True, agent_execution=True, providers=["claude", "mock"]),
        execution=dict(roles=["gameplay_engineer", "qa_engineer"],
                       path_classes=dict(source=dict(globs=["src/**"], protection="writable"),
                                         tests=dict(globs=["tests/**"], protection="writable")),
                       role_write=dict(gameplay_engineer=["source"], qa_engineer=["tests"]), **execution),
        preferences={"orchestrator": {"provider": "mock"},
                     "gameplay_engineer": {"provider": "claude", "model": "pref-model"}})
    rig.state["spec"] = spec
    return spec


def setup(rig, **execution):
    build(rig, **execution)
    mock = Fake(chat=[plan_reply(*TASKS)], respond=lambda key: writes_own_file(key, "gameplay_engineer"))
    preferred = Fake(respond=lambda key: writes_own_file(key, "gameplay_engineer"))
    from fastapi.testclient import TestClient
    from backend.tests.test_orchestration import HEADERS
    app = main.create(rig.engine, {}, chat_providers={"mock": mock, "claude": preferred}, restricted_mode=True)
    c = TestClient(app, base_url="http://localhost", headers=HEADERS)
    c.__enter__()
    pid = c.get("/api/workspace").json()["projects"][0]["id"]
    base = f"/api/projects/{pid}/chat"
    cid = c.post(base, json={}).json()["id"]
    message, _ = send(c, base, cid, "Plan it", intent="plan", provider="mock")
    assert message["meta"]["plan"]["version"] == 1
    return c, pid, f"{base}/{cid}", mock, preferred


def task_of(view, key="cooldown"):
    return next(t for t in view["versions"][-1]["body"]["tasks"] if t["key"] == key)


def approve(c, url, target, **extra):
    return c.post(f"{url}/plan/approve", json=dict(version=1, target=target, **extra))


def test_plan_view_shows_assignment_and_allowed_providers(rig):
    c, _, url, _, _ = setup(rig)
    with c:
        view = c.get(url).json()["plan"]
        assert view["allowed_providers"] == ["claude", "mock"]
        assert task_of(view)["assignment"] == dict(provider="claude", model="pref-model",
                                                   source="preference", editable=True)
    # No preference for the role: the executor's default applies.
    c, _, url, _, _ = setup(rig)
    with c:
        spec = rig.state["spec"]
        spec.preferences.pop("gameplay_engineer")
        view = c.get(url).json()["plan"]
        assert task_of(view)["assignment"]["source"] == "default" and task_of(view)["assignment"]["editable"]


def test_catalog_binding_is_shown_and_fixed(rig):
    c, _, url, _, _ = setup(rig)
    with c:
        spec = rig.state["spec"]
        binding = projects.AgentBinding(agent="fixed_agent", fingerprint="a" * 64, model="fixed-model")
        object.__setattr__(spec.execution, "agent_bindings", {"gameplay_engineer": binding})
        view = c.get(url).json()["plan"]
        assert task_of(view)["assignment"] == dict(provider="fixed_agent", model="fixed-model",
                                                   source="binding", editable=False)
        assert approve(c, url, "cooldown", assignment=dict(provider="mock")).status_code == 409
        assert approve(c, url, "cooldown", assignment=dict(provider="mock")).json()["detail"] == \
            "Assignment fixed by operator binding"


@pytest.mark.slow
def test_approved_override_runs_on_that_adapter_and_is_recorded(rig):
    c, pid, url, mock, preferred = setup(rig)
    with c:
        for target in ("plan",):
            assert approve(c, url, target).status_code == 200
        r = approve(c, url, "cooldown", assignment=dict(provider="mock", model="m-1"))
        assert r.status_code == 200, r.text
        view = r.json()
        assert task_of(view)["assignment"] == dict(provider="mock", model="m-1", source="approved", editable=True)
        assert view["approvals"]["cooldown"] == "approved" and view["allowed_providers"] == ["claude", "mock"]
        assert c.get(url).json()["plan"]["versions"][-1]["body"]["tasks"][0]["assignment"]["source"] == "approved"
        run = c.post(f"/api/projects/{pid}/runs", json=dict(conversation_id=url.rsplit("/", 1)[1], version=1))
        assert run.status_code == 201, run.text
        assert drive(c, run.json()["id"]).state == "completed"
        assert mock.executed == ["cooldown"] and preferred.executed == []
        (row,) = executions(rig.engine)
        assert (row.provider, row.model) == ("mock", "m-1")
        with Session(rig.engine) as s:
            events = s.scalars(select(db.TaskEvent).filter_by(execution_id=row.id, kind="assignment")).all()
        assert len(events) == 1
        assert events[0].summary == "mock / m-1 (approved)"
        assert events[0].data == dict(provider="mock", model="m-1", source="approved")


def test_invalid_assignments_are_rejected(rig):
    c, _, url, _, _ = setup(rig)
    with c:
        assert approve(c, url, "cooldown", assignment=dict(provider="codex")).status_code == 422
        assert approve(c, url, "cooldown", assignment=dict(provider="codex")).json()["detail"] == "Provider not allowed"
        assert approve(c, url, "cooldown", assignment=dict(provider="mock", model="bad model!")).status_code == 422
        r = approve(c, url, "plan", assignment=dict(provider="mock"))
        assert (r.status_code, r.json()["detail"]) == (422, "Assignment needs a task target")
        r = c.post(f"{url}/plan/approve-all", json=dict(version=1, assignments=dict(nope=dict(provider="mock"))))
        assert (r.status_code, r.json()["detail"]) == (422, "Unknown task")
        r = c.post(f"{url}/plan/approve-all", json=dict(version=1, assignments=dict(plan=dict(provider="mock"))))
        assert r.status_code == 422
        # Nothing was approved by the rejected requests.
        assert set(c.get(url).json()["plan"]["approvals"].values()) == {"pending"}


@pytest.mark.slow
def test_approve_all_with_assignments(rig):
    c, _, url, _, _ = setup(rig)
    with c:
        r = c.post(f"{url}/plan/approve-all", json=dict(version=1, assignments=dict(
            cooldown=dict(provider="mock", model="m-2"))))
        assert r.status_code == 200, r.text
        view = r.json()["plan"]
        assert task_of(view)["assignment"]["source"] == "approved" and task_of(view)["assignment"]["model"] == "m-2"
        assert set(view["approvals"].values()) == {"approved"}


@pytest.mark.slow
def test_reapproval_supersedes_and_changed_assignment_makes_old_approval_stale(rig):
    c, _, url, _, _ = setup(rig)
    with c:
        approve(c, url, "plan")
        approve(c, url, "cooldown", assignment=dict(provider="mock", model="m-1"))
        view = approve(c, url, "cooldown", assignment=dict(provider="claude")).json()
        assert task_of(view)["assignment"] == dict(provider="claude", model=None, source="approved", editable=True)
        assert view["approvals"]["cooldown"] == "approved"
        # Approving again without a choice clears it back to the preference.
        view = approve(c, url, "cooldown").json()
        assert task_of(view)["assignment"]["source"] == "preference"
        # An approval made with a choice goes stale when the operator later forbids that provider.
        approve(c, url, "cooldown", assignment=dict(provider="mock"))
        assert c.get(url).json()["plan"]["approvals"]["cooldown"] == "approved"
        spec = rig.state["spec"]
        object.__setattr__(spec.permissions, "providers", ("claude",))
        view = c.get(url).json()["plan"]
        assert view["allowed_providers"] == ["claude"]
        assert view["approvals"]["cooldown"] == "stale"
        assert task_of(view)["assignment"]["source"] == "preference"


# ================================================================ session path (non-restricted)

import threading  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import local as lm  # noqa: E402
from backend.app import task_driver  # noqa: E402
from backend.app.adapters.mock import MockAdapter  # noqa: E402
from backend.tests.test_orchestration import HEADERS  # noqa: E402


def session_rig(rig):
    """Local-mode session manager; claude is preferred, codex and mock are permitted adapters."""
    spec = rig.make(mode_ceiling="ask")
    spec = spec.model_copy(update=dict(
        permissions=spec.permissions.model_copy(update=dict(providers=("mock", "claude", "codex"))),
        preferences=dict(spec.preferences, gameplay_engineer=projects.Preference(provider="claude"))))
    rig.state["spec"] = spec
    made = []

    def factory(name):
        def make():
            made.append(name)
            return MockAdapter([[{"edit": "src/a.py", "content": "A = 1\n"}]])
        return make

    chat = Fake(chat=[plan_reply(*TASKS)])
    app = main.create(rig.engine, {}, chat_providers={"mock": chat},
                      adapters={n: factory(n) for n in ("mock", "claude", "codex")}, local_worker=lm.LocalWorker())
    c = TestClient(app, base_url="http://localhost", headers=HEADERS)
    c.__enter__()
    pid = c.get("/api/workspace").json()["projects"][0]["id"]
    base = f"/api/projects/{pid}/chat"
    cid = c.post(base, json={}).json()["id"]
    message, _ = send(c, base, cid, "Plan it", intent="plan", provider="mock")
    assert message["meta"]["plan"]["version"] == 1
    return c, pid, f"{base}/{cid}", cid, made


@pytest.mark.slow
def test_session_path_runs_the_approved_adapter(rig):
    c, pid, url, cid, made = session_rig(rig)
    with c:
        r = c.post(f"{url}/plan/approve-all", json=dict(version=1, assignments=dict(
            cooldown=dict(provider="codex", model="m-3"))))
        assert r.status_code == 200, r.text
        run = c.post(f"/api/projects/{pid}/runs", json=dict(conversation_id=cid, version=1))
        assert run.status_code == 201, run.text
        assert drive(c, run.json()["id"], timeout=120).state == "completed"
        (row,) = executions(rig.engine)
        assert (row.state, row.provider, row.model) == ("completed", "codex", "m-3")
        assert "codex" in made and "claude" not in made


def dispatched_but_not_started(c, rig, pid, cid, monkeypatch):
    """Dispatch the run but hold the worker so the test can change things before perform()."""
    held = []
    executor = c.app.state.executor
    monkeypatch.setattr(executor, "work", lambda execution_id, cancel: held.append((execution_id, cancel)))
    run = c.post(f"/api/projects/{pid}/runs", json=dict(conversation_id=cid, version=1))
    assert run.status_code == 201, run.text
    executor.tick()
    assert len(held) == 1
    return executor, held[0]


def perform_code(c, executor, held):
    with pytest.raises(Exception) as caught:
        task_driver.perform(executor, c.app.state.sessions, held[0], threading.Event())
    return getattr(caught.value, "code", repr(caught.value))


def test_session_perform_rejects_altered_row(rig, monkeypatch):
    c, pid, url, cid, made = session_rig(rig)
    with c:
        c.post(f"{url}/plan/approve-all", json=dict(version=1, assignments=dict(cooldown=dict(provider="codex"))))
        executor, held = dispatched_but_not_started(c, rig, pid, cid, monkeypatch)
        with Session(rig.engine) as s, s.begin():
            s.get(db.TaskExecution, held[0]).provider = "claude"
        assert perform_code(c, executor, held) == "approval"
        assert made == []  # rejected before any adapter launched


def test_session_perform_rejects_changed_approval(rig, monkeypatch):
    c, pid, url, cid, made = session_rig(rig)
    with c:
        c.post(f"{url}/plan/approve-all", json=dict(version=1, assignments=dict(cooldown=dict(provider="codex"))))
        executor, held = dispatched_but_not_started(c, rig, pid, cid, monkeypatch)
        assert approve(c, url, "cooldown", assignment=dict(provider="mock")).status_code == 200
        assert perform_code(c, executor, held) == "approval"
        assert made == []  # rejected before any adapter launched
