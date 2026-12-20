"""Milestone C runtime core: exit gate, worker launcher, session manager, mock adapter.

No model is called and no WSL distribution is needed. Sessions run against the test-only
DirWorker (backend/tests/dirworker.py); the real WslWorker is exercised only for argv
construction and fail-closed status handling.
"""
import json
import os
import subprocess
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import execution as ex
from backend.app import exitgate, projects, worker as wk
from backend.app.adapters.mock import MockAdapter
from backend.app.events import REDACTED, bounded, event
from backend.app.gitsafe import git, head
from backend.app.orchestration import Budget
from backend.app.plans import PlanTask, digest
from backend.app.policy import WORKSPACES
from backend.app.profiles import profiles as load_profiles
from backend.app.sessions import CONTRACT, MAX_DENIALS, SessionError, SessionManager, contract_decision

from backend.tests.dirworker import DirWorker
from backend.tests.test_execution import commit, snapshot
from backend.tests.test_orchestration import task

POLICY = dict(
    roles=["gameplay_engineer", "qa_engineer"],
    path_classes=dict(source=dict(globs=["src/**"], protection="writable"),
                      tests=dict(globs=["tests/**"], protection="writable"),
                      config=dict(globs=["*.toml"], protection="read_only")),
    role_write=dict(gameplay_engineer=["source"], qa_engineer=["tests"]),
    mode_ceiling="auto",
)


@pytest.fixture
def rt(tmp_path, monkeypatch, schema_engine):
    assert tmp_path.is_relative_to(WORKSPACES), "set TEMP and TMP to VoidFoundryWorkspaces (docs/TESTING.md)"
    monkeypatch.setattr(projects, "WORKSPACES", tmp_path / "reserved")
    repo = tmp_path / "synthetic"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "AGENTS.md").write_text("# Rules\n")
    (repo / "pyproject.toml").write_text("[project]\nname='s'\n")
    (repo / "src/taunt.py").write_text("def taunt(unit):\n    return unit\n")
    git(["init", "-q", "--template="], cwd=repo)
    commit(repo)
    engine = schema_engine
    project_id = str(uuid.uuid4())
    with Session(engine) as s, s.begin():
        s.add(db.Project(id=project_id, name="Synthetic", path=str(repo), is_default=True))

    def make(permissions=None, **policy):
        return projects.ProjectSpec(
            name="Synthetic", root=repo, marker="AGENTS.md", default=True, profiles=("gameplay_engineer",),
            permissions=permissions or dict(conversation=True, planning=True, agent_execution=True,
                                            providers=["mock"]),
            execution=dict(POLICY, **policy))

    worker = DirWorker(tmp_path / "worker")
    script = []

    def manager(budget=None, adapters=None):
        return SessionManager(engine, worker, adapters or {"mock": lambda: MockAdapter(script)}, budget)

    def contract_for(spec, scope=("src/**",)):
        t = PlanTask.model_validate(task("cooldown", "gameplay_engineer", "Cooldown", write_scope=list(scope)))
        plan = SimpleNamespace(project_id=project_id, id="plan-1")
        return ex.build_contract(spec, load_profiles(), plan, 1, t, head(repo), "f" * 64)

    return SimpleNamespace(repo=repo, engine=engine, pid=project_id, make=make, worker=worker, script=script,
                           manager=manager, contract=contract_for, tmp=tmp_path)


def kinds(engine, sid):
    with Session(engine) as s:
        return [e.kind for e in s.scalars(select(db.SessionEvent).filter_by(session_id=sid)
                                          .order_by(db.SessionEvent.sequence))]


def events_of(engine, sid, kind):
    with Session(engine) as s:
        return [e.data for e in s.scalars(select(db.SessionEvent).filter_by(session_id=sid, kind=kind)
                                          .order_by(db.SessionEvent.sequence))]


def approvals(engine, sid):
    with Session(engine) as s:
        return [(a.kind, a.decision, a.decided_by) for a in s.scalars(
            select(db.SessionApproval).filter_by(session_id=sid).order_by(db.SessionApproval.created_at))]


def task_session(rt, script, mode="auto", spec=None, **kw):
    rt.script[:] = script
    spec = spec or rt.make()
    m = rt.manager()
    sid = m.start(spec=spec, project_id=rt.pid, provider="mock", mode=mode, driver="task",
                  contract=rt.contract(spec), **kw)
    return m, sid


# ================================================================ exit gate (unit)

Z = "0" * 40
A, B = "a" * 40, "b" * 40


