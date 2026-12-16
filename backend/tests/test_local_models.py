"""C17 model routing against a synthetic loopback endpoint and a Python ACP fixture."""
import json
import sys
from hashlib import file_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend import agent_smoke
from backend.app import local, main, projects
from backend.app.execution import RUNTIME_DEFAULTS, policy_hash
from backend.app.local_models import LocalModelRoute, LocalModelServer
from backend.app.orchestration import Budget
from backend.app.plans import digest
from backend.app.sessions import SessionError, SessionManager
from backend.app.worker_agents import RegistryError, WorkerAgent, WorkerAgents
from backend.tests.dirworker import DirWorker
from backend.tests.test_local import lo  # noqa: F401 - fixture
from backend.tests.test_worker_agents import description, enabled


MODEL = "fixture/local:1"
FIXTURE_AGENT = Path(__file__).parent / "fixtures/acp-1/local_model_agent.py"


def model_server(url="http://127.0.0.1:7732/v1"):
    return LocalModelServer(id="fixture_server", base_url=url, models=(MODEL,))


def routed_registry(server, launch=None, *, activate=True):
    data = launch or description()
    draft = WorkerAgent.model_validate(data | {"models": [MODEL], "model_server": {
        "server": server.id, "endpoint_env": "FIXTURE_BASE_URL",
    }})
    registry = WorkerAgents(agents=(draft,), model_servers=(server,))
    if not activate:
        return registry
    verified = WorkerAgent.model_validate(draft.model_dump(mode="json") | {"enabled": True, "verification": {
        "fingerprint": registry.fingerprint(draft), "help_reviewed": True, "fixtures_passed": True, "smoke_passed": True,
    }})
    return WorkerAgents(agents=(verified,), model_servers=(server,))


def binding(registry):
    agent = registry.agents[0]
    return {"agent": agent.id, "model": agent.models[0], "fingerprint": registry.fingerprint(agent)}


def local_only_spec(lo, role_binding):
    initial = lo.make(roles=("gameplay_engineer",), role_write={"gameplay_engineer": ("source",)},
                      agent_bindings={"gameplay_engineer": role_binding})
    data = initial.model_dump(mode="json")
    data["permissions"]["local_models_only"] = True
    return projects.ProjectSpec.model_validate(data)


@pytest.mark.parametrize("url", [
    "http://localhost:9000/v1", "http://127.1:9000/v1", "http://0.0.0.0:9000/v1",
    "http://127.0.0.1.evil.invalid:9000/v1", "http://127.0.0.1:9000@outside.invalid/v1",
    "http://user:secret@127.0.0.1:9000/v1", "http://[::ffff:127.0.0.1]:9000/v1",
    "http://127.0.0.1/v1", "http://127.0.0.1:0/v1", "http://127.0.0.1:65536/v1",
    "ftp://127.0.0.1:9000/v1", "http://127.0.0.1:9000/v1/../admin", "http://127.0.0.1:9000/%2fadmin",
    "http://127.0.0.1:9000/v1?redirect=https://outside.invalid", "http://127.0.0.1:9000/v1#fragment",
])
def test_model_endpoint_rejects_nonliteral_and_ambiguous_urls(url):
    with pytest.raises(ValidationError):
        model_server(url)


def test_routes_only_supply_registered_loopback_env(monkeypatch):
    server = model_server("https://[::1]:9443/v1")
    route = LocalModelRoute(endpoint_env="OPENAI_BASE_URL", base_url=server.base_url)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://outside.invalid")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-value")
    monkeypatch.setenv("HTTPS_PROXY", "https://outside.invalid")
    env = local.local_env(registered=True, model_route=route)
    assert env["OPENAI_BASE_URL"] == "https://[::1]:9443/v1"
    assert not {"OPENAI_API_KEY", "HTTPS_PROXY"} & env.keys()
    assert "OPENAI_BASE_URL" not in local.local_env(registered=True)
    with pytest.raises(PermissionError):
        local.local_env(model_route=route)
    for name in ("OPENAI_API_KEY", "HTTPS_PROXY", "PATH"):
        with pytest.raises(ValidationError):
            LocalModelRoute(endpoint_env=name, base_url=server.base_url)


def test_server_changes_invalidate_attestation_and_project_binding():
    original = routed_registry(model_server())
    agent = original.agents[0]
    old = projects.AgentBinding.model_validate(binding(original))
    updated_server = model_server("http://127.0.0.1:7733/v1")
    with pytest.raises(ValidationError, match="verification of the current model route"):
        WorkerAgents(agents=(agent,), model_servers=(updated_server,))
    revised = routed_registry(updated_server)
    with pytest.raises(RegistryError, match="binding, model or mode"):
        revised.authorize(old, "ask", local=True, local_models_only=True)
    with pytest.raises(RegistryError, match="verified local launch"):
        original.authorize(old, "ask", local=False, local_models_only=True)


