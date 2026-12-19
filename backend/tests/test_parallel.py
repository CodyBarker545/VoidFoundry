"""Milestone C18-C19: parallel dispatch, write-scope leases, one-action approval, run view.

Mock adapter only (registered under the claude and codex names to show per-task providers),
synthetic repositories, local mode with worktrees. No model is called.
"""
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import local as lm
from backend.app import main, projects
from backend.app.adapters.mock import MockAdapter
from backend.app.gitsafe import git
from backend.app.scope import globs_overlap, scopes_overlap
from backend.tests.test_execution import snapshot
from backend.tests.test_execution_core import Fake, drive, executions, plan_reply, rig, run_row, settle  # noqa: F401
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_runtime import POLICY, task


def edit(path, content):
    return {"edit": path, "content": content}


def scoped(key, role, scope, deps=()):
    return task(key, role, key.title(), list(deps), write_scope=list(scope))


class Tracker:
    """Records how many sessions are inside a turn at once and which provider ran each."""

    def __init__(self, scripts, hold=None):
        self.scripts, self.hold = scripts, hold
        self.lock = threading.Lock()
        self.inside = self.peak = 0
        self.providers = {}
        self.release = threading.Event()

    def factory(self, provider):
        tracker = self

        class Tracked(MockAdapter):
            def turn(self, ctx, text):
                key = next(k for k in tracker.scripts if f'"title":"{k.title()}"' in text)
                with tracker.lock:
                    tracker.inside += 1
                    tracker.peak = max(tracker.peak, tracker.inside)
                    tracker.providers[key] = provider
                try:
                    if tracker.hold and key in tracker.hold:
                        while not tracker.release.wait(0.02):
                            if ctx.cancel.is_set():  # like a CLI killed mid-turn
                                return
                    self.turns = [list(tracker.scripts[key])]
                    yield from super().turn(ctx, text)
                finally:
                    with tracker.lock:
                        tracker.inside -= 1

        return lambda: Tracked([])


def spec_for(rig, concurrency=2):
    return projects.ProjectSpec(
        name="Synthetic", root=rig.root, marker="README.md", default=True, profiles=("gameplay_engineer",),
        permissions=dict(conversation=True, planning=True, agent_execution=True, providers=["mock", "claude", "codex"]),
        execution=dict(POLICY, concurrency=concurrency),
        preferences={"orchestrator": {"provider": "mock"}, "gameplay_engineer": {"provider": "claude"},
                     "qa_engineer": {"provider": "codex"}})


def client(rig, tracker, *tasks):
    fake = Fake(chat=[plan_reply(*tasks)])
    adapters = {name: tracker.factory(name) for name in ("mock", "claude", "codex")}
    app = main.create(rig.engine, {}, chat_providers={"mock": fake}, adapters=adapters, local_worker=lm.LocalWorker())
    return TestClient(app, base_url="http://localhost", headers=HEADERS)


def plan(c):
    """Plan through Main Chat; returns project id, chat base URL and conversation id."""
    from backend.tests.test_orchestration import send
    pid = c.get("/api/workspace").json()["projects"][0]["id"]
    base = f"/api/projects/{pid}/chat"
    cid = c.post(base, json={}).json()["id"]
    message, _ = send(c, base, cid, "Plan it", intent="plan", provider="mock")
    assert message["meta"]["plan"]["version"] == 1
    return pid, base, cid


def tick_until(c, run_id, done, timeout=30):
    deadline = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < deadline, run_row(c.app.state.executor.engine, run_id).detail
        c.app.state.executor.tick()
        time.sleep(0.05)


# ================================================================ write-scope overlap

@pytest.mark.parametrize("a,b,overlap", [
    ("src/**", "src/ui/x.py", True), ("src/ui/**", "src/game/**", False), ("**/*.py", "tests/a.py", True),
    ("src/a.py", "src/a.py", True), ("src/a.py", "src/b.py", False), ("src", "src/ui/**", False),
    ("src/*.py", "src/ui/**", True), ("tests/**", "src/**", False), ("SRC/**", "src/x.py", True),
])
def test_glob_overlap_is_conservative_and_symmetric(a, b, overlap):
    assert globs_overlap(a, b) is overlap and globs_overlap(b, a) is overlap


def test_scope_lists_overlap_when_any_pair_does():
    assert scopes_overlap(["docs/**", "src/a/**"], ["src/**"])
    assert not scopes_overlap(["docs/**"], ["src/**", "tests/**"])


# ================================================================ C18: parallel dispatch