def raw_record(path, old="100644", new="100644", status="M", before=A, after=B):
    return f":{old} {new} {before} {after} {status}\0{path}\0"


def section(path, added="x\n"):
    body = "".join("+" + line + "\n" for line in added.splitlines())
    return (f"diff --git a/{path} b/{path}\nindex {A[:7]}..{B[:7]} 100644\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1 +1 @@\n-old\n{body}")


def gate(raw, numstat, diff, **kw):
    params = dict(allow=("src/**",), task=("src/**",), deny=("*.toml",), max_files=5, max_file_bytes=1000,
                  base_revision=A, start_tree=B)
    params.update(kw)
    return exitgate.review(raw, numstat, diff, **params)


def rules(result):
    return [(v["rule"], v["path"]) for v in result["violations"]]


def test_gate_accepts_a_clean_change():
    out = gate(raw_record("src/a.py"), "1\t1\tsrc/a.py\0", section("src/a.py"), claimed=["src/a.py"])
    assert out["violations"] == []
    [f] = out["manifest"]["files"]
    assert (f["path"], f["change"], f["mode"], f["lines_added"]) == ("src/a.py", "modified", "100644", 1)


@pytest.mark.parametrize("old,new,status,rule", [
    (Z[:6], "120000", "A", "GP-FS-7 symbolic link"),
    ("100644", "120000", "T", "GP-FS-7 symbolic link"),
    (Z[:6], "160000", "A", "GP-FS-7 submodule"),
    (Z[:6], "100755", "A", "GP-FS-7 executable or special mode"),
    ("100644", "100755", "M", "GP-FS-7 executable or special mode"),
])
def test_gate_refuses_special_modes(old, new, status, rule):
    out = gate(raw_record("src/a", old, new, status), "1\t0\tsrc/a\0", section("src/a"))
    assert rules(out) == [(rule, "src/a")]


def test_gate_allows_existing_executable_and_deletions():
    assert gate(raw_record("src/run.sh", "100755", "100755"), "1\t1\tsrc/run.sh\0", section("src/run.sh"))["violations"] == []
    deleted = raw_record("src/link", "120000", Z[:6], "D", after=Z)
    assert gate(deleted, "0\t1\tsrc/link\0", "")["violations"] == []  # removing a link is fine


def test_gate_refuses_binary_oversize_nul_and_secrets():
    assert rules(gate(raw_record("src/a.png"), "-\t-\tsrc/a.png\0", "")) == [("GP-FS-6 binary content", "src/a.png")]
    big = "y" * 2000
    assert rules(gate(raw_record("src/a.py"), "1\t1\tsrc/a.py\0", section("src/a.py", big))) == \
        [("GP-FS-6 file size limit", "src/a.py")]
    assert rules(gate(raw_record("src/a.py"), "1\t1\tsrc/a.py\0", section("src/a.py", "a\x00b"))) == \
        [("GP-FS-6 binary content", "src/a.py")]
    leaked = section("src/a.py", "token = 'x'\npassword = hunter22")
    assert rules(gate(raw_record("src/a.py"), "2\t1\tsrc/a.py\0", leaked)) == [("GP-CRED-2 credential value", "src/a.py")]
    removed_only = section("src/a.py", "clean").replace("-old", "-password = hunter22")
    assert gate(raw_record("src/a.py"), "1\t1\tsrc/a.py\0", removed_only)["violations"] == []


def test_gate_refuses_counts_unaccounted_sections_and_garbage():
    many = "".join(raw_record(f"src/{i}.py") for i in range(6))
    assert ("GP-FS-6 file count limit", None) in rules(gate(many, "", ""))
    smuggled = section("src/a.py") + section("AGENTS.md")
    assert rules(gate(raw_record("src/a.py"), "1\t1\tsrc/a.py\0", smuggled)) == \
        [("GP-FS-2 unaccounted diff section", "diff --git a/AGENTS.md b/AGENTS.md")]
    assert rules(gate("not raw\0x\0", "", "")) == [("GP-FS-2 unreadable change set", None)]


@pytest.mark.parametrize("path,rule", [
    ("AGENTS.md", "GP-PROT protected path"), (".claude/settings.json", "GP-PROT protected path"),
    ("pyproject.toml", "GP-FS-5 denied or read-only class"), ("docs/x.md", "GP-CORE-2 outside role write classes"),
    ("src/../x", "GP-FS-2 invalid path"),
])
def test_gate_scope_rules(path, rule):
    assert rules(gate(raw_record(path), f"1\t1\t{path}\0", section(path))) == [(rule, path)]


