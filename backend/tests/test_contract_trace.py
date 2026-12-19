"""T-BE-32: contracts carry the approved team version, the profile hash and requirement/roadmap IDs.

Synthetic data and mock adapters only (VF_MODEL_CALL_BUDGET stays 0).
"""
import json
from uuid import uuid4
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import execution as ex
from backend.app import plans, teams, workflows
from backend.app.plans import PlanBody, PlanRejected, PlanTask, fingerprints, task_content
from backend.app.profiles import profiles as load_profiles
from backend.tests.test_execution_core import POLICY, scoped
from backend.app import projects

OLD_PLAN = dict(objective="o", tasks=[
    dict(key="a", role="gameplay_engineer", title="A", description="d", deliverables=["x"],
         acceptance=["y"], validation=["z"]),
    dict(key="b", role="qa_engineer", title="B", description="d", dependencies=["a"], deliverables=["x"],
         acceptance=["y"], validation=["z"], write_scope=["tests/**"], read_hints=["src/a.py"]),
])


def spec(tmp_path):
    return projects.ProjectSpec(
        name="Synthetic", root=tmp_path, marker="README.md", default=True, profiles=("gameplay_engineer",),
        permissions=dict(conversation=True, planning=True, agent_execution=True, providers=["mock"]),
        execution=dict(POLICY), preferences={"orchestrator": {"provider": "mock"}})


# Computed with plans.py from main e8c0811, before the trace fields existed. They must never change.
PINNED = {"a": "9ff083f77ab574fd72632062c3850dbb207d2393dd4cd1faa4d4eecf4446643a",
          "b": "5382eedb1c11115e14743c84845e0e6f62efe7d1952995a70f3f4045ee79c5b6",
          "plan": "37009ffd5a908a585b85c6fb5d46c95c937c764d2df026eed3c25aeb69d651bf"}


def test_existing_plan_fingerprints_are_unchanged():
    assert fingerprints(PlanBody.model_validate(OLD_PLAN)) == PINNED


def test_old_plan_fingerprints_do_not_include_empty_trace_fields():
    body = PlanBody.model_validate(OLD_PLAN)
    for task in body.tasks:
        content = task_content(task)
        assert "requirement_ids" not in content and "roadmap_ids" not in content
    legacy = {t.key: {k: v for k, v in t.model_dump(mode="json").items()
                      if k not in ("requirement_ids", "roadmap_ids") and (v or k not in ("write_scope", "read_hints"))}
              for t in body.tasks}
    assert {t.key: task_content(t) for t in body.tasks} == legacy
    # The fingerprint is a pure function of that content, so it equals the pre-change value.
    assert plans.graph_fingerprints(body.tasks, lambda t: legacy[t.key])["b"] == fingerprints(body)["b"]


def test_trace_ids_change_the_fingerprint_for_new_plans():
    old = PlanBody.model_validate(OLD_PLAN)
    data = json.loads(json.dumps(OLD_PLAN))
    data["tasks"][0]["requirement_ids"] = ["R-one"]
    new = PlanBody.model_validate(data)
    assert fingerprints(new)["a"] != fingerprints(old)["a"]
    assert fingerprints(new)["b"] != fingerprints(old)["b"]  # downstream follows
    assert task_content(new.tasks[0])["requirement_ids"] == ["R-one"]


def test_plan_task_caps_trace_ids():
    base = OLD_PLAN["tasks"][0]
    with pytest.raises(ValidationError):
        PlanTask.model_validate(dict(base, requirement_ids=[f"R-{i}" for i in range(25)]))
    with pytest.raises(ValidationError):
        PlanTask.model_validate(dict(base, roadmap_ids=["x" * 65]))


def test_templates_cannot_set_trace_ids():
    data = dict(name="t", description="d", objective="o", placeholders={}, tasks=[
        dict(key="a", role="gameplay_engineer", title="A", description="d", requirement_ids=["R-one"])])
    with pytest.raises(ValueError, match="authority.*requirement_ids"):
        workflows.refuse_authority(data)


