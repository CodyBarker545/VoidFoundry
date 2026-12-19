"""Registry and launch policy tests. Synthetic binaries are never executed."""
import json
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend import agent_smoke
from backend.app import local, main, projects
from backend.app.execution import policy_hash
from backend.app.gitsafe import head
from backend.app.orchestration import Budget
from backend.app.sessions import SessionError, SessionManager
from backend.app.worker import WorkspaceRef
from backend.app.worker_agents import RegistryError, WorkerAgent, WorkerAgents, load_registry
from backend.tests.dirworker import DirWorker
from backend.tests.test_acp import AcpReplay, reply
from backend.tests.test_adapters import SID
from backend.tests.test_local import lo  # noqa: F401 - fixture
from backend.tests.test_runtime import rt  # noqa: F401 - fixture


def description(command=(r"D:\Agents\fixture.exe", "--acp"), pin="a" * 64):
    return dict(id="fixture_acp", name="Fixture Agent", adapter="acp", sandbox=True,
                models=["fixture-model"], features=["plan_mode", "approvals"],
                mode_ids={"plan": "plan", "ask": "review"},
                local=dict(command=command, version="1.0", sha256=pin))


def enabled(data):
    draft = WorkerAgent.model_validate(data)
    return WorkerAgent.model_validate(data | {"enabled": True, "verification": dict(
        fingerprint=draft.fingerprint, help_reviewed=True, fixtures_passed=True, smoke_passed=True)})


def binding(agent, model="fixture-model", fingerprint=None):
    return dict(agent=agent.id, model=model, fingerprint=fingerprint or agent.fingerprint)


def install_fixture(tmp_path, monkeypatch):
    binary = tmp_path / "fixture.exe"
    binary.write_bytes(b"synthetic binary, never executed")
    monkeypatch.setattr(local, "WORKSPACES", tmp_path / "reserved")
    return binary, description((str(binary), "--acp"), sha256(binary.read_bytes()).hexdigest())


def replay_model(process):
    process.incoming[1]["result"]["configOptions"] = [{"id": "model", "category": "model",
                                                       "currentValue": "fixture-model"}]


def test_shipped_registry_preserves_builtin_adapters_and_enables_no_acp():
    registry = load_registry()
    assert {agent.id for agent in registry.agents if agent.enabled} == {"claude", "codex"}
    assert not registry.local_commands()


@pytest.mark.parametrize("fault", ["unverified", "duplicate", "shim", "relative", "reserved", "stale",
                                   "credential", "isolated_without_sandbox", "missing_approvals"])
def test_registry_rejects_invalid_authority(fault):
    data = description()
    if fault == "unverified":
        data["enabled"] = True
    elif fault == "duplicate":
        draft = WorkerAgent.model_validate(data)
        with pytest.raises(ValidationError):
            WorkerAgents(agents=(draft, draft.model_copy(update={"id": "same_command"})))
        return
    elif fault == "shim":
        data["local"]["command"] = (r"D:\Agents\fixture.cmd",)
    elif fault == "relative":
        data["local"]["command"] = ("fixture.exe",)
    elif fault == "reserved":
        data["id"] = "codex"
    elif fault == "stale":
        data = enabled(data).model_dump(mode="json")
        data["local"]["command"].append("--different")
    elif fault == "credential":
        data["local"]["command"] = (r"D:\Agents\fixture.exe", "secret=synthetic-value")
    elif fault == "missing_approvals":
        data["features"] = ["plan_mode"]
        with pytest.raises(ValidationError):
            enabled(data)
        return
    else:
        data.update(sandbox=False, isolated={"command": ["/opt/vf/agents/test"], "version": "1.0"})
    with pytest.raises(ValidationError):
        WorkerAgent.model_validate(data)


def test_registry_loader_rejects_duplicate_keys_without_echo(tmp_path):
    path = tmp_path / "worker_agents.json"
    path.write_text('{"agents": [], "agents": ["SYNTHETIC PRIVATE VALUE"]}', encoding="utf8")
    with pytest.raises(RegistryError, match="^invalid runtime agent registry$"):
        load_registry(path)
    path.write_text(json.dumps({"agents": [description()]}), encoding="utf8")
    assert not load_registry(path).agents[0].enabled


def test_launcher_requires_exact_argv_and_binary_pin(tmp_path, monkeypatch):
    binary, data = install_fixture(tmp_path, monkeypatch)
    agent = enabled(data)
    registry = WorkerAgents(agents=(agent,))
    processes = []
    monkeypatch.setattr(local, "LocalProcess", lambda argv, cwd, *, registered, model_route=None:
                        processes.append((argv, cwd, registered)))
    worker = local.LocalWorker(registered_commands=registry.local_commands())
    ref = WorkspaceRef(project_id=SID, session_id=SID, user="local", path=str(tmp_path), base_revision="a" * 40)
    worker.spawn(ref, agent.local.command)
    assert processes == [([str(binary), "--acp"], str(tmp_path), True)]
    with pytest.raises(PermissionError, match="program not allowed"):
        worker.spawn(ref, [str(binary), "--other"])
    worker.roots[SID] = tmp_path
    with pytest.raises(PermissionError, match="launch pin"):
        worker.spawn(ref, agent.local.command)
    worker.roots.clear()
    binary.write_bytes(b"changed after approval")
    with pytest.raises(PermissionError, match="launch pin"):
        worker.spawn(ref, agent.local.command)
    assert len(processes) == 1