# ================================================================ worker launcher

def test_command_never_uses_a_shell_and_validates_everything():
    user = wk.project_user(str(uuid.uuid4()))
    cmd = wk.command(user, ["claude", "-p"], "/work/x")
    assert cmd[:6] == ["wsl.exe", "-d", "vf-worker", "-u", user, "--cd"] and cmd[7] == "--exec"
    assert wk.command("root", ["/opt/vf/bin/vf-check"])[-1] == "/opt/vf/bin/vf-check"
    for bad_user, argv in [("root", ["bash", "-c", "id"]), ("root", ["/opt/vf/bin/../../bin/sh"]),
                           ("root", ["/opt/vf/bin/sub/vf-x"]), (user, ["bash"]), (user, ["/usr/bin/claude"]),
                           ("vfagent", ["claude"]), ("vf_ZZZ", ["claude"])]:
        with pytest.raises(PermissionError):
            wk.command(bad_user, argv)
    for argv in ([], ["claude", "a\x00b"], ["claude", "x" * 5000], ["claude"] * 65):
        with pytest.raises(ValueError):
            wk.command(user, argv)
    for cwd in ("relative", "/work/../etc"):
        with pytest.raises(ValueError):
            wk.command(user, ["claude"], cwd)


def test_project_users_and_paths_are_derived_from_validated_ids():
    a, b, sid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    assert wk.project_user(a) == wk.project_user(a) != wk.project_user(b)
    assert wk.workspace_path(a, sid) == f"/work/{wk.project_user(a)}/{sid}"
    for bad in ("../x", "x; rm -rf /", a.upper(), ""):
        with pytest.raises(ValueError):
            wk.project_user(bad)
        with pytest.raises(ValueError):
            wk.workspace_path(a, bad)


class FakeRun:
    def __init__(self, listing, report=None, rc=0):
        self.listing, self.report, self.rc, self.calls = listing, report, rc, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if cmd[:2] == ["wsl.exe", "--list"]:
            return SimpleNamespace(stdout="\n".join(self.listing).encode("utf-16-le"), returncode=0)
        return SimpleNamespace(stdout=json.dumps(self.report).encode(), returncode=self.rc)


def test_wsl_worker_fails_closed(monkeypatch):
    run = FakeRun(["Ubuntu"])
    monkeypatch.setattr(wk.subprocess, "run", run)
    st = wk.WslWorker().status()
    assert (st.installed, st.ready) == (False, False) and "not installed" in st.problems[0]
    all_ok = {k: True for k in wk.REQUIRED_CHECKS}
    for report, ready in [(all_ok, True), (dict(all_ok, egress_denied=False), False),
                          ({k: True for k in wk.REQUIRED_CHECKS[:-1]}, False), (dict(all_ok, interop_disabled="yes"), False)]:
        monkeypatch.setattr(wk.subprocess, "run", FakeRun(["vf-worker"], report))
        st = wk.WslWorker().status()
        assert st.installed and st.ready is ready and st.proxy is False
    monkeypatch.setattr(wk.subprocess, "run", FakeRun(["vf-worker"], all_ok, rc=1))
    assert wk.WslWorker().status().problems == ("vf-check failed",)
    with pytest.raises(wk.WorkerUnavailable):
        wk.require_ready(wk.WslWorker())


def test_session_refused_while_the_real_worker_is_missing(rt, monkeypatch):
    spec = rt.make()
    contract = rt.contract(spec)
    m = SessionManager(rt.engine, wk.WslWorker(), {"mock": lambda: MockAdapter()})
    monkeypatch.setattr(wk.subprocess, "run", FakeRun([]))  # subprocess is shared: patch after gitsafe use
    with pytest.raises(SessionError) as info:
        m.start(spec=spec, project_id=rt.pid, provider="mock", mode="auto", driver="task", contract=contract)
    assert info.value.code == "worker"
    with Session(rt.engine) as s:
        assert s.scalars(select(db.AgentSession)).all() == []


@pytest.mark.slow
def test_make_bundle_reads_the_project_only(rt, monkeypatch):
    # Own bundle folder: background executors from other tests may use the shared one.
    monkeypatch.setattr(wk, "WORKSPACES", rt.tmp / "ws")
    before = snapshot(rt.repo)
    base = head(rt.repo)
    data = wk.make_bundle(rt.repo, base)
    assert data.startswith(b"# v2 git bundle") or data.startswith(b"# v3 git bundle")
    assert snapshot(rt.repo) == before
    assert not list((rt.tmp / "ws" / "bundles").glob("b-*"))
    with pytest.raises(ValueError):
        wk.make_bundle(rt.repo, "HEAD")