def project_with(engine, requirements=("R-one",), roadmap=("m1",)):
    with Session(engine) as s:
        project = db.Project(name="Synthetic", path=f"/synthetic/{uuid4()}")
        s.add(project)
        s.flush()
        conv = db.Conversation(project_id=project.id, title="c")
        s.add(conv)
        s.flush()
        if requirements is not None:
            s.add(db.RequirementVersion(project_id=project.id, version=1, changes=[], fingerprints={},
                                        body=dict(items=[dict(key=k) for k in requirements])))
        if roadmap is not None:
            s.add(db.RoadmapVersion(project_id=project.id, version=1, changes=[], fingerprints={},
                                    body=dict(items=[dict(key=k) for k in roadmap])))
        s.commit()
        return project.id, conv.id


def traced(**ids):
    data = json.loads(json.dumps(OLD_PLAN))
    data["tasks"][0].update(ids)
    return PlanBody.model_validate(data)


def test_save_plan_refuses_unknown_ids_and_accepts_known(schema_engine):
    pid, cid = project_with(schema_engine)
    with Session(schema_engine) as s:
        with pytest.raises(PlanRejected, match="unknown requirement ID.*R-missing"):
            plans.save_plan(s, pid, cid, traced(requirement_ids=["R-one", "R-missing"]), None)
        with pytest.raises(PlanRejected, match="unknown roadmap item ID.*nope"):
            plans.save_plan(s, pid, cid, traced(roadmap_ids=["nope"]), None)
        assert plans.save_plan(s, pid, cid, traced(requirement_ids=["R-one"], roadmap_ids=["m1"]), None)
        # A plan without IDs needs no requirements at all.
    pid2, cid2 = project_with(schema_engine, None, None)
    with Session(schema_engine) as s:
        assert plans.save_plan(s, pid2, cid2, PlanBody.model_validate(OLD_PLAN), None)
        with pytest.raises(PlanRejected):
            plans.save_plan(s, pid2, cid2, traced(requirement_ids=["R-one"]), None)


def test_ids_of_another_project_are_refused(schema_engine):
    project_with(schema_engine, ("R-theirs",), ("theirs",))
    pid, cid = project_with(schema_engine)
    with Session(schema_engine) as s:
        with pytest.raises(PlanRejected):
            plans.save_plan(s, pid, cid, traced(requirement_ids=["R-theirs"]), None)


def test_unchanged_task_is_not_rechecked(schema_engine):
    pid, cid = project_with(schema_engine)
    with Session(schema_engine) as s:
        plans.save_plan(s, pid, cid, traced(requirement_ids=["R-one"]), None)
        s.commit()
        row = s.query(db.RequirementVersion).one()
        row.body = dict(items=[dict(key="R-other")])  # the requirement later disappears
        data = traced(requirement_ids=["R-one"]).model_dump(mode="json")
        data["objective"] = "changed objective"
        assert plans.save_plan(s, pid, cid, PlanBody.model_validate(data), None)


def test_contract_carries_trace_fields(tmp_path):
    profs = load_profiles()
    body = traced(requirement_ids=["R-one"], roadmap_ids=["m1"])
    plan = SimpleNamespace(project_id="proj", id="plan-1")
    prints = fingerprints(body)
    c = ex.build_contract(spec(tmp_path), profs, plan, 1, body.tasks[0], "a" * 40, prints["a"], 4)
    assert (c.team_version, c.requirement_ids, c.roadmap_ids) == (4, ("R-one",), ("m1",))
    assert c.profile_hash == ex.profile_hash(profs["gameplay_engineer"]) != c.profile_version
    plain = ex.build_contract(spec(tmp_path), profs, plan, 1, body.tasks[1], "a" * 40, prints["b"])
    assert plain.team_version is None and plain.requirement_ids == () and plain.roadmap_ids == ()


def test_old_stored_contract_still_validates_and_keeps_digest(tmp_path):
    profs = load_profiles()
    body = PlanBody.model_validate(OLD_PLAN)
    plan = SimpleNamespace(project_id="proj", id="plan-1")
    c = ex.build_contract(spec(tmp_path), profs, plan, 1, body.tasks[0], "a" * 40, fingerprints(body)["a"])
    stored = {k: v for k, v in c.model_dump(mode="json").items() if k not in ex.TRACE_FIELDS}
    again = ex.TaskContract.model_validate(stored)  # a row written before these fields existed
    assert again.schema_version == "1"
    assert (again.team_version, again.profile_hash, again.requirement_ids, again.roadmap_ids) == (None, None, (), ())
    assert ex.digest(stored) == ex.digest(json.loads(json.dumps(stored)))  # stored digest is of the stored dict


