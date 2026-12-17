from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app import database as db, main, projects
from backend.app.adapters.claude import ClaudeAdapter
from backend.app.adapters.codex import CodexAdapter
from backend.app.agents import Agent
from backend.app.providers import Status


URL = "/api/providers/overview"
HEADERS = {"X-Void-Foundry": "local"}


@pytest.fixture
def app_client(schema_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "5")
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setattr(projects, "WORKSPACES", tmp_path / "reserved")
    specs = []
    for name, allowed in [("Zeta", ["codex"]), ("Alpha", ["codex", "claude"]), ("Closed", [])]:
        root = tmp_path / name
        root.mkdir()
        specs.append(projects.ProjectSpec(root=root.resolve(), name=name, marker=None, default=name == "Alpha",
                                         permissions={"providers": allowed}))
    monkeypatch.setattr(main, "catalog", lambda: specs)
    statuses = [
        Status(name="codex", available=True, version=CodexAdapter.version, capabilities=[]),
        Status(name="claude", available=True, version="0.0.1", capabilities=[]),
        Status(name="mock", available=True, capabilities=[]),
    ]
    providers = {status.name: Mock(spec=["status"], status=Mock(return_value=status)) for status in statuses}
    app = main.create(schema_engine, providers, adapters={}, restricted_mode=True)
    with TestClient(app, base_url="http://localhost") as client:
        yield client, providers


def response(client):
    result = client.get(URL, headers=HEADERS)
    assert result.status_code == 200
    return result.json()


def at(value):
    return datetime.fromisoformat(value)


def add_events(engine, pid, now, entries, provider="codex"):
    with Session(engine) as session, session.begin():
        agent = db.AgentSession(project_id=pid, provider=provider, driver="human", mode="plan",
                                state="ended", base_revision="0" * 40, policy_hash="fixture",
                                created_at=now - timedelta(days=9))
        session.add(agent)
        session.flush()
        for sequence, (age, kind, data) in enumerate(entries, start=1):
            session.add(db.SessionEvent(session_id=agent.id, kind=kind, sequence=sequence,
                                        data=data, created_at=now - timedelta(days=age)))


def test_overview_reports_status_fixture_permissions_defaults_and_shared_budget(app_client, monkeypatch):
    client, providers = app_client
    state = client.app.state
    state.agents["developer"] = Agent(name="Developer", role="developer", description="Fixture",
                                     provider="codex", model="fixture-model", instructions="Fixture")
    assert state.budget.take() and state.budget.take()
    # The report uses the running server's budget even if the environment subsequently changes.
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "99")
    data = response(client)
    codex, claude, mock = data["providers"]
    assert codex == {
        "name": "codex", "available": True, "cli_version": CodexAdapter.version,
        "verified_fixture_version": CodexAdapter.version, "verified": True,
        "default_model": "fixture-model", "projects_allowing": ["Alpha", "Zeta"], "last_failure": None,
        "recent": {"sessions": 0, "failed": 0, "usage_limited": 0, "since": codex["recent"]["since"]},
    }
    assert at(data["measured_at"]) - at(codex["recent"]["since"]) == timedelta(days=7)
    assert claude["projects_allowing"] == ["Alpha"]
    assert claude["verified_fixture_version"] == ClaudeAdapter.version and claude["verified"] is False
    assert mock["verified_fixture_version"] is None and mock["verified"] is False
    assert mock["default_model"] is None and mock["projects_allowing"] == []
    assert data["budget"] == {"limit": 5, "used": 2, "remaining": 3}
    pid = next(iter(state.active))
    assert client.get(f"/api/projects/{pid}/chat", headers=HEADERS).json()["budget"] == 3
    for provider in providers.values():
        provider.status.assert_called_once_with()


def test_overview_uses_newest_categorized_failure_and_counts_recent_activity(app_client, schema_engine):
    client, _ = app_client
    now = db.now()
    pid = next(iter(client.app.state.active))
    add_events(schema_engine, pid, now, [
        (8, "turn.failed", {"error": "provider", "reason": "usageLimitExceeded"}),
        (6, "turn.failed", {"error": "provider", "reason": "rate-limit"}),
        (2, "turn.failed", {"error": "provider", "reason": "usageLimitExceeded", "message": "raw fixture detail"}),
        (1, "turn.failed", {"error": "provider"}),
        (0, "turn.failed", {"error": "adapter", "reason": "auth"}),
    ])
    add_events(schema_engine, pid, now, [(1, "turn.completed", {}), (0, "turn.started", {})])
    add_events(schema_engine, pid, now, [(8, "turn.completed", {})])
    add_events(schema_engine, pid, now, [(0, "turn.failed", {"error": "provider", "reason": "auth"})], "claude")
    data = response(client)
    codex, claude, _ = data["providers"]
    failure = codex["last_failure"]
    assert at(failure["at"]) == now - timedelta(days=2)
    assert failure["category"] == "usage_limited"
    assert failure["message"] == "Codex usage limit reached; try again later or assign another provider."
    assert codex["recent"] == {"sessions": 2, "failed": 3, "usage_limited": 2, "since": codex["recent"]["since"]}
    assert claude["last_failure"]["category"] == "auth"
    assert claude["last_failure"]["message"] == "Claude needs you to sign in again."


def test_overview_hides_unknown_reason_codes_and_raw_messages(app_client, schema_engine):
    client, _ = app_client
    pid = next(iter(client.app.state.active))
    add_events(schema_engine, pid, db.now(), [
        (0, "turn.failed", {"error": "provider", "reason": "unknownFixtureCode", "message": "raw fixture detail"}),
    ])
    data = response(client)
    failure = data["providers"][0]["last_failure"]
    assert failure["category"] == "other" and failure["message"] is None
    assert "unknownFixtureCode" not in str(data) and "raw fixture detail" not in str(data)


def test_overview_guards_requests_before_probing_status(app_client):
    client, providers = app_client
    assert client.get(URL).status_code == 403
    assert client.get(URL, headers={**HEADERS, "Origin": "https://example.test"}).status_code == 403
    assert client.post(URL, headers=HEADERS).status_code == 405
    for provider in providers.values():
        provider.status.assert_not_called()
