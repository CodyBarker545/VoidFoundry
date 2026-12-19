"""Re-execution preview and confirmation with synthetic attempts and measured paths."""
import hashlib
import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app.execution import build_contract
from backend.app.plans import PlanBody, digest, fingerprints
from backend.tests.test_execution_core import Fake, plan_reply, rig, run_row, scoped, start


STATES = dict(dependent="completed", failed="failed", overlap="completed", held="blocked", kept="completed")


@pytest.fixture
def source_run(rig):
    role = "gameplay_engineer"
    plan_tasks = [
        scoped("dependent", role, ["failed", "overlap"]),
        scoped("failed", role),
        scoped("overlap", role),
        scoped("held", role, ["failed"]),
        scoped("downstream", role, ["dependent"]),
        scoped("kept", role),
    ]
    with rig.client(Fake([plan_reply(*plan_tasks)])) as c:
        pid, _, _, source_id = start(c, None, keys=[task["key"] for task in reversed(plan_tasks)])
        with Session(rig.engine) as s, s.begin():
            source = s.get(db.PlanRun, source_id)
            source.state = "failed"
            plan = s.get(db.Plan, source.plan_id)
            body = PlanBody.model_validate(s.scalar(select(db.PlanVersion.body).filter_by(
                plan_id=plan.id, version=source.plan_version)))
            prints = fingerprints(body)
            base = source.selection["base_revision"]
            for task in body.tasks:
                if task.key not in STATES:
                    continue  # The failed dependencies kept downstream from being attempted.
                contract = build_contract(c.app.state.active[pid], c.app.state.profiles, plan,
                                          source.plan_version, task, base, prints[task.key]).model_dump(mode="json")
                row = db.TaskExecution(run_id=source.id, project_id=pid, plan_id=plan.id,
                                       plan_version=source.plan_version, task_key=task.key, attempt=1,
                                       state=STATES[task.key], provider="mock", contract=contract,
                                       contract_sha=digest(contract))
                s.add(row)
                s.flush()
                path = {"failed": "src/Shared.py", "kept": "src/kept.py"}.get(task.key, "src/shared.py")
                s.add(db.Patch(execution_id=row.id, project_id=pid, base_revision=base,
                               sha256="0" * 64, manifest={"files": [{"path": path}]},
                               diff="", violations=[]))
        c.app.state.executor.wake.clear()
        yield c, pid, source_id


def snapshot_rows(engine):
    tables = (db.PlanRun, db.TaskExecution, db.Patch, db.TaskEvent, db.Lease)
    with engine.connect() as conn:
        return [conn.execute(select(table.__table__).order_by(table.id)).all() for table in tables]


def test_preview_reports_reasons_and_retained_in_plan_order_without_writes(rig, source_run):
    c, pid, source_id = source_run
    before = snapshot_rows(rig.engine)
    response = c.get(f"/api/projects/{pid}/runs/{source_id}/reexecute-preview")
    assert response.status_code == 200, response.text
    source = run_row(rig.engine, source_id)
    keys = ["dependent", "failed", "overlap", "held", "downstream"]
    with Session(rig.engine) as s:
        pinned = {row.task_key: row.contract_sha for row in s.scalars(
            select(db.TaskExecution).filter_by(run_id=source_id)) if row.task_key in keys}
    payload = dict(source_run_id=source_id, plan_version=source.plan_version,
                   base_revision=source.selection["base_revision"], tasks=keys, contract_hashes=pinned)
    expected_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert response.json() == dict(
        run_id=source_id, plan_version=source.plan_version, base_revision=source.selection["base_revision"],
        selection_hash=expected_hash, retained=["kept"], tasks=[
            dict(key="dependent", reason="dependent", because=["failed", "overlap"]),
            dict(key="failed", reason="failed", because=[]),
            dict(key="overlap", reason="path_overlap", because=["failed", "held"]),
            dict(key="held", reason="failed", because=[]),
            dict(key="downstream", reason="dependent", because=["dependent"]),
        ],
    )
    assert snapshot_rows(rig.engine) == before
    assert not c.app.state.executor.wake.is_set()


