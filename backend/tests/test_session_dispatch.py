"""Synthetic plan -> scheduler -> SessionManager -> worker exit gate."""
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db, main
from backend.app.adapters.mock import MockAdapter
from backend.tests.dirworker import DirWorker
from backend.tests.test_execution_core import (Fake, active_leases, drive, executions, plan_reply,
                                               rig, scoped, snapshot, start)
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_runtime import approvals, kinds


def launch(rig, scripts, *tasks, ready=True, mode="ask"):
    rig.state["spec"] = rig.make(mode_ceiling=mode, mode="isolated")  # DirWorker stands in for vf-worker
    fake = Fake(chat=[plan_reply(*tasks)])
    worker = DirWorker(rig.tmp / "wk", ready=ready)
    prompts = []

    class Specialist(MockAdapter):
        def turn(self, ctx, text):
            prompts.append(text)
            yield from super().turn(ctx, text)

    app = main.create(rig.engine, {}, chat_providers={"mock":fake}, worker=worker,
                      adapters={"mock":lambda: Specialist([scripts.pop(0)])})
    return TestClient(app, base_url="http://localhost", headers=HEADERS), worker, prompts, fake


def sessions(engine):
    with Session(engine) as s:
        return s.scalars(select(db.AgentSession).order_by(db.AgentSession.created_at)).all()


@pytest.mark.slow
def test_three_task_plan_through_session_manager(rig):
    before = snapshot(rig.root)
    tasks = [scoped("first", "gameplay_engineer"), scoped("second", "qa_engineer", ["first"]),
             scoped("third", "gameplay_engineer", ["second"])]
    scripts = [[{"ask":"network", "details":{"host":"example.invalid"}}, {"shell":"pytest"},
                {"edit":"tests/unapproved.py", "content":"refused"},
                {"edit":"src/first.py", "content":"FIRST = True\n"}, {"usage":{"input_tokens":13}}],
               [{"edit":"tests/test_first.py", "content":"def test_first(): pass\n"}],
               [{"edit":"src/third.py", "content":"THIRD = True\n"}]]
    client, worker, prompts, fake = launch(rig, scripts, *tasks, mode="auto")
    with client as c:
        pid, _, _, run_id = start(c, None)
        run = drive(c, run_id)
        rows = executions(rig.engine)
        assert run.state == "completed", [(r.task_key, r.error) for r in rows]
        assert [r.task_key for r in rows] == ["first","second","third"]
        assert rows[0].usage == {"input_tokens":13, "turns":1}
        assert not fake.executed and len(prompts) == 3
        assert "src/first.py" in prompts[-1] and "tests/test_first.py" in prompts[-1]
        assert all("Plan it" not in p and "vf-edits" not in p and str(rig.root) not in p for p in prompts)
        records = sessions(rig.engine)
        assert [r.execution_id for r in records] == [r.id for r in rows]
        assert all(r.driver == "task" and r.mode == "ask" and r.outcome == "proposed" for r in records)
        assert approvals(rig.engine, records[0].id) == [
            ("network","deny","task-contract"), ("command","deny","task-contract"),
            ("file_change","deny","task-contract"), ("file_change","allow","task-contract")]
        for r in records:
            sequence = kinds(rig.engine, r.id)
            assert {"approval.requested","approval.resolved","file.changed","turn.completed"} <= set(sequence)
            assert sequence[-2:] == ["checkpoint.created","session.ended"]
        patches = c.get(f"/api/projects/{pid}/changes").json()["changes"]
        assert len(patches) == 3
        assert sorted(f["path"] for p in patches for f in p["files"]) == [
            "src/first.py","src/third.py","tests/test_first.py"]
        assert not worker.workspaces(pid) and not active_leases(rig.engine)
        assert c.app.state.budget.remaining == 0
    assert snapshot(rig.root) == before


@pytest.mark.parametrize("case", ["gate", "cancel", "worker", "failure", "secret"])
@pytest.mark.slow
def test_session_dispatch_failures_do_not_fall_back(rig, case, monkeypatch):
    before = snapshot(rig.root)
    task = scoped("first","gameplay_engineer")
    if case == "secret":
        # A trusted profile is still scanned before dispatch.
        from backend.app import profiles
        seed = profiles.profiles()
        role = seed["gameplay_engineer"]
        seed["gameplay_engineer"] = role.model_copy(update={"instructions":"password=" + "x"*20})
        monkeypatch.setattr(main, "profiles", lambda: seed)
    script = [{"edit":"src/safe.py", "content":"ok\n"}]
    if case == "cancel":
        script.append({"hang":True})
    if case == "failure":
        script.append({"fail":"protocol"})
    client, worker, prompts, fake = launch(rig, [script], task, ready=case!="worker")
    if case == "gate":
        write = worker.agent_write

        def unauthorized(ref, rel, content):
            write(ref, rel, content)
            write(ref, "AGENTS.md", "refused\n")
        monkeypatch.setattr(worker, "agent_write", unauthorized)
    with client as c:
        pid, _, _, run_id = start(c, None)
        executor = c.app.state.executor
        if case == "cancel":
            executor.tick()
            deadline = time.monotonic()+20
            while not prompts and time.monotonic() < deadline:
                time.sleep(0.02)
            assert executor.cancel_run(run_id)
        run = drive(c, run_id)
        assert run.state == ("cancelled" if case == "cancel" else "failed")
        [row] = executions(rig.engine)
        assert row.error == dict(cancel="cancelled", worker="worker", gate="policy",
                                 failure="session", secret="secret")[case]
        assert not fake.executed and not active_leases(rig.engine)
        assert not worker.workspaces(pid) and not c.app.state.sessions.live
        assert not c.get(f"/api/projects/{pid}/changes").json()["changes"]
        if case == "gate":
            assert sessions(rig.engine)[0].outcome == "rejected"
        if case in ("secret", "worker"):
            assert not prompts
    assert snapshot(rig.root) == before


@pytest.mark.slow
def test_a_prompt_that_cannot_be_prepared_ends_the_task_cleanly(rig, monkeypatch):
    """The driver gets send()'s refusal and must finish the run: no live session, worktree or lease."""
    client, worker, prompts, fake = launch(rig, [[]], scoped("first", "gameplay_engineer"))
    start_session = MockAdapter.start

    def real_start(self, ctx):
        yield from start_session(self, ctx)
        self.real = True  # only real adapters are preflighted; the refusal comes before any budget use

    def refuse(self, ctx, text):
        raise ValueError("synthetic")

    monkeypatch.setattr(MockAdapter, "start", real_start)
    monkeypatch.setattr(MockAdapter, "validate_turn_input", refuse, raising=False)
    with client as c:
        pid, _, _, run_id = start(c, None)
        drive(c, run_id)
        [execution] = executions(rig.engine)
        assert (execution.state, execution.error) == ("failed", "session")
        assert not prompts and not c.app.state.sessions.live
        assert not worker.workspaces(pid) and not active_leases(rig.engine)
        [record] = sessions(rig.engine)
        assert record.turns == 0 and record.state != "active"
