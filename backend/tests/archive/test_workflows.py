"""T-BE-30: workflow templates (plan shapes). Mock providers only; synthetic repositories."""
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db, main, projects, workflows
from backend.app.plans import PlanBody

HEADERS = {"origin": "http://localhost:5173", "x-void-foundry": "local"}
VALUES = {"fix-with-test": dict(goal="Login fails on empty password", area="auth"),
          "feature-with-review": dict(goal="Add a dark theme", constraints="No new dependencies"),
          "refactor-safe": dict(goal="Split the parser", area="parser")}


@pytest.fixture
def rig(tmp_path, monkeypatch, schema_engine):
    monkeypatch.setattr(projects, "WORKSPACES", tmp_path / "reserved")
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / "README.md").write_text("# Synthetic")
    spec = projects.ProjectSpec(name="Synthetic", root=root, marker="README.md", default=True,
                                permissions=dict(conversation=True, planning=True, providers=["mock"]),
                                preferences={"orchestrator": {"provider": "mock"}})
    monkeypatch.setattr(main, "catalog", lambda: [spec])
    app = main.create(schema_engine, {})
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as c:
        pid = c.get("/api/workspace").json()["projects"][0]["id"]
        cid = c.post(f"/api/projects/{pid}/chat", json={}).json()["id"]
        yield c, app, schema_engine, pid, cid


def url(pid, cid):
    return f"/api/projects/{pid}/conversations/{cid}/plan/from-workflow"


def start(c, pid, cid, name="fix-with-test", values=None, **kw):
    return c.post(url(pid, cid), json=dict(workflow=name, values=values or VALUES[name]), **kw)


def write(tmp_path, **changes):
    data = json.loads((workflows.WORKFLOWS / "fix-with-test.json").read_text())
    data.update(changes)
    path = tmp_path / "fix-with-test.json"
    path.write_text(json.dumps(data))
    return path


def test_list(rig):
    c, *_ = rig
    found = {w["name"]: w for w in c.get("/api/workflows").json()}
    assert set(found) == set(VALUES)
    fix = found["fix-with-test"]
    assert fix["task_count"] == 3 and len(fix["hash"]) == 64 and fix["description"]
    assert [p["name"] for p in fix["placeholders"]] == ["goal", "area"]
    assert {"label", "max_length"} <= set(fix["placeholders"][0])
    assert [t["key"] for t in fix["tasks"]] == ["reproduce", "fix", "verify"] and "{goal}" in fix["tasks"][0]["description"]
    assert set(fix["tasks"][0]) == {"key", "role", "title", "description"}


def test_malformed_template_lists_as_422(rig, monkeypatch, tmp_path):
    c, *_ = rig
    (tmp_path / "bad.json").write_text("{not json")
    monkeypatch.setattr(workflows, "WORKFLOWS", tmp_path)
    assert c.get("/api/workflows").status_code == 422


@pytest.mark.parametrize("name", sorted(VALUES))
def test_each_builtin_fills_and_validates(name):
    workflow, digest = workflows.workflows()[name]
    body = workflows.fill(workflow, workflows.checked_values(workflow, VALUES[name]))
    assert isinstance(body, PlanBody) and len(digest) == 64
    text = json.dumps(body.model_dump(mode="json"))
    assert "{goal}" not in text and VALUES[name]["goal"] in text
    assert not any(t.write_scope for t in body.tasks)


def test_feature_workflow_ends_with_review_task():
    workflow, _ = workflows.workflows()["feature-with-review"]
    assert workflow.tasks[-1]["role"] == "code_reviewer"


@pytest.mark.parametrize("extra, match", [
    ({"permissions": {"conversation": True}}, "authority"),
    ({"execution_enabled": True}, "authority"),
    ({"validation_commands": ["pytest"]}, "authority"),
    ({"surprise": 1}, "unsupported"),
])
def test_unknown_and_authority_fields_refused_at_load(tmp_path, extra, match):
    with pytest.raises(ValueError, match=match):
        workflows.read_workflow(write(tmp_path, **extra))


def test_task_level_authority_field_refused(tmp_path):
    data = json.loads((workflows.WORKFLOWS / "fix-with-test.json").read_text())
    data["tasks"][0]["provider"] = "claude"
    path = write(tmp_path, tasks=data["tasks"])
    with pytest.raises(ValueError, match="authority"):
        workflows.read_workflow(path)