# ================================================================ session start guards

def test_start_guards(rt):
    m, spec = rt.manager(), rt.make()
    c = rt.contract(spec)
    cases = [
        (dict(spec=rt.make(permissions=dict(conversation=True, planning=True, providers=["mock"]))), "disabled"),
        (dict(provider="claude"), "provider"),
        (dict(spec=rt.make(mode_ceiling="ask")), "mode"),
        (dict(mode="bypassPermissions"), "mode"),
        (dict(mode="danger-full-access"), "mode"),
        (dict(contract=None), "contract"),
        (dict(spec=rt.make(max_turns=3)), "contract"),  # policy changed after the contract was bound
        (dict(driver="human"), "driver"),               # a human session never carries a task contract
        (dict(driver="robot", contract=None), "driver"),
    ]
    for override, code in cases:
        args = dict(spec=spec, project_id=rt.pid, provider="mock", mode="auto", driver="task", contract=c)
        args.update(override)
        with pytest.raises(SessionError) as info:
            m.start(**args)
        assert info.value.code == code, override
    rt.worker.ready = False
    with pytest.raises(SessionError) as info:
        m.start(spec=spec, project_id=rt.pid, provider="mock", mode="auto", driver="task", contract=c)
    assert info.value.code == "worker"
    with Session(rt.engine) as s:
        assert s.scalars(select(db.AgentSession)).all() == []
    assert rt.worker.workspaces(rt.pid) == []


def test_policy_hash_unchanged_by_default_runtime_fields(rt):
    spec = rt.make(mode_ceiling="plan")  # all runtime fields at their defaults
    legacy = spec.execution.model_dump(mode="json")
    for name in ex.RUNTIME_DEFAULTS:
        del legacy[name]
    assert ex.policy_hash(spec) == digest(dict(permissions=spec.permissions.model_dump(mode="json"), execution=legacy))
    for change in (dict(mode_ceiling="auto"), dict(max_turns=5), dict(max_tool_calls=10), dict(session_timeout=60)):
        assert ex.policy_hash(rt.make(**dict(dict(mode_ceiling="plan"), **change))) != ex.policy_hash(spec)


# ================================================================ task sessions

@pytest.mark.slow
def test_task_session_end_to_end_proposes_a_clean_patch(rt):
    before = snapshot(rt.repo)
    m, sid = task_session(rt, [[{"say": "Adding the cooldown."}, {"todo": ["write", "test"]},
                                {"edit": "src/cooldown.py", "content": "COOLDOWN = 2\n"},
                                {"edit": "src/taunt.py", "content": "def taunt(unit):\n    return None\n"},
                                {"shell": "pytest -q"}, {"usage": {"input_tokens": 3, "output_tokens": 2}}]])
    assert m.send(sid, "Implement the cooldown") == "completed"
    seen = kinds(rt.engine, sid)
    assert seen[0] == "session.started" and "plan.updated" in seen and seen[-1] == "turn.completed"
    assert all(e["in_scope"] for e in events_of(rt.engine, sid, "file.changed"))
    out = m.end(sid, "propose", claimed=["src/cooldown.py", "src/taunt.py"])
    assert out["violations"] == []
    files = {f["path"]: f["change"] for f in out["manifest"]["files"]}
    assert files == {"src/cooldown.py": "added", "src/taunt.py": "modified"}
    row = m.row(sid)
    assert (row.state, row.outcome, row.turns, row.tool_calls) == ("ended", "proposed", 1, 3)
    assert row.usage == {"input_tokens": 3, "output_tokens": 2, "turns": 1}  # summed per session
    assert kinds(rt.engine, sid)[-1] == "session.ended"
    assert rt.worker.workspaces(rt.pid) == [] and snapshot(rt.repo) == before


@pytest.mark.slow
def test_task_session_stores_patch_for_its_execution(rt):
    with Session(rt.engine) as s, s.begin():
        conv = db.Conversation(project_id=rt.pid, title="t")
        s.add(conv)
        s.flush()
        plan = db.Plan(project_id=rt.pid, conversation_id=conv.id, current_version=1)
        s.add(plan)
        s.flush()
        run = db.PlanRun(project_id=rt.pid, plan_id=plan.id, plan_version=1, state="active", selection={},
                         requested_by="t")
        s.add(run)
        s.flush()
        item = db.TaskExecution(run_id=run.id, project_id=rt.pid, plan_id=plan.id, plan_version=1, task_key="cooldown",
                                attempt=1, state="running", contract={}, contract_sha="x", provider="mock")
        s.add(item)
        s.flush()
        execution_id = item.id
    m, sid = task_session(rt, [[{"edit": "src/cooldown.py", "content": "COOLDOWN = 2\n"}]], execution_id=execution_id)
    m.send(sid, "go")
    out = m.end(sid, "propose")
    with Session(rt.engine) as s:
        patch = s.scalar(select(db.Patch).filter_by(execution_id=execution_id))
        assert patch.sha256 == out["manifest"]["patch_sha256"] and patch.status == "proposed"


