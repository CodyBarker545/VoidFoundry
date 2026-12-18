"""Structured development plans proposed by the orchestrator.

Model output is untrusted. Everything here is deterministic: schema validation,
assignment checks against the project's registered team, dependency graph checks,
revision diffs and approval fingerprints. Nothing in this module dispatches work.
"""
import json
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from typing import Annotated

from pydantic import Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import select

from . import database as db
from .planning import Key, Label, Strict
from .scope import normalize, protected, valid_glob

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
Items = Field(min_length=1, max_length=12)

# Roles that coordinate rather than receive assignments.
UNASSIGNABLE = frozenset({"orchestrator"})
# Approvals Void Foundry always requires, whatever the model proposes.
MANDATORY_APPROVALS = (
    "Operator approval of this plan version before any task may be scheduled",
    "Per-task operator approval; any change to a task or its upstream dependencies invalidates it",
    "Separate activation: agent execution needs operator-enabled roles and runs only in disposable workspaces; applying changes is disabled until Milestone D",
)


class PlanTask(Strict):
    key: Key
    role: Key
    title: Label
    description: str = Field(min_length=1, max_length=4000)
    dependencies: tuple[Key, ...] = Field(default=(), max_length=16)
    deliverables: tuple[Line, ...] = Items
    acceptance: tuple[Line, ...] = Items
    validation: tuple[Line, ...] = Items
    # Proposed by the model, narrowed by operator policy at execution. Never widens it.
    write_scope: tuple[str, ...] = Field(default=(), max_length=12)
    read_hints: tuple[str, ...] = Field(default=(), max_length=24)
    # Traceability (C14): IDs of this project's requirements and roadmap items this task serves.
    # Checked against the project when a plan version is saved; never widen any scope or authority.
    requirement_ids: tuple[Annotated[str, StringConstraints(max_length=64)], ...] = Field(default=(), max_length=24)
    roadmap_ids: tuple[Annotated[str, StringConstraints(max_length=64)], ...] = Field(default=(), max_length=24)

    @model_validator(mode="after")
    def paths(self):
        for glob in self.write_scope:
            valid_glob(glob)
            if protected(glob.replace("*", "x")):
                raise ValueError("write scope names a protected path")
        for path in self.read_hints:
            normalize(path)
        return self


class PlanBody(Strict):
    objective: str = Field(min_length=1, max_length=2000)
    tasks: tuple[PlanTask, ...] = Field(min_length=1, max_length=24)
    unresolved_decisions: tuple[Line, ...] = Field(default=(), max_length=12)
    required_approvals: tuple[Line, ...] = Field(default=(), max_length=12)

    @model_validator(mode="after")
    def graph(self):
        nodes = {t.key: t.dependencies for t in self.tasks}
        if len(nodes) != len(self.tasks):
            raise ValueError("duplicate task key")
        for key, edges in nodes.items():
            if len(set(edges)) != len(edges) or set(edges) - nodes.keys() or key in edges:
                raise ValueError("invalid task dependency")
        try:
            TopologicalSorter(nodes).prepare()
        except CycleError as exc:
            raise ValueError("cyclic dependency") from exc
        return self


class PlanPatch(Strict):
    """Revision of the current plan: unchanged tasks are carried over verbatim."""
    objective: str | None = Field(default=None, min_length=1, max_length=2000)
    upsert: tuple[PlanTask, ...] = Field(default=(), max_length=24)
    remove: tuple[Key, ...] = Field(default=(), max_length=24)
    unresolved_decisions: tuple[Line, ...] | None = Field(default=None, max_length=12)
    required_approvals: tuple[Line, ...] | None = Field(default=None, max_length=12)


class PlanRejected(ValueError):
    pass


def check_assignments(body: PlanBody, team: dict) -> PlanBody:
    """Only registered, non-coordinating team members may receive tasks."""
    for task in body.tasks:
        if task.role not in team:
            raise PlanRejected(f"task {task.key}: {task.role} is not registered for this project")
        if task.role in UNASSIGNABLE:
            raise PlanRejected(f"task {task.key}: the orchestrator cannot be assigned work")
    return body


def check_trace_ids(session, project_id, body: PlanBody, before: PlanBody | None = None) -> None:
    """Refuse requirement and roadmap IDs that do not exist in this project. Tasks unchanged from
    the prior version are not re-checked, so an old plan stays editable if a requirement later goes."""
    old = {t.key: t for t in before.tasks} if before else {}
    wanted = [t for t in body.tasks if (t.requirement_ids or t.roadmap_ids) and old.get(t.key) != t]
    if not wanted:
        return
    known = {}
    for name, table in (("requirement", db.RequirementVersion), ("roadmap item", db.RoadmapVersion)):
        row = session.scalar(select(table).filter_by(project_id=project_id).order_by(table.version.desc()).limit(1))
        known[name] = {i.get("key") for i in (row.body.get("items", ()) if row else ())}
    for task in wanted:
        for name, ids in (("requirement", task.requirement_ids), ("roadmap item", task.roadmap_ids)):
            missing = [i for i in ids if i not in known[name]]
            if missing:
                raise PlanRejected(f"task {task.key}: unknown {name} ID(s) for this project: "
                                   + ", ".join(missing[:5]))


def patch_items(current, upsert, remove):
    tasks = {t.key: t for t in current}
    if len({t.key for t in upsert}) != len(upsert) or set(remove) & {t.key for t in upsert}:
        raise PlanRejected("duplicate patch key")
    for key in remove:
        if key not in tasks:
            raise PlanRejected(f"cannot remove unknown task {key}")
        del tasks[key]
    for task in upsert:
        tasks[task.key] = task
    return tasks


