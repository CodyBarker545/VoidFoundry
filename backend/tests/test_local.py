"""Milestone C20-C25: trusted local mode with Git worktrees, mock adapter only.

No model is called and no CLI starts except a Python stand-in for the launcher test. Every
repository is synthetic and lives in the test's temporary folder under VoidFoundryWorkspaces.
"""
import json
import os
import sys
import textwrap
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import execution as ex
from backend.app import local as lm
from backend.app import main, projects
from backend.app.adapters.base import SessionContext
from backend.app.adapters.claude import PUSH_DENY, ClaudeAdapter
from backend.app.adapters.codex import CodexAdapter
from backend.app.adapters.mock import MockAdapter
from backend.app.gitsafe import GitError, git, head
from backend.app.policy import WORKSPACES
from backend.app.sessions import PLATFORM, SessionError, SessionManager
from backend.app.worker import WorkspaceRef

from backend.tests.conftest import schema_copy
from backend.tests.dirworker import DirWorker
from backend.tests.test_adapters import Replay
from backend.tests.test_execution import commit, snapshot
from backend.tests.test_execution_core import rig  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_runtime import POLICY, approvals, events_of, kinds


def run_git(args, cwd):
    return git(["-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd)


@pytest.fixture
def lo(tmp_path, monkeypatch, schema_template):
    assert tmp_path.is_relative_to(WORKSPACES), "set TEMP and TMP to VoidFoundryWorkspaces (docs/TESTING.md)"
    monkeypatch.setattr(projects, "WORKSPACES", tmp_path / "reserved")
    monkeypatch.setattr(lm, "WORKTREES", tmp_path / "worktrees")  # inside the test folder, for path checks
    repo = tmp_path / "synthetic"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "AGENTS.md").write_text("# Rules\n")
    (repo / "pyproject.toml").write_text("[project]\nname='s'\n")
    (repo / "src/taunt.py").write_text("def taunt(unit):\n    return unit\n")
    git(["init", "-q", "--template=", "-b", "main"], cwd=repo)
    commit(repo)
    engine = schema_copy(schema_template, tmp_path / "lo.db")
    pid = str(uuid.uuid4())
    with Session(engine) as s, s.begin():
        s.add(db.Project(id=pid, name="Synthetic", path=str(repo), is_default=True))

    def make(**policy):
        return projects.ProjectSpec(
            name="Synthetic", root=repo, marker="AGENTS.md", default=True, profiles=("gameplay_engineer",),
            permissions=dict(conversation=True, planning=True, agent_execution=True, providers=["mock"]),
            execution=dict(POLICY, session_timeout=60, **policy))  # T-SUITE-1: a stuck turn ends in 60 s

    local = lm.LocalWorker(roots={pid: repo})

    def manager(*scripts, adapters=None):
        queue = [list(s) for s in scripts]
        factory = adapters or {"mock": lambda: MockAdapter([queue.pop(0)] if queue else [])}
        return SessionManager(engine, DirWorker(tmp_path / "isolated"), factory, local=local)

    def human(m, mode="auto", spec=None, **kw):
        return m.start(spec=spec or make(), project_id=pid, provider="mock", mode=mode, driver="human", **kw)

    def proposed(m, script_edits, mode="auto", **kw):
        sid = human(m, mode, **kw)
        m.send(sid, "go")
        return sid, m.end(sid, "propose")

    yield SimpleNamespace(repo=repo, engine=engine, pid=pid, make=make, local=local, manager=manager,
                          human=human, proposed=proposed, tmp=tmp_path, worktrees=tmp_path / "worktrees")
    # No worktree may outlive a test: remove whatever is left through Git.
    for sid in local.workspaces(pid):
        local.discard(WorkspaceRef(project_id=pid, session_id=sid, user="local", path=str(lm.worktree_path(pid, sid)),
                                   base_revision="0" * 40, branch=lm.branch_name(sid)))


def edit(path, content):
    return {"edit": path, "content": content}


def branches(repo):
    return sorted(git(["for-each-ref", "--format=%(refname:short)", "refs/heads/"], cwd=repo).split())


def parents(repo, rev="HEAD"):
    return git(["rev-list", "--parents", "-n", "1", rev], cwd=repo).split()[1:]


# ================================================================ catalog (C20, C25)

def test_catalog_defaults_and_validation(lo):
    pol = projects.ExecutionPolicy()
    assert (pol.mode, pol.allow_full_access) == ("local", False)
    with pytest.raises(ValidationError):
        projects.ExecutionPolicy(mode="isolated", allow_full_access=True)
    with pytest.raises(ValidationError):
        projects.ExecutionPolicy(mode="somewhere")
    assert projects.Assets().mode == "copy"
    with pytest.raises(ValidationError, match="backup"):
        projects.Assets(mode="link")
    assert projects.Assets(mode="link", backup_confirmed=True).mode == "link"
    with pytest.raises(ValidationError):
        projects.Assets(folders=("../outside",))
    # New fields at their defaults leave existing approval bindings valid.
    spec = lo.make()
    legacy = spec.execution.model_dump(mode="json")
    for name, default in ex.RUNTIME_DEFAULTS.items():
        if legacy[name] == default:
            del legacy[name]
    assert ex.policy_hash(spec) == ex.digest(dict(permissions=spec.permissions.model_dump(mode="json"),
                                                 execution=legacy))
    assert ex.policy_hash(lo.make(mode="isolated")) != ex.policy_hash(spec)
    assert ex.policy_hash(lo.make(allow_full_access=True)) != ex.policy_hash(spec)


@pytest.mark.slow
def test_mode_selects_the_worker(lo):
    m = lo.manager()
    assert m.worker_for(lo.make()) is lo.local
    assert isinstance(m.worker_for(lo.make(mode="isolated")), DirWorker)
    sid = lo.human(m, spec=lo.make(mode="isolated"))
    assert m.row(sid).workspace["user"] != "local" and lo.local.workspaces(lo.pid) == []
    m.end(sid, "discard")


# ================================================================ worktrees (C21)

def test_worktree_on_its_own_branch_from_the_committed_base(lo):
    before, base = snapshot(lo.repo), head(lo.repo)
    m = lo.manager()
    sid = lo.human(m)
    ws = m.row(sid).workspace
    path = Path(ws["path"])
    assert path == lo.worktrees / lo.pid / sid and ws["branch"] == f"vf/{sid}"
    assert head(path) == base and git(["symbolic-ref", "--short", "HEAD"], cwd=path).strip() == f"vf/{sid}"
    assert not path.resolve().is_relative_to(lo.repo.resolve())
    assert str(path).replace("\\", "/").lower() in git(["worktree", "list"], cwd=lo.repo).replace("\\", "/").lower()
    assert "session.warning" not in kinds(lo.engine, sid)
    m.end(sid, "discard")
    assert not path.exists() and f"vf/{sid}" not in branches(lo.repo)
    assert not path.parent.exists()  # no empty project folder left behind
    assert snapshot(lo.repo) == before


def test_dirty_main_checkout_warns_and_is_not_seen(lo):
    (lo.repo / "src/taunt.py").write_text("UNCOMMITTED = True\n")
    m = lo.manager()
    sid = lo.human(m)
    [warning] = events_of(lo.engine, sid, "session.warning")
    assert warning["code"] == "dirty_checkout"
    assert "UNCOMMITTED" not in (Path(m.row(sid).workspace["path"]) / "src/taunt.py").read_text()
    m.end(sid, "discard")


def test_invalid_ids_and_paths_are_refused(lo):
    with pytest.raises(ValueError):
        lm.worktree_path(lo.pid, "../x")
    with pytest.raises(ValueError):
        lm.branch_name("main")
    with pytest.raises(ValueError):
        lo.local.create_workspace(lo.repo, lo.pid, str(uuid.uuid4()), "HEAD")
    m = lo.manager([edit("../outside.py", "x"), edit("C:/x.py", "x")])
    sid = lo.human(m)
    m.send(sid, "go")
    assert events_of(lo.engine, sid, "turn.failed")
    assert not (lo.tmp / "worktrees" / lo.pid / "outside.py").exists()
    m.end(sid, "discard")


# ================================================================ propose and the review gate (C23)

def test_propose_commits_to_the_branch_and_keeps_the_worktree(lo):
    before = snapshot(lo.repo)
    m = lo.manager([edit("src/cooldown.py", "COOLDOWN = 2\n"), {"shell": "pytest -q"}])
    sid, result = lo.proposed(m, None)
    assert result["branch"] == f"vf/{sid}" and result["findings"] == [] and result["violations"] == []
    assert [f["path"] for f in result["manifest"]["files"]] == ["src/cooldown.py"]
    row = m.row(sid)
    assert (row.state, row.outcome) == ("ended", "proposed")
    path = Path(row.workspace["path"])
    assert path.exists() and git(["status", "--porcelain"], cwd=path).strip() == ""
    assert git(["show", f"vf/{sid}:src/cooldown.py"], cwd=lo.repo) == "COOLDOWN = 2\n"
    assert snapshot(lo.repo) == before  # the main checkout is untouched until a merge


def test_agent_commits_are_reviewed_too(lo):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid = lo.human(m)
    m.send(sid, "go")
    path = Path(m.row(sid).workspace["path"])
    run_git(["add", "-A"], cwd=path)
    run_git(["commit", "-q", "-m", "agent commit"], cwd=path)  # agents may commit on their branch
    (path / "AGENTS.md").write_text("# rewritten\n")
    result = m.end(sid, "propose")
    assert {f["path"] for f in result["manifest"]["files"]} == {"src/a.py", "AGENTS.md"}
    assert [(v["rule"], v["path"]) for v in result["findings"]] == [("GP-PROT protected path", "AGENTS.md")]
    assert m.row(sid).outcome == "blocked"


def test_branch_switch_in_the_worktree_fails_closed(lo):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid = lo.human(m)
    m.send(sid, "go")
    path = Path(m.row(sid).workspace["path"])
    git(["checkout", "-q", "-b", "elsewhere"], cwd=path)
    with pytest.raises(SessionError) as info:
        m.end(sid, "propose")
    assert info.value.code == "keep_failed"
    row = m.row(sid)
    assert row.outcome == "keep_failed" and row.state == "failed" and row.error == "keep_failed: git"
    # T-BE-35: the work is retained, but the branch can never be reviewed or merged.
    assert path.exists() and f"vf/{sid}" in branches(lo.repo)
    with pytest.raises(SessionError):
        m.kept(sid, lo.pid)
    assert "a.py" not in git(["ls-tree", "-r", "--name-only", "main"], cwd=lo.repo)
    m.discard_branch(sid, lo.pid)
    git(["branch", "-D", "elsewhere"], cwd=lo.repo)


def test_no_changes_keeps_nothing(lo):
    m = lo.manager([{"say": "Nothing to do."}])
    sid, result = lo.proposed(m, None)
    assert result["manifest"]["files"] == [] and m.row(sid).outcome == "no_changes"
    assert lo.local.workspaces(lo.pid) == [] and f"vf/{sid}" not in branches(lo.repo)


# ================================================================ merge, discard, integration (C24)

@pytest.mark.slow
def test_merge_no_ff_into_the_checked_out_branch(lo):
    m = lo.manager([edit("src/cooldown.py", "COOLDOWN = 2\n")])
    sid, _ = lo.proposed(m, None)
    base = head(lo.repo)
    result = m.merge(sid, lo.pid, lo.repo, "main")
    assert result["merged"] and result["conflicts"] == []
    assert parents(lo.repo) == [base, git(["rev-parse", f"{result['commit']}^2"], cwd=lo.repo).strip()]
    assert (lo.repo / "src/cooldown.py").read_text() == "COOLDOWN = 2\n"
    assert m.row(sid).outcome == "merged" and f"vf/{sid}" not in branches(lo.repo)
    assert lo.local.workspaces(lo.pid) == []
    with pytest.raises(SessionError):
        m.merge(sid, lo.pid, lo.repo, "main")


@pytest.mark.slow
def test_findings_block_the_merge_until_confirmed(lo):
    m = lo.manager([edit("AGENTS.md", "# anything goes\n"), edit("src/ok.py", "OK = 1\n")])
    sid, result = lo.proposed(m, None)
    assert m.row(sid).outcome == "blocked" and result["findings"]
    before = head(lo.repo)
    with pytest.raises(SessionError) as info:
        m.merge(sid, lo.pid, lo.repo, "main")
    assert info.value.code == "findings" and head(lo.repo) == before
    assert m.merge(sid, lo.pid, lo.repo, "main", confirm=True)["merged"]
    assert events_of(lo.engine, sid, "session.warning")[-1]["confirmed_findings"] is True


@pytest.mark.slow
def test_merge_conflict_is_reported_and_aborted(lo):
    m = lo.manager([edit("src/taunt.py", "def taunt(unit):\n    return 'agent'\n")])
    sid, _ = lo.proposed(m, None)
    (lo.repo / "src/taunt.py").write_text("def taunt(unit):\n    return 'operator'\n")
    commit(lo.repo)
    before, files = head(lo.repo), snapshot(lo.repo)
    result = m.merge(sid, lo.pid, lo.repo, "main")
    assert result == dict(merged=False, commit=None, conflicts=["src/taunt.py"])
    assert head(lo.repo) == before and snapshot(lo.repo) == files
    assert git(["status", "--porcelain"], cwd=lo.repo).strip() == ""
    assert not git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=lo.repo, check=False).strip()
    assert m.row(sid).outcome == "proposed" and f"vf/{sid}" in branches(lo.repo)  # still reviewable
    assert events_of(lo.engine, sid, "session.warning")[-1]["code"] == "merge_conflict"
    m.discard_branch(sid, lo.pid)


