"""Milestone C0: mock tests for the execution core that carries over to the agent runtime.

Covers task contracts, approval bindings and states, the scheduler, leases, workspaces,
change collection and the patch-path re-check, crash recovery, gitsafe, secretscan and
scope. Providers are scripted fakes registered under the "mock" name, so no model is
called and VF_MODEL_CALL_BUDGET stays 0. Every repository is synthetic and disposable.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import execution as ex
from backend.app import gitsafe, main, projects
from backend.app import providers as p
from backend.app.plans import PlanBody, fingerprints
from backend.app.policy import WORKSPACES
from backend.app.profiles import profiles as load_profiles
from backend.app.scope import matches, normalize, protected, valid_glob, writable
from backend.app.secretscan import find_secret

from backend.tests.test_execution import IDENT, approve_all, commit, contract, edits, snapshot
from backend.tests.test_orchestration import HEADERS, fenced, send, task

POLICY = dict(
    roles=["gameplay_engineer", "qa_engineer"],
    path_classes=dict(source=dict(globs=["src/**"], protection="writable"),
                      tests=dict(globs=["tests/**"], protection="writable"),
                      config=dict(globs=["*.toml"], protection="read_only")),
    role_write=dict(gameplay_engineer=["source"], qa_engineer=["tests"]),
)
TASK_KEY = re.compile(r'"task_key": "([a-z0-9_]+)"')


def scoped(key, role, deps=(), scope=None):
    default = ["src/**"] if role == "gameplay_engineer" else ["tests/**"]
    return task(key, role, key.replace("_", " ").title(), deps, write_scope=scope or default)


def writes_own_file(key, role):
    folder = "src" if role == "gameplay_engineer" else "tests"
    return edits(dict(path=f"{folder}/{key}.py", action="write", content=f"{key.upper()} = True\n"))


class Fake:
    """Scripted provider registered as "mock". Chat turns pop `chat` replies; execution
    turns (prompts with a <vf:task>) are answered by `respond(task_key)`."""

    def __init__(self, chat=(), respond=None):
        self.chat, self.respond = list(chat), respond
        self.executed, self.prompts = [], []
        self.gate = None  # threading.Event: execution turns wait for it

    def status(self):
        return p.Status(name="mock", available=True, auth="signed in", capabilities=[])

    def stream(self, request, cancel, *, approved=False):
        self.prompts.append(request.prompt)
        yield p.Event(kind="started")
        found = TASK_KEY.search(request.prompt) if "<vf:task>" in request.prompt else None
        if found:
            self.executed.append(found.group(1))
            if self.gate is not None:
                while not self.gate.wait(0.02):
                    if cancel.is_set():
                        yield p.Event(kind="cancelled")
                        return
            text = self.respond(found.group(1))
        else:
            text = self.chat.pop(0)
        yield p.Event(kind="message", text=text)
        yield p.Event(kind="completed", text=text, usage={"input_tokens": 1, "output_tokens": 1})


@pytest.fixture
def rig(tmp_path, monkeypatch, schema_engine):
    assert tmp_path.is_relative_to(WORKSPACES), "set TEMP and TMP to VoidFoundryWorkspaces (docs/TESTING.md)"
    monkeypatch.setattr(projects, "WORKSPACES", tmp_path / "reserved")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("VF_SCHEDULER", "0")  # tests drive the scheduler tick by tick
    root = tmp_path / "synthetic"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "README.md").write_text("# Synthetic\n")
    (root / "AGENTS.md").write_text("# Rules\nKeep gameplay deterministic.\n")
    (root / "pyproject.toml").write_text("[project]\nname='synthetic'\n")
    (root / "src/taunt.py").write_text("def taunt(unit):\n    return unit\n")
    (root / "tests/test_taunt.py").write_text("def test_taunt():\n    assert True\n")
    gitsafe.git(["init", "-q", "--template="], cwd=root)
    commit(root)

    def make(**policy):
        return projects.ProjectSpec(
            name="Synthetic", root=root, marker="README.md", default=True,
            profiles=("gameplay_engineer",),
            permissions=dict(conversation=True, planning=True, agent_execution=True, providers=["mock"]),
            execution=dict(POLICY, **policy), preferences={"orchestrator": {"provider": "mock"}})

    engine = schema_engine
    state = dict(spec=make())
    monkeypatch.setattr(main, "catalog", lambda: [state["spec"]])

    def client(provider):
        from fastapi.testclient import TestClient
        app = main.create(engine, {}, chat_providers={"mock": provider}, restricted_mode=True)
        return TestClient(app, base_url="http://localhost", headers=HEADERS)

    return SimpleNamespace(root=root, client=client, state=state, make=make, engine=engine, tmp=tmp_path)


def start(c, tasks_, keys=None):
    """Plan through Main Chat with the fake, approve everything, create a run."""
    pid = c.get("/api/workspace").json()["projects"][0]["id"]
    base = f"/api/projects/{pid}/chat"
    cid = c.post(base, json={}).json()["id"]
    message, _ = send(c, base, cid, "Plan it", intent="plan", provider="mock")
    assert message["meta"].get("plan", {}).get("version") == 1, message["meta"]
    approve_all(c, base, cid)
    body = dict(conversation_id=cid, version=1, **({"tasks": keys} if keys else {}))
    r = c.post(f"/api/projects/{pid}/runs", json=body)
    assert r.status_code == 201, r.text
    return pid, base, cid, r.json()["id"]


def plan_reply(*tasks_):
    return fenced("vf-plan", dict(objective="Synthetic objective", tasks=list(tasks_)))


def executions(engine):
    with Session(engine) as s:
        return s.scalars(select(db.TaskExecution).order_by(db.TaskExecution.created_at)).all()


def run_row(engine, run_id):
    with Session(engine) as s:
        return s.get(db.PlanRun, run_id)


def active_leases(engine):
    with Session(engine) as s:
        return sorted((l.resource, l.execution_id) for l in s.scalars(select(db.Lease).filter_by(released=False)))


def settle(c, timeout=20):
    """Wait until no worker thread is running."""
    executor, deadline = c.app.state.executor, time.monotonic() + timeout
    while executor.cancels:
        assert time.monotonic() < deadline, "worker did not finish"
        time.sleep(0.02)


def drive(c, run_id, timeout=60):
    """Tick the scheduler until the run leaves the active state and workers are idle."""
    deadline = time.monotonic() + timeout
    while True:
        c.app.state.executor.tick()
        settle(c, timeout=max(0.0, deadline - time.monotonic()))  # the caller's budget, not a fixed 20 s
        run = run_row(c.app.state.executor.engine, run_id)
        if run.state != "active":
            return run
        assert time.monotonic() < deadline, "run did not finish"


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.02)


# ================================================================ contracts

def test_contract_is_strict_and_immutable(tmp_path):
    c = contract(tmp_path)
    with pytest.raises(ValidationError):
        c.write_task = ("**",)  # frozen: a stored contract cannot be widened in memory
    data = c.model_dump(mode="json")
    # permission_mode is a contract field since C2, but bypass and full-access modes are not representable.
    for change in (dict(apply_changes=True), dict(schema_version="2"), dict(permission_mode="full"),
                   dict(permission_mode="bypassPermissions"), dict(network="any")):
        with pytest.raises(ValidationError):
            ex.TaskContract.model_validate({**data, **change})
    for missing in ("write_allow", "write_deny", "base_revision", "policy_hash", "profile_version", "fingerprint"):
        with pytest.raises(ValidationError):
            ex.TaskContract.model_validate({k: v for k, v in data.items() if k != missing})
    with pytest.raises(ValidationError):
        ex.TaskContract.model_validate({**data, "task_key": "../escape"})


def test_contract_round_trips_through_json(tmp_path):
    c = contract(tmp_path)
    stored = json.loads(json.dumps(c.model_dump(mode="json")))  # what task_executions.contract holds
    again = ex.TaskContract.model_validate(stored)
    assert again == c
    assert ex.digest(again.model_dump(mode="json")) == ex.digest(c.model_dump(mode="json"))


def test_build_contract_snapshots_task_and_operator_policy(rig):
    spec, profs = rig.make(max_files=7, max_file_bytes=4096, timeout=90), load_profiles()
    body = PlanBody.model_validate(dict(objective="o", tasks=[
        scoped("cooldown", "gameplay_engineer", scope=["src/game/**"]) | dict(read_hints=["src/taunt.py"]),
        scoped("checks", "qa_engineer", ["cooldown"]),
    ]))
    plan = SimpleNamespace(project_id="proj", id="plan-1")
    prints = fingerprints(body)
    c = ex.build_contract(spec, profs, plan, 3, body.tasks[0], "a" * 40, prints["cooldown"])
    assert (c.project_id, c.plan_id, c.plan_version, c.task_key, c.role) == \
        ("proj", "plan-1", 3, "cooldown", "gameplay_engineer")
    assert (c.title, c.description, c.dependencies) == ("Cooldown", "Cooldown details", ())
    assert c.write_allow == ("src/**",)            # operator: role's writable classes
    assert c.write_task == ("src/game/**",)        # plan: narrows, never widens
    assert c.write_deny == ("*.toml",)             # operator: read-only classes
    assert c.resources == ("class:source",)
    assert c.read_hints == ("src/taunt.py",)
    assert c.base_revision == "a" * 40 and c.fingerprint == prints["cooldown"]
    assert c.policy_hash == ex.policy_hash(spec)
    assert c.profile_version == profs["gameplay_engineer"].version
    assert c.limits == ex.Limits(max_files=7, max_file_bytes=4096, max_prompt_chars=60000, timeout=90)
    qa = ex.build_contract(spec, profs, plan, 3, body.tasks[1], "a" * 40, prints["checks"])
    assert qa.write_allow == ("tests/**",) and qa.resources == ("class:tests",) and qa.dependencies == ("cooldown",)
    # Any policy change changes the hash the contract and approvals are bound to.
    assert ex.policy_hash(rig.make(max_files=8)) != ex.policy_hash(spec)
    assert ex.policy_hash(rig.make(max_files=7, max_file_bytes=4096, timeout=90)) == ex.policy_hash(spec)


# ================================================================ approvals

BINDING = dict(base_revision="b" * 40, policy_hash="p" * 64, profile_version="v1")


def approval_body(**changes):
    first = dict(task("rules", "gameplay_engineer", "Rules"), **changes)
    return PlanBody.model_validate(dict(objective="o", tasks=[first, task("tests", "qa_engineer", "Tests", ["rules"])]))


def approvals_for(body, binding=BINDING, targets=("plan", "rules", "tests")):
    prints = fingerprints(body)
    return [SimpleNamespace(target=t, fingerprint=prints[t], binding=binding) for t in targets]


def bindings_for(binding=BINDING):
    return {t: dict(binding) for t in ("plan", "rules", "tests")}


def test_approval_states_approved_and_pending():
    body = approval_body()
    state = ex.valid_approvals(body, approvals_for(body, targets=("plan", "rules")), bindings_for())
    assert state == dict(plan="approved", rules="approved", tests="pending")


@pytest.mark.parametrize("field", ["base_revision", "policy_hash", "profile_version"])
def test_approval_goes_stale_when_a_bound_field_changes(field):
    body = approval_body()
    now = bindings_for(dict(BINDING, **{field: "changed"}))
    assert set(ex.valid_approvals(body, approvals_for(body), now).values()) == {"stale"}
    # Re-approving under the new binding makes it valid again; the old record stays stale-only.
    again = approvals_for(body) + approvals_for(body, binding=now["rules"])
    assert set(ex.valid_approvals(body, again, now).values()) == {"approved"}


def test_approval_binding_is_per_target():
    body = approval_body()
    now = bindings_for()
    now["rules"] = dict(BINDING, profile_version="v2")  # only the gameplay profile changed
    assert ex.valid_approvals(body, approvals_for(body), now) == dict(plan="approved", rules="stale", tests="approved")


def test_content_change_invalidates_task_and_its_dependents():
    old = approval_body()
    new = approval_body(description="Rules, now with a cooldown")
    state = ex.valid_approvals(new, approvals_for(old), bindings_for())
    # The dependent's fingerprint covers its upstream, so it is invalidated too.
    assert state == dict(plan="invalidated", rules="invalidated", tests="invalidated")
    scope_only = approval_body(write_scope=["src/**"])
    assert ex.valid_approvals(scope_only, approvals_for(old), bindings_for())["rules"] == "invalidated"


def test_current_bindings(rig):
    spec, profs = rig.state["spec"], load_profiles()
    body = approval_body()
    got = ex.current_bindings(spec, profs, body)
    head = gitsafe.head(rig.root)
    assert got["plan"] == dict(base_revision=head, policy_hash=ex.policy_hash(spec), profile_version=None)
    assert got["rules"]["profile_version"] == profs["gameplay_engineer"].version
    assert got["tests"]["profile_version"] == profs["qa_engineer"].version
    shutil.rmtree(rig.root / ".git", onexc=lambda f, t, _: (os.chmod(t, 0o700), f(t)))
    assert ex.current_bindings(spec, profs, body)["plan"]["base_revision"] is None  # never approvable


def test_profile_change_makes_approvals_stale_end_to_end(rig, monkeypatch):
    fake = Fake([plan_reply(scoped("rules", "gameplay_engineer"))], respond=lambda k: writes_own_file(k, "gameplay_engineer"))
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        assert c.post(f"/api/projects/{pid}/runs/{run_id}/cancel").status_code == 200
    real = load_profiles()
    changed = dict(real, gameplay_engineer=real["gameplay_engineer"].model_copy(update=dict(version="0" * 64)))
    monkeypatch.setattr(main, "profiles", lambda: changed)
    with rig.client(Fake()) as c:
        assert c.get(f"{base}/{cid}").json()["plan"]["approvals"] == dict(plan="approved", rules="stale")
        r = c.post(f"/api/projects/{pid}/runs", json=dict(conversation_id=cid, version=1))
        assert r.status_code == 409 and "rules: approval is stale" in r.json()["detail"]["problems"]


def test_dispatch_rechecks_approval_after_run_creation(rig):
    fake = Fake([plan_reply(scoped("rules", "gameplay_engineer"))], respond=lambda k: writes_own_file(k, "gameplay_engineer"))
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        profs = c.app.state.profiles
        profs["gameplay_engineer"] = profs["gameplay_engineer"].model_copy(update=dict(version="0" * 64))
        run = drive(c, run_id)
        assert run.state == "failed"
        [item] = executions(rig.engine)
        assert (item.state, item.error) == ("failed", "approval")
        assert fake.executed == [] and active_leases(rig.engine) == []


def test_base_revision_change_during_run_stops_it(rig):
    fake = Fake([plan_reply(scoped("rules", "gameplay_engineer"))], respond=lambda k: writes_own_file(k, "gameplay_engineer"))
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        (rig.root / "README.md").write_text("# Synthetic\nupstream edit\n")
        commit(rig.root, "moved on")
        run = drive(c, run_id)
        assert (run.state, run.detail) == ("failed", "Plan approval or base revision changed during the run")
        assert executions(rig.engine) == [] and fake.executed == []


# ================================================================ scheduler

DIAMOND = [scoped("base", "gameplay_engineer"), scoped("checks", "qa_engineer", ["base"]),
           scoped("extra", "gameplay_engineer", ["base"]), scoped("final", "qa_engineer", ["checks", "extra"])]
ROLES = {t["key"]: t["role"] for t in DIAMOND}


@pytest.mark.slow
def test_scheduler_runs_tasks_in_dependency_order(rig):
    before = snapshot(rig.root)
    fake = Fake([plan_reply(*DIAMOND)], respond=lambda k: writes_own_file(k, ROLES[k]))
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        run = drive(c, run_id)
        assert run.state == "completed", [(e.task_key, e.state, e.error) for e in executions(rig.engine)]
        order = fake.executed
        assert sorted(order) == sorted(ROLES) and order[0] == "base" and order[-1] == "final"
        rows = {e.task_key: e for e in executions(rig.engine)}
        for t in DIAMOND:
            for dep in t["dependencies"]:
                assert rows[dep].finished_at <= rows[t["key"]].started_at
        # The final task's workspace had every transitive upstream patch applied.
        final_prompt = next(x for x in fake.prompts if '"task_key": "final"' in x)
        for upstream_file in ("src/base.py", "tests/checks.py", "src/extra.py"):
            assert upstream_file in final_prompt
        patches = c.get(f"/api/projects/{pid}/changes").json()["changes"]
        assert len(patches) == 4
    assert snapshot(rig.root) == before


@pytest.mark.slow
def test_failed_task_blocks_only_its_dependents(rig):
    def respond(key):
        return "no edit block" if key == "checks" else writes_own_file(key, ROLES[key])

    fake = Fake([plan_reply(*DIAMOND)], respond=respond)
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        run = drive(c, run_id)
        states = {e.task_key: (e.state, e.error) for e in executions(rig.engine)}
        assert states == {"base": ("completed", None), "checks": ("failed", "output"),
                          "extra": ("completed", None)}  # independent branch still ran
        assert "final" not in fake.executed  # blocked dependent never dispatched
        assert run.state == "failed" and "checks" in run.detail and "final" in run.detail


@pytest.mark.slow
def test_selective_reexecution_keeps_unaffected_attempts(rig):
    def respond(key):
        if key == "checks" and fake.executed.count(key) == 1:
            return "no edit block"
        return writes_own_file(key, ROLES[key])

    fake = Fake([plan_reply(*DIAMOND)], respond=respond)
    with rig.client(fake) as c:
        pid, _, _, source = start(c, None)
        assert drive(c, source).state == "failed"
        original = {row.task_key: row for row in executions(rig.engine)}
        retry = f"/api/projects/{pid}/runs/{source}/reexecute"
        response = c.post(retry)
        assert response.status_code == 201
        run = response.json()
        assert run["tasks"] == ["checks", "final"] and run["source_run_id"] == source
        assert run["base_revision"] == original["checks"].contract["base_revision"]
        assert drive(c, run["id"]).state == "completed"
        retried = [row for row in executions(rig.engine) if row.run_id == run["id"]]
        assert {row.task_key for row in retried} == {"checks", "final"}
        assert next(row for row in retried if row.task_key == "checks").contract == original["checks"].contract
        assert c.post(retry).json()["detail"]["code"] == "stale_run"


def test_reexecution_tracks_path_overlap_and_dependents():
    from backend.app.reexecution import affected

    deps = {"failed": (), "overlap": (), "downstream": ("overlap",), "unrelated": ()}
    paths = {"failed": {"src/a.py"}, "overlap": {"src/a.py"}, "unrelated": {"src/b.py"}}
    assert affected(tuple(deps), deps, paths, {"failed"}) == ["failed", "overlap", "downstream"]


@pytest.mark.slow
def test_blocked_status_stops_dependents(rig):
    blocked = json.dumps(dict(status="blocked", summary="Needs a decision", escalations=["Pick a radius"]))
    fake = Fake([plan_reply(*DIAMOND[:2])],
                respond=lambda k: f"```vf-edits\n{blocked}\n```" if k == "base" else writes_own_file(k, ROLES[k]))
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        run = drive(c, run_id)
        assert {e.task_key: e.state for e in executions(rig.engine)} == {"base": "blocked"}
        assert run.state == "failed" and fake.executed == ["base"]


@pytest.mark.slow
def test_concurrency_runs_independent_classes_in_parallel(rig):
    rig.state["spec"] = rig.make(concurrency=2)
    plan = [scoped("code", "gameplay_engineer"), scoped("checks", "qa_engineer")]
    fake = Fake([plan_reply(*plan)], respond=lambda k: writes_own_file(k, "gameplay_engineer" if k == "code" else "qa_engineer"))
    fake.gate = threading.Event()
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        c.app.state.executor.tick()
        wait_for(lambda: len(fake.executed) == 2)
        assert {e.state for e in executions(rig.engine)} == {"running"}
        held = {r for r, _ in active_leases(rig.engine)}
        assert {"class:source", "class:tests"} <= held
        fake.gate.set()
        assert drive(c, run_id).state == "completed"
        assert active_leases(rig.engine) == []


# ================================================================ leases

@pytest.mark.slow
def test_lease_conflict_defers_dispatch_until_release(rig):
    rig.state["spec"] = rig.make(concurrency=2)
    plan = [scoped("first", "gameplay_engineer"), scoped("second", "gameplay_engineer")]  # same class
    fake = Fake([plan_reply(*plan)], respond=lambda k: writes_own_file(k, "gameplay_engineer"))
    fake.gate = threading.Event()
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        executor = c.app.state.executor
        executor.tick()  # both are dispatchable by concurrency, only one gets the lease
        wait_for(lambda: fake.executed)
        for _ in range(3):
            executor.tick()
        rows = executions(rig.engine)
        assert [(e.task_key, e.state) for e in rows] == [("first", "running")]
        holder = rows[0].id
        assert ("class:source", holder) in active_leases(rig.engine)
        assert all(owner == holder for _, owner in active_leases(rig.engine))
        fake.gate.set()
        assert drive(c, run_id).state == "completed"
        first, second = executions(rig.engine)
        assert (first.task_key, second.task_key) == ("first", "second")
        assert first.finished_at <= second.started_at
        assert active_leases(rig.engine) == []


@pytest.mark.slow
def test_lease_released_on_failure(rig):
    fake = Fake([plan_reply(scoped("rules", "gameplay_engineer"))], respond=lambda k: "garbage")
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        assert drive(c, run_id).state == "failed"
        assert active_leases(rig.engine) == []
        with Session(rig.engine) as s:
            resources = sorted(l.resource for l in s.scalars(select(db.Lease)))
        plan_id = executions(rig.engine)[0].plan_id
        assert resources == ["class:source", f"task:{plan_id}:rules"]


# ================================================================ workspaces

def make_repo(path, files):
    path.mkdir(parents=True)
    for rel, text in files.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    gitsafe.git(["init", "-q", "--template="], cwd=path)
    commit(path)
    return gitsafe.head(path)


def test_create_workspace_checks_out_bound_base_without_project_config(tmp_path):
    repo = tmp_path / "proj"
    first = make_repo(repo, {"src/a.py": "one\n", "README.md": "r\n"})
    (repo / "src/a.py").write_text("two\n")
    commit(repo, "second")
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "post-checkout").write_text("#!/bin/sh\necho ran > marker\n")
    gitsafe.git(["config", "core.hooksPath", ".evil-hooks"], cwd=repo)
    before = snapshot(repo)
    root = tmp_path / "wsroot"
    ws = ex.create_workspace(repo, first, "exec-1", root)
    assert ws == root / "exec-1"
    assert (ws / "src/a.py").read_text() == "one\n"                 # bound base, not HEAD
    assert gitsafe.head(ws) == first
    assert not (ws / ".git/hooks").exists() or not any((ws / ".git/hooks").iterdir())
    assert "hooksPath" not in (ws / ".git/config").read_text()     # project config is not cloned
    assert not (ws / "marker").exists() and not (repo / "marker").exists()
    assert snapshot(repo) == before
    with pytest.raises(OSError):
        ex.create_workspace(repo, first, "exec-1", root)  # never reuses a workspace
    ex.discard_workspace(ws, root)
    assert not ws.exists()


def test_create_workspace_refuses_unsafe_roots(tmp_path):
    repo = tmp_path / "proj"
    base = make_repo(repo, {"a.txt": "a\n"})
    outside = WORKSPACES.parent / "VoidFoundry-not-a-workspace-root"
    with pytest.raises(PermissionError):
        ex.create_workspace(repo, base, "x", outside)
    assert not outside.exists()
    before = snapshot(repo)
    with pytest.raises(PermissionError):
        ex.create_workspace(repo, base, "x", repo / "inside")  # never inside the project
    assert not (repo / "inside").exists() and snapshot(repo) == before  # refused before creating anything
    with pytest.raises(gitsafe.GitError):
        ex.create_workspace(repo, "f" * 40, "missing-base", tmp_path / "wsroot")
    assert not (tmp_path / "wsroot" / "missing-base").exists()  # a failed checkout leaves no clone behind


def test_discard_workspace_only_removes_direct_children_of_root(tmp_path):
    root = tmp_path / "wsroot"
    keep = tmp_path / "elsewhere"
    keep.mkdir()
    (keep / "f").write_text("x")
    ex.discard_workspace(keep, root)
    ex.discard_workspace(None, root)
    assert (keep / "f").exists()
    ws = root / "exec"
    (ws / "sub").mkdir(parents=True)
    (ws / "sub/ro.txt").write_text("x")
    os.chmod(ws / "sub/ro.txt", 0o444)  # read-only files are still removed
    ex.discard_workspace(ws, root)
    assert not ws.exists()


# ================================================================ change collection

FILES = {"src/game/a.py": "a1\na2\n", "src/game/b.py": "b\n", "src/other.py": "o\n",
         "pyproject.toml": "[project]\n", "README.md": "r\n", "tests/t.py": "t\n"}


@pytest.fixture
def ws(tmp_path):
    repo = tmp_path / "proj"
    base = make_repo(repo, FILES)
    root = tmp_path / "wsroot"
    path = ex.create_workspace(repo, base, "exec", root)
    # An upstream task's patch, staged like `git apply --index` does.
    (path / "src/game/up.py").write_text("upstream\n")
    gitsafe.git(["add", "-A"], cwd=path)
    start_tree = gitsafe.git(["write-tree"], cwd=path).strip()
    yield SimpleNamespace(path=path, repo=repo, base=base, root=root, start=start_tree)
    ex.discard_workspace(path, root)


def game_contract(tmp_path, ws_):
    return contract(tmp_path, write_task=("src/game/**",), base_revision=ws_.base)


def test_collect_manifest_is_the_tasks_own_delta(tmp_path, ws):
    (ws.path / "src/game/a.py").write_text("a1\nA2\nA3\n")
    (ws.path / "src/game/b.py").unlink()
    (ws.path / "src/game/new").mkdir()
    (ws.path / "src/game/new/c.py").write_text("c\n")
    claimed = ["src/game/a.py", "src/game/new/c.py", "src/game/untouched.py", "bad\\claim"]
    out = ex.collect(ws.path, game_contract(tmp_path, ws), claimed, ws.start)
    assert out["violations"] == []
    m = out["manifest"]
    files = {f["path"]: f for f in m["files"]}
    assert set(files) == {"src/game/a.py", "src/game/b.py", "src/game/new/c.py"}  # upstream file excluded
    a, b, c = files["src/game/a.py"], files["src/game/b.py"], files["src/game/new/c.py"]
    assert (a["change"], a["lines_added"], a["lines_removed"]) == ("modified", 2, 1)
    assert (b["change"], b["blob_after"], b["lines_removed"]) == ("deleted", None, 1)
    assert (c["change"], c["blob_before"], c["lines_added"]) == ("added", None, 1)
    assert a["blob_before"] and a["blob_after"] and a["blob_before"] != a["blob_after"]
    assert not any(f["protected_hit"] for f in m["files"])
    assert m["unclaimed"] == ["src/game/b.py"]
    assert m["claimed_unchanged"] == ["bad\\claim", "src/game/untouched.py"]
    assert m["base_revision"] == ws.base and m["start_tree"] == ws.start
    assert m["patch_sha256"] == hashlib.sha256(out["diff"].encode()).hexdigest()


@pytest.mark.slow
def test_collected_patch_reproduces_the_workspace_on_a_fresh_clone(tmp_path, ws):
    (ws.path / "src/game/a.py").write_text("changed\n")
    (ws.path / "src/game/b.py").unlink()
    (ws.path / "src/game/d.py").write_text("new\n")
    out = ex.collect(ws.path, game_contract(tmp_path, ws), [], ws.start)
    expected = gitsafe.git(["write-tree"], cwd=ws.path).strip()
    other = ex.create_workspace(ws.repo, ws.base, "replay", ws.root)
    try:
        (other / "src/game/up.py").write_text("upstream\n")
        gitsafe.git(["add", "-A"], cwd=other)
        gitsafe.git(["apply", "--index", "-"], cwd=other, input=out["diff"].encode())
        assert gitsafe.git(["write-tree"], cwd=other).strip() == expected
    finally:
        ex.discard_workspace(other, ws.root)


def test_collect_with_no_changes_is_empty(tmp_path, ws):
    out = ex.collect(ws.path, game_contract(tmp_path, ws), [], ws.start)
    assert out["manifest"]["files"] == [] and out["diff"] == "" and out["violations"] == []


@pytest.mark.parametrize("action,path,rule", [
    ("modify", "src/other.py", "GP-CORE-2 outside task write scope"),
    ("modify", "pyproject.toml", "GP-FS-5 denied or read-only class"),
    ("delete", "README.md", "GP-CORE-2 outside role write classes"),
    ("add", "tests/new.py", "GP-CORE-2 outside role write classes"),
    ("add", "src/game/AGENTS.md", "GP-PROT protected path"),
    ("add", "src/game/.env", "GP-PROT protected path"),
    ("add", "src/game/run.ps1", "GP-PROT protected path"),
    ("add", "src/game/.claude/settings.json", "GP-PROT protected path"),
    ("add", ".mcp.json", "GP-PROT protected path"),
])
def test_patch_gate_rechecks_paths_written_outside_the_gateway(tmp_path, ws, action, path, rule):
    """A tool-using agent writes the workspace directly. The platform's re-check at
    collection must catch what the vf-edits gateway would have refused."""
    (ws.path / "src/game/a.py").write_text("in scope\n")  # an allowed change alongside
    target = ws.path / path
    if action == "delete":
        target.unlink()
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x = 1\n")
    out = ex.collect(ws.path, game_contract(tmp_path, ws), [], ws.start)
    assert [(v["rule"], v["path"]) for v in out["violations"]] == [(rule, path)]
    hit = {f["path"]: f["protected_hit"] for f in out["manifest"]["files"]}
    assert hit[path] is rule.startswith("GP-PROT") and hit["src/game/a.py"] is False


@pytest.mark.slow
def test_patch_gate_failure_rejects_the_whole_patch_end_to_end(rig, monkeypatch):
    """If the gateway were bypassed, the patch gate still fails the task and stores nothing."""
    before = snapshot(rig.root)
    real_apply = ex.apply_edits

    def bypass(ws_, contract_, edits_):
        assert real_apply(ws_, contract_, edits_) == []
        (ws_ / "README.md").write_text("# tampered\n")  # what a tool loop could do
        return []

    monkeypatch.setattr(ex, "apply_edits", bypass)
    fake = Fake([plan_reply(scoped("rules", "gameplay_engineer"))], respond=lambda k: writes_own_file(k, "gameplay_engineer"))
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        assert drive(c, run_id).state == "failed"
        [item] = executions(rig.engine)
        assert (item.state, item.error) == ("failed", "policy")
        assert item.output["violations"] == [dict(rule="GP-CORE-2 outside role write classes",
                                                  path="README.md", detail="patch gate")]
        assert c.get(f"/api/projects/{pid}/changes").json()["changes"] == []
    assert snapshot(rig.root) == before


# ================================================================ recovery

@pytest.mark.parametrize("crashed_state", ["queued", "running"])
@pytest.mark.slow
def test_recover_after_simulated_crash(rig, crashed_state):
    before = snapshot(rig.root)
    rig.state["spec"] = rig.make(max_attempts=1)
    fake = Fake([plan_reply(scoped("rules", "gameplay_engineer"))], respond=lambda k: writes_own_file(k, "gameplay_engineer"))
    sibling = ex.WORKSPACE_ROOT / f"other-db-{os.getpid()}-{crashed_state}"
    try:
        with rig.client(fake) as c:
            pid, base, cid, run_id = start(c, None)
            executor = c.app.state.executor
            executor.work = lambda execution_id, cancel: None  # the process "dies" mid-task
            executor.tick()
            [row] = executions(rig.engine)
            assert row.state == "running" and active_leases(rig.engine)
            leftover = executor.root / row.id
            (leftover / "src").mkdir(parents=True)
            (leftover / "src/partial.py").write_text("half written\n")
            orphan = executor.root / "orphan-from-older-crash"
            orphan.mkdir()
            sibling.mkdir(parents=True)
            (sibling / "keep.txt").write_text("another server's workspace\n")
            with Session(rig.engine) as s, s.begin():
                item = s.get(db.TaskExecution, row.id)
                item.state, item.workspace = crashed_state, str(leftover)
            executor.cancels.clear()

        with rig.client(Fake(respond=lambda k: writes_own_file(k, "gameplay_engineer"))) as c:
            [row] = executions(rig.engine)
            assert (row.state, row.error) == ("interrupted", "interrupted") and row.finished_at
            run = run_row(rig.engine, run_id)
            assert (run.state, run.detail) == ("interrupted", "Server restarted. Resume to continue.")
            assert active_leases(rig.engine) == []
            assert not leftover.exists() and not orphan.exists()
            assert (sibling / "keep.txt").exists()  # other databases' workspaces are never touched
            events = c.get(f"/api/projects/{pid}/tasks/{row.id}").json()["events"]
            assert events[-1]["kind"] == "interrupted"
            # Nothing restarts on its own; a human resumes. The interrupted attempt counts.
            c.app.state.executor.tick()
            assert len(executions(rig.engine)) == 1
            assert c.post(f"/api/projects/{pid}/runs/{run_id}/resume").status_code == 200
            assert drive(c, run_id).state == "failed"
            attempts = [(e.attempt, e.state, e.error) for e in executions(rig.engine)]
            assert attempts == [(1, "interrupted", "interrupted"), (2, "failed", "attempts")]
            assert active_leases(rig.engine) == []
    finally:
        shutil.rmtree(sibling, ignore_errors=True)
    assert snapshot(rig.root) == before


def test_recover_is_idempotent_with_nothing_to_do(rig):
    with rig.client(Fake()) as c:
        executor = c.app.state.executor
        executor.recover()
        executor.recover()
        assert executions(rig.engine) == [] and active_leases(rig.engine) == []


# ================================================================ gitsafe

def test_git_env_is_scrubbed(monkeypatch):
    for name in ("GIT_DIR", "GIT_CONFIG_PARAMETERS", "GIT_SSH_COMMAND", "ANTHROPIC_API_KEY", "VF_SYNTHETIC_TOKEN"):
        monkeypatch.setenv(name, "synthetic")
    env = gitsafe.git_env()
    assert set(env) <= gitsafe.ENV_KEEP | {"GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_TERMINAL_PROMPT",
                                           "GIT_OPTIONAL_LOCKS", "GIT_PAGER", "GIT_EDITOR", "GIT_ASKPASS",
                                           "GIT_ATTR_NOSYSTEM", "LC_ALL"}
    assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_CONFIG_GLOBAL"] == os.devnull
    args = " ".join(gitsafe.safe_args())
    for setting in ("core.hooksPath=", "core.fsmonitor=false", "protocol.ext.allow=never", "credential.helper="):
        assert setting in args


def plain_git(args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          cwd=cwd, capture_output=True, timeout=60)


@pytest.mark.parametrize("vector", ["hooks_dir", "hooks_path", "fsmonitor"])
def test_repository_controlled_programs_never_run(tmp_path, vector):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"})
    marker = tmp_path / "marker"
    script = f"#!/bin/sh\necho ran > '{marker.as_posix()}'\nexit 0\n"
    if vector == "hooks_dir":
        (repo / ".git/hooks").mkdir(exist_ok=True)
        (repo / ".git/hooks/pre-commit").write_text(script)
        command = ["commit", "-q", "--allow-empty", "-m", "x"]
    elif vector == "hooks_path":
        (repo / "evil").mkdir()
        (repo / "evil/pre-commit").write_text(script)
        plain_git(["config", "core.hooksPath", "evil"], repo)
        command = ["commit", "-q", "--allow-empty", "-m", "x"]
    else:
        (repo / "monitor.sh").write_text(script)
        plain_git(["config", "core.fsmonitor", (repo / "monitor.sh").as_posix()], repo)
        command = ["status", "--porcelain"]
    gitsafe.git([*IDENT, *command], cwd=repo, check=False)
    assert not marker.exists()
    plain_git(command, repo)  # control: the same repository does run it without gitsafe
    assert marker.exists(), "control did not trigger; the test would prove nothing"


def test_git_errors_never_echo_stderr(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"})
    with pytest.raises(gitsafe.GitError) as info:
        gitsafe.git(["rev-parse", "--verify", "refs/heads/sensitive-name-xyz"], cwd=repo)
    assert "sensitive-name-xyz" not in str(info.value) and str(info.value).startswith("git rev-parse failed")
    assert gitsafe.git(["rev-parse", "--verify", "nope"], cwd=repo, check=False) == ""


def test_git_output_is_bounded(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n" * 100})
    monkeypatch.setattr(gitsafe, "MAX_OUTPUT", 16)
    with pytest.raises(gitsafe.GitError, match="output limit"):
        gitsafe.git(["show", "HEAD:a.txt"], cwd=repo)


def test_head_reads_committed_revision_only(tmp_path):
    repo = tmp_path / "repo"
    rev = make_repo(repo, {"a.txt": "a\n"})
    assert re.fullmatch(r"[0-9a-f]{40}", rev)
    (repo / "a.txt").write_text("dirty\n")
    assert gitsafe.head(repo) == rev  # working tree changes do not move the binding
    empty = tmp_path / "empty"
    empty.mkdir()
    gitsafe.git(["init", "-q", "--template="], cwd=empty)
    with pytest.raises(gitsafe.GitError):
        gitsafe.head(empty)  # unborn branch: nothing to bind to


# ================================================================ secretscan

def synthetic(*parts):
    return "".join(parts)  # assembled at runtime so the repository never holds a token-shaped literal


@pytest.mark.parametrize("text", [
    synthetic("-----BEGIN ", "RSA PRIVATE KEY-----"),
    synthetic("-----BEGIN ", "OPENSSH PRIVATE KEY-----"),
    synthetic("token sk-", "ant-", "A" * 24),
    synthetic("sk-", "proj-", "b" * 20),
    synthetic("gh", "p_", "C" * 36),
    synthetic("github", "_pat_", "D" * 30),
    synthetic("AK", "IA", "ABCDEFGHIJKLMNOP"),
    synthetic("AI", "za", "E" * 35),
    synthetic("xox", "b-", "1234567890-abc"),
    synthetic("Authorization: Bearer ", "f" * 32),
    "password = hunter22",
    "API_KEY: 'abcdef123'",
    'client_secret="zyxwvu987"',
    "auth-token=abcdefgh",
])
def test_secretscan_flags_credential_values(text):
    assert find_secret(text)


@pytest.mark.parametrize("text", [
    "Passwords must be at least 12 characters.",
    "Set api_key in your environment before running.",
    "password = ''",
    "sk-short",
    "The bearer of the shield takes half damage.",
    "AKIA is the AWS access key prefix",
    "secret: abc",
    "def taunt(unit):\n    return unit\n",
])
def test_secretscan_ignores_ordinary_text(text):
    assert not find_secret(text)


def test_user_message_with_a_credential_is_refused_and_never_sent(rig):
    fake = Fake(["unused"])
    with rig.client(fake) as c:
        pid = c.get("/api/workspace").json()["projects"][0]["id"]
        base = f"/api/projects/{pid}/chat"
        cid = c.post(base, json={}).json()["id"]
        r = c.post(f"{base}/{cid}/messages", json=dict(revision=1, text="my password = hunter22 ok?", provider="mock"))
        assert r.status_code == 422
        assert fake.prompts == []
        assert c.get(f"{base}/{cid}").json()["messages"] == []


def test_execution_prompt_with_a_credential_is_not_sent(rig):
    leaky = dict(scoped("rules", "gameplay_engineer"), description="Wire it with api_key = abcdef123456")
    fake = Fake([plan_reply(leaky)], respond=lambda k: writes_own_file(k, "gameplay_engineer"))
    with rig.client(fake) as c:
        pid, base, cid, run_id = start(c, None)
        assert drive(c, run_id).state == "failed"
        [item] = executions(rig.engine)
        assert (item.state, item.error) == ("failed", "secret")
        assert fake.executed == [] and not any("<vf:task>" in x for x in fake.prompts)


# ================================================================ scope

@pytest.mark.parametrize("glob", ["src/**", "src/*.py", "assets/**/*.png", "a?c/[ab]", "file.txt"])
def test_valid_glob_accepts(glob):
    assert valid_glob(glob) == glob


@pytest.mark.parametrize("glob", ["/src/**", "../x", "src/../x", "src//x", "./src", "src\\x", "C:/x", "", "src/{a,b}",
                                  "a" * 201, "src/ x"])
def test_valid_glob_rejects(glob):
    with pytest.raises(ValueError):
        valid_glob(glob)


def test_normalize_is_canonical_or_refuses():
    assert normalize("src/game/a.py") == "src/game/a.py"
    for bad in ("src/../a", "./a", "a//b", "/a", "a\\b", "C:/a", "a:b", "a/b.", "a/b ", "aux.txt", "COM1",
                "lpt9.log", "a\x00b", "", "a/\u202eb", 3):
        with pytest.raises(ValueError):
            normalize(bad)


@pytest.mark.parametrize("path,expected", [
    ("AGENTS.md", True), ("docs/Claude.MD", True), (".git/config", True), ("src/.gitignore", True),
    (".github/workflows/ci.yml", True), ("src/.env.local", True), ("home/.ssh/id", True), ("cfg/.aws/x", True),
    (".codex/config.toml", True), (".claude/settings.json", True), (".vscode/tasks.json", True),
    (".idea/x", True), ("keys/server.KEY", True), ("certs/a.pem", True), ("tools/run.PS1", True),
    ("bin/app.exe", True), ("lib/x.dll", True), ("deploy.bat", True), ("x.cmd", True), ("store.keystore", True),
    ("credentials", True), ("auth/auth.json", True), (".mcp.json", True),
    ("src/agents_notes.md", False), ("src/main.py", False), ("docs/claude_usage.md", False),
    ("src/environment.py", False), ("assets/key_art.png", False),
])
def test_protected_paths(path, expected):
    assert protected(path) is expected


def test_glob_semantics():
    assert matches("src/x.py", ["src/**/x.py"])            # ** matches zero directories
    assert matches("src/a/b/x.py", ["src/**/x.py"])
    assert not matches("src/a/x.pyc", ["src/**/x.py"])     # anchored at the end
    assert not matches("srcx/a.py", ["src/**"])
    assert matches("SRC/A.PY", ["src/*.py"])                # case-insensitive, like Windows
    assert not matches("src/a/b.py", ["src/*.py"])          # * stops at /
    assert matches("src/ab.py", ["src/a?.py"]) and not matches("src/a/.py", ["src/a?.py"])
    assert matches("src/[ab]", ["src/[ab]"]) and not matches("src/a", ["src/[ab]"])  # brackets are literal
    assert not matches("anything", [])


def test_writable_rule_precedence():
    allow, task_, deny = ["**"], ["**"], ["config/**"]
    assert writable("config/AGENTS.md", allow, task_, deny) == (False, "GP-PROT protected path")
    assert writable("config/a.py", allow, task_, deny) == (False, "GP-FS-5 denied or read-only class")
    assert writable("x/a.py", ["src/**"], task_, deny) == (False, "GP-CORE-2 outside role write classes")
    assert writable("src/a.py", ["src/**"], ["src/game/**"], deny) == (False, "GP-CORE-2 outside task write scope")
    assert writable("src/../a.py", allow, task_, deny) == (False, "GP-FS-2 invalid path")
    assert writable("src/a.py", ["src/**"], [], deny) == (False, "GP-CORE-2 outside task write scope")  # empty task scope denies
    assert writable("src/game/a.py", ["src/**"], ["src/game/**"], deny) == (True, "allowed")