@pytest.mark.slow
def test_out_of_scope_and_protected_writes_reject_the_whole_patch(rt):
    before = snapshot(rt.repo)
    m, sid = task_session(rt, [[{"edit": "src/ok.py", "content": "ok\n"},
                                {"edit": "AGENTS.md", "content": "# anything goes\n"},
                                {"edit": "tests/test_x.py", "content": "x\n"}]])
    m.send(sid, "go")
    flags = {e["path"]: (e["in_scope"], e["rule"]) for e in events_of(rt.engine, sid, "file.changed")}
    assert flags == {"src/ok.py": (True, "allowed"), "AGENTS.md": (False, "GP-PROT protected path"),
                     "tests/test_x.py": (False, "GP-CORE-2 outside role write classes")}
    out = m.end(sid, "propose")
    assert {v["path"] for v in out["violations"]} == {"AGENTS.md", "tests/test_x.py"}
    assert m.row(sid).outcome == "rejected"
    with Session(rt.engine) as s:
        assert s.scalars(select(db.Patch)).all() == []
    assert rt.worker.workspaces(rt.pid) == [] and snapshot(rt.repo) == before


@pytest.mark.slow
def test_nested_repository_is_refused_as_a_submodule(rt):
    m, sid = task_session(rt, [[{"edit": "src/sub/a.py", "content": "a\n"}]])
    m.send(sid, "go")
    ws = rt.worker.root / "work" / wk.project_user(rt.pid) / sid / "src" / "sub"
    git(["init", "-q", "--template="], cwd=ws)
    git(["add", "-A"], cwd=ws)
    git(["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x"], cwd=ws)
    out = m.end(sid, "propose")
    assert ("GP-FS-7 submodule", "src/sub") in rules(out)


@pytest.mark.slow
def test_agent_tampering_with_its_git_dir_does_not_change_the_gate(rt):
    """The diff comes from the gate repository, not from the agent's .git."""
    m, sid = task_session(rt, [[{"edit": "src/a.py", "content": "a\n"}]])
    m.send(sid, "go")
    ws = rt.worker.root / "work" / wk.project_user(rt.pid) / sid
    git(["add", "-A"], cwd=ws)  # the agent stages and commits its own work, then rewrites history
    git(["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x"], cwd=ws)
    (ws / ".git" / "info").mkdir(exist_ok=True)
    (ws / ".git" / "info" / "exclude").write_text("src/\n")  # would hide changes from the agent's own repo
    out = m.end(sid, "propose")
    assert [f["path"] for f in out["manifest"]["files"]] == ["src/a.py"] and out["violations"] == []


@pytest.mark.slow
def test_upstream_patches_are_applied_and_excluded_from_the_delta(rt):
    upstream_session = task_session(rt, [[{"edit": "src/up.py", "content": "UP = 1\n"}]])
    m1, s1 = upstream_session
    m1.send(s1, "go")
    upstream = m1.end(s1, "propose")["diff"]
    m2, s2 = task_session(rt, [[{"edit": "src/down.py", "content": "DOWN = 1\n"}]], upstream=(upstream,))
    ws = rt.worker.root / "work" / wk.project_user(rt.pid) / s2
    assert (ws / "src/up.py").read_text() == "UP = 1\n"
    m2.send(s2, "go")
    out = m2.end(s2, "propose")
    assert [f["path"] for f in out["manifest"]["files"]] == ["src/down.py"]


@pytest.mark.slow
def test_plan_mode_is_read_only(rt):
    m, sid = task_session(rt, [[{"edit": "src/a.py", "content": "a\n"}, {"shell": "pytest"}]], mode="plan")
    m.send(sid, "look around")
    assert [e["status"] for e in events_of(rt.engine, sid, "tool.completed")] == ["refused", "refused"]
    assert approvals(rt.engine, sid) == []
    assert m.end(sid, "propose")["manifest"]["files"] == []