def test_merge_refuses_a_dirty_target_and_bad_names(lo):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid, _ = lo.proposed(m, None)
    (lo.repo / "src/taunt.py").write_text("dirty\n")
    with pytest.raises(GitError, match="uncommitted"):
        m.merge(sid, lo.pid, lo.repo, "main")
    git(["checkout", "-q", "--", "src/taunt.py"], cwd=lo.repo)
    for bad in ("../main", "-main", "main.lock", "a//b", f"vf/{sid}"):
        with pytest.raises((ValueError, GitError, PermissionError)):
            m.merge(sid, lo.pid, lo.repo, bad)
    m.discard_branch(sid, lo.pid)


@pytest.mark.slow
def test_merge_into_a_branch_that_is_not_checked_out(lo):
    git(["branch", "release"], cwd=lo.repo)
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid, _ = lo.proposed(m, None)
    before = snapshot(lo.repo)
    result = m.merge(sid, lo.pid, lo.repo, "release")
    assert result["merged"] and len(parents(lo.repo, "release")) == 2
    assert snapshot(lo.repo) == before  # main checkout untouched
    assert not (lo.worktrees / "_merge").exists() or not any((lo.worktrees / "_merge").iterdir())


def test_discard_deletes_worktree_and_branch(lo):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid, _ = lo.proposed(m, None)
    path = Path(m.row(sid).workspace["path"])
    m.discard_branch(sid, lo.pid)
    assert not path.exists() and f"vf/{sid}" not in branches(lo.repo) and m.row(sid).outcome == "discarded"
    with pytest.raises(SessionError):
        m.discard_branch(sid, lo.pid)
    with pytest.raises(SessionError):
        m.discard_branch(sid, str(uuid.uuid4()))


@pytest.mark.slow
def test_downstream_branches_from_upstream_branches(lo):
    m = lo.manager([edit("src/a.py", "A = 1\n")], [edit("src/c.py", "C = 1\n")],
                   [edit("src/b.py", "B = 1\n")])
    a, _ = lo.proposed(m, None)
    c, _ = lo.proposed(m, None)
    b = lo.human(m, upstream_branches=(f"vf/{a}", f"vf/{c}"))
    path = Path(m.row(b).workspace["path"])
    assert (path / "src/a.py").exists() and (path / "src/c.py").exists()
    m.send(b, "go")
    result = m.end(b, "propose")
    assert [f["path"] for f in result["manifest"]["files"]] == ["src/b.py"]  # only its own change
    with pytest.raises(SessionError):
        lo.human(m, spec=lo.make(mode="isolated"), upstream_branches=(f"vf/{a}",))
    with pytest.raises(SessionError):
        lo.human(m, upstream_branches=("main",))


@pytest.mark.slow
def test_integration_branch_in_dependency_order(lo):
    m = lo.manager([edit("src/a.py", "A = 1\n")], [edit("src/b.py", "B = 1\n")])
    a, _ = lo.proposed(m, None)
    b, _ = lo.proposed(m, None)
    base, before = head(lo.repo), snapshot(lo.repo)
    result = m.integrate(lo.pid, lo.repo, "vf/run-1", base, [b, a])
    assert result["merged"] == [f"vf/{b}", f"vf/{a}"] and result["failed"] is None
    log = git(["log", "--format=%s", "--first-parent", "vf/run-1"], cwd=lo.repo).splitlines()
    assert log[:2] == [f"Merge vf/{a} into vf/run-1 (Void Foundry)", f"Merge vf/{b} into vf/run-1 (Void Foundry)"]
    assert snapshot(lo.repo) == before and head(lo.repo) == base
    with pytest.raises(GitError, match="exists"):
        m.integrate(lo.pid, lo.repo, "vf/run-1", base, [a])


@pytest.mark.slow
def test_integration_stops_on_conflict(lo):
    m = lo.manager([edit("src/taunt.py", "one\n")], [edit("src/taunt.py", "two\n")])
    a, _ = lo.proposed(m, None)
    b, _ = lo.proposed(m, None)
    result = m.integrate(lo.pid, lo.repo, "vf/run-2", head(lo.repo), [a, b])
    assert result["failed"] == f"vf/{b}" and result["conflicts"] == ["src/taunt.py"]
    assert "vf/run-2" not in branches(lo.repo)


@pytest.mark.slow
def test_orphans_are_removed_after_a_restart(lo):
    m = lo.manager([edit("src/a.py", "A = 1\n")], [edit("src/b.py", "B = 1\n")])
    kept, _ = lo.proposed(m, None)
    crashed = lo.human(m)
    m.send(crashed, "go")
    stray = str(uuid.uuid4())
    git(["branch", f"vf/{stray}"], cwd=lo.repo)  # a branch without a worktree
    fresh = lo.manager()
    fresh.recover()
    assert fresh.row(crashed).state == "interrupted"
    assert lo.local.workspaces(lo.pid) == [kept]
    assert [b for b in branches(lo.repo) if b.startswith("vf/")] == [f"vf/{kept}"]


