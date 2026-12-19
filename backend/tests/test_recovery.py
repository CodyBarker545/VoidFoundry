"""Recovery steps that docs/RECOVERY.md relies on, exercised through main.create on disposable
SQLite files and disposable Git repositories. Claims already proved elsewhere are cited in the
runbook, not repeated here. No model runs (the mock adapter and a scripted chat fake only)."""
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from backend.app import audit, main
from backend.app import database as db
from backend.app import local as lm
from backend.app.adapters.mock import MockAdapter
from backend.app.gitsafe import git
from backend.tests.dirworker import DirWorker
from backend.tests.test_execution_core import Fake, rig  # noqa: F401 (fixture)
from backend.tests.test_orchestration import HEADERS


def open_app(engine, tmp_path):
    """The application on `engine` with mock adapters, a local worker and an unready sandbox worker
    (so startup never probes wsl.exe). Entering the client runs the lifespan, hence recovery."""
    app = main.create(engine, {}, chat_providers={"mock": Fake()}, adapters={"mock": lambda: MockAdapter([])},
                      worker=DirWorker(tmp_path / "dirworker", ready=False), local_worker=lm.LocalWorker())
    return TestClient(app, base_url="http://localhost", headers=HEADERS)


def project_id(client):
    pid, = client.app.state.active
    return pid


