"""T-BE-35: a Keep that errors must never delete the agent's work.

Mock adapters and disposable repositories only. The over-limit case is real: a text file larger
than gitsafe.MAX_OUTPUT is written by the mock edit step and `git diff --binary` trips the limit.
"""
import threading
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.app import execution as ex
from backend.app import gitsafe, main
from backend.app.adapters.mock import MockAdapter
from backend.app.gitsafe import GitError, head
from backend.app.sessions import SessionError
from backend.tests.test_local import branches, edit, lo  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_runtime import events_of

BIG = "x = 1\n" * (gitsafe.MAX_OUTPUT // 6 + 200_000)  # about 5 MiB of text


@pytest.fixture
def wb(lo, monkeypatch):
    spec = lo.make(mode_ceiling="auto")

    class Scripted(MockAdapter):
        script = ()

        def __init__(self):
            super().__init__(self.script)

    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setattr(main, "catalog", lambda: [spec])
    app = main.create(lo.engine, {}, adapters={"mock": Scripted}, local_worker=lo.local)
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as client:
        yield SimpleNamespace(client=client, base=f"/api/projects/{lo.pid}/sessions", adapter=Scripted)


def session_with(wb, content, path="src/big.py"):
    wb.adapter.script = [[edit(path, content)]]
    created = wb.client.post(wb.base, json={"provider": "mock", "mode": "auto"})
    assert created.status_code == 201, created.text
    url = f"{wb.base}/{created.json()['id']}"
    assert wb.client.post(url + "/messages", json={"text": "go"}).json()["outcome"] == "completed"
    return url, created.json()["id"], created.json()["branch"]


def code(response):
    return response.json()["detail"]["code"]


def row_of(lo, sid):
    return lo.manager().row(sid)


# ------------------------------------------------------------------ the real over-limit Keep
def test_keep_over_the_git_output_limit_keeps_the_work_and_says_so(wb, lo):
    url, sid, branch = session_with(wb, BIG)
    kept = wb.client.post(url + "/end", json={"outcome": "keep"})
    assert kept.status_code == 409 and code(kept) == "keep_failed"
    detail = kept.json()["detail"]["detail"]
    assert "could not be checked" in detail and "git output limit" in detail and branch in detail

    # The work is still on disk, on its branch, intact.
    assert branch in branches(lo.repo)
    worktree = lo.worktrees / lo.pid / sid
    assert (worktree / "src/big.py").read_text() == BIG
    assert int(gitsafe.git(["cat-file", "-s", f"{branch}:src/big.py"], cwd=lo.repo)) == len(BIG.encode())

    # The row says what happened; it does not look like a decided discard.
    row = row_of(lo, sid)
    assert row.outcome == "keep_failed" and row.state == "failed"
    assert row.error == "keep_failed: git_output_limit"
    ended = events_of(lo.engine, sid, "session.ended")[-1]
    assert ended["outcome"] == "keep_failed" and ended["error"] == "keep_failed: git_output_limit"
    view = wb.client.get(url).json()
    assert view["branch"] == branch and view["outcome"] == "keep_failed"

    # Nothing that needs a completed gate accepts it.
    assert wb.client.post(url + "/merge", json={"confirm": True}).status_code == 409
    assert code(wb.client.post(url + "/merge", json={"confirm": True})) == "state"
    assert wb.client.post(url + "/approval", json=dict(patch_sha256="0" * 64)).status_code == 409
    shown = wb.client.get(url + "/review").json()  # read-only view: no approval is offered
    assert shown["outcome"] == "keep_failed" and shown["approval"] is None and shown["files"] == 0
    assert head(lo.repo) == gitsafe.git(["rev-parse", "main"], cwd=lo.repo).strip()
    assert "big.py" not in gitsafe.git(["ls-tree", "-r", "--name-only", "main"], cwd=lo.repo)

    # Explicit discard is the way out and removes both.
    assert wb.client.post(url + "/end", json={"outcome": "discard"}).status_code == 200
    assert branch not in branches(lo.repo) and not worktree.exists()
    assert row_of(lo, sid).outcome == "discarded"


def test_a_branch_whose_gate_never_completed_cannot_be_integrated_or_reviewed(lo, monkeypatch):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid = lo.human(m)
    m.send(sid, "go")
    monkeypatch.setattr(m, "_gate", lambda *a, **k: (_ for _ in ()).throw(GitError("git output limit")))
    with pytest.raises(SessionError) as info:
        m.end(sid, "propose")
    assert info.value.code == "keep_failed"
    for call in (lambda: m.kept(sid, lo.pid), lambda: m.merge(sid, lo.pid, lo.repo, "main", confirm=True),
                 lambda: m.integrate(lo.pid, lo.repo, "integration", "main", [sid], confirm=True)):
        with pytest.raises(SessionError) as refused:
            call()
        assert refused.value.code == "state"
    m.discard_branch(sid, lo.pid)
    assert lo.local.workspaces(lo.pid) == [] and branches(lo.repo) == ["main"]


# ------------------------------------------------------------------ other propose-path failures
def test_adapter_close_failure_keeps_the_work(lo, monkeypatch):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid = lo.human(m)
    m.send(sid, "go")
    monkeypatch.setattr(m.live[sid].adapter, "close", lambda ctx: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(SessionError):
        m.end(sid, "propose")
    row = m.row(sid)
    assert row.outcome == "keep_failed" and row.error == "keep_failed: adapter" and row.state == "failed"
    assert lo.local.workspaces(lo.pid) == [sid] and f"vf/{sid}" in branches(lo.repo)
    assert events_of(lo.engine, sid, "session.ended")[-1]["error"] == "keep_failed: adapter"


def test_a_gate_exception_such_as_a_locked_database_keeps_the_work(lo, monkeypatch):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid = lo.human(m)
    m.send(sid, "go")

    def locked(*a, **k):
        raise OperationalError("insert", {}, Exception("database is locked"))

    monkeypatch.setattr(m, "_gate", locked)
    with pytest.raises(SessionError) as info:
        m.end(sid, "propose")
    assert info.value.code == "keep_failed"
    row = m.row(sid)
    assert row.outcome == "keep_failed" and row.error == "keep_failed: OperationalError"  # no SQL text
    assert lo.local.workspaces(lo.pid) == [sid] and f"vf/{sid}" in branches(lo.repo)


def test_a_failure_after_the_gate_passed_still_keeps_the_work(lo, monkeypatch):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid = lo.human(m)
    m.send(sid, "go")
    monkeypatch.setattr(m, "_record", lambda s, ev: (_ for _ in ()).throw(RuntimeError("down"))
                        if ev.kind == "checkpoint.created" else type(m)._record(m, s, ev))
    with pytest.raises(SessionError):
        m.end(sid, "propose")
    assert m.row(sid).outcome == "keep_failed" and f"vf/{sid}" in branches(lo.repo)


# ------------------------------------------------------------------ task sessions
def test_task_session_with_a_gate_error_keeps_its_workspace_and_fails(lo, monkeypatch):
    from backend.app.plans import PlanTask
    from backend.app.profiles import profiles as load_profiles
    from backend.tests.test_runtime import task

    m = lo.manager([edit("src/a.py", "A = 1\n")])
    spec = lo.make()
    t = PlanTask.model_validate(task("cooldown", "gameplay_engineer", "Cooldown", write_scope=["src/**"]))
    contract = ex.build_contract(spec, load_profiles(), SimpleNamespace(project_id=lo.pid, id="plan-1"), 1, t,
                                 head(lo.repo), "f" * 64)
    sid = m.start(spec=spec, project_id=lo.pid, provider="mock", mode="auto", driver="task", contract=contract)
    assert m.send_task(sid, "go", threading.Event()) == "completed"
    monkeypatch.setattr(m, "_gate", lambda *a, **k: (_ for _ in ()).throw(GitError("git output limit")))
    # task_driver.run turns any SessionError from end() into a failed execution (error "session").
    with pytest.raises(SessionError):
        m.end(sid, "propose")
    assert m.row(sid).outcome == "keep_failed" and m.row(sid).state == "failed"
    assert lo.local.workspaces(lo.pid) == [sid] and f"vf/{sid}" in branches(lo.repo)


# ------------------------------------------------------------------ normal paths are unchanged
@pytest.mark.slow
def test_no_changes_discard_and_a_small_change_behave_as_before(lo):
    m = lo.manager([], [edit("src/a.py", "A = 1\n")], [edit("src/b.py", "B = 1\n")])
    empty = lo.human(m)
    m.send(empty, "go")
    assert m.end(empty, "propose")["manifest"]["files"] == []
    assert m.row(empty).outcome == "no_changes" and m.row(empty).error is None

    small = lo.human(m)
    m.send(small, "go")
    assert m.end(small, "propose")["manifest"]["files"][0]["path"] == "src/a.py"
    assert m.row(small).outcome == "proposed" and m.row(small).state == "ended"

    chosen = lo.human(m)
    m.send(chosen, "go")
    assert m.end(chosen, "discard") is None
    assert m.row(chosen).outcome == "discarded"
    assert lo.local.workspaces(lo.pid) == [small] and branches(lo.repo) == ["main", f"vf/{small}"]


# ------------------------------------------------------------------ recovery
@pytest.mark.slow
def test_startup_recovery_leaves_the_retained_workspace_and_removes_real_orphans(lo, monkeypatch):
    m = lo.manager([edit("src/a.py", "A = 1\n")], [edit("src/b.py", "B = 1\n")])
    failed = lo.human(m)
    m.send(failed, "go")
    monkeypatch.setattr(m, "_gate", lambda *a, **k: (_ for _ in ()).throw(GitError("git output limit")))
    with pytest.raises(SessionError):
        m.end(failed, "propose")
    crashed = lo.human(m)
    m.send(crashed, "go")
    stray = str(uuid.uuid4())
    gitsafe.git(["branch", f"vf/{stray}"], cwd=lo.repo)
    lo.manager().recover()
    assert lo.local.workspaces(lo.pid) == [failed]
    assert [b for b in branches(lo.repo) if b.startswith("vf/")] == [f"vf/{failed}"]
    assert lo.manager().row(failed).outcome == "keep_failed"


# ------------------------------------------------------------------ the end-of-session writes can fail too
def _failing_keep(lo, monkeypatch, *, fail_update):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid = lo.human(m)
    m.send(sid, "go")
    real_record, real_update = m._record, m._update
    monkeypatch.setattr(m, "_gate", lambda *a, **k: (_ for _ in ()).throw(GitError("git output limit")))

    def record(s, ev, *a, **k):
        if ev.kind == "session.ended":
            raise OperationalError("insert", {}, Exception("database is locked"))
        return real_record(s, ev, *a, **k)

    def update(s, **values):
        if fail_update and "state" in values:
            raise OperationalError("update", {}, Exception("database is locked"))
        return real_update(s, **values)

    monkeypatch.setattr(m, "_record", record)
    monkeypatch.setattr(m, "_update", update)
    with pytest.raises(SessionError):
        m.end(sid, "propose")
    return m, sid


@pytest.mark.parametrize("fail_update", [False, True])
def test_a_failed_session_ended_write_never_lets_recovery_delete_the_work(lo, monkeypatch, fail_update):
    m, sid = _failing_keep(lo, monkeypatch, fail_update=fail_update)
    assert lo.local.workspaces(lo.pid) == [sid]
    lo.manager().recover()
    fresh = lo.manager()
    assert lo.local.workspaces(lo.pid) == [sid] and f"vf/{sid}" in branches(lo.repo)
    assert (lo.worktrees / lo.pid / sid / "src/a.py").read_text() == "A = 1\n"
    assert fresh.row(sid).outcome == "keep_failed"
    with pytest.raises(SessionError):
        fresh.kept(sid, lo.pid)
    fresh.discard_branch(sid, lo.pid)  # and the operator can still discard it
    assert lo.local.workspaces(lo.pid) == [] and branches(lo.repo) == ["main"]