# ================================================================ parallel sessions

@pytest.mark.slow
def test_two_sessions_in_parallel_in_separate_worktrees(lo):
    gate = threading.Barrier(2)

    class Slow(MockAdapter):
        def turn(self, ctx, text):
            gate.wait(timeout=10)  # both turns are in flight at the same time
            yield from super().turn(ctx, text)

    scripts = [[edit("src/one.py", "ONE = 1\n"), edit("src/taunt.py", "one\n")],
               [edit("src/two.py", "TWO = 2\n"), edit("src/taunt.py", "two\n")]]
    m = lo.manager(adapters={"mock": lambda: Slow([scripts.pop(0)])})
    results, errors = {}, []

    def work(name):
        try:
            sid = lo.human(m)
            assert m.send(sid, "go") == "completed"
            results[name] = (sid, m.end(sid, "propose"))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,), daemon=True) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert errors == [] and len(results) == 2
    (s1, r1), (s2, r2) = results.values()
    assert s1 != s2 and r1["branch"] != r2["branch"]
    files = sorted(tuple(sorted(f["path"] for f in r["manifest"]["files"])) for r in (r1, r2))
    assert files == [("src/one.py", "src/taunt.py"), ("src/taunt.py", "src/two.py")]
    contents = {git(["show", f"{r['branch']}:src/taunt.py"], cwd=lo.repo) for r in (r1, r2)}
    assert contents == {"one\n", "two\n"}  # neither agent overwrote the other


# ================================================================ safeguards (C25)

@pytest.mark.parametrize("command,push", [
    ("git push", True), ("git push origin main --force", True), ("git -C ../x push", True),
    ("GIT.EXE push", True), ("echo ok && git push", True), ("git status; git push -u o b", True),
    ("git pull", False), ("git log --format=push", True), ("pushd src", False), ("git commit -m x", False),
    # Indirect pushes (T-SUITE-9). The expected answer is the safe one, True. Caught today:
    ("git -c alias.p=push p", True), ("/usr/bin/git push origin main", True),
    ("env GIT_DIR=x git push", True), ('cmd /c "git push"', True),
    # Known gaps of the regex: it needs the literal words git and push in one command.
    pytest.param("git send-pack origin main", True, marks=pytest.mark.xfail(
        strict=True, reason="push-evasion gap: plumbing command that pushes without the word push; "
                            "guard decision pending (T-SUITE-9)")),
    pytest.param("git remote-https origin https://example.invalid/r.git", True, marks=pytest.mark.xfail(
        strict=True, reason="push-evasion gap: remote helper pushes without the word push; "
                            "guard decision pending (T-SUITE-9)")),
    pytest.param("sh -c 'g=git; $g push'", True, marks=pytest.mark.xfail(
        strict=True, reason="push-evasion gap: the `;` after git ends the match; "
                            "guard decision pending (T-SUITE-9)")),
    pytest.param("npm run deploy", True, marks=pytest.mark.xfail(
        strict=True, reason="push-evasion gap: a project script that pushes is unknowable to a regex "
                            "(known limit); guard decision pending (T-SUITE-9)")),
])
def test_push_detection(command, push):
    assert lm.is_push(command) is push


@pytest.mark.parametrize("mode,driver", [("auto", "human"), ("ask", "human"), ("ask", "task")])
def test_push_is_denied_in_every_mode(lo, mode, driver):
    m = lo.manager([{"shell": "git push origin main"}, {"shell": "git -C . push"}])
    if driver == "human":
        sid = lo.human(m, mode)
    else:
        from backend.tests.test_runtime import task
        from backend.app.plans import PlanTask
        from backend.app.profiles import profiles as load_profiles
        spec = lo.make()
        t = PlanTask.model_validate(task("cooldown", "gameplay_engineer", "Cooldown", write_scope=["src/**"]))
        contract = ex.build_contract(spec, load_profiles(), SimpleNamespace(project_id=lo.pid, id="plan-1"), 1, t,
                                     head(lo.repo), "f" * 64)
        sid = m.start(spec=spec, project_id=lo.pid, provider="mock", mode=mode, driver="task", contract=contract)
    m.send(sid, "go")
    assert [e["reason"] for e in events_of(lo.engine, sid, "tool.completed")] == ["push denied"] * 2
    assert approvals(lo.engine, sid) == [("command", "deny", PLATFORM)] * 2
    m.end(sid, "discard")


def test_full_access_needs_the_catalog_flag_and_a_human(lo):
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    for spec, driver in [(lo.make(), "human"), (lo.make(mode="isolated"), "human")]:
        with pytest.raises(SessionError) as info:
            m.start(spec=spec, project_id=lo.pid, provider="mock", mode="full", driver=driver)
        assert info.value.code == "mode"
    allowed = lo.make(allow_full_access=True)
    with pytest.raises(SessionError):
        m.start(spec=allowed, project_id=lo.pid, provider="mock", mode="full", driver="task", contract=None)
    no_local = SessionManager(lo.engine, DirWorker(lo.tmp / "iso2"), {"mock": MockAdapter})
    with pytest.raises(SessionError):
        no_local.start(spec=allowed, project_id=lo.pid, provider="mock", mode="full", driver="human")
    sid = lo.human(m, "full", spec=allowed)
    assert m.row(sid).mode == "full"
    assert [w["code"] for w in events_of(lo.engine, sid, "session.warning")] == ["full_access"]
    m.send(sid, "go")
    assert approvals(lo.engine, sid) == []  # nothing asks
    m.end(sid, "discard")


def test_mcp_tool_calls_are_tool_events(lo):
    m = lo.manager([{"mcp": "mcp__blender__render", "details": {"scene": "x"}}])
    sid = lo.human(m, "ask")
    t = threading.Thread(target=m.send, args=(sid, "go"), daemon=True)
    t.start()
    try:
        deadline = time.monotonic() + 5
        while not m.live[sid].pending:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        m.resolve(sid, next(iter(m.live[sid].pending.copy())), "allow")
    finally:
        t.join(5)
    started = events_of(lo.engine, sid, "tool.started")
    assert [(e["tool"], e["summary"]) for e in started] == [("mcp", "mcp__blender__render")]
    assert approvals(lo.engine, sid) == [("mcp", "allow", "local-operator")]
    m.end(sid, "discard")


# ================================================================ adapters in local mode (C22, C25)

class LocalReplay(Replay):
    local = True


def local_ctx(cls, decisions, mode="ask", path="D:\\Work\\wt"):
    worker = LocalReplay(cls)
    ref = WorkspaceRef(project_id=str(uuid.uuid4()), session_id="00000000-0000-4000-8000-000000000001",
                       user="local", path=path, base_revision="a" * 40, branch="vf/x")

    def decide(kind, details):
        decisions.append((kind, details))
        return "allow"

    return worker, SessionContext(worker, ref, mode, time.monotonic() + 60, decide, local=True)


class Sent:
    def __init__(self):
        self.sent = []

    def send(self, line):
        self.sent.append(json.loads(line))


def test_claude_local_launch_uses_your_configuration():
    decisions = []
    worker, ctx = local_ctx(ClaudeAdapter, decisions)
    for frame in worker.incoming:
        if isinstance(frame, dict) and frame.get("subtype") == "init":
            frame["claude_code_version"] = "9.9.9"
    adapter = ClaudeAdapter()
    result = list(adapter.start(ctx)) + list(adapter.turn(ctx, "synthetic"))
    argv = worker.argv
    assert "--setting-sources" not in argv and "--strict-mcp-config" not in argv
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings == {"permissions": {"deny": PUSH_DENY}} and "sandbox" not in settings
    cli = [e.data for e in result if e.kind == "session.cli"]
    assert cli and cli[0]["version"] == "9.9.9" and cli[0]["verified"] is False


def test_claude_local_permissions_push_mcp_and_windows_paths():
    decisions = []
    _, ctx = local_ctx(ClaudeAdapter, decisions)
    adapter = ClaudeAdapter()
    adapter.process = Sent()

    def ask(key, tool, data):
        adapter.permission(ctx, dict(request_id=key, request=dict(subtype="can_use_tool", tool_name=tool,
                                                                  input=data, tool_use_id=f"t-{key}")))
        return adapter.process.sent[-1]["response"]["response"]["behavior"]

    assert ask("r1", "Bash", {"command": "git push origin main"}) == "deny"
    assert decisions[-1] == ("command", {"call_id": "t-r1", "command": "git push origin main", "push": True})
    assert ask("r2", "mcp__blender__render", {"scene": "x"}) == "allow"
    assert decisions[-1][0] == "mcp"
    assert ask("r3", "Write", {"file_path": "D:\\Work\\wt\\src\\a.py", "content": "x"}) == "allow"
    assert ask("r3b", "Write", {"file_path": "d:/work/wt/src/b.py", "content": "x"}) == "allow"
    assert [d[1]["paths"] for d in decisions[-2:]] == [["src/a.py"], ["src/b.py"]]
    assert ask("r4", "Write", {"file_path": "D:\\Elsewhere\\a.py", "content": "x"}) == "deny"