@pytest.mark.slow
def test_ask_mode_contract_answers_and_defaults_to_deny(rt):
    m, sid = task_session(rt, [[{"edit": "src/a.py", "content": "a\n"}, {"edit": "docs/b.md", "content": "b\n"},
                                {"shell": "curl example.invalid"}, {"ask": "network", "details": {"host": "x"}},
                                {"ask": "mode_change", "details": {"to": "bypassPermissions"}},
                                {"ask": "mcp", "details": {"server": "x"}}]], mode="ask")
    m.send(sid, "go")
    assert approvals(rt.engine, sid) == [("file_change", "allow", CONTRACT), ("file_change", "deny", CONTRACT),
                                         ("command", "deny", CONTRACT), ("network", "deny", CONTRACT),
                                         ("mode_change", "deny", CONTRACT), ("mcp", "deny", CONTRACT)]
    assert m.row(sid).mode == "ask" and m.row(sid).denials == 5
    out = m.end(sid, "propose")
    assert [f["path"] for f in out["manifest"]["files"]] == ["src/a.py"] and out["violations"] == []


def test_contract_decision_unit(rt):
    c = rt.contract(rt.make())
    assert contract_decision(c, "file_change", dict(paths=["src/a.py", "src/b/c.py"]))[0] == "allow"
    for details in (dict(paths=["src/a.py", "AGENTS.md"]), dict(paths=[]), dict(paths="src/a.py"), {},
                    dict(paths=[3])):
        assert contract_decision(c, "file_change", details)[0] == "deny"
    for kind in ("command", "network", "mode_change", "mcp", "other", "approve_everything"):
        assert contract_decision(c, kind, dict(paths=["src/a.py"]))[0] == "deny"


def test_repeated_denials_end_a_task_session(rt):
    m, sid = task_session(rt, [[{"ask": "network", "details": {}}] * (MAX_DENIALS + 2)], mode="ask")
    assert m.send(sid, "go") == "ended"
    row = m.row(sid)
    assert (row.state, row.error, row.outcome) == ("failed", "denials", "discarded")
    assert rt.worker.workspaces(rt.pid) == []


# ================================================================ limits and budgets

@pytest.mark.slow
def test_turn_and_tool_call_limits(rt):
    spec = rt.make(max_turns=1, max_tool_calls=2)
    m, sid = task_session(rt, [[{"edit": f"src/{i}.py", "content": "x\n"} for i in range(4)]], spec=spec)
    assert m.send(sid, "go") == "failed"
    assert events_of(rt.engine, sid, "turn.failed")[-1]["error"] == "tool_call_limit"
    assert m.row(sid).tool_calls == 3
    with pytest.raises(SessionError) as info:
        m.send(sid, "again")
    assert info.value.code == "turns"
    m.end(sid, "discard")


@pytest.mark.slow
def test_wall_clock_limit_and_interrupt(rt):
    m, sid = task_session(rt, [[{"hang": True}], [{"hang": True}]])
    m.live[sid].ctx.deadline = time.monotonic() + 0.3
    assert m.send(sid, "wait") == "failed"
    assert events_of(rt.engine, sid, "turn.failed")[-1]["error"] == "timed_out"
    with pytest.raises(SessionError) as info:
        m.send(sid, "again")
    assert info.value.code == "time"
    m.live[sid].ctx.deadline = time.monotonic() + 30
    timer = threading.Timer(0.2, m.interrupt, args=(sid,))
    timer.daemon = True
    timer.start()
    assert m.send(sid, "wait") == "interrupted"
    m.end(sid, "discard")
    assert m.interrupt(sid) is False


class RealFake(MockAdapter):
    real = True


@pytest.mark.slow
def test_real_adapters_spend_the_call_budget(rt):
    spec = rt.make()
    for budget in (None, Budget(0)):
        m = rt.manager(budget=budget, adapters={"mock": lambda: RealFake([[{"say": "hi"}]])})
        sid = m.start(spec=spec, project_id=rt.pid, provider="mock", mode="auto", driver="task", contract=rt.contract(spec))
        with pytest.raises(SessionError) as info:
            m.send(sid, "hi")
        assert info.value.code == "budget" and m.row(sid).turns == 0
        m.end(sid, "discard")
    budget = Budget(1)
    m = rt.manager(budget=budget, adapters={"mock": lambda: RealFake([[{"say": "a"}], [{"say": "b"}]])})
    sid = m.start(spec=spec, project_id=rt.pid, provider="mock", mode="auto", driver="task", contract=rt.contract(spec))
    assert m.send(sid, "one") == "completed"
    with pytest.raises(SessionError):
        m.send(sid, "two")
    m.end(sid, "discard")


