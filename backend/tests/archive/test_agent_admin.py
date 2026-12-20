"""Read-only agent management routes on a synthetic database."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app import agent_admin, database as db
from backend.app.plans import digest

HEADERS = {"origin": "http://localhost:5173", "x-void-foundry": "local"}
PROMPT = "Never reveal this prompt body " * 5
T0 = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def rig(schema_engine):
    app = FastAPI()
    app.include_router(agent_admin.router(schema_engine))
    ids = {}
    with Session(schema_engine) as s, s.begin():
        for name in ("a", "b"):
            project = db.Project(name=name, path=f"/synthetic/{name}")
            s.add(project)
            s.flush()
            ids[name] = project.id
        agent = db.Agent(role="developer")
        s.add(agent)
        s.flush()
        s.add(db.Config(agent_id=agent.id, created_at=T0, settings=dict(
            name="Developer", description="Implements", provider="codex", model=None, instructions=PROMPT,
            tools=[], scope="scratch", access="read-only", approval=True, corrections=0, timeout=30,
            enabled=True, knowledge=[])))
        for i, body in enumerate((
                dict(name="QA", mission="m", instructions=PROMPT, version="v1", api_key="sk-secretvalue"),
                dict(name="QA", mission="m", instructions=PROMPT + "more", version="v2", api_key="sk-secretvalue"),
                dict(name="QA 2", mission="m", instructions=PROMPT + "more", version="v2"))):
            s.add(db.ProfileRevision(role="qa", fingerprint=f"f{i}", body=body, created_at=T0 + timedelta(hours=i)))
        for i in range(250):
            s.add(db.ProfileRevision(role="bulk", fingerprint=f"b{i}", body=dict(version=str(i)),
                                     created_at=T0 + timedelta(minutes=i)))
    return TestClient(app, base_url="http://localhost", headers=HEADERS), schema_engine, ids


def team(s, pid, version, roles, approve=None):
    body = dict(items=[dict(key=r, preference=None) for r in roles])
    prints = {r: "x" for r in roles}
    s.add(db.TeamVersion(project_id=pid, version=version, body=body, fingerprints=prints, changes=list(roles),
                         created_at=T0 + timedelta(days=version)))
    if approve:
        s.add(db.ConfigurationApproval(
            project_id=pid, target="team",
            fingerprint=digest([pid, "team", body, prints]), decision=approve, created_at=T0))


def test_registry_marks_authority_and_hides_prompt(rig):
    client, _, _ = rig
    body = client.get("/api/agents").json()
    assert body["read_only"] is True
    dev, = body["agents"]
    assert dev["role"] == "developer" and dev["preference"] == dict(provider="codex", model=None,
                                                                    source="agent_configurations")
    assert dev["configuration"]["hash"] and dev["profile"] is None
    fields = {f["field"]: f for f in dev["fields"]}
    assert set(fields) >= {"provider", "tools", "scope", "access", "approval", "timeout"}
    assert all(f["authority"] is True for f in fields.values())
    assert "instructions" not in fields
    assert dev["instructions"]["length"] == len(PROMPT)
    assert PROMPT not in client.get("/api/agents").text


def test_revisions_summarize_changes_without_prompt_or_secret_text(rig):
    client, _, _ = rig
    body = client.get("/api/agents/qa/revisions").json()
    assert [r["hash"] for r in body["revisions"]] == ["f2", "f1", "f0"]
    newest, middle, oldest = body["revisions"]
    assert {c["field"]: c["change"] for c in oldest["changes"]} == dict(
        name="added", mission="added", instructions="added", version="added", api_key="added")
    assert {c["field"]: c["change"] for c in middle["changes"]} == dict(instructions="changed", version="changed")
    changes = {c["field"]: c for c in newest["changes"]}
    assert changes["name"]["before"] == "QA" and changes["name"]["after"] == "QA 2"
    assert changes["api_key"]["change"] == "removed" and changes["api_key"]["before"] == "[redacted]"
    ins = {c["field"]: c for c in middle["changes"]}["instructions"]
    assert set(ins["before"]) == {"length", "sha256"} and ins["after"]["length"] == len(PROMPT + "more")
    text = client.get("/api/agents/qa/revisions").text
    assert "Never reveal" not in text and "sk-secretvalue" not in text
    assert newest["created_by"].startswith("operator seed")


def test_revision_lists_are_bounded_and_newest_first(rig):
    client, _, _ = rig
    items = client.get("/api/agents/bulk/revisions").json()["revisions"]
    assert len(items) == 200 and items[0]["hash"] == "b249"
    assert len(client.get("/api/agents/bulk/revisions?limit=5").json()["revisions"]) == 5
    assert client.get("/api/agents/bulk/revisions?limit=201").status_code == 422


def test_team_versions_statuses_and_proposals(rig):
    client, engine, ids = rig
    with Session(engine) as s, s.begin():
        team(s, ids["a"], 1, ["orchestrator"], approve="approved")
        team(s, ids["a"], 2, ["orchestrator", "qa"], approve="approved")
        team(s, ids["a"], 3, ["orchestrator", "qa", "ux"])
        team(s, ids["a"], 4, ["orchestrator", "docs"], approve="rejected")
    body = client.get(f"/api/projects/{ids['a']}/team/versions").json()
    assert [(v["version"], v["status"]) for v in body["versions"]] == [
        (4, "rejected"), (3, "proposed"), (2, "current"), (1, "superseded")]
    assert [p["version"] for p in body["proposals"]] == [3]
    by_version = {v["version"]: v for v in body["versions"]}
    assert by_version[2]["decided_by"] == "local-operator"
    assert [m["role"] for m in by_version[2]["members"]] == ["orchestrator", "qa"]
    assert by_version[3]["decided_by"] is None


def test_team_versions_are_isolated_between_projects(rig):
    client, engine, ids = rig
    with Session(engine) as s, s.begin():
        team(s, ids["a"], 1, ["orchestrator", "qa"], approve="approved")
    assert client.get(f"/api/projects/{ids['b']}/team/versions").json()["versions"] == []
    assert len(client.get(f"/api/projects/{ids['a']}/team/versions").json()["versions"]) == 1


def test_team_versions_are_capped(rig):
    client, engine, ids = rig
    with Session(engine) as s, s.begin():
        for v in range(1, 206):
            team(s, ids["a"], v, ["orchestrator"])
    items = client.get(f"/api/projects/{ids['a']}/team/versions").json()["versions"]
    assert len(items) == 200 and items[0]["version"] == 205


def test_unknown_role_project_guard_and_read_only(rig):
    client, _, ids = rig
    assert client.get("/api/agents/nobody/revisions").status_code == 404
    assert client.get("/api/projects/missing/team/versions").status_code == 404
    assert client.get("/api/agents/developer/revisions").json()["revisions"] == []
    bad = dict(origin="http://evil.test")
    assert client.get("/api/agents", headers=bad).status_code == 403
    assert client.get("/api/agents", headers={"x-void-foundry": "bad"}).status_code == 403
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)("/api/agents").status_code == 405
        assert getattr(client, method)(f"/api/projects/{ids['a']}/team/versions").status_code == 405