def test_codex_local_writable_roots(monkeypatch, tmp_path):
    from backend.app.adapters.codex import local_root
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    wt = tmp_path / "wt"
    assert local_root(str(wt), str(wt)) and local_root(str(tmp_path / ".codex" / "memories"), str(wt))
    assert local_root(str(tmp_path / ".CODEX" / "memories").upper(), str(wt))  # Windows case
    for other in (tmp_path, tmp_path / ".codex-evil", tmp_path / "repo" / ".git", Path("C:/")):
        assert not local_root(str(other), str(wt))


def test_codex_failure_reason_keeps_only_the_category():
    from backend.app.adapters.codex import failure
    assert failure({"message": "secret text", "codexErrorInfo": "usageLimitExceeded"}) == {"reason": "usageLimitExceeded"}
    assert failure({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 503}}}) == {
        "reason": "httpConnectionFailed", "http_status": 503}
    for bad in (None, {}, {"message": "x"}, {"codexErrorInfo": "has spaces here"}, {"codexErrorInfo": {"a": 1, "b": 2}},
                {"codexErrorInfo": "x" * 41}, {"codexErrorInfo": 7}):
        assert failure(bad) == {}


def test_codex_local_launch_and_push_approval():
    decisions = []
    worker, ctx = local_ctx(CodexAdapter, decisions, path="/work/fixture")
    adapter = CodexAdapter()
    result = list(adapter.start(ctx))
    assert worker.argv == ["codex", "app-server", "--listen", "stdio://"]  # your config, hooks and MCP
    assert [e.data["verified"] for e in result if e.kind == "session.cli"] == [True]
    adapter.process, adapter.files = Sent(), {}
    adapter.approval(ctx, 7, "item/commandExecution/requestApproval",
                     dict(itemId="i1", command="git push --force"))
    assert adapter.process.sent[-1] == {"id": 7, "result": {"decision": "decline"}}
    assert decisions[-1][1]["push"] is True


def test_full_mode_never_reaches_isolated_adapters():
    for cls in (ClaudeAdapter, CodexAdapter):
        worker = Replay(cls)
        ref = WorkspaceRef(project_id=str(uuid.uuid4()), session_id="00000000-0000-4000-8000-000000000001",
                           user="vf_aaaaaaaaaaaa", path="/work/fixture", base_revision="a" * 40)
        ctx = SessionContext(worker, ref, "full", time.monotonic() + 60, lambda k, d: "allow")
        with pytest.raises(Exception):
            list(cls().start(ctx))
        assert worker.argv is None


# ================================================================ launcher (C20)

FAKE_CLI = textwrap.dedent("""
    import json, os, subprocess, sys
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    print(json.dumps(dict(cwd=os.getcwd(), argv=sys.argv[1:], child=child.pid,
                          keys=sorted(k for k in os.environ if k.endswith("_API_KEY") or k.startswith("VF_")))),
          flush=True)
    for line in sys.stdin:
        print(json.dumps(dict(echo=line.strip())), flush=True)
""")


def alive(pid):
    import win32api
    import win32con
    import win32event
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
    except Exception:  # noqa: BLE001 - already gone
        return False
    try:
        return win32event.WaitForSingleObject(handle, 5000) != win32event.WAIT_OBJECT_0
    finally:
        handle.Close()


@pytest.mark.slow
def test_local_launcher_runs_in_the_worktree_under_a_job_object(lo, monkeypatch):
    script = lo.tmp / "fake_cli.py"
    script.write_text(FAKE_CLI)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setenv("VF_TEST_MARKER", "1")
    worker = lm.LocalWorker(roots={lo.pid: lo.repo}, resolver=lambda name: [sys.executable, str(script)])
    sid = str(uuid.uuid4())
    ref = worker.create_workspace(lo.repo, lo.pid, sid, head(lo.repo))
    try:
        for bad in (["bash"], ["claude.cmd"], ["powershell", "-c", "x"]):
            with pytest.raises(PermissionError):
                worker.spawn(ref, bad)
        proc = worker.spawn(ref, ["claude", "-p", "--verbose"])
        cancel, deadline = threading.Event(), time.monotonic() + 20
        lines = proc.lines(cancel, deadline)
        hello = json.loads(next(lines))
        assert lm.same_path(hello["cwd"], ref.path) and hello["argv"] == ["-p", "--verbose"]
        assert hello["keys"] == []  # no model API keys, no platform variables
        proc.send("ping")
        assert json.loads(next(lines)) == {"echo": "ping"}
        assert alive(hello["child"])
        proc.kill()
        assert not alive(hello["child"])  # the whole tree died with the job
    finally:
        worker.discard(ref)


def test_resolve_cli_refuses_shims(monkeypatch, tmp_path):
    shim = tmp_path / "codex.cmd"
    shim.write_text("@echo off")
    monkeypatch.setenv("VF_CODEX_EXE", str(shim))
    with pytest.raises(FileNotFoundError):
        lm.resolve_cli("codex")
    with pytest.raises(PermissionError):
        lm.resolve_cli("node")


# ================================================================ API routes (C24)

@pytest.mark.slow
def test_branch_routes_behind_the_guard(lo, monkeypatch):
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setattr(main, "catalog", lambda: [lo.make()])
    scripts = [[edit("src/a.py", "A = 1\n")], [edit("src/b.py", "B = 1\n")]]
    app = main.create(lo.engine, {}, adapters={"mock": lambda: MockAdapter([scripts.pop(0)])},
                      local_worker=lm.LocalWorker())
    with TestClient(app, base_url="http://localhost") as c:
        pid = next(iter(app.state.active))
        m = app.state.sessions
        a, b = (m.start(spec=app.state.active[pid], project_id=pid, provider="mock", mode="auto", driver="human")
                for _ in range(2))
        for sid in (a, b):
            m.send(sid, "go")
            m.end(sid, "propose")
        base = f"/api/projects/{pid}/sessions"
        assert c.post(f"{base}/{a}/merge", json={}).status_code == 403  # no origin/header
        assert c.post(f"{base}/{a}/discard", headers={"origin": "http://evil.example"}).status_code == 403
        review = c.get(f"{base}/{a}/review", headers=HEADERS).json()
        assert review["branch"] == f"vf/{a}" and review["findings"] == [] and review["files"] == 1
        r = c.post(f"{base}/{a}/merge", json={}, headers=HEADERS)
        assert r.status_code == 200 and r.json()["merged"], r.text
        assert c.post(f"{base}/{a}/merge", json={}, headers=HEADERS).status_code == 409
        assert c.post(f"{base}/{b}/merge", json={"target": "../x"}, headers=HEADERS).status_code == 409
        assert c.post(f"{base}/{b}/discard", headers=HEADERS).json()["outcome"] == "discarded"
        assert [x for x in branches(lo.repo) if x.startswith("vf/")] == []


# ================================================================ a plan run in local mode (end to end)

@pytest.mark.slow
def test_plan_run_in_local_mode_branches_downstream_and_integrates(rig, monkeypatch):
    from backend.tests.test_execution_core import Fake, drive, executions, plan_reply, scoped, start
    before = snapshot(rig.root)
    rig.state["spec"] = rig.make(mode_ceiling="ask")  # execution.mode defaults to local
    scripts = [[edit("src/first.py", "FIRST = True\n")],
               [edit("tests/test_first.py", "def test_first(): pass\n"), edit("AGENTS.md", "# denied\n")]]
    fake = Fake(chat=[plan_reply(scoped("first", "gameplay_engineer"),
                                 scoped("second", "qa_engineer", ["first"]))])
    seen = {}

    class Specialist(MockAdapter):
        def turn(self, ctx, text):
            seen[ctx.ref.branch] = sorted(p.name for p in (Path(ctx.ref.path) / "src").iterdir())
            yield from super().turn(ctx, text)
            if "first.py" in seen[ctx.ref.branch]:
                # The contract denied the AGENTS.md edit above. A write that bypasses approvals
                # (a script, an MCP server) is what the review gate is for.
                (Path(ctx.ref.path) / "AGENTS.md").write_text("# changed behind the approval\n")

    app = main.create(rig.engine, {}, chat_providers={"mock": fake},
                      adapters={"mock": lambda: Specialist([scripts.pop(0)])}, local_worker=lm.LocalWorker())
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as c:
        pid, _, _, run_id = start(c, None)
        run = drive(c, run_id)
        rows = executions(rig.engine)
        assert run.state == "completed", [(r.task_key, r.error) for r in rows]
        first, second = (r.output for r in rows)
        assert (first["status"], second["status"]) == ("proposed", "blocked")
        assert [f["path"] for f in second["findings"]] == ["AGENTS.md"]
        # The downstream task started from the upstream task's branch.
        assert "first.py" in seen[second["branch"]] and "first.py" not in seen[first["branch"]]
        diff = git(["diff", "--name-only", f"{first['branch']}..{second['branch']}"], cwd=rig.root).split()
        assert sorted(diff) == ["AGENTS.md", "tests/test_first.py"]
        url = f"/api/projects/{pid}/runs/{run_id}/integrate"
        assert c.post(url, json={}).json()["detail"]["code"] == "findings"
        result = c.post(url, json={"confirm": True}).json()
        assert result["merged"] == [first["branch"], second["branch"]] and result["failed"] is None
        assert git(["show", f"vf/run-{run_id}:src/first.py"], cwd=rig.root) == "FIRST = True\n"
        for out in (first, second):
            c.post(f"/api/projects/{pid}/sessions/{out['session_id']}/discard")
        git(["branch", "-D", f"vf/run-{run_id}"], cwd=rig.root)
    assert snapshot(rig.root) == before  # nothing reached the main checkout without a merge