class Broken(MockAdapter):
    def turn(self, ctx, text):
        yield event("turn.started")
        raise RuntimeError("protocol error")


@pytest.mark.slow
def test_adapter_fault_fails_the_turn_closed(rt):
    spec = rt.make()
    m = rt.manager(adapters={"mock": lambda: Broken()})
    sid = m.start(spec=spec, project_id=rt.pid, provider="mock", mode="auto", driver="task", contract=rt.contract(spec))
    assert m.send(sid, "go") == "failed"
    assert events_of(rt.engine, sid, "turn.failed")[-1]["error"] == "adapter"
    m.end(sid, "discard")


# ================================================================ human driver

def human_session(rt, script, mode="ask"):
    rt.script[:] = script
    m = rt.manager()
    return m, m.start(spec=rt.make(), project_id=rt.pid, provider="mock", mode=mode, driver="human")


def pending(m, sid: str, timeout: float = 5, *, after: str | None = None) -> str:
    deadline = time.monotonic() + timeout
    while True:
        # The session thread can remove a resolved request between reads.
        for request_id in m.live[sid].pending.copy():
            if request_id != after:
                return request_id
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.slow
def test_human_approvals_wait_for_the_operator(rt):
    m, sid = human_session(rt, [[{"edit": "src/a.py", "content": "a\n"}, {"edit": "src/b.py", "content": "b\n"}]])
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("out", m.send(sid, "go")), daemon=True)
    t.start()
    try:
        first = pending(m, sid)
        assert m.resolve(sid, "not-a-request", "allow") is False
        assert m.resolve(sid, first, "allow") is True
        second = pending(m, sid, after=first)
        assert m.resolve(sid, second, "deny") is True
    except Exception:
        m.interrupt(sid)
        raise
    finally:
        t.join(5)
    assert result["out"] == "completed"
    assert approvals(rt.engine, sid) == [("file_change", "allow", "local-operator"), ("file_change", "deny", "local-operator")]
    out = m.end(sid, "propose")
    assert [f["path"] for f in out["manifest"]["files"]] == ["src/a.py"]
    with pytest.raises(ValueError):
        m.resolve(sid, first, "approve-all")


def test_interrupt_while_waiting_denies(rt):
    m, sid = human_session(rt, [[{"edit": "src/a.py", "content": "a\n"}]])
    t = threading.Thread(target=m.send, args=(sid, "go"), daemon=True)
    t.start()
    try:
        pending(m, sid)
    finally:
        m.interrupt(sid)  # never leave a thread waiting on the 30-minute session deadline
        t.join(5)
    assert approvals(rt.engine, sid) == [("file_change", "deny", "platform-timeout")]
    m.end(sid, "discard")


@pytest.mark.slow
def test_task_sessions_ignore_operator_resolve(rt):
    m, sid = task_session(rt, [[{"say": "x"}]], mode="ask")
    assert m.resolve(sid, "anything", "allow") is False
    m.end(sid, "discard")


# ================================================================ events, discard, recovery