def apply_patch(current: PlanBody, patch: PlanPatch) -> PlanBody:
    tasks = patch_items(current.tasks, patch.upsert, patch.remove)
    data = current.model_dump(mode="json")
    data["tasks"] = [t.model_dump(mode="json") for t in tasks.values()]
    if patch.objective is not None:
        data["objective"] = patch.objective
    for field in ("unresolved_decisions", "required_approvals"):
        value = getattr(patch, field)
        if value is not None:
            data[field] = list(value)
    if not data["tasks"]:
        raise PlanRejected("a plan needs at least one task")
    return PlanBody.model_validate(data)


def parse_proposal(kind: str, raw: str, current: PlanBody | None, team: dict) -> PlanBody:
    """Turn a fenced model block into a validated plan or raise PlanRejected."""
    try:
        data = json.loads(raw)
        if kind == "vf-plan-patch":
            if current is None:
                raise PlanRejected("revision proposed but no plan exists")
            body = apply_patch(current, PlanPatch.model_validate(data))
        else:
            body = PlanBody.model_validate(data)
    except PlanRejected:
        raise
    except json.JSONDecodeError:
        raise PlanRejected("plan block is not valid JSON") from None
    except (ValidationError, ValueError) as exc:
        first = exc.errors()[0] if isinstance(exc, ValidationError) else {"msg": str(exc), "loc": ()}
        where = ".".join(str(p) for p in first.get("loc", ()))
        raise PlanRejected(f"plan failed validation{' at ' + where if where else ''}: {first['msg']}"[:300]) from None
    return check_assignments(body, team)


def digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def store_version(session, table, parent, body, changes, *, previous=0, **fields):
    """Append an immutable JSON snapshot and advance its head in one transaction."""
    number = (parent.current_version if parent else previous) or 0
    if parent:
        parent.current_version = number + 1
    version = table(version=number + 1, body=body.model_dump(mode="json"), changes=changes, **fields)
    session.add(version)
    session.flush()
    return version


def save_plan(session, project_id, conversation_id, body, message_id):
    """Store `body` as the next version of the conversation's plan (created on first use).

    Shared by chat proposals and workflow templates. Only appends an immutable version and
    reports which approvals the change invalidates; it never approves or schedules anything.
    Returns (version row, changes) or None when the body equals the current version.
    """
    plan = session.scalar(select(db.Plan).filter_by(conversation_id=conversation_id))
    before = None
    if plan is not None:
        current = session.scalar(select(db.PlanVersion).filter_by(plan_id=plan.id, version=plan.current_version))
        before = PlanBody.model_validate(current.body)
    if before == body:
        return None
    check_trace_ids(session, project_id, body, before)  # before anything is added
    if plan is None:
        plan = db.Plan(project_id=project_id, conversation_id=conversation_id, current_version=0)
        session.add(plan)
        session.flush()
    changes = diff(before, body)
    if before is None:
        changes["invalidated_approvals"] = []
    else:
        prior = session.scalars(select(db.PlanApproval).filter_by(plan_id=plan.id)).all()
        old_state, new_state = approval_state(before, prior), approval_state(body, prior)
        changes["invalidated_approvals"] = [k for k, v in old_state.items()
                                            if v == "approved" and new_state.get(k) != "approved"]
    version = store_version(session, db.PlanVersion, plan, body, changes, plan_id=plan.id, message_id=message_id)
    return version, changes


def fingerprint_state(fingerprint, approved):
    return "approved" if fingerprint in approved else "invalidated" if approved else "pending"


def task_content(task: PlanTask) -> dict:
    """Fingerprinted content. Empty scope fields are omitted so approvals recorded
    before they existed keep their fingerprints."""
    data = task.model_dump(mode="json")
    for name in ("write_scope", "read_hints", "requirement_ids", "roadmap_ids"):
        if not data[name]:
            del data[name]
    return data


def graph_fingerprints(items, content):
    tasks = {t.key: t for t in items}
    order = TopologicalSorter({t.key: t.dependencies for t in items}).static_order()
    result = {}
    for key in order:
        task = tasks[key]
        result[key] = digest([content(task),
                              sorted(result[d] for d in task.dependencies)])
    return result


def fingerprints(body: PlanBody) -> dict[str, str]:
    """Task fingerprint covers its content and every upstream task's fingerprint."""
    result = graph_fingerprints(body.tasks, task_content)
    result["plan"] = digest([body.objective, sorted(result.values()),
                             list(body.unresolved_decisions)])
    return result


def diff(before: PlanBody | None, after: PlanBody) -> dict:
    if before is None:
        return dict(added=[t.key for t in after.tasks], modified=[], removed=[], unchanged=[],
                    affected=[t.key for t in after.tasks], objective_changed=True)
    old = {t.key: t for t in before.tasks}
    new = {t.key: t for t in after.tasks}
    old_fp, new_fp = fingerprints(before), fingerprints(after)
    modified = [k for k in new if k in old and new[k] != old[k]]
    return dict(
        added=[k for k in new if k not in old],
        modified=modified,
        removed=[k for k in old if k not in new],
        unchanged=[k for k in new if k in old and new[k] == old[k] and old_fp[k] == new_fp[k]],
        # Content-identical tasks whose upstream dependency changed.
        affected=[k for k in new if k in old and old_fp[k] != new_fp[k]],
        objective_changed=before.objective != after.objective,
    )


def approval_state(body: PlanBody, approvals) -> dict[str, str]:
    """approved, invalidated (approved earlier, content or upstream changed) or pending."""
    current = fingerprints(body)
    granted: dict[str, set[str]] = {}
    for approval in approvals:
        granted.setdefault(approval.target, set()).add(approval.fingerprint)
    return {target: fingerprint_state(fp, granted.get(target, ()))
            for target, fp in current.items()}