def test_approved_team_version_follows_operator_approval(schema_engine):
    pid, _ = project_with(schema_engine)
    with Session(schema_engine) as s:
        assert teams.approved_team_version(s, pid) is None
        for v in (1, 2):
            s.add(db.TeamVersion(project_id=pid, version=v, changes=[], fingerprints={"k": str(v)},
                                 body=dict(items=[dict(key="orchestrator")])))
        s.flush()
        rows = {r.version: r for r in s.query(db.TeamVersion)}
        s.add(db.ConfigurationApproval(project_id=pid, target="team", decision="approved",
                                       fingerprint=plans.digest([pid, "team", rows[1].body, rows[1].fingerprints])))
        s.flush()
        assert teams.approved_team_version(s, pid) == 1  # version 2 is only proposed
        s.add(db.ConfigurationApproval(project_id=pid, target="team", decision="approved",
                                       fingerprint=plans.digest([pid, "team", rows[2].body, rows[2].fingerprints])))
        s.flush()
        assert teams.approved_team_version(s, pid) == 2


def test_latest_team_decision_wins(schema_engine):
    from datetime import datetime, timedelta
    pid, _ = project_with(schema_engine)
    t0 = datetime(2026, 1, 1)
    with Session(schema_engine) as s:
        s.add(db.TeamVersion(project_id=pid, version=1, changes=[], fingerprints={"k": "1"},
                             body=dict(items=[dict(key="orchestrator")])))
        s.flush()
        row = s.query(db.TeamVersion).one()
        fp = plans.digest([pid, "team", row.body, row.fingerprints])
        s.add(db.ConfigurationApproval(project_id=pid, target="team", decision="approved", fingerprint=fp,
                                       created_at=t0))
        s.flush()
        assert teams.approved_team_version(s, pid) == 1
        s.add(db.ConfigurationApproval(project_id=pid, target="team", decision="rejected", fingerprint=fp,
                                       created_at=t0 + timedelta(seconds=1)))
        s.flush()
        assert teams.approved_team_version(s, pid) is None  # approved, then rejected: does not count


# ---- re-execution pinning (C12): the refusal names what changed
from backend.tests.test_execution_core import rig  # noqa: E402,F401
from backend.tests.test_reexecute_preview import source_run  # noqa: E402,F401


def rewrite_contracts(engine, run_id, change):
    with Session(engine) as s, s.begin():
        for row in s.scalars(
                select(db.TaskExecution).filter_by(run_id=run_id)):
            contract = change(dict(row.contract))
            row.contract = contract
            row.contract_sha = plans.digest(contract)


def preview(c, pid, run_id):
    return c.get(f"/api/projects/{pid}/runs/{run_id}/reexecute-preview")


@pytest.mark.slow
def test_reexecution_ignores_trace_fields_missing_from_an_old_contract(rig, source_run):
    c, pid, run_id = source_run
    rewrite_contracts(rig.engine, run_id, lambda d: {k: v for k, v in d.items() if k not in ex.TRACE_FIELDS})
    assert preview(c, pid, run_id).status_code == 200


@pytest.mark.slow
def test_reexecution_refused_when_the_approved_team_version_changed(rig, source_run):
    c, pid, run_id = source_run
    assert preview(c, pid, run_id).status_code == 200  # stored contracts say team_version None
    with Session(rig.engine) as s, s.begin():
        body, prints = dict(items=[dict(key="orchestrator")]), {"k": "1"}
        s.add(db.TeamVersion(project_id=pid, version=1, changes=[], fingerprints=prints, body=body))
        s.add(db.ConfigurationApproval(project_id=pid, target="team", decision="approved",
                                       fingerprint=plans.digest([pid, "team", body, prints])))
    refused = preview(c, pid, run_id)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["detail"] == "The approved team version changed from none to 1 since this task ran"


@pytest.mark.slow
def test_reexecution_refused_when_the_profile_changed(rig, source_run):
    c, pid, run_id = source_run
    rewrite_contracts(rig.engine, run_id, lambda d: dict(d, profile_hash="0" * 64))
    refused = preview(c, pid, run_id)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["detail"] == "The role's profile changed since this task ran"