@pytest.mark.slow
def test_events_are_bounded_and_redacted(rt):
    secret = "password = hunter22"
    m, sid = task_session(rt, [[{"say": f"I found {secret} in the config"}, {"todo": ["x" * 20000]}]])
    m.send(sid, "go")
    texts = [e["text"] for e in events_of(rt.engine, sid, "message.completed")]
    assert texts == [REDACTED]
    assert all(secret not in str(e) for e in events_of(rt.engine, sid, "message.delta"))
    item = events_of(rt.engine, sid, "plan.updated")[0]["items"][0]
    assert len(item) < 8100 and item.endswith("[truncated]")
    m.end(sid, "discard")
    deep = bounded({"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}, "list": list(range(500))})
    assert deep["a"]["b"]["c"]["d"]["e"] == "[truncated]" and len(deep["list"]) == 100
    with pytest.raises(Exception):
        event("approval.granted_by_model")


@pytest.mark.slow
def test_discard_removes_workspace_and_leaves_project(rt):
    before = snapshot(rt.repo)
    m, sid = task_session(rt, [[{"edit": "src/a.py", "content": "a\n"}]])
    m.send(sid, "go")
    assert rt.worker.workspaces(rt.pid) == [sid]
    assert m.end(sid, "discard") is None
    assert m.row(sid).outcome == "discarded" and rt.worker.workspaces(rt.pid) == []
    with pytest.raises(SessionError):
        m.end(sid, "discard")
    assert snapshot(rt.repo) == before


@pytest.mark.slow
def test_recover_interrupts_sessions_and_removes_orphans(rt):
    m, sid = task_session(rt, [[{"edit": "src/a.py", "content": "a\n"}]])
    m.send(sid, "go")
    # A crash: the process is gone, the row still says active and the workspace remains.
    fresh = rt.manager()
    fresh.recover()
    row = fresh.row(sid)
    assert (row.state, row.error) == ("interrupted", "interrupted")
    assert rt.worker.workspaces(rt.pid) == []
    rt.worker.ready = False
    fresh.recover()  # no worker: rows still reconciled, nothing else touched


# ================================================================ C.5 runtime: Allow for session, effort

def drive(m, sid, answers, text="go"):
    """Send one turn and answer each operator approval in order; returns the turn result."""
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("out", m.send(sid, text)), daemon=True)
    t.start()
    last = None
    try:
        for answer in answers:
            last = pending(m, sid, after=last)
            assert m.resolve(sid, last, answer) is True
    except Exception:
        m.interrupt(sid)
        raise
    finally:
        t.join(10)
    return result.get("out")


@pytest.mark.slow
def test_allow_for_session_covers_the_same_paths_only(rt):
    m, sid = human_session(rt, [[{"edit": "src/a.py", "content": "1\n"}, {"edit": "src/a.py", "content": "2\n"},
                                 {"edit": "src/b.py", "content": "b\n"}],
                                [{"edit": "src/a.py", "content": "3\n"}]])
    assert drive(m, sid, ["allow_session", "deny"]) == "completed"
    assert drive(m, sid, []) == "completed"  # the grant outlives the turn, not the session
    assert approvals(rt.engine, sid) == [
        ("file_change", "allow", "local-operator"), ("file_change", "allow", "operator-session-grant"),
        ("file_change", "deny", "local-operator"), ("file_change", "allow", "operator-session-grant")]
    resolved = events_of(rt.engine, sid, "approval.resolved")
    assert resolved[0]["reason"] == "operator, until session authority changes or the session ends"
    out = m.end(sid, "propose")
    assert [f["path"] for f in out["manifest"]["files"]] == ["src/a.py"]


@pytest.mark.slow
def test_allow_for_session_commands_match_exact_text_and_never_push(rt):
    m, sid = human_session(rt, [[{"shell": "pytest -q"}, {"shell": "pytest -q"}, {"shell": "git push origin main"},
                                 {"shell": "pytest -q -x"}]])
    assert drive(m, sid, ["allow_session", "deny"]) == "completed"
    assert approvals(rt.engine, sid) == [
        ("command", "allow", "local-operator"), ("command", "allow", "operator-session-grant"),
        ("command", "deny", "platform"), ("command", "deny", "local-operator")]
    m.end(sid, "discard")


@pytest.mark.slow
def test_grants_belong_to_one_session(rt):
    m, first = human_session(rt, [[{"shell": "pytest -q"}]])
    assert drive(m, first, ["allow_session"]) == "completed"
    rt.script[:] = [[{"shell": "pytest -q"}]]
    second = m.start(spec=rt.make(), project_id=rt.pid, provider="mock", mode="ask", driver="human")
    assert drive(m, second, ["deny"]) == "completed"
    assert approvals(rt.engine, second) == [("command", "deny", "local-operator")]
    m.end(first, "discard"), m.end(second, "discard")


@pytest.mark.slow
def test_effort_is_validated_recorded_and_needs_provider_support(rt, monkeypatch):
    m = rt.manager()
    sid = m.start(spec=rt.make(), project_id=rt.pid, provider="mock", mode="ask", driver="human", effort="high")
    assert m.row(sid).effort == "high" and m.live[sid].ctx.effort == "high"
    m.end(sid, "discard")
    with pytest.raises(SessionError) as bad:
        m.start(spec=rt.make(), project_id=rt.pid, provider="mock", mode="ask", driver="human", effort="max")
    assert bad.value.code == "effort"
    monkeypatch.setattr(MockAdapter, "efforts", ())
    with pytest.raises(SessionError) as unsupported:
        m.start(spec=rt.make(), project_id=rt.pid, provider="mock", mode="ask", driver="human", effort="low")
    assert unsupported.value.code == "effort"
    sid = m.start(spec=rt.make(), project_id=rt.pid, provider="mock", mode="ask", driver="human")
    assert m.row(sid).effort is None
    m.end(sid, "discard")