def test_oversize_and_undeclared_and_secret_refused_at_load(tmp_path):
    path = write(tmp_path)
    path.write_text(path.read_text() + " " * workflows.WORKFLOW_MAX)
    with pytest.raises(ValueError, match="too large"):
        workflows.read_workflow(path)
    with pytest.raises(ValueError, match="undeclared"):
        workflows.read_workflow(write(tmp_path, objective="Fix {nothing}"))
    with pytest.raises(ValueError, match="credential"):
        workflows.read_workflow(write(tmp_path, objective="Fix {goal} password=hunter22secret"))
    with pytest.raises(ValueError, match="match its file name"):
        workflows.read_workflow(write(tmp_path, name="other"))


def test_worst_case_values_must_still_make_a_plan(tmp_path):
    long = json.loads((workflows.WORKFLOWS / "fix-with-test.json").read_text())["tasks"]
    long[0]["acceptance"] = ["{goal} {goal} {goal}"]  # 3 x 300 characters exceeds the 400 character line cap
    with pytest.raises(ValueError):
        workflows.read_workflow(write(tmp_path, tasks=long))


def test_stores_unapproved_version_and_run_still_needs_approval(rig):
    c, app, engine, pid, cid = rig
    result = start(c, pid, cid)
    assert result.status_code == 200, result.text
    assert result.json()["version"] == 1
    detail = c.get(f"/api/projects/{pid}/chat/{cid}").json()
    plan = detail["plan"]
    assert plan["current_version"] == 1 and set(plan["approvals"].values()) == {"pending"}
    assert [t["key"] for t in plan["versions"][-1]["body"]["tasks"]] == ["reproduce", "fix", "verify"]
    system = [m for m in detail["messages"] if m["meta"].get("route") == "workflow"]
    assert system and system[0]["meta"]["plan"]["version"] == 1
    with Session(engine) as s:
        version = s.scalar(select(db.PlanVersion))
        assert version.message_id == system[0]["id"] and not s.scalars(select(db.PlanApproval)).all()
        assert not s.scalars(select(db.PlanRun)).all() and not s.scalars(select(db.TaskExecution)).all()
    with pytest.raises(ValueError):  # nothing approved: the executor refuses to start
        app.state.executor.create_run(pid, cid, 1, [])
    with Session(engine) as s:
        assert not s.scalars(select(db.PlanRun)).all()
    # The operator approves exactly as before.
    approved = c.post(f"/api/projects/{pid}/chat/{cid}/plan/approve", json=dict(version=1, target="plan"))
    assert approved.status_code == 200 and approved.json()["approvals"]["plan"] == "approved"
    assert approved.json()["approvals"]["fix"] == "pending"


def test_conversation_with_a_plan_is_refused(rig):
    c, _, engine, pid, cid = rig
    assert start(c, pid, cid).status_code == 200
    again = start(c, pid, cid, "refactor-safe")
    assert again.status_code == 409 and "already has a plan" in again.json()["detail"]
    with Session(engine) as s:
        assert len(s.scalars(select(db.PlanVersion)).all()) == 1
    other = c.post(f"/api/projects/{pid}/chat", json={}).json()["id"]
    assert start(c, pid, other, "refactor-safe").status_code == 200


@pytest.mark.parametrize("values", [
    dict(goal="x"),
    dict(goal="x", area="a", extra="b"),
    dict(goal="", area="a"),
    dict(goal="x" * 301, area="a"),
    dict(goal="x", area="a" * 121),
    dict(goal="token ghp_" + "a" * 30, area="a"),
    dict(goal="password=hunter22secret", area="a"),
])
def test_bad_values_refused_and_store_nothing(rig, values):
    c, _, engine, pid, cid = rig
    assert start(c, pid, cid, values=values).status_code == 422
    with Session(engine) as s:
        assert not s.scalars(select(db.Plan)).all()


def test_placeholder_syntax_in_values_stays_literal(rig):
    c, _, _, pid, cid = rig
    assert start(c, pid, cid, values=dict(goal="{area} {__class__} ${x}", area="SECRET-AREA")).status_code == 200
    body = c.get(f"/api/projects/{pid}/chat/{cid}").json()["plan"]["versions"][-1]["body"]
    assert "{area} {__class__} ${x}" in body["objective"] and "{area}" in json.dumps(body["tasks"])


def test_unknown_workflow_unregistered_role_and_unknown_fields(rig, monkeypatch):
    c, app, _, pid, cid = rig
    assert start(c, pid, cid, "nope", values={"goal": "x"}).status_code == 404
    assert c.post(url(pid, cid), json=dict(workflow="fix-with-test", values=VALUES["fix-with-test"],
                                            approve=True)).status_code == 422
    assert c.post(url("missing", cid), json=dict(workflow="fix-with-test", values=VALUES["fix-with-test"])
                  ).status_code == 404
    assert start(c, pid, "missing").status_code == 404
    spec = app.state.active[pid]
    monkeypatch.setitem(app.state.active, pid, spec.model_copy(update={"excluded_roles": ("qa_engineer",)}))
    refused = start(c, pid, cid)
    assert refused.status_code == 422 and "qa_engineer" in refused.json()["detail"]