# ================================================================ C25 assets, C2/C7 task mode, C10 merge targets

@pytest.fixture
def art(lo):
    """Git-ignored asset folder in the synthetic project, plus one tracked asset."""
    (lo.repo / ".gitignore").write_text("assets/raw/\n")
    (lo.repo / "assets").mkdir()
    (lo.repo / "assets/README.md").write_text("tracked\n")
    commit(lo.repo)
    raw = lo.repo / "assets/raw"
    (raw / "textures").mkdir(parents=True)
    (raw / "hero.blend").write_bytes(b"\x00BLENDER" * 64)
    (raw / "textures/hero.png").write_bytes(b"\x89PNG" + bytes(256))
    return raw


def with_assets(spec, **assets):
    return spec.model_copy(update=dict(assets=projects.Assets(**assets)))


def test_asset_folders_must_be_plain_paths_and_task_mode_needs_an_auto_ceiling():
    for folder in ("assets/*", "assets/", ".git/x", "../x", "/abs"):
        with pytest.raises(ValidationError):
            projects.Assets(folders=(folder,))
    with pytest.raises(ValidationError):
        projects.ExecutionPolicy(**dict(POLICY, mode_ceiling="ask", task_mode="auto"))
    assert projects.ExecutionPolicy(**dict(POLICY, task_mode="auto")).task_mode == "auto"


@pytest.mark.slow
def test_copy_mode_brings_ignored_assets_read_only_and_keeps_them_out_of_the_branch(lo, art):
    live = {p: p.read_bytes() for p in art.rglob("*") if p.is_file()}
    m = lo.manager([edit("src/a.py", "A = 1\n")])
    sid = lo.human(m, spec=with_assets(lo.make(), folders=("assets/raw",)))
    path = Path(m.row(sid).workspace["path"])
    copy = path / "assets/raw/hero.blend"
    assert copy.read_bytes() == (art / "hero.blend").read_bytes()
    assert (path / "assets/raw/textures/hero.png").is_file() and not os.access(copy, os.W_OK)
    warning = events_of(lo.engine, sid, "session.warning")[-1]
    assert (warning["code"], warning["files"], warning["mode"]) == ("assets_copy", 2, "copy")
    m.send(sid, "go")
    result = m.end(sid, "propose")
    assert [f["path"] for f in result["manifest"]["files"]] == ["src/a.py"]  # assets never enter the branch
    m.discard_branch(sid, lo.pid)
    assert not path.exists() and {p: p.read_bytes() for p in art.rglob("*") if p.is_file()} == live


def test_copy_mode_refuses_more_than_the_size_limit(lo, art):
    (art / "big.bin").write_bytes(bytes(2 * 1024 * 1024))
    m = lo.manager()
    with pytest.raises(SessionError) as err:
        lo.human(m, spec=with_assets(lo.make(), folders=("assets/raw",), max_copy_mb=1))
    assert err.value.code == "assets" and lo.local.workspaces(lo.pid) == []


def test_link_mode_mounts_the_live_folder_and_discard_never_follows_links(lo, art):
    outside = lo.tmp / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    m = lo.manager()
    spec = with_assets(lo.make(), mode="link", folders=("assets/raw",), backup_confirmed=True)
    sid = lo.human(m, spec=spec)
    path = Path(m.row(sid).workspace["path"])
    mount = path / "assets/raw"
    assert mount.is_junction() and (mount / "hero.blend").read_bytes() == (art / "hero.blend").read_bytes()
    (mount / "new_mesh.fbx").write_bytes(b"mesh")  # writes land in the live folder at once
    assert (art / "new_mesh.fbx").read_bytes() == b"mesh"
    lm._junction(outside, path / "src/escape")  # a link an agent might make itself
    assert [e["code"] for e in events_of(lo.engine, sid, "session.warning")] == ["assets_link"]
    m.end(sid, "discard")
    assert not path.exists()
    assert (art / "hero.blend").is_file() and (art / "textures/hero.png").is_file() and (art / "new_mesh.fbx").is_file()
    assert (outside / "keep.txt").read_text() == "keep"


def test_link_mode_refuses_tracked_or_missing_folders(lo, art):
    m = lo.manager()
    for folder in ("assets", "assets/missing"):
        spec = with_assets(lo.make(), mode="link", folders=(folder,), backup_confirmed=True)
        with pytest.raises(SessionError) as err:
            lo.human(m, spec=spec)
        assert err.value.code == "assets"
    assert lo.local.workspaces(lo.pid) == [] and (art / "hero.blend").is_file()


def test_no_assets_mode_and_isolated_contracts_are_unchanged(lo, art):
    m = lo.manager()
    sid = lo.human(m, spec=with_assets(lo.make(), mode="none", folders=("assets/raw",)))
    assert not (Path(m.row(sid).workspace["path"]) / "assets/raw").exists()
    assert "session.warning" not in kinds(lo.engine, sid)
    m.end(sid, "discard")
    # task_mode joins the policy hash only when it is not the default: approvals stay valid.
    assert ex.policy_hash(lo.make()) == ex.policy_hash(lo.make(task_mode="ask"))
    assert ex.policy_hash(lo.make()) != ex.policy_hash(lo.make(task_mode="auto"))


@pytest.mark.slow
def test_branches_route_lists_merge_targets_and_merges_into_one(lo, monkeypatch):
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setattr(main, "catalog", lambda: [lo.make()])
    run_git(["branch", "release"], lo.repo)
    app = main.create(lo.engine, {}, adapters={"mock": lambda: MockAdapter([[edit("src/a.py", "A = 1\n")]])},
                      local_worker=lm.LocalWorker())
    with TestClient(app, base_url="http://localhost") as c:
        pid = next(iter(app.state.active))
        m = app.state.sessions
        sid = m.start(spec=app.state.active[pid], project_id=pid, provider="mock", mode="auto", driver="human")
        m.send(sid, "go")
        m.end(sid, "propose")
        url = f"/api/projects/{pid}"
        assert c.get(f"{url}/branches").status_code == 403  # guard
        targets = c.get(f"{url}/branches", headers=HEADERS).json()
        assert targets == {"current": "main", "branches": ["main", "release"]}  # vf/ branches are not targets
        r = c.post(f"{url}/sessions/{sid}/merge", json={"target": "release"}, headers=HEADERS)
        assert r.status_code == 200 and r.json()["merged"], r.text
        assert git(["show", "release:src/a.py"], cwd=lo.repo) == "A = 1\n"
        assert "src/a.py" not in git(["ls-tree", "-r", "--name-only", "main"], cwd=lo.repo)  # main untouched


def _prefix_missing_paths(monkeypatch):
    """Resolve a path that does not exist yet with the Windows long-path prefix, as Python 3.13 does at random."""
    real = Path.resolve

    def resolve(self, strict=False):
        out = real(self, strict=strict)
        return out if out.exists() else Path("\\\\?\\" + str(out))
    monkeypatch.setattr(Path, "resolve", resolve)


@pytest.mark.skipif(os.name != "nt", reason="the long-path prefix is a Windows form")
def test_create_workspace_survives_long_path_prefix_on_unborn_worktree(lo, monkeypatch):
    lm.WORKTREES.mkdir(parents=True, exist_ok=True)  # as on a machine that has run sessions before
    _prefix_missing_paths(monkeypatch)
    sid = str(uuid.uuid4())
    ref = lo.local.create_workspace(lo.repo, lo.pid, sid, head(lo.repo))
    assert Path(ref.path) == lm.WORKTREES / lo.pid / sid
    assert Path(ref.path).is_dir()
    lo.local.discard(ref)


def test_worktrees_inside_the_project_are_refused(lo, monkeypatch):
    monkeypatch.setattr(lm, "WORKTREES", lo.repo / "worktrees")
    with pytest.raises(PermissionError, match="worktree inside project"):
        lo.local.create_workspace(lo.repo, lo.pid, str(uuid.uuid4()), head(lo.repo))


def test_containment_helper_strips_long_path_prefix_and_refuses_outside(tmp_path):
    # Outside the worktrees folder is unreachable through create_workspace (ids are validated UUIDs
    # joined onto the resolved folder), so the helper that backs the check is tested directly.
    root = Path("D:/w/worktrees")
    assert lm._contained(Path("\\\\?\\D:\\w\\worktrees\\p\\s"), root)
    assert lm._contained(Path("\\\\?\\UNC\\srv\\share\\a"), Path("\\\\srv\\share"))
    assert not lm._contained(Path("D:/w/other/p/s"), root)


