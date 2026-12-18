import json
import os
import subprocess
import threading
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from backend.app import database as db, execution, local as localmode, resources
from backend.tests.test_execution_core import Fake, rig  # noqa: F401


def write(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def link(target, where):
    """A directory junction on Windows, a symlink elsewhere; None when neither can be made."""
    try:
        if os.name == "nt":
            done = subprocess.run(["cmd", "/c", "mklink", "/J", str(where), str(target)], capture_output=True)
            return where if done.returncode == 0 else None
        os.symlink(target, where, target_is_directory=True)
        return where
    except OSError:
        return None


def session(s, pid, sid, state, outcome=None):
    s.add(db.AgentSession(id=sid, project_id=pid, driver="task", provider="mock", mode="plan", state=state,
                          outcome=outcome, base_revision="0" * 40, policy_hash="h"))


@pytest.fixture
def world(rig, monkeypatch):
    worktrees, spaces = rig.tmp / "wt", rig.tmp / "ws"
    worktrees.mkdir()
    spaces.mkdir()
    monkeypatch.setattr(localmode, "WORKTREES", worktrees)
    monkeypatch.setattr(execution, "WORKSPACE_ROOT", spaces)
    return worktrees, spaces


def get(rig, **kw):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        return pid, client.get("/api/resources", **kw), client


def test_items_states_sizes_and_labels(rig, world):
    worktrees, spaces = world
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        ids = {k: str(uuid4()) for k in ("active", "kept", "gone", "ghost", "unchecked")}
        with Session(rig.engine) as s, s.begin():
            session(s, pid, ids["active"], "active")
            session(s, pid, ids["kept"], "ended", "proposed")
            session(s, pid, ids["gone"], "ended", "discarded")
            session(s, pid, ids["unchecked"], "failed", "keep_failed")
        write(worktrees / pid / ids["active"] / "a.txt", 100)
        write(worktrees / pid / ids["active"] / "sub" / "b.txt", 50)
        write(worktrees / pid / ids["kept"] / "k.txt", 10)
        write(worktrees / pid / ids["gone"] / "g.txt", 5)
        write(worktrees / pid / ids["unchecked"] / "u.txt", 5)
        write(worktrees / pid / ids["ghost"] / "x.txt", 7)  # no session row
        write(worktrees / "_merge" / "m.txt", 3)
        own = client.app.state.executor.root
        write(own / "exec1" / "w.txt", 20)
        write(spaces / "otherhash" / "exec2" / "w.txt", 4)
        body = client.get("/api/resources").json()
    by = {i["path_label"]: i for i in body["workspaces"]["items"]}
    act = by[f"wt/{pid}/{ids['active']}"]
    assert (act["kind"], act["state"], act["bytes"], act["files"], act["session_id"], act["project_id"]) == (
        "worktree", "active", 150, 2, ids["active"], pid)
    assert by[f"wt/{pid}/{ids['kept']}"]["state"] == "kept"
    assert by[f"wt/{pid}/{ids['gone']}"]["state"] == "orphaned"
    assert by[f"wt/{pid}/{ids['unchecked']}"]["state"] == "kept"  # a failed Keep is saved work (T-BE-35)
    ghost = by[f"wt/{pid}/{ids['ghost']}"]
    assert ghost["state"] == "orphaned" and ghost["session_id"] is None
    assert by["wt/_merge"]["kind"] == "other" and by["wt/_merge"]["state"] == "unknown"
    assert by[f"ws/{own.name}/exec1"]["kind"] == "workspace" and by[f"ws/{own.name}/exec1"]["state"] == "orphaned"
    assert by["ws/otherhash/exec2"]["state"] == "unknown"
    assert body["workspaces"]["total_bytes"] == 150 + 10 + 5 + 5 + 7 + 3 + 20 + 4
    assert body["workspaces"]["truncated"] is False
    assert body["disk"]["total_bytes"] >= body["disk"]["free_bytes"] > 0
    assert body["measured_at"] and body["seconds"] >= 0
    text = json.dumps(body)
    assert str(rig.tmp) not in text and str(worktrees) not in text and str(spaces) not in text


def test_unrecorded_execution_workspace_is_orphaned(rig, world):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        own = client.app.state.executor.root
        path = own / "run1"
        write(path / "f", 1)
        found = resources.collect(rig.engine, own)
    assert found.items[0].state == "orphaned"


def test_links_are_not_followed(rig, world, tmp_path_factory):
    worktrees, _ = world
    outside = tmp_path_factory.mktemp("outside")
    write(outside / "secret.bin", 5000)
    pid, sid = str(uuid4()), str(uuid4())
    write(worktrees / pid / sid / "own.txt", 2)
    made = link(outside, worktrees / pid / sid / "escape")
    if made is None:
        pytest.skip("cannot create a link here")
    try:
        with rig.client(Fake()) as client:
            body = client.get("/api/resources").json()
    finally:
        if os.name == "nt":
            os.rmdir(made)
    item, = body["workspaces"]["items"]
    assert item["bytes"] == 2 and item["files"] == 2  # the link counts as one entry, its target is not entered
    assert str(outside) not in json.dumps(body)
    # a link at the top level of the root is not an item either
    top = link(outside, worktrees / "linked")
    if top is not None:
        try:
            assert all("linked" not in i.path_label for i in resources.collect(rig.engine, None).items)
        finally:
            if os.name == "nt":
                os.rmdir(top)


def test_caps_set_truncated(rig, world, monkeypatch):
    worktrees, _ = world
    pid = str(uuid4())
    for n in range(5):
        write(worktrees / pid / str(uuid4()) / "f", 1)
    monkeypatch.setattr(resources, "MAX_ITEMS", 3)
    found = resources.collect(rig.engine, None)
    assert len(found.items) == 3 and found.truncated is True
    monkeypatch.setattr(resources, "MAX_ITEMS", 200)
    monkeypatch.setattr(resources, "ITEM_FILES", 2)
    big = worktrees / "_big"
    for n in range(10):
        write(big / f"{n}.txt", 1)
    found = resources.collect(rig.engine, None)
    assert found.truncated is True
    assert next(i for i in found.items if i.path_label == "wt/_big").files <= 2
    monkeypatch.setattr(resources, "ITEM_FILES", 50_000)
    monkeypatch.setattr(resources, "ITEM_SECONDS", -1.0)
    assert resources.collect(rig.engine, None).truncated is True


def test_processes_come_from_tracked_handles(rig, world):
    with rig.client(Fake()) as client:
        app = client.app
        pid, = app.state.active
        sid = str(uuid4())
        with Session(rig.engine) as s, s.begin():
            session(s, pid, sid, "active")
        manager = app.state.sessions
        stop = threading.Event()
        review = threading.Thread(target=stop.wait, daemon=True, name="vf-review-abc")
        review.start()
        dead = threading.Thread(target=lambda: None, daemon=True, name="vf-post-validation-xyz")
        dead.start()
        dead.join()
        live = type("L", (), dict(driver="task", adapter=type("A", (), dict(pid=4321))()))()
        manager.live[sid] = live
        manager.manual_workers["r1"] = review
        app.state.integrations.threads.append(dead)
        try:
            body = client.get("/api/resources").json()
        finally:
            stop.set()
            manager.live.pop(sid)
            manager.manual_workers.pop("r1")
            app.state.integrations.threads.remove(dead)
    procs = body["processes"]
    task, = [p for p in procs if p["kind"] == "task_session"]
    assert task["session_id"] == sid and task["pid"] == 4321 and task["alive"] is True and task["started_at"]
    assert [p["alive"] for p in procs if p["kind"] == "manual_review"] == [True]
    assert [p["alive"] for p in procs if p["kind"] == "validation"] == [False]
    assert {p["kind"] for p in procs} <= {"task_session", "manual_review", "validation", "scheduler"}
    assert "command" not in json.dumps(procs) and "env" not in json.dumps(procs)


def test_local_only_header(rig, world):
    with rig.client(Fake()) as client:
        assert client.get("/api/resources", headers={"X-Void-Foundry": "bad"}).status_code == 403
        assert client.get("/api/resources", headers={"Origin": "https://example.test"}).status_code == 403
        assert client.post("/api/resources").status_code in (403, 405)


def test_running_execution_workspace_is_active(rig, world):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        own = client.app.state.executor.root
        write(own / "running" / "f", 3)
        write(own / "finished" / "f", 3)
        with Session(rig.engine) as s, s.begin():
            conversation = db.Conversation(project_id=pid, title="t")
            s.add(conversation)
            s.flush()
            plan = db.Plan(project_id=pid, conversation_id=conversation.id, current_version=1)
            s.add(plan)
            s.flush()
            run = db.PlanRun(project_id=pid, plan_id=plan.id, plan_version=1, state="active", selection=[],
                             requested_by="t")
            s.add(run)
            s.flush()
            for name, state in (("running", "running"), ("finished", "succeeded")):
                s.add(db.TaskExecution(run_id=run.id, project_id=pid, plan_id=plan.id, plan_version=1, task_key=name,
                                       attempt=1, state=state, contract={}, contract_sha="x", provider="mock",
                                       workspace=str(own / name)))
        found = {i.path_label.rsplit("/", 1)[1]: i.state for i in resources.collect(rig.engine, own).items}
    assert found == {"running": "active", "finished": "orphaned"}


def test_unreadable_entries_mark_truncated_without_error_text(rig, world, monkeypatch):
    worktrees, _ = world
    pid, sid = str(uuid4()), str(uuid4())
    write(worktrees / pid / sid / "ok.txt", 1)
    write(worktrees / pid / sid / "locked" / "x.txt", 1)
    real = os.scandir

    def scandir(path):
        if str(path).endswith("locked"):
            raise PermissionError(13, "denied secret-detail")
        return real(path)
    monkeypatch.setattr(resources.os, "scandir", scandir)
    found = resources.collect(rig.engine, None)
    assert found.truncated is True
    assert "secret-detail" not in found.model_dump_json()
    monkeypatch.setattr(resources.os, "scandir", real)
    assert resources.collect(rig.engine, None).truncated is False


def test_unreadable_top_folder_marks_truncated(rig, world, monkeypatch):
    worktrees, _ = world
    write(worktrees / str(uuid4()) / str(uuid4()) / "f", 1)
    real = os.scandir
    monkeypatch.setattr(resources.os, "scandir",
                        lambda p: (_ for _ in ()).throw(OSError("x")) if Path(p) == worktrees else real(p))
    assert resources.collect(rig.engine, None).truncated is True


def test_empty_workspace_hash_folders_are_ignored(rig, world):
    _, spaces = world
    (spaces / "emptyhash").mkdir()
    assert resources.collect(rig.engine, None).items == []


def test_link_falls_back_to_reparse_attribute(monkeypatch):
    class Stat:
        st_file_attributes = resources.stat.FILE_ATTRIBUTE_REPARSE_POINT if hasattr(
            resources.stat, "FILE_ATTRIBUTE_REPARSE_POINT") else 0x400

    class Entry:  # no is_junction attribute
        def __init__(self, attrs):
            self.attrs = attrs

        def is_symlink(self):
            return False

        def stat(self, follow_symlinks=True):
            assert follow_symlinks is False
            return type("S", (), dict(st_file_attributes=self.attrs))()

    monkeypatch.setattr(resources.stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400, raising=False)
    assert resources._link(Entry(0x400)) is True
    assert resources._link(Entry(0x10)) is False