def test_planning_disabled_and_archived_refused(rig, monkeypatch):
    c, app, _, pid, cid = rig
    spec = app.state.active[pid]
    off = spec.model_copy(update={"permissions": spec.permissions.model_copy(update={"planning": False})})
    monkeypatch.setitem(app.state.active, pid, off)
    assert start(c, pid, cid).status_code == 403
    monkeypatch.setitem(app.state.active, pid, spec)
    row = c.get(f"/api/projects/{pid}/chat/{cid}").json()
    assert c.patch(f"/api/projects/{pid}/chat/{cid}", json=dict(archived=True, revision=row["revision"])).is_success
    assert start(c, pid, cid).status_code == 409


def test_guard(rig):
    c, *_ = rig
    _, _, _, pid, cid = rig
    assert start(c, pid, cid, headers={"origin": "https://evil.test"}).status_code == 403
    assert start(c, pid, cid, headers={"x-void-foundry": "other"}).status_code == 403
    assert c.get("/api/workflows", headers={"origin": "https://evil.test"}).status_code == 403


def test_audit_entry_written_without_values(rig):
    c, _, engine, pid, cid = rig
    assert start(c, pid, cid).status_code == 200
    rows = c.get("/api/audit", params=dict(action="plan.from_workflow")).json()
    assert len(rows) == 1 and rows[0]["project_id"] == pid and rows[0]["subject_type"] == "plan"
    assert rows[0]["data"]["workflow"] == "fix-with-test" and rows[0]["data"]["tasks"] == 3
    assert "Login fails" not in json.dumps(rows[0]["data"])
    assert c.get("/api/audit/verify").json()["ok"] is True


def test_trace_ids_refused_in_templates_at_load(tmp_path):
    for field in ("requirement_ids", "roadmap_ids"):
        data = json.loads((workflows.WORKFLOWS / "fix-with-test.json").read_text())
        data["tasks"][0][field] = ["R-one"]
        with pytest.raises(ValueError, match=f"authority.*{field}"):
            workflows.read_workflow(write(tmp_path, tasks=data["tasks"]))


def test_rejected_plan_gives_422_and_writes_nothing(rig, monkeypatch):
    c, _, engine, pid, cid = rig

    def refuse(*args):
        raise workflows.PlanRejected("task x: unknown requirement ID(s) for this project: R-nope")

    monkeypatch.setattr(workflows, "save_plan", refuse)
    r = start(c, pid, cid)
    assert r.status_code == 422 and "unknown requirement ID" in r.json()["detail"]
    with Session(engine) as s:
        assert not s.scalars(select(db.Plan)).all() and not s.scalars(select(db.PlanVersion)).all()
        assert not s.scalars(select(db.Message).filter_by(route="workflow")).all()
        assert not s.scalars(select(db.AuditLog).filter_by(action="plan.from_workflow")).all()


def test_race_with_another_plan_gives_409_and_writes_nothing(rig, monkeypatch):
    c, _, engine, pid, cid = rig

    def racing(s, project_id, conversation_id, body, message_id):
        # Another request created the plan after the check: the unique constraint fires.
        s.add(db.Plan(project_id=project_id, conversation_id=conversation_id, current_version=0))
        s.add(db.Plan(project_id=project_id, conversation_id=conversation_id, current_version=0))
        s.flush()

    monkeypatch.setattr(workflows, "save_plan", racing)
    lost = start(c, pid, cid)
    assert lost.status_code == 409 and lost.json()["detail"] == "This conversation already has a plan"
    with Session(engine) as s:
        assert not s.scalars(select(db.Plan)).all() and not s.scalars(select(db.PlanVersion)).all()
        assert not s.scalars(select(db.Message).filter_by(route="workflow")).all()
        assert not s.scalars(select(db.AuditLog).filter_by(action="plan.from_workflow")).all()


def test_streaming_conversation_refused(rig, monkeypatch):
    c, app, engine, pid, cid = rig
    monkeypatch.setattr(app.state.runs, "busy", lambda conversation: conversation == cid)
    refused = start(c, pid, cid)
    assert refused.status_code == 409 and "streaming" in refused.json()["detail"]
    with Session(engine) as s:
        assert not s.scalars(select(db.Plan)).all()