@pytest.mark.slow
def test_one_action_approves_everything_and_runs_tasks_in_parallel_with_their_own_providers(rig):
    tracker = Tracker({"gameplay": [edit("src/gameplay.py", "G = 1\n")],
                       "checks": [edit("tests/test_checks.py", "def test_checks(): pass\n")]},
                      hold={"gameplay", "checks"})
    rig.state["spec"] = spec_for(rig)
    before = snapshot(rig.root)
    tasks = [scoped("gameplay", "gameplay_engineer", ["src/**"]), scoped("checks", "qa_engineer", ["tests/**"])]
    with client(rig, tracker, *tasks) as c:
        pid, base, cid = plan(c)
        r = c.post(f"{base}/{cid}/plan/approve-all", json={"version": 1, "run": True})
        assert r.status_code == 200 and r.json()["problems"] == [], r.text
        run_id = r.json()["run_id"]
        approvals = r.json()["plan"]["approvals"]
        assert approvals["plan"] == approvals["gameplay"] == approvals["checks"] == "approved"
        c.app.state.executor.tick()
        tick_until(c, run_id, lambda: tracker.inside == 2)  # both sessions are mid-turn at once
        view = c.get(f"/api/projects/{pid}/runs/{run_id}").json()
        assert [e["session"]["live"] for e in view["entries"]] == [True, True] and view["mode"] == "local"
        assert {e["session"]["branch"] for e in view["entries"]} == {
            f"vf/{e['session']['id']}" for e in view["entries"]}  # separate branches
        tracker.release.set()
        run = drive(c, run_id)
        assert run.state == "completed", [(x.task_key, x.error) for x in executions(rig.engine)]
        assert tracker.peak == 2
        assert tracker.providers == {"gameplay": "claude", "checks": "codex"}  # chosen per task's role
        assert {x.provider for x in executions(rig.engine)} == {"claude", "codex"}
        # C10: the conversation is told where the work is, not that nothing changed.
        notes = [m["content"] for m in c.get(f"{base}/{cid}").json()["messages"] if m["role"] == "system"]
        assert sum("Changes are on branch `vf/" in n and "nothing is merged yet" in n for n in notes) == 2, notes
        assert not any("No file changes" in n for n in notes)
        policy = c.get(f"/api/projects/{pid}/tasks").json()["policy"]
        assert policy["mode"] == "local" and policy["allow_full_access"] is False
        # A second approve-all records nothing new and refuses a second active run cleanly.
        again = c.post(f"{base}/{cid}/plan/approve-all", json={"version": 1, "run": False}).json()
        assert again["run_id"] is None and again["problems"] == []
        for e in c.get(f"/api/projects/{pid}/runs/{run_id}").json()["entries"]:
            c.post(f"/api/projects/{pid}/sessions/{e['session']['id']}/discard")
    assert snapshot(rig.root) == before


@pytest.mark.slow
def test_overlapping_write_scopes_wait_without_starving_independent_tasks(rig):
    tracker = Tracker({"first": [edit("src/first.py", "A = 1\n")], "second": [edit("src/second.py", "B = 1\n")],
                       "checks": [edit("tests/test_c.py", "def test_c(): pass\n")]}, hold={"first", "checks"})
    rig.state["spec"] = spec_for(rig)
    tasks = [scoped("first", "gameplay_engineer", ["src/**"]), scoped("second", "gameplay_engineer", ["src/**"]),
             scoped("checks", "qa_engineer", ["tests/**"])]
    with client(rig, tracker, *tasks) as c:
        pid, base, cid = plan(c)
        run_id = c.post(f"{base}/{cid}/plan/approve-all", json={"version": 1, "run": True}).json()["run_id"]
        tick_until(c, run_id, lambda: tracker.inside == 2)
        assert set(tracker.providers) == {"first", "checks"}  # second waits; checks was not starved
        c.app.state.executor.tick()
        assert "second waits for first: overlapping write scope" == run_row(rig.engine, run_id).detail
        assert "second" not in {x.task_key for x in executions(rig.engine)}
        tracker.release.set()
        run = drive(c, run_id)
        assert run.state == "completed" and tracker.peak == 2
        assert set(tracker.providers) == {"first", "second", "checks"}
        for e in c.get(f"/api/projects/{pid}/runs/{run_id}").json()["entries"]:
            c.post(f"/api/projects/{pid}/sessions/{e['session']['id']}/discard")


def test_approve_all_without_execution_only_approves(rig):
    tracker = Tracker({"gameplay": [edit("src/g.py", "G = 1\n")]})
    spec = spec_for(rig)
    rig.state["spec"] = spec.model_copy(update=dict(permissions=spec.permissions.model_copy(
        update=dict(agent_execution=False))))
    with client(rig, tracker, scoped("gameplay", "gameplay_engineer", ["src/**"])) as c:
        pid, base, cid = plan(c)
        assert c.post(f"{base}/{cid}/plan/approve-all", json={"version": 1, "run": True}).status_code == 403
        r = c.post(f"{base}/{cid}/plan/approve-all", json={"version": 1, "run": False}).json()
        assert r["plan"]["approvals"]["plan"] == "approved" and r["run_id"] is None
        assert c.post(f"{base}/{cid}/plan/approve-all", json={"version": 2}).status_code == 409