def test_registered_environment_drops_vendor_credentials(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-value")
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-value")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("USERPROFILE", r"D:\SyntheticProfile")
    env = local.local_env(registered=True)
    assert not {"GEMINI_API_KEY", "OPENROUTER_API_KEY", "VF_MODEL_CALL_BUDGET"} & env.keys()
    assert env["USERPROFILE"] == r"D:\SyntheticProfile"


def test_project_binding_is_hashed_and_does_not_authorize_chat(rt):
    agent = enabled(description())
    original = rt.make()
    spec = rt.make(agent_bindings={"gameplay_engineer": binding(agent)})
    assert policy_hash(spec) != policy_hash(original)
    assert spec.permissions.providers == original.permissions.providers == ("mock",)
    with pytest.raises(ValidationError):
        projects.Preference(provider=agent.id)
    with pytest.raises(ValidationError):
        rt.make(agent_bindings={"unassigned": binding(agent)})


@pytest.mark.parametrize("fault", [None, "reported_version", "reported_model"])
@pytest.mark.slow
def test_default_app_dispatch_uses_registered_worker_and_zero_budget(lo, monkeypatch, fault):
    binary, data = install_fixture(lo.tmp, monkeypatch)
    agent = enabled(data)
    registry = WorkerAgents(agents=(*load_registry().agents, agent))
    process = AcpReplay()
    replay_model(process)
    if fault == "reported_version":
        process.incoming[0]["result"]["agentInfo"]["version"] = "2.0"
    elif fault == "reported_model":
        process.incoming[1]["result"]["configOptions"][0]["currentValue"] = "other-model"
    spawned = []

    def spawn(argv, cwd, *, registered, model_route=None):
        spawned.append((argv, cwd, registered))
        return process

    spec = lo.make(agent_bindings={"gameplay_engineer": binding(agent)})
    monkeypatch.setattr(main, "load_registry", lambda: registry)
    monkeypatch.setattr(main, "catalog", lambda: [spec])
    monkeypatch.setattr(local, "LocalProcess", spawn)
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    app = main.create(lo.engine, {})
    with TestClient(app):
        manager = app.state.sessions
        assert app.state.executor.provider_for(spec, "gameplay_engineer") == (agent.id, "fixture-model")
        options = dict(spec=spec, project_id=lo.pid, provider=agent.id, model="fixture-model", mode="ask", driver="human")
        if fault:
            with pytest.raises(SessionError, match="^start"):
                manager.start(**options)
            assert process.killed and not manager.local.workspaces(lo.pid)
            assert not any(frame.get("method") == "session/prompt" for frame in process.sent)
            return
        sid = manager.start(**options)
        assert manager.row(sid).provider == agent.id
        assert spawned == [([str(binary), "--acp"], manager.live[sid].ctx.ref.path, True)]
        with pytest.raises(SessionError, match="^budget"):
            manager.send(sid, "synthetic")
        assert [frame["method"] for frame in process.sent] == ["initialize", "session/new"]
        manager.end(sid, "discard")
        assert process.killed


@pytest.mark.parametrize("fault", ["disabled", "stale", "no_binding", "model", "isolated", "mode", "substitute"])
def test_failed_binding_stops_before_workspace_or_launch(rt, monkeypatch, fault):
    agent = WorkerAgent.model_validate(description()) if fault == "disabled" else enabled(description())
    registry = WorkerAgents(agents=(agent,))
    local_worker = local.LocalWorker(roots={rt.pid: rt.repo})
    monkeypatch.setattr(local_worker, "create_workspace", lambda *a, **kw: pytest.fail("workspace created"))
    isolated = DirWorker(rt.tmp / "isolated")
    monkeypatch.setattr(isolated, "create_workspace", lambda *a, **kw: pytest.fail("workspace created"))
    manager = SessionManager(rt.engine, isolated, {"mock": object}, local=local_worker, runtime_agents=registry)
    spec = rt.make(mode="isolated" if fault == "isolated" else "local", agent_bindings=(
        {} if fault == "no_binding" else {"gameplay_engineer": binding(agent, fingerprint="f" * 64 if fault == "stale" else None)}))
    with pytest.raises(SessionError, match="^provider"):
        manager.start(spec=spec, project_id=rt.pid, provider="mock" if fault == "substitute" else agent.id,
                      model="other" if fault == "model" else "fixture-model", mode="auto" if fault == "mode" else "ask",
                      driver="task", contract=rt.contract(spec))


def test_operator_smoke_requires_budget_then_runs_one_fixed_fake_prompt(tmp_path, monkeypatch):
    binary, data = install_fixture(tmp_path, monkeypatch)
    agent = WorkerAgent.model_validate(data)
    process = AcpReplay()
    replay_model(process)
    process.incoming[1]["result"]["modes"]["currentModeId"] = "plan"
    process.incoming[2:] = [
        {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "fixture-session", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "OK"},
        }}}, reply(3, stopReason="end_turn"),
    ]
    checked = []
    monkeypatch.setattr(agent_smoke, "scratch", lambda: tmp_path)
    monkeypatch.setattr(agent_smoke, "approve_scratch", lambda path: checked.append(path))
    monkeypatch.setattr(agent_smoke, "discard", lambda path: checked.append(path))
    spawned = []

    def spawn(argv, cwd, *, registered, model_route=None):
        spawned.append((argv, cwd, registered))
        return process

    monkeypatch.setattr(local, "LocalProcess", spawn)
    with pytest.raises(RegistryError, match="budgeted"):
        agent_smoke.smoke(agent, "fixture-model", Budget(0))
    assert not spawned
    budget = Budget(1)
    agent_smoke.smoke(agent, "fixture-model", budget)
    assert spawned == [([str(binary), "--acp"], str(tmp_path), True)]
    assert process.sent[-1]["params"]["prompt"] == [{"type": "text", "text": "Respond only with OK. Do not use tools."}]
    assert checked == [tmp_path, tmp_path] and not budget.take() and process.killed