def test_server_references_and_model_lists_are_validated():
    server = model_server()
    agent = routed_registry(server, activate=False).agents[0]
    with pytest.raises(ValidationError, match="unknown model server"):
        WorkerAgents(agents=(agent,))
    with pytest.raises(ValidationError, match="duplicate model server ID"):
        WorkerAgents(agents=(agent,), model_servers=(server, server))
    with pytest.raises(ValidationError, match="allowed by their server"):
        WorkerAgents(agents=(agent,), model_servers=(server.model_copy(update={"models": ("other",)}),))


def test_local_only_preserves_legacy_hash_and_blocks_cloud_chat(lo):
    original = lo.make()
    execution = original.execution.model_dump(mode="json")
    for name, default in RUNTIME_DEFAULTS.items():
        if execution.get(name) == default:
            del execution[name]
    expected = digest(dict(permissions=original.permissions.model_dump(mode="json", exclude={"local_models_only"}),
                           execution=execution))
    assert policy_hash(original) == expected
    bound = local_only_spec(lo, binding(routed_registry(model_server())))
    ordinary = bound.model_copy(update={"permissions": original.permissions})
    assert policy_hash(bound) != policy_hash(ordinary)
    with pytest.raises(ValidationError, match="mock chat provider"):
        projects.Permissions(local_models_only=True, providers=["claude"])
    data = bound.model_dump(mode="json")
    data["execution"]["agent_bindings"] = {}
    with pytest.raises(ValidationError, match="binding for every enabled role"):
        projects.ProjectSpec.model_validate(data)


@pytest.mark.parametrize("fault", ["native", "cloud_acp", "missing_worker_route"])
def test_local_only_rejects_fallback_before_creating_a_workspace(lo, monkeypatch, fault):
    registry = routed_registry(model_server())
    if fault == "cloud_acp":
        registry = WorkerAgents(agents=(enabled(description()),))
    spec = local_only_spec(lo, binding(registry))
    monkeypatch.setattr(lo.local, "create_workspace", lambda *a, **k: pytest.fail("workspace created"))
    manager = SessionManager(lo.engine, DirWorker(lo.tmp / "isolated"), {"mock": object},
                             local=lo.local, runtime_agents=registry)
    with pytest.raises(SessionError, match="^provider"):
        manager.start(spec=spec, project_id=lo.pid, provider="mock" if fault == "native" else registry.agents[0].id,
                      model=registry.agents[0].models[0], mode="ask", driver="human")


@pytest.fixture
def fake_server():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            content = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, json.loads(content)))
            answer = b'{"choices":[{"message":{"content":"OK"}}]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        runner = Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            yield model_server(f"http://127.0.0.1:{server.server_port}/v1"), requests
        finally:
            server.shutdown()
            runner.join(timeout=5)


def fixture_launch():
    exe = Path(sys.executable).resolve(strict=True)
    with exe.open("rb") as handle:
        pin = file_digest(handle, "sha256").hexdigest()
    return description((str(exe), "-I", "-S", str(FIXTURE_AGENT)), pin)


def test_local_session_reaches_only_the_registered_fake_endpoint(lo, fake_server, monkeypatch):
    server, requests = fake_server
    additional = routed_registry(server, fixture_launch())
    registry = WorkerAgents(agents=(*additional.agents, *main.load_registry().agents), model_servers=(server,))
    spec = local_only_spec(lo, binding(registry))
    monkeypatch.setattr(main, "catalog", lambda: [spec])
    monkeypatch.setattr(main, "load_registry", lambda: registry)
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("FIXTURE_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-value")
    app = main.create(lo.engine, {})
    with TestClient(app):
        manager = app.state.sessions
        # The in-memory allowance is for the stand-in process and fake HTTP server only.
        manager.budget = Budget(1)
        agent_id = additional.agents[0].id
        assert app.state.executor.provider_for(spec, "gameplay_engineer") == (agent_id, MODEL)
        sid = manager.start(spec=spec, project_id=lo.pid, provider=agent_id, model=MODEL, mode="ask", driver="human")
        try:
            assert manager.send(sid, "synthetic C17 prompt") == "completed"
            with pytest.raises(SessionError, match="^budget"):
                manager.send(sid, "no second call")
        finally:
            manager.end(sid, "discard")
        assert not manager.local.workspaces(lo.pid)
    assert requests == [("/v1/chat/completions", {"model": MODEL, "messages": [
        {"role": "user", "content": "synthetic C17 prompt"},
    ]})]


def test_disabled_agent_can_smoke_against_fake_local_server(fake_server):
    server, requests = fake_server
    registry = routed_registry(server, fixture_launch(), activate=False)
    agent = registry.agents[0]
    with pytest.raises(RegistryError, match="registered model route"):
        agent_smoke.smoke(agent, MODEL, Budget(1))
    agent_smoke.smoke(agent, MODEL, Budget(1), registry=registry)
    assert requests == [("/v1/chat/completions", {"model": MODEL, "messages": [
        {"role": "user", "content": "Respond only with OK. Do not use tools."},
    ]})]
