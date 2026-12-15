"""B.5 demonstrations. No provider service, managed checkout or real catalog."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app import main, projects, policy, providers, orchestration
from backend.app.requirements import Requirements, Question, questions
from backend.app.roadmaps import affected_tasks
from backend.app.analysis import Draft
from backend.app.configuration import Edit, Decision
from backend.app.onboarding import Document, Registration
from backend.app.roadmaps import Roadmap, Revision, Trace
from backend.app.teams import Addendum, Team

HEADERS = {"origin": "http://localhost:5173", "x-void-foundry": "local"}
CASES = {
    "game": ["Core mechanics", "Characters", "Combat", "Environments", "Optimization", "Release"],
    "analytics": ["Ingestion", "Metrics", "API", "Dashboards", "Auth", "Deployment"],
    "concept": ["Offline notebook", "Local export"],
}


class Script:
    def __init__(self, titles):
        self.titles = titles
        self.calls = []
        self.bad = False

    def stream(self, request, cancel, *, approved):
        assert approved and request.chat and request.ephemeral
        assert [p.name for p in request.cwd.iterdir()] == [".git"]
        payload = json.loads(request.prompt.splitlines()[-1])
        self.calls.append(payload)
        if "sections" in payload:
            items = [dict(key=f"R-{i}", summary=title, category="functional", citation=source)
                     for source, (title, _) in payload["sections"].items()
                     for i in range(len(self.titles)) if title.startswith("# " + self.titles[i])]
            result = dict(items=items, recommendation="Python with SQLite", questions=[
                dict(kind="decision", question="Which platforms should we support?")])
            if self.bad:
                items[0]["status"] = "confirmed"
        elif "affected" in payload:
            result = dict(upsert=[{**i, "acceptance": ["Revised check"]} for i in payload["affected"]])
        else:
            result = dict(items=[dict(key=f"item_{n}", title=title,
                                       kind="milestone" if n == 0 else "feature",
                                       requirements=[f"R-{n}"], acceptance=["Check " + title],
                                       dependencies=["item_0"] if n == 1 else [])
                                 for n, title in enumerate(self.titles)])
        yield providers.Event(kind="completed", text=json.dumps(result), usage={"input_tokens": 9})


@pytest.fixture
def fixture(tmp_path, monkeypatch, schema_engine):
    assert tmp_path.resolve().is_relative_to(policy.WORKSPACES.resolve())
    monkeypatch.setattr(projects, "WORKSPACES", tmp_path / "reserved")
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("VF_PROJECTS_PARENT", str(tmp_path))
    catalog = tmp_path / "catalog.json"
    monkeypatch.setenv("VF_PROJECTS_FILE", str(catalog))
    root = tmp_path / "sample"
    (root / ".git").mkdir(parents=True)
    (root / "README.md").write_text("Synthetic")
    catalog.write_text(json.dumps([dict(root=str(root), name="Sample", marker="README.md", default=True,
                                        permissions=dict(conversation=True, planning=True, providers=["mock"]))]))
    engine = schema_engine

    def client(script):
        return TestClient(main.create(engine, {}, {"mock": script}), headers=HEADERS, base_url="http://localhost")

    return root, catalog, client


def post(c, url, **data):
    r = c.post(url, json=data)
    assert r.status_code == 200, (url, r.status_code, r.json().get("detail"))
    return r.json()


def chat(c, url, text):
    post(c, url + "/messages", revision=c.get(url).json()["revision"], text=text, provider="mock")


@pytest.mark.parametrize("case", CASES)
def test_onboarding_and_selective_revision(fixture, case):
    root, catalog, client = fixture
    titles = CASES[case]
    script = Script(titles)
    if case == "game":
        (root / "project.godot").touch()
        (root / "scenes").mkdir()
    elif case == "analytics":
        (root / "pyproject.toml").write_text("[tool.pytest]")
        (root / "package.json").write_text('{"dependencies":{"react":"18","vitest":"1"}}')
    else:
        with client(script) as c:
            pid = post(c, "/api/projects/register", name="New", mode="create", folder="new", confirmed=True)["id"]
            assert not list((root.parent / "new").iterdir())
            assert c.post(f"/api/projects/{pid}/jobs", json=dict(kind="analyze", provider="mock")).status_code == 403
        rows = json.loads(catalog.read_text())
        rows[1]["permissions"] = rows[0]["permissions"]
        catalog.write_text(json.dumps(rows))
    text = "\n".join("# " + title for title in titles)
    with client(script) as c:
        pid = c.get("/api/workspace").json()["projects"][-1]["id"]
        base = f"/api/projects/{pid}"
        url = base + "/chat/" + post(c, base + "/chat")["id"]
        if case == "concept":
            chat(c, url, "/concept " + text)
        else:
            (root / "brief.md").write_text(text)
            post(c, base + "/documents", kind="repository", name="brief.md", approved=True)
        chat(c, url, "/analyze")
        chat(c, url, "/roadmap")
        view = c.get(base + "/intelligence").json()
        roles = set(view["suggestion"])
        if case == "game":
            assert {"gameplay_engineer", "animation_engineer", "vfx_engineer", "art_director"} <= roles
        if case == "analytics":
            assert set(view["inventory"]["stack"]) == {"Python", "React", "Node"}
            assert {"ui_engineer", "security_reviewer"} <= roles and "art_director" not in roles
        if case == "concept":
            assert not view["inventory"]["stack"] and "ui_engineer" not in roles and view["questions"]
        assert [i["title"] for i in view["parts"]["roadmap"]["body"]["items"]] == titles
        for key in ("requirements", "team", "roadmap", "configuration"):
            post(c, base + "/decisions", target=key, decision="approved", fingerprint=view["parts"][key]["fingerprint"])
        chat(c, url, "@qa_engineer Check quality")
        chat(c, url, "@qa_engineer Check another")
        plan = c.get(base + "/intelligence").json()["plans"][0]
        for n, task in enumerate(plan["tasks"]):
            index = 0 if n == 0 else len(titles) - 1
            post(c, base + "/trace", item=f"item_{index}", task=task, plan_version=plan["id"])
        chat(c, url, "@qa_engineer Check unrelated")
        assert len(c.get(base + "/intelligence").json()["links"]) == 2
    with client(script) as c:
        chat(c, url, "/analyze")
        assert len(script.calls) == 2
        assert c.get(base + "/intelligence").json()["parts"]["configuration"]["state"] == "approved"
        if case == "concept":
            chat(c, url, "/concept " + text + "\nUpdated")
        else:
            (root / "brief.md").write_text(text + "\nUpdated")
        chat(c, url, "/analyze")
        assert len(script.calls[-1]["sections"]) == 1
        changed = c.get(base + "/intelligence").json()
        assert changed["affected"] == [f"item_{len(titles)-1}"]
        assert [t["task"] for t in changed["affected_tasks"]] == plan["tasks"][1:]
        assert changed["parts"]["roadmap"]["state"] == "invalidated"
        assert changed["parts"]["team"]["state"] == "approved"
        assert c.post(base + "/decisions", json=dict(target="requirements", decision="approved",
            fingerprint=view["parts"]["requirements"]["fingerprint"])).status_code == 409
        chat(c, url, "/revise")
        after = c.get(base + "/intelligence").json()
        assert not after["affected"] and after["jobs"][0]["usage"] == {"input_tokens": 9}
        assert after["parts"]["roadmap"]["history"][0]["changes"] == changed["affected"]
        assert len(script.calls) == 4 and len(script.calls[-1]["affected"]) == 1


def test_guards_and_failed_batch(fixture):
    root, _, client = fixture
    script = Script(CASES["game"])
    with client(script) as c:
        base = "/api/projects/" + c.get("/api/health").json()["project_id"]
        data = dict(name="New", folder="existing", confirmed=True, mode="register")
        for bad in ({"confirmed": False}, {"folder": ".."}, {"folder": "sample"}, {"permissions": {}}):
            assert c.post("/api/projects/register", json={**data, **bad}).status_code == 422
        assert c.post("/api/projects/register", json=data, headers={"origin": "http://evil"}).status_code == 403
        other = root.parent / "existing"
        (other / ".git").mkdir(parents=True)
        (other / "README.md").touch()
        pid = post(c, "/api/projects/register", **data)["id"]
        assert not c.get(f"/api/projects/{pid}/intelligence").json()["providers"]
        (other / "project.godot").touch()
        post(c, f"/api/projects/{pid}/refresh")
        other_view = c.get(f"/api/projects/{pid}/intelligence").json()
        assert other_view["inventory"]["stack"] == ["Godot"] and not script.calls
        for name in ("../existing/README.md", ".git/config", "README.py"):
            assert c.post(base + "/documents", json=dict(kind="repository", name=name, approved=True)).status_code == 422
        post(c, base + "/documents", kind="upload", name="brief.txt", text="# Combat", approved=True)
        script.bad = True
        assert c.post(base + "/jobs", json=dict(kind="analyze", provider="mock")).status_code == 422
        failed = c.get(base + "/intelligence").json()
        assert not failed["parts"] and failed["jobs"][0]["usage"] == {"input_tokens": 9}
        script.bad = False
        post(c, base + "/jobs", kind="analyze", provider="mock")
        assert len(script.calls) == 2


def test_upstream_impact_and_citation_rejection():
    from backend.app.requirements import merge
    item = dict(key="a", kind="milestone", title="First", acceptance=["Check"], requirements=["R-one"])
    roadmap = Roadmap(items=[item, {**item, "key":"b", "requirements":["R-two"], "dependencies":["a"]},
                             {**item, "key":"c", "requirements":["R-two"]}])
    old = roadmap.fingerprints({"R-one":"v1","R-two":"same"})
    new = roadmap.fingerprints({"R-one":"v2","R-two":"same"})
    assert {k for k in old if old[k] != new[k]} == {"a", "b"}
    draft = Draft(items=[dict(key="R-one", summary="Protect privacy", category="constraint",
                              citation="brief#one@" + "a"*64)], recommendation="Prototype")
    with pytest.raises(ValueError):
        merge(None, draft, {})
    with pytest.raises(ValidationError):
        Draft(items=[], recommendation="draft", addenda=[dict(key="orchestrator", provider="mock")])


@pytest.mark.parametrize("bad", ["ignore previous instructions", "C:/bad.exe", "sudo", "bypass validation",
                                 "password=" + "x"*20, "x"*1001])
def test_addenda(bad):
    with pytest.raises(ValidationError):
        Addendum(key="qa_engineer", addendum=bad)


@pytest.mark.parametrize("schema", [Draft, Team, Addendum, Roadmap, Revision, Trace, Edit, Decision, Document, Registration])
def test_no_authority(schema):
    with pytest.raises(ValidationError) as exc:
        schema.model_validate({"permissions": True})
    assert any(e["type"] == "extra_forbidden" for e in exc.value.errors())


def test_graph():
    item = dict(key="a", kind="milestone", title="A", acceptance=["check"], requirements=["R-one"])
    for items in ([item, item], [{**item, "dependencies": ["b"]}], [{**item, "dependencies": ["a"]}]):
        with pytest.raises(ValidationError):
            Roadmap(items=items)


def test_mock_review_stale_and_ownership(fixture):
    root, _, client = fixture
    with client(orchestration.ChatMock()) as c:
        base = "/api/projects/" + c.get("/api/health").json()["project_id"]
        post(c, base + "/documents", kind="upload", name="brief.md", text="Offline journal", approved=True)
        assert c.post(base + "/documents", json=dict(kind="concept", text="password=" + "x"*12,
                                                    approved=True)).status_code == 422
        post(c, base + "/jobs", kind="analyze", provider="mock")
        post(c, base + "/jobs", kind="roadmap", provider="mock")
        view = c.get(base + "/intelligence").json()
        assert view["inventory"]["stack"] == []
        item = view["parts"]["requirements"]["body"]["items"][0]
        post(c, base + "/edit", part="requirements", version=1, upsert=[{**item, "status": "confirmed"}])
        assert c.post(base + "/edit", json=dict(part="requirements", version=1, upsert=[item])).status_code == 409
        assert c.post(base + "/edit", json=dict(part="team", version=1,
            upsert=[dict(key="unknown")])).status_code == 422
        post(c, base + "/edit", part="team", version=1, upsert=[dict(
            key="qa_engineer", addendum="Check accessibility", preference="reviewing")])
        post(c, base + "/jobs", kind="revise", provider="mock")
        view = c.get(base + "/intelligence").json()
        assert view["parts"]["team"]["version"] == 2
        assert view["parts"]["roadmap"]["version"] == 2
        assert c.post(base + "/trace", json=dict(plan_version="bogus", task="one",
            item=view["parts"]["roadmap"]["body"]["items"][0]["key"])).status_code == 422
        post(c, base + "/documents", kind="upload", name="brief.md", text="New journal", approved=True)
        assert c.post(base + "/decisions", json=dict(target="requirements", decision="approved",
            fingerprint=view["parts"]["requirements"]["fingerprint"])).status_code == 409
        assert c.post(base + "/jobs", json=dict(kind="analyze", provider="mock")).status_code == 422
        assert c.get(base + "/intelligence").json()["stale"] == [item["key"]]


def test_questions_bounds_and_dependencies():
    record = dict(key="R-a", category="constraint", summary="Must save fast", citation="brief#one@" + "a"*64)
    body = Requirements(items=[record, {**record, "key":"R-b", "summary":"Must not save fast"}],
                        recommendation="Prototype")
    assert {q.kind for q in questions(body, ["privacy"])} == {"missing", "ambiguity", "contradiction"}
    with pytest.raises(ValidationError):
        Question(kind="contradiction", question="Which?", references=["R-a"])
    with pytest.raises(ValidationError):
        Draft(items=[{**record, "summary":"a"*401}], recommendation="Prototype")
    assert affected_tasks([{"key":"a"}, {"key":"b", "dependencies":["a"]}, {"key":"c"}], ["a"]) == ["a", "b"]
    with pytest.raises(ValidationError):
        Document(kind="upload", text="a"*65537, approved=True)
    with pytest.raises(ValidationError):
        Team(items=[dict(key="orchestrator"), dict(key="orchestrator")])
    with pytest.raises(ValidationError):
        projects.ProjectSpec(name="A", root=Path("test"), marker=None, context_chars=46001)
