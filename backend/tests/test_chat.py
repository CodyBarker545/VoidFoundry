import pytest
from fastapi.testclient import TestClient
from backend.app import database as db, main, projects
from backend.app.planning import DevelopmentPlan


def test_history(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "WORKSPACES", tmp_path / "reserved")
    specs = []
    for i in range(2):
        root = tmp_path / str(i)
        (root / ".git").mkdir(parents=True)
        (root / "README.md").write_text(f"# CONFIRMED\nunique{i}")
        specs.append(projects.ProjectSpec(name=str(i), root=root, marker="README.md",
                     default=i == 0, knowledge={"README.md": "T1"},
                     profiles=("animation_engineer",) if not i else ()))
    monkeypatch.setattr(main, "catalog", lambda: specs)
    engine = db.database(tmp_path / "chat.db")
    db.Base.metadata.create_all(engine)
    headers = {"origin": "http://localhost:5173", "x-void-foundry": "local"}

    def client():
        return TestClient(main.create(engine, {}), base_url="http://localhost", headers=headers)

    with client() as c:
        a, b = ["/api/projects/" + p["id"] + "/chat"
                for p in c.get("/api/workspace").json()["projects"]]
        assert "animation_engineer" in c.get(a).json()["team"]
        assert "animation_engineer" not in c.get(b).json()["team"]
        def search(base):
            return c.post(base + "/knowledge/search", json={"title": "unique0"}).json()
        assert search(a)["results"][0]["labels"] == ["CONFIRMED"]
        assert not search(b)["results"]
        (specs[0].root / "README.md").write_text("unique0 password=synthetic")
        assert search(a) == {"configured": 1, "skipped": 1, "results": []}
        (specs[0].root / "README.md").write_text("# revised\nunique0")
        assert search(a)["results"][0]["heading"] == "# revised"
        assert c.post(a, json={"title":"t"}, headers={"origin":"https://evil.test"}).status_code == 403
        cid = "/" + c.post(a, json={"title":"First"}).json()["id"]
        assert c.get(b + cid).status_code == 404
        data = dict(text="example", revision=1, workflow="Feature")
        assert c.post(b + cid, json=data).status_code == 404
        assert c.post(a + cid, json={**data,"tools":["shell"]}).status_code == 422
        assert c.post(a + cid, json=data).json()["revision"] == 2
        assert c.post(a + cid, json=data).status_code == 409
        assert c.patch(a + cid, json=dict(title="New", archived=True, revision=2)).is_success
        assert c.post(a + cid, json={**data,"revision":3}).status_code == 409
    with client() as c:
        row = c.get(a + cid).json()
        assert row["title"] == "New" and row["archived"]
        assert row["messages"][0]["proposal"]["tasks"][1]["dependencies"] == ["design"]
        assert c.get(b).json()["conversations"] == []
    specs.pop(0)
    specs[0] = specs[0].model_copy(update={"default": True})
    with client() as c:
        assert c.get(a + cid).status_code == 404


def test_untrusted_plan():
    task = dict(key="first", role="qa_engineer", objective="check", acceptance=["report"])
    def plan(*tasks):
        return DevelopmentPlan(schema_version="1", project_id="p", conversation_id="c", tasks=tasks)
    for tasks in [(task,task), ({**task,"dependencies":["missing"]},),
                  ({**task,"tools":["shell"]},), ({**task,"dependencies":["second"]},
                  {**task,"key":"second","dependencies":["first"]})]:
        with pytest.raises(ValueError):
            plan(*tasks)
    for args in [("p","c",[]),("q","c",["qa_engineer"]),("p","x",["qa_engineer"])]:
        with pytest.raises(ValueError):
            plan(task).check_scope(*args)