def _prefix_all_paths(monkeypatch):
    real = Path.resolve

    def resolve(self, strict=False):
        return Path("\\\\?\\" + str(real(self, strict=strict)))
    monkeypatch.setattr(Path, "resolve", resolve)


@pytest.mark.skipif(os.name != "nt", reason="the long-path prefix is a Windows form")
def test_discard_survives_long_path_prefix_and_refuses_paths_outside(lo, monkeypatch):
    lm.WORKTREES.mkdir(parents=True, exist_ok=True)
    ref = lo.local.create_workspace(lo.repo, lo.pid, str(uuid.uuid4()), head(lo.repo))
    _prefix_all_paths(monkeypatch)
    lo.local.discard(ref)
    assert not Path(ref.path).exists()
    outside = lo.repo.parent / "elsewhere"
    outside.mkdir()
    with pytest.raises(PermissionError, match="not a session worktree"):
        lo.local.discard(SimpleNamespace(project_id=lo.pid, path=str(outside), branch=None))
    assert outside.exists()


def test_checkpoint_snapshot_restore_and_cleanup(lo, monkeypatch):
    """T-WB-1: a snapshot is the worktree's content in a temporary index; restore changes only
    non-ignored files; HEAD, the branch and the real index never move."""
    sid = str(uuid.uuid4())
    ref = lo.local.create_workspace(lo.repo, lo.pid, sid, head(lo.repo))
    wt = Path(ref.path)
    put = lambda p, text: p.write_bytes(text.encode())  # noqa: E731 - exact bytes, no CRLF translation

    def state():
        return (head(wt), git(["symbolic-ref", "HEAD"], cwd=wt), git(["ls-files", "-s"], cwd=wt))

    put(wt / ".gitignore", "*.log\n")
    put(wt / "src/taunt.py", "def taunt(unit):\n    return 'one'\n")
    put(wt / "src/new.py", "one\n")
    put(wt / "debug.log", "ignored one\n")
    before = state()
    tree_one = lo.local.checkpoint(ref, 1)
    assert state() == before  # the real index, HEAD and branch are untouched
    assert git(["rev-parse", f"refs/vf/checkpoints/{sid}/1"], cwd=lo.repo).strip() == tree_one
    assert git(["show", f"{tree_one}:src/new.py"], cwd=lo.repo) == "one\n"
    with pytest.raises(GitError):
        git(["cat-file", "-e", f"{tree_one}:debug.log"], cwd=lo.repo)  # ignored files are not snapshotted

    put(wt / "src/taunt.py", "changed\n")
    (wt / "src/new.py").unlink()
    put(wt / "src/later.py", "later\n")
    put(wt / "debug.log", "ignored two\n")
    (wt / "pyproject.toml").unlink()  # a tracked file deleted after the checkpoint comes back
    tree_two = lo.local.checkpoint(ref, 2)
    assert lo.local.changed_files(ref, tree_one, tree_two) == 4 and lo.local.changed_files(ref, tree_one, tree_one) == 0

    before = state()
    assert lo.local.restore(ref, tree_one) == (3, 1)  # taunt, new, pyproject.toml written; later.py removed
    assert (wt / "src/taunt.py").read_bytes().decode().endswith("'one'\n") and (wt / "src/new.py").read_bytes().decode() == "one\n"
    assert (wt / "pyproject.toml").read_bytes().decode().startswith("[project]") and not (wt / "src/later.py").exists()
    assert (wt / "debug.log").read_bytes().decode() == "ignored two\n"  # ignored files are never deleted or restored
    assert state() == before
    assert lo.local.restore(ref, tree_one) == (0, 0)  # already there: nothing to do

    # A failed restore is reported, never silent: here the write step fails after the removals.
    real = lm._index_git
    monkeypatch.setattr(lm, "_index_git", lambda args, **kw: (_ for _ in ()).throw(GitError("x"))
                        if args[0] == "checkout-index" else real(args, **kw))
    with pytest.raises(lm.RestoreFailed):
        lo.local.restore(ref, tree_two)
    monkeypatch.undo()

    lo.local.drop_checkpoints(ref)
    assert git(["for-each-ref", "refs/vf/"], cwd=lo.repo).strip() == ""


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows only")
def test_restore_refuses_a_junction_and_changes_nothing(lo):
    """T-WB-1 review: an agent can replace a checkpointed folder with a junction to a folder
    outside the worktree; git would then write through it, so the rewind is refused up front."""
    import _winapi
    import shutil
    ref = lo.local.create_workspace(lo.repo, lo.pid, str(uuid.uuid4()), head(lo.repo))
    wt, outside = Path(ref.path), lo.tmp / "outside"
    outside.mkdir()
    tree = lo.local.checkpoint(ref, 1)
    shutil.rmtree(wt / "src")
    _winapi.CreateJunction(str(outside), str(wt / "src"))
    (wt / "notes.txt").write_bytes(b"later\n")  # would be removed by a restore: must stay
    with pytest.raises(lm.RestoreRefused):
        lo.local.restore(ref, tree)
    assert list(outside.iterdir()) == [] and (wt / "src").is_junction()
    assert (wt / "notes.txt").read_bytes() == b"later\n"


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows only")
def test_restore_refuses_a_junction_to_another_folder_inside_the_worktree(lo):
    """T-WB-1 review: a junction INSIDE the worktree passes the containment check, but a restore
    would write or delete through it into the other tracked folder."""
    import _winapi
    import shutil
    ref = lo.local.create_workspace(lo.repo, lo.pid, str(uuid.uuid4()), head(lo.repo))
    wt = Path(ref.path)
    (wt / "other").mkdir()
    (wt / "other/keep.txt").write_bytes(b"keep\n")
    tree = lo.local.checkpoint(ref, 1)
    shutil.rmtree(wt / "src")
    _winapi.CreateJunction(str(wt / "other"), str(wt / "src"))
    with pytest.raises(lm.RestoreRefused):
        lo.local.restore(ref, tree)
    assert (wt / "other/keep.txt").read_bytes() == b"keep\n" and sorted(p.name for p in (wt / "other").iterdir()) == ["keep.txt"]


def test_safe_relative_refuses_unsafe_paths():
    assert lm._safe_relative("src/a.py")
    for bad in ("", "a/../b", ".git/x", "a/.GIT/x", "C:x", "a\\b", "/abs", "a//b", "./a"):
        assert not lm._safe_relative(bad), bad


# ================================================================ T-FIX-1: rewind guards (review of T-WB-1)

def worktree(lo, **extra):
    sid = str(uuid.uuid4())
    ref = lo.local.create_workspace(lo.repo, lo.pid, sid, head(lo.repo))
    return ref, Path(ref.path)


def wt_state(wt):
    return (head(wt), git(["symbolic-ref", "HEAD"], cwd=wt), git(["ls-files", "-s"], cwd=wt))


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())