# ================================================================ C19: run view

@pytest.mark.slow
def test_run_view_session_timeline_and_cancel_one_or_all(rig):
    tracker = Tracker({"first": [edit("src/first.py", "A = 1\n"), {"shell": "pytest -q"}],
                       "checks": [edit("tests/test_c.py", "def test_c(): pass\n")]}, hold={"first", "checks"})
    rig.state["spec"] = spec_for(rig)
    tasks = [scoped("first", "gameplay_engineer", ["src/**"]), scoped("checks", "qa_engineer", ["tests/**"])]
    with client(rig, tracker, *tasks) as c:
        pid, base, cid = plan(c)
        run_id = c.post(f"{base}/{cid}/plan/approve-all", json={"version": 1, "run": True}).json()["run_id"]
        tick_until(c, run_id, lambda: tracker.inside == 2)
        url = f"/api/projects/{pid}"
        view = c.get(f"{url}/runs/{run_id}").json()
        first, checks = view["entries"]
        assert (first["task_key"], first["execution"]["state"], first["session"]["state"]) == ("first", "running", "active")
        assert view["concurrency"] == 2 and set(first["session"]["telemetry"]["unavailable"])
        sid = first["session"]["id"]
        page = c.get(f"{url}/sessions/{sid}/events").json()
        kinds = [e["kind"] for e in page["events"]]
        assert kinds[0] == "session.started" and page["session"]["live"]
        after = page["events"][-1]["sequence"]
        assert c.get(f"{url}/sessions/{sid}/events", params={"after": after}).json()["events"] == []
        # Guard and project ownership.
        assert TestClient(c.app, base_url="http://localhost").get(f"{url}/runs/{run_id}").status_code == 403
        assert c.get(f"/api/projects/{'0' * 8}-0000-4000-8000-{'0' * 12}/runs/{run_id}").status_code == 404
        assert c.get(f"{url}/sessions/{'0' * 8}-0000-4000-8000-{'0' * 12}/events").status_code == 404
        # Cancel one task: the other keeps running.
        assert c.post(f"{url}/tasks/{first['execution']['id']}/cancel").json()["cancelling"]
        tick_until(c, run_id, lambda: c.get(f"{url}/runs/{run_id}").json()["entries"][0]["execution"]["state"]
                   not in ("queued", "running"))
        view = c.get(f"{url}/runs/{run_id}").json()
        assert view["entries"][1]["execution"]["state"] == "running" and view["state"] == "active"
        later = c.get(f"{url}/sessions/{sid}/events", params={"after": after}).json()
        assert not later["session"]["live"] and later["events"]  # the rest of its timeline
        # Cancel all.
        assert c.post(f"{url}/runs/{run_id}/cancel").status_code == 200
        settle(c)
        tracker.release.set()
        assert c.get(f"{url}/runs/{run_id}").json()["state"] == "cancelled"
        assert [x.state for x in executions(rig.engine)] == ["cancelled", "cancelled"]
    # Cancelled sessions leave no worktree or branch behind.
    assert not [b for b in git(["branch", "--format=%(refname:short)"], cwd=rig.root).split() if b.startswith("vf/")]


# ================================================================ C2, C7: task permission mode

@pytest.mark.parametrize("task_mode", ["ask", "auto"])
@pytest.mark.slow
def test_task_sessions_run_in_the_contract_permission_mode(rig, task_mode):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from backend.app import database as db
    tracker = Tracker({"gameplay": [edit("src/g.py", "G = 1\n")]})
    spec = spec_for(rig)
    rig.state["spec"] = spec.model_copy(update=dict(execution=spec.execution.model_copy(update=dict(task_mode=task_mode))))
    with client(rig, tracker, scoped("gameplay", "gameplay_engineer", ["src/**"])) as c:
        pid, base, cid = plan(c)
        run_id = c.post(f"{base}/{cid}/plan/approve-all", json={"version": 1, "run": True}).json()["run_id"]
        assert drive(c, run_id).state == "completed"
        with Session(rig.engine) as s:
            ex = s.scalars(select(db.TaskExecution)).one()
            session = s.scalars(select(db.AgentSession).filter_by(execution_id=ex.id)).one()
            assert ex.contract["permission_mode"] == task_mode and session.mode == task_mode
        for e in c.get(f"/api/projects/{pid}/runs/{run_id}").json()["entries"]:
            c.post(f"/api/projects/{pid}/sessions/{e['session']['id']}/discard")