@pytest.mark.parametrize("confirm", [True, False], ids=["matching_hash", "no_body"])
@pytest.mark.slow
def test_reexecute_selects_previewed_tasks(rig, source_run, confirm):
    c, pid, source_id = source_run
    url = f"/api/projects/{pid}/runs/{source_id}/reexecute"
    preview = c.get(f"{url}-preview").json()
    arguments = {"json": {"selection_hash": preview["selection_hash"]}} if confirm else {}
    response = c.post(url, **arguments)
    assert response.status_code == 201, response.text
    run = response.json()
    keys = [task["key"] for task in preview["tasks"]]
    assert run["tasks"] == (keys if confirm else list(reversed(keys)))
    assert run["source_run_id"] == source_id
    assert run["plan_version"] == preview["plan_version"]
    assert run["base_revision"] == preview["base_revision"]
    assert list(run_row(rig.engine, run["id"]).selection["retained_executions"]) == preview["retained"]


@pytest.mark.slow
def test_reexecute_rejects_stale_selection_without_creating_run(rig, source_run):
    c, pid, source_id = source_run
    url = f"/api/projects/{pid}/runs/{source_id}/reexecute"
    original = c.get(f"{url}-preview").json()
    with Session(rig.engine) as s, s.begin():
        s.scalar(select(db.TaskExecution).filter_by(run_id=source_id, task_key="kept")).state = "cancelled"
    updated = c.get(f"{url}-preview").json()
    assert updated["selection_hash"] != original["selection_hash"]
    assert updated["tasks"][-1] == dict(key="kept", reason="failed", because=[])
    before = snapshot_rows(rig.engine)
    response = c.post(url, json={"selection_hash": original["selection_hash"]})
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "selection_stale"
    assert snapshot_rows(rig.engine) == before
    assert not c.app.state.executor.wake.is_set()


@pytest.mark.parametrize("value", ["a" * 63, "g" * 64, " " + "a" * 64, 123])
@pytest.mark.slow
def test_reexecute_rejects_malformed_hash(rig, source_run, value):
    c, pid, source_id = source_run
    before = snapshot_rows(rig.engine)
    response = c.post(f"/api/projects/{pid}/runs/{source_id}/reexecute", json={"selection_hash": value})
    assert response.status_code == 422, response.text
    assert snapshot_rows(rig.engine) == before


@pytest.mark.parametrize("code", ["run_state", "run_active", "nothing_to_retry", "stale_run"])
@pytest.mark.slow
def test_preview_conflicts_match_reexecute(rig, source_run, code):
    c, pid, source_id = source_run
    with Session(rig.engine) as s, s.begin():
        source = s.get(db.PlanRun, source_id)
        if code == "run_state":
            source.state = "interrupted"
        elif code == "run_active":
            s.add(db.PlanRun(project_id=pid, plan_id=source.plan_id, plan_version=source.plan_version,
                             state="active", selection=source.selection, requested_by=source.requested_by))
        elif code == "nothing_to_retry":
            for row in s.scalars(select(db.TaskExecution).filter_by(run_id=source_id)):
                row.state = "completed"
        else:
            s.delete(s.scalar(select(db.PlanApproval).filter_by(plan_id=source.plan_id, target="plan")))
    url = f"/api/projects/{pid}/runs/{source_id}/reexecute"
    preview = c.get(f"{url}-preview")
    reexecute = c.post(url)
    assert preview.status_code == reexecute.status_code == 409
    assert preview.json() == reexecute.json()
    assert preview.json()["detail"]["code"] == code
    if code == "stale_run":
        assert preview.json()["detail"]["problems"]


def test_preview_requires_execution_permission_and_an_existing_run(source_run):
    c, pid, source_id = source_run
    runs = f"/api/projects/{pid}/runs"
    assert c.get(f"{runs}/missing/reexecute-preview").status_code == 404
    spec = c.app.state.active[pid]
    disabled = spec.permissions.model_copy(update={"agent_execution": False})
    c.app.state.active[pid] = spec.model_copy(update={"permissions": disabled})
    assert c.get(f"{runs}/{source_id}/reexecute-preview").status_code == 403