def make_worktree(root: Path, pid: str, sid: str) -> Path:
    """What a local-mode session leaves behind: a worktree under WORKTREES and a vf/ branch."""
    path = lm.worktree_path(pid, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    git(["worktree", "add", "-q", "-b", lm.branch_name(sid), str(path)], cwd=root)
    return path


def vf_branches(root: Path) -> list[str]:
    return [b for b in git(["for-each-ref", "--format=%(refname:short)", "refs/heads/vf/"], cwd=root).split()]


def resource_items(client, state):
    body = client.get("/api/resources").json()
    return [i for i in body["workspaces"]["items"] if i["state"] == state]


# ------------------------------------------------------------------ restart reconciliation

def test_restart_reconciles_sessions_reviews_and_analysis_jobs(rig, tmp_path):  # noqa: F811
    """RECOVERY.md section 1: a restart marks every live record of the dead process."""
    with open_app(rig.engine, tmp_path) as c:
        pid = project_id(c)
    ids = {k: str(uuid.uuid4()) for k in ("live", "starting", "ended", "review_session")}
    with Session(rig.engine) as s, s.begin():
        for key, state in (("live", "active"), ("starting", "starting"), ("ended", "ended")):
            s.add(db.AgentSession(id=ids[key], project_id=pid, driver="task", provider="mock", mode="auto",
                                  state=state, outcome="proposed" if state == "ended" else None,
                                  base_revision="0" * 40, policy_hash="h"))
        s.flush()
        s.add(db.ManualReview(project_id=pid, session_id=ids["ended"], revision="a" * 40, state="running"))
        s.add(db.ManualReview(project_id=pid, session_id=ids["ended"], revision="b" * 40, state="passed"))
        s.add(db.AnalysisJob(project_id=pid, kind="requirements", provider="mock", state="running"))
        s.add(db.AnalysisJob(project_id=pid, kind="requirements", provider="mock", state="completed"))

    with open_app(rig.engine, tmp_path):
        pass

    with Session(rig.engine) as s:
        rows = {r.id: (r.state, r.error) for r in s.scalars(select(db.AgentSession))}
        assert rows[ids["live"]] == ("interrupted", "interrupted")
        assert rows[ids["starting"]] == ("interrupted", "interrupted")
        assert rows[ids["ended"]] == ("ended", None)  # a kept branch is not a live session
        reviews = {r.revision[0]: (r.state, r.reason) for r in s.scalars(select(db.ManualReview))}
        assert reviews == {"a": ("failed", "interrupted"), "b": ("passed", None)}
        assert sorted(j.state for j in s.scalars(select(db.AnalysisJob))) == ["completed", "interrupted"]


@pytest.mark.slow
def test_restart_removes_orphan_worktrees_and_branches_but_keeps_branches_awaiting_review(rig, tmp_path):  # noqa: F811
    """RECOVERY.md sections 1 and 2: startup cleanup of local worktrees, including one whose folder
    was deleted by hand (the Explorer case), while a kept (proposed) branch survives."""
    with open_app(rig.engine, tmp_path) as c:
        pid = project_id(c)
    kept, crashed, deleted = (str(uuid.uuid4()) for _ in range(3))
    with Session(rig.engine) as s, s.begin():
        s.add(db.AgentSession(id=kept, project_id=pid, driver="task", provider="mock", mode="auto",
                              state="ended", outcome="proposed", base_revision="0" * 40, policy_hash="h"))
    kept_path = make_worktree(rig.root, pid, kept)
    crashed_path = make_worktree(rig.root, pid, crashed)
    deleted_path = make_worktree(rig.root, pid, deleted)
    shutil.rmtree(deleted_path)  # deleted outside Git: the branch and the worktree record remain
    assert deleted_path.resolve().as_posix().lower() in git(["worktree", "list", "--porcelain"], cwd=rig.root).lower()

    with open_app(rig.engine, tmp_path):
        pass

    assert vf_branches(rig.root) == [f"vf/{kept}"]
    assert kept_path.is_dir() and not crashed_path.exists() and not deleted_path.exists()
    listed = git(["worktree", "list", "--porcelain"], cwd=rig.root).lower()
    assert kept_path.resolve().as_posix().lower() in listed
    assert crashed_path.resolve().as_posix().lower() not in listed and deleted_path.resolve().as_posix().lower() not in listed


def test_resources_page_shows_an_orphan_workspace_and_a_restart_removes_only_this_databases_folder(rig, tmp_path, monkeypatch):  # noqa: F811
    """RECOVERY.md sections 1 and 2: the page that reports orphans, then the startup cleanup that
    removes this database's own folder and never another database's."""
    from backend.app import execution
    spaces = tmp_path / "ws"
    spaces.mkdir()
    monkeypatch.setattr(execution, "WORKSPACE_ROOT", spaces)
    other = spaces / "otherdb000000" / "exec-x"
    other.mkdir(parents=True)
    (other / "keep.txt").write_text("another database's workspace\n")
    with open_app(rig.engine, tmp_path) as c:
        own = c.app.state.executor.root
        orphan = own / "left-by-a-crash"
        (orphan / "src").mkdir(parents=True)
        (orphan / "src/partial.py").write_text("half written\n")
        shown = resource_items(c, "orphaned")
        assert [i["path_label"] for i in shown] == [f"ws/{own.name}/left-by-a-crash"]
        assert [i["path_label"] for i in resource_items(c, "unknown")] == ["ws/otherdb000000/exec-x"]
        # Leave the orphan on disk across the "crash": a clean stop only removes an empty root.
    assert orphan.exists()
    with open_app(rig.engine, tmp_path) as c:
        assert not orphan.exists()
        assert resource_items(c, "orphaned") == []
    assert (other / "keep.txt").exists()


def test_manual_cleanup_of_an_orphan_worktree_with_git(rig, tmp_path):  # noqa: F811
    """RECOVERY.md section 2: the operator steps. `git branch -d` refuses an unmerged session branch,
    `-D` removes it; `git worktree prune` clears a worktree whose folder was deleted by hand."""
    pid, sid, gone = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    path = make_worktree(rig.root, pid, sid)
    (path / "src/new.py").write_text("X = 1\n")
    git(["add", "-A"], cwd=path)
    lm.lgit(["commit", "-q", "--no-verify", "-m", "work"], cwd=path)
    gone_path = make_worktree(rig.root, pid, gone)
    shutil.rmtree(gone_path)

    pruned = git(["worktree", "list", "--porcelain"], cwd=rig.root)
    assert "prunable" in pruned  # git itself reports the missing folder
    git(["worktree", "prune"], cwd=rig.root)
    assert gone_path.resolve().as_posix().lower() not in git(["worktree", "list", "--porcelain"], cwd=rig.root).lower()

    git(["worktree", "remove", "--force", str(path)], cwd=rig.root)
    refused = subprocess.run(["git", "-C", str(rig.root), "branch", "-d", f"vf/{sid}"], capture_output=True, text=True)
    assert refused.returncode != 0 and "not fully merged" in refused.stderr
    git(["branch", "-D", f"vf/{sid}"], cwd=rig.root)
    git(["branch", "-D", f"vf/{gone}"], cwd=rig.root)
    assert vf_branches(rig.root) == [] and not path.exists()


# ------------------------------------------------------------------ database backup and restore

@pytest.fixture
def head(tmp_path):
    config = Config(str(db.ROOT / "alembic.ini"))
    return config, ScriptDirectory.from_config(config).get_current_head()


def stamped(engine):
    with engine.connect() as conn:
        return conn.execute(text("select version_num from alembic_version")).scalar_one()


def test_file_copy_backup_restores_migrates_to_head_and_audit_verifies(rig, head, tmp_path):  # noqa: F811
    """RECOVERY.md section 4: a copy of the database file taken while the server is stopped is a
    complete backup; restoring an older backup then `alembic upgrade head` migrates it, keeps its
    data and the audit chain verifies. Records written after the backup are lost, and the chain
    cannot show that (tail truncation needs an external anchor)."""
    config, newest = head
    live = tmp_path / "var" / "foundry.db"
    engine = db.database(live)
    config.attributes["engine"] = engine
    command.upgrade(config, "r640")  # an older application's schema
    for n in range(3):
        audit.record(engine, action="branch.discard", actor="local-operator", project_id=None,
                     subject_type="session", subject_id=f"s{n}", data={"n": n})
    engine.dispose()  # the server is stopped: no connection holds the file

    backup = tmp_path / "backup" / "foundry-before-upgrade.db"
    backup.parent.mkdir()
    shutil.copy2(live, backup)
    assert not list(live.parent.glob("foundry.db-*"))  # no journal or WAL file left beside it

    engine = db.database(live)  # the live database moves on: two more records, then it is lost
    for n in range(3, 5):
        audit.record(engine, action="branch.discard", actor="local-operator", project_id=None,
                     subject_type="session", subject_id=f"s{n}", data={"n": n})
    assert audit.verify(engine)["rows"] == 5
    engine.dispose()
    live.unlink()

    shutil.copy2(backup, live)  # restore
    engine = db.database(live)
    config.attributes["engine"] = engine
    assert stamped(engine) == "r640" and stamped(engine) != newest
    assert audit.verify(engine) == dict(ok=True, rows=3, first_bad_seq=None, reason=None)
    command.upgrade(config, "head")
    assert stamped(engine) == newest
    assert inspect(engine).has_table("evaluation_runs")  # a table added after r640
    assert audit.verify(engine) == dict(ok=True, rows=3, first_bad_seq=None, reason=None)
    command.upgrade(config, "head")  # idempotent
    assert stamped(engine) == newest

    with open_app(engine, tmp_path) as c:  # the application starts on the restored file
        assert c.get("/api/health").json()["database"] == "connected"
        assert c.get("/api/audit/verify").json() == dict(ok=True, rows=3, first_bad_seq=None, reason=None)
        assert [e["subject_id"] for e in c.get("/api/audit").json()] == ["s2", "s1", "s0"]


def test_an_unknown_revision_stops_the_upgrade_and_leaves_the_data_alone(empty_engine, tmp_path):
    """RECOVERY.md section 4, migration failure: a database stamped with a revision this code does not
    know (a backup from a newer build, or a hand edit) is refused before any change."""
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = empty_engine
    command.upgrade(config, "r640")
    audit.record(empty_engine, action="branch.discard", actor="local-operator", project_id=None,
                 subject_type="session", subject_id="s", data={})
    with empty_engine.begin() as conn:
        conn.execute(text("update alembic_version set version_num='zz999'"))
    with pytest.raises(CommandError):
        command.upgrade(config, "head")
    assert stamped(empty_engine) == "zz999"
    assert audit.verify(empty_engine)["rows"] == 1
    assert not inspect(empty_engine).has_table("evaluation_runs")