def files_of(wt):
    return {str(p.relative_to(wt)): p.read_bytes() for p in sorted(wt.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(wt).parts[:1]}


def test_restore_refuses_protected_and_denied_paths_and_changes_nothing(lo):
    ref, wt = worktree(lo)
    put(wt / "src/free.py", "one\n")
    tree = lo.local.checkpoint(ref, 1)
    original = (wt / "AGENTS.md").read_bytes()
    put(wt / "AGENTS.md", "# Rules changed after the checkpoint\n")
    put(wt / "src/free.py", "two\n")
    before, state = files_of(wt), wt_state(wt)
    with pytest.raises(lm.RestoreRefused, match="protected path: AGENTS.md"):
        lo.local.restore(ref, tree)
    assert files_of(wt) == before and wt_state(wt) == state
    # An operator-denied glob is refused the same way, even for an ordinary file.
    (wt / "AGENTS.md").write_bytes(original)
    before = files_of(wt)
    with pytest.raises(lm.RestoreRefused, match="denied by the project policy"):
        lo.local.restore(ref, tree, deny=("src/**",))
    assert files_of(wt) == before and wt_state(wt) == state
    assert lo.local.restore(ref, tree) == (1, 0)  # nothing protected or denied: it restores
    assert (wt / "src/free.py").read_bytes() == b"one\n"


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows only")
@pytest.mark.parametrize("operation", ["restore", "checkpoint"])
def test_restore_refuses_a_junction_at_the_worktree_root_before_any_git_command(lo, monkeypatch, operation):
    import _winapi
    ref, wt = worktree(lo)
    tree = lo.local.checkpoint(ref, 1)
    real_dir = wt.with_name(wt.name + "-moved")
    wt.rename(real_dir)
    _winapi.CreateJunction(str(real_dir), str(wt))
    put(real_dir / "notes.txt", "later\n")

    def forbidden(*args, **kwargs):
        raise AssertionError("a Git command ran before the worktree was verified")

    try:
        with monkeypatch.context() as scoped:
            for name in ("git", "git_bytes", "_index_git"):
                scoped.setattr(lm, name, forbidden)
            with pytest.raises(lm.RestoreRefused):
                getattr(lo.local, operation)(ref, tree if operation == "restore" else 2)
        assert (real_dir / "notes.txt").read_bytes() == b"later\n"
    finally:
        wt.rmdir()  # drop the junction, not its target
        real_dir.rename(wt)


def test_restore_refuses_a_worktree_that_is_not_the_sessions_own(lo):
    ref, wt = worktree(lo)
    tree = lo.local.checkpoint(ref, 1)
    other = SimpleNamespace(project_id=ref.project_id, session_id=str(uuid.uuid4()), path=ref.path, branch=ref.branch)
    with pytest.raises(lm.RestoreRefused, match="not a session worktree"):
        lo.local.restore(other, tree)
    elsewhere = SimpleNamespace(project_id=ref.project_id, session_id=ref.session_id, path=str(lo.repo),
                                branch=ref.branch)
    with pytest.raises(lm.RestoreRefused, match="not a session worktree"):
        lo.local.restore(elsewhere, tree)
    # a worktree whose branch is no longer the session's own is not trusted either
    git(["checkout", "-q", "-b", "other"], cwd=wt)
    with pytest.raises(lm.RestoreRefused, match="session branch"):
        lo.local.restore(ref, tree)
    with pytest.raises(lm.RestoreRefused, match="session branch"):
        lo.local.checkpoint(ref, 2)


def test_restore_refuses_a_leaf_symlink_without_touching_its_target(lo):
    ref, wt = worktree(lo)
    tree = lo.local.checkpoint(ref, 1)
    outside = lo.tmp / "outside.txt"
    outside.write_bytes(b"outside\n")
    os.chmod(outside, 0o444)  # read-only: the old code cleared this on the target before unlinking
    try:
        os.symlink(outside, wt / "link.txt")
    except OSError:
        pytest.skip("symbolic links need a privilege this account does not have")
    attrs = os.stat(outside).st_file_attributes
    with pytest.raises(lm.RestoreRefused, match="link inside the worktree"):
        lo.local.restore(ref, tree)
    assert os.stat(outside).st_file_attributes == attrs and outside.read_bytes() == b"outside\n"
    assert (wt / "link.txt").is_symlink()


def test_any_reparse_point_is_a_link():
    plain = SimpleNamespace(st_mode=0o100644, st_file_attributes=0x20)
    mount = SimpleNamespace(st_mode=0o100644, st_file_attributes=0x400)  # FILE_ATTRIBUTE_REPARSE_POINT: any tag
    assert not lm._reparse(plain) and lm._reparse(mount)
    assert lm._reparse(SimpleNamespace(st_mode=0o120000, st_file_attributes=0))


def test_restore_never_overwrites_a_file_that_became_ignored(lo):
    ref, wt = worktree(lo)
    put(wt / "notes.txt", "older bytes\n")
    tree = lo.local.checkpoint(ref, 1)
    put(lo.repo / ".git/info/exclude", "notes.txt\n")  # now ignored (and still untracked)
    put(wt / "notes.txt", "newer bytes, now ignored\n")
    before, state = files_of(wt), wt_state(wt)
    with pytest.raises(lm.RestoreRefused, match="ignores is in the way: notes.txt"):
        lo.local.restore(ref, tree)
    assert files_of(wt) == before and wt_state(wt) == state
    assert (wt / "notes.txt").read_bytes() == b"newer bytes, now ignored\n"


def test_a_failed_checkout_puts_every_file_back(lo, monkeypatch):
    ref, wt = worktree(lo)
    put(wt / "src/keep.py", "keep\n")
    put(wt / "src/gone.py", "gone\n")
    put(wt / "src/edit.py", "old\n")
    tree = lo.local.checkpoint(ref, 1)
    (wt / "src/gone.py").unlink()  # a deletion the restore would undo (written)...
    put(wt / "src/edit.py", "new\n")
    put(wt / "src/extra.py", "extra\n")  # ...and an added file it would remove
    put(wt / "pyproject.toml", "[project]\nname='changed'\n")
    os.chmod(wt / "src/extra.py", 0o444)  # read-only files come back read-only
    before, state = files_of(wt), wt_state(wt)
    real = lm._index_git

    def writes_then_fails(args, **kwargs):
        out = real(args, **kwargs)
        if args[0] == "checkout-index":
            raise GitError("disk full")  # after the files were written
        return out

    with monkeypatch.context() as scoped:
        scoped.setattr(lm, "_index_git", writes_then_fails)
        with pytest.raises(lm.RestoreUndone):
            lo.local.restore(ref, tree)
    assert files_of(wt) == before and wt_state(wt) == state
    assert not os.access(wt / "src/extra.py", os.W_OK)
    # the same restore then works
    assert lo.local.restore(ref, tree) == (3, 1)
    assert (wt / "src/gone.py").read_bytes() == b"gone\n" and not (wt / "src/extra.py").exists()


def test_a_failed_checkout_that_cannot_be_undone_says_so(lo, monkeypatch):
    ref, wt = worktree(lo)
    put(wt / "src/edit.py", "old\n")
    tree = lo.local.checkpoint(ref, 1)
    put(wt / "src/edit.py", "new\n")
    real = lm._index_git

    def fails(args, **kwargs):
        if args[0] == "checkout-index":
            raise GitError("x")
        return real(args, **kwargs)

    real_copy = lm.shutil.copy2

    def copy_back_fails(source, target, **kwargs):
        if "vf-undo" in str(source):  # the undo copy, not the save
            raise OSError("locked")
        return real_copy(source, target, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(lm, "_index_git", fails)
        scoped.setattr(lm.shutil, "copy2", copy_back_fails)
        with pytest.raises(lm.RestoreFailed) as caught:
            lo.local.restore(ref, tree)
    assert not isinstance(caught.value, (lm.RestoreUndone, lm.RestoreRefused))


@pytest.mark.parametrize("label", [0, -1, True, "1", "../x", 1.0, None])
def test_snapshot_label_must_be_a_positive_integer(lo, label):
    ref, wt = worktree(lo)
    with pytest.raises(ValueError):
        lm.snapshot(wt, ref.session_id, label)
    assert git(["for-each-ref", "refs/vf/"], cwd=lo.repo).strip() == ""


def test_snapshot_updates_exactly_the_named_ref_and_a_failure_keeps_the_others(lo, monkeypatch):
    ref, wt = worktree(lo)
    first = lo.local.checkpoint(ref, 1)
    refs = git(["for-each-ref", "--format=%(refname) %(objectname)", "refs/vf/"], cwd=lo.repo)
    # a symbolic ref at the named place is replaced, never followed to the branch it names
    main = git(["rev-parse", "refs/heads/main"], cwd=lo.repo).strip()
    git(["symbolic-ref", f"refs/vf/checkpoints/{ref.session_id}/5", "refs/heads/main"], cwd=lo.repo)
    put(wt / "src/n.py", "n\n")
    tree = lo.local.checkpoint(ref, 5)
    assert git(["rev-parse", "refs/heads/main"], cwd=lo.repo).strip() == main
    assert git(["rev-parse", f"refs/vf/checkpoints/{ref.session_id}/5"], cwd=lo.repo).strip() == tree
    # a failed ref update leaves the existing refs as they were and no lock file behind
    refs = git(["for-each-ref", "--format=%(refname) %(objectname)", "refs/vf/"], cwd=lo.repo)
    real = lm.git

    def failing(args, **kwargs):
        if args[0] == "update-ref":
            raise GitError("git update-ref failed (128)")
        return real(args, **kwargs)

    put(wt / "src/m.py", "m\n")
    with monkeypatch.context() as scoped:
        scoped.setattr(lm, "git", failing)
        with pytest.raises(GitError):
            lo.local.checkpoint(ref, 6)
    assert git(["for-each-ref", "--format=%(refname) %(objectname)", "refs/vf/"], cwd=lo.repo) == refs
    assert git(["rev-parse", f"refs/vf/checkpoints/{ref.session_id}/1"], cwd=lo.repo).strip() == first
    assert not list((lo.repo / ".git").rglob("*.lock"))


def test_a_failed_snapshot_removes_its_temporary_index_and_leaves_the_real_one(lo, monkeypatch):
    ref, wt = worktree(lo)
    folders = []
    real_dir = lm.tempfile.TemporaryDirectory

    def tracked(*args, **kwargs):
        made = real_dir(*args, **kwargs)
        folders.append(made.name)
        return made

    real = lm._index_git
    state = wt_state(wt)
    with monkeypatch.context() as scoped:
        scoped.setattr(lm.tempfile, "TemporaryDirectory", tracked)
        scoped.setattr(lm, "_index_git", lambda args, **kw: (_ for _ in ()).throw(GitError("x"))
                       if args[0] == "write-tree" else real(args, **kw))
        with pytest.raises(GitError):
            lo.local.checkpoint(ref, 1)
    assert folders and not any(Path(f).exists() for f in folders)
    assert wt_state(wt) == state and git(["for-each-ref", "refs/vf/"], cwd=lo.repo).strip() == ""


def test_safe_relative_refuses_windows_aliases():
    for bad in ("aux", "src/CON.txt", "nul.md", "src/com1", "a/trail. ", "a/dot.", "a/space ", ".git.", "x/.git /y",
                "GIT~1/config", "src/lpt3.log"):
        assert not lm._safe_relative(bad), bad
    for good in ("src/a.py", "docs/aux_notes.md", ".github/x.yml", "src/console.py", "a b/c d.txt"):
        assert lm._safe_relative(good), good


def test_a_leaf_reported_as_a_reparse_point_is_refused_before_anything_changes(lo, monkeypatch):
    """The same guard as the symlink test, without needing the privilege to create a symlink."""
    ref, wt = worktree(lo)
    tree = lo.local.checkpoint(ref, 1)
    put(wt / "leaf.txt", "later\n")  # not in the checkpoint: the restore would remove it
    real = lm._info
    link = SimpleNamespace(st_mode=0o100644, st_file_attributes=0x400)
    before, state = files_of(wt), wt_state(wt)
    with monkeypatch.context() as scoped:
        scoped.setattr(lm, "_info", lambda p: link if p.name == "leaf.txt" else real(p))
        with pytest.raises(lm.RestoreRefused, match="link inside the worktree"):
            lo.local.restore(ref, tree)
    assert files_of(wt) == before and wt_state(wt) == state


def test_a_replacement_for_a_checkpoint_tree_does_not_change_what_rewind_restores(lo):
    """T-FIX-3 S3: `git replace` swaps an object for another in every plain Git read, so every read
    and write in a checkpoint or rewind goes through --no-replace-objects."""
    ref = lo.local.create_workspace(lo.repo, lo.pid, str(uuid.uuid4()), head(lo.repo))
    wt = Path(ref.path)
    (wt / "src/taunt.py").write_bytes(b"one\n")
    tree_one = lo.local.checkpoint(ref, 1)
    (wt / "src/taunt.py").write_bytes(b"evil\n")
    tree_two = lo.local.checkpoint(ref, 2)
    git(["replace", tree_one, tree_two], cwd=lo.repo)  # a plain read of tree_one now shows tree_two
    (wt / "src/taunt.py").write_bytes(b"later\n")
    assert lo.local.changed_files(ref, tree_one, tree_two) == 1  # replaced reads would say 0
    assert lo.local.restore(ref, tree_one) == (1, 0)
    assert (wt / "src/taunt.py").read_bytes() == b"one\n"
    assert lo.local.checkpoint(ref, 3) == tree_one  # and a snapshot of the restored files is the real tree


def test_a_checkpoint_does_not_hold_the_lock_other_sessions_need_but_one_session_stays_serial(lo, monkeypatch):
    """T-FIX-3 N3: a slow snapshot blocks neither workspace creation nor another session's checkpoint;
    two checkpoints of the same session never overlap."""
    ref_a = lo.local.create_workspace(lo.repo, lo.pid, str(uuid.uuid4()), head(lo.repo))
    ref_b = lo.local.create_workspace(lo.repo, lo.pid, str(uuid.uuid4()), head(lo.repo))
    real = lm.snapshot
    inside, release, running, overlap = threading.Event(), threading.Event(), [], []

    def slow(path, session_id, label):
        running.append(session_id)
        if running.count(session_id) > 1:
            overlap.append(session_id)
        if session_id == ref_a.session_id and label == 1:
            inside.set()
            assert release.wait(30)
        try:
            return real(path, session_id, label)
        finally:
            running.remove(session_id)

    monkeypatch.setattr(lm, "snapshot", slow)
    first = threading.Thread(target=lo.local.checkpoint, args=(ref_a, 1))
    first.start()
    assert inside.wait(30)
    try:
        assert lo.local.lock.acquire(timeout=5), "a checkpoint holds the global lock"
        lo.local.lock.release()
        assert lo.local.checkpoint(ref_b, 1)  # another session is not blocked
        second = threading.Thread(target=lo.local.checkpoint, args=(ref_a, 2))
        second.start()
        second.join(0.5)
        assert second.is_alive() and not overlap  # the same session waits its turn
    finally:
        release.set()
    first.join(30)
    second.join(30)
    assert not first.is_alive() and not second.is_alive() and not overlap
    lo.local.discard(ref_b)
    lo.local.discard(ref_a)

# ---------------------------------------------------------------- T-READY-GIT: checkpoint review follow-up

def test_rewind_refuses_a_checkpoint_link_when_the_live_leaf_is_absent(lo):
    """A synthetic Git tree carries a link without requiring Windows to create one."""
    ref, wt = worktree(lo)
    before, state = files_of(wt), wt_state(wt)
    oid = git(["hash-object", "-w", "--stdin"], cwd=wt, input=b"other.txt").strip()
    listing = git(["ls-tree", "HEAD"], cwd=wt)
    tree = git(["mktree"], cwd=wt, input=(listing + f"120000 blob {oid}\tlink.txt\n").encode()).strip()
    assert not (wt / "link.txt").exists()
    with pytest.raises(lm.RestoreRefused):
        lo.local.restore(ref, tree)
    assert files_of(wt) == before and wt_state(wt) == state


def test_dropping_checkpoint_refs_preserves_a_symbolic_refs_target(lo):
    ref, _ = worktree(lo)
    main = head(lo.repo)
    name = f"refs/vf/checkpoints/{ref.session_id}/1"
    git(["symbolic-ref", name, "refs/heads/main"], cwd=lo.repo)
    lo.local.checkpoint(ref, 2)
    other = f"refs/vf/checkpoints/{uuid.uuid4()}/1"
    git(["update-ref", other, main], cwd=lo.repo)
    lo.local.drop_checkpoints(ref)
    assert git(["for-each-ref", "--format=%(refname)", lm.CHECKPOINTS], cwd=lo.repo).split() == [other]
    assert head(lo.repo) == main


def test_discard_cleans_refs_after_an_in_progress_checkpoint(lo, monkeypatch):
    """Hold a real checkpoint at its ref write until the discard tries to take the session lock."""
    from concurrent.futures import ThreadPoolExecutor

    ref, wt = worktree(lo)
    publishing, discarding, release = threading.Event(), threading.Event(), threading.Event()
    order: list[str] = []
    real_git, real_lock = lm.git, lo.local.session_lock
    real_cleanup = lm.drop_checkpoints

    def block_publication(args, **kwargs):
        if args[0] == "update-ref" and "--stdin" not in args and args[2].startswith(lm.CHECKPOINTS):
            publishing.set()
            assert release.wait(30)
            order.append("publish")
        return real_git(args, **kwargs)

    def announce_lock(session_id):
        if publishing.is_set():
            discarding.set()
        return real_lock(session_id)

    def log_cleanup(root, session_id):
        order.append("cleanup")
        return real_cleanup(root, session_id)

    monkeypatch.setattr(lm, "git", block_publication)
    monkeypatch.setattr(lo.local, "session_lock", announce_lock)
    monkeypatch.setattr(lm, "drop_checkpoints", log_cleanup)
    with ThreadPoolExecutor(max_workers=2) as pool:
        checkpoint = pool.submit(lo.local.checkpoint, ref, 1)
        try:
            assert publishing.wait(30)
            discard = pool.submit(lo.local.discard, ref)
            assert discarding.wait(30)
        finally:
            release.set()
        assert checkpoint.result(timeout=30)
        discard.result(timeout=30)
    assert order == ["publish", "cleanup"]
    assert not wt.exists()
    assert not git(["for-each-ref", lm.CHECKPOINTS], cwd=lo.repo).strip()


@pytest.mark.parametrize("failed_command", ["diff-tree", "cat-file"])
def test_rewind_git_validation_failure_is_refused(tmp_path, monkeypatch, failed_command):
    oid = "a" * 40
    monkeypatch.setattr(lm, "verify_worktree", lambda *args: None)
    monkeypatch.setattr(lm, "snapshot_tree", lambda path: "b" * 40)
    monkeypatch.setattr(lm, "_apply", lambda *args: pytest.fail("rewind started applying files"))

    def fail_validation(args, **kwargs):
        if args[1] == failed_command:
            raise GitError("validation failed")
        assert args[1] == "diff-tree"
        return f":000000 100644 {'0' * 40} {oid} A\0added.txt\0".encode("ascii")

    monkeypatch.setattr(lm, "git_bytes", fail_validation)
    with pytest.raises(lm.RestoreRefused):
        lm.restore_tree(tmp_path, "c" * 40, project_id="project", session_id="session")


def test_failed_rewind_recreates_preexisting_empty_directories(lo, monkeypatch):
    """A file has vanished after the current snapshot. Undo still restores its empty parents."""
    ref, wt = worktree(lo)
    target = wt / "only/empty/leaf.txt"
    put(wt / "src/edit.py", "checkpoint\n")
    selected = lo.local.checkpoint(ref, 1)
    put(wt / "src/edit.py", "live\n")
    put(target, "removed by another process\n")
    current = lm.snapshot_tree(wt)
    target.unlink()
    before, state = files_of(wt), wt_state(wt)
    real = lm._index_git

    def fail_after_prune(args, **kwargs):
        if args[0] == "checkout-index":
            assert not (wt / "only").exists()
            raise GitError("checkout failed")
        return real(args, **kwargs)

    monkeypatch.setattr(lm, "snapshot_tree", lambda path: current)
    monkeypatch.setattr(lm, "_index_git", fail_after_prune)
    with pytest.raises(lm.RestoreUndone):
        lo.local.restore(ref, selected)
    assert target.parent.is_dir() and not target.exists()
    assert files_of(wt) == before and wt_state(wt) == state
