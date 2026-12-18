"""Reusable workflow templates: plan shapes the operator can start a plan from.

A template is a non-authority JSON file (backend/workflows). It holds only the fields of a plan
task plus declared `{placeholder}` slots. Filling is plain, single-pass substitution of
screened operator values; nothing is evaluated. The result is stored as a new, unapproved plan
version through the same helper chat uses, so the operator still approves it as usual.
Nothing in this module schedules or runs work.
"""
import hashlib
import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from . import audit, database as db
from .chat import guard
from .execution import OPERATOR
from .planning import Key, Label, Strict
from .plans import PlanBody, PlanRejected, PlanTask, check_assignments, save_plan
from .secretscan import find_secret

WORKFLOW_MAX = 32768
WORKFLOWS = Path(__file__).resolve().parent.parent / "workflows"
VALUE_CAP = 300
SLOT = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
# Fields that would grant authority or start work. Named so the refusal is unambiguous.
AUTHORITY = {"permissions", "providers", "agent_execution", "execution", "execution_enabled", "roles",
             "role_write", "path_classes", "agent_bindings", "allow_full_access", "mode_ceiling",
             "task_mode", "validation_commands", "validation_profile", "approved", "approvals",
             "apply_changes", "run", "assignment", "provider", "model", "required_approvals",
             "requirement_ids", "roadmap_ids"}  # traceability IDs name project data a template cannot know
TASK_FIELDS = set(PlanTask.model_fields) - {"requirement_ids", "roadmap_ids"}


class Placeholder(Strict):
    label: Label
    max_length: int = Field(default=VALUE_CAP, ge=1, le=VALUE_CAP)


class Workflow(Strict):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    description: str = Field(min_length=1, max_length=300)
    placeholders: dict[Key, Placeholder] = Field(min_length=1, max_length=6)
    objective: str = Field(min_length=1, max_length=2000)
    tasks: tuple[dict, ...] = Field(min_length=1, max_length=12)


def refuse_authority(data: dict):
    """Unknown fields never pass; authority fields are named in the error."""
    bad = set(data) - set(Workflow.model_fields)
    for task in data.get("tasks") or ():
        if isinstance(task, dict):
            bad |= set(task) - TASK_FIELDS
    if bad:
        kind = "authority" if bad & AUTHORITY else "unsupported"
        raise ValueError(f"workflow has {kind} field(s): {', '.join(sorted(bad))}")


def texts(workflow):
    yield workflow.objective
    for task in workflow.tasks:
        yield from (v for v in task.values() if isinstance(v, str))
        yield from (i for v in task.values() if isinstance(v, (list, tuple)) for i in v if isinstance(i, str))


def fill(workflow: Workflow, values: dict[str, str]) -> PlanBody:
    """Plain single-pass substitution: replaced text is never scanned again, so a value such
    as `{goal}` stays literal. Raises ValueError/ValidationError if the result is not a valid plan."""
    def sub(text):
        return SLOT.sub(lambda m: values[m.group(1)], text)

    def walk(value):
        if isinstance(value, str):
            return sub(value)
        if isinstance(value, (list, tuple)):
            return [walk(v) for v in value]
        return value

    tasks = [{k: walk(v) for k, v in task.items()} for task in workflow.tasks]
    return PlanBody(objective=sub(workflow.objective), tasks=tasks)


def read_workflow(path):
    with Path(path).open("rb") as f:
        raw = f.read(WORKFLOW_MAX + 1)
    if len(raw) > WORKFLOW_MAX:
        raise ValueError("workflow file too large")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("workflow must be an object")
    refuse_authority(data)
    workflow = Workflow.model_validate(data)
    if workflow.name != Path(path).stem:
        raise ValueError("workflow name must match its file name")
    declared = set(workflow.placeholders)
    used = {m for text in texts(workflow) for m in SLOT.findall(text)}
    if used - declared:
        raise ValueError(f"workflow uses undeclared placeholder(s): {', '.join(sorted(used - declared))}")
    for text in texts(workflow):
        if find_secret(text):
            raise ValueError("workflow text looks like a credential")
    # Worst case: every value at its cap must still build a valid plan.
    fill(workflow, {k: "x" * p.max_length for k, p in workflow.placeholders.items()})
    return workflow, hashlib.sha256(raw).hexdigest()


def workflows():
    return {w.name: (w, h) for w, h in (read_workflow(p) for p in sorted(WORKFLOWS.glob("*.json")))}


def describe():
    return [dict(name=w.name, description=w.description, hash=h, task_count=len(w.tasks),
                 tasks=[{k: task[k] for k in ("key", "role", "title", "description")} for task in w.tasks],
                 placeholders=[dict(name=k, label=p.label, max_length=p.max_length)
                               for k, p in w.placeholders.items()])
            for w, h in workflows().values()]


def checked_values(workflow: Workflow, given: dict[str, str]):
    if set(given) != set(workflow.placeholders):
        missing = sorted(set(workflow.placeholders) - set(given))
        extra = sorted(set(given) - set(workflow.placeholders))
        raise ValueError("missing value(s): " + ", ".join(missing) if missing
                         else "unknown value(s): " + ", ".join(extra))
    values = {}
    for name, value in given.items():
        limit = workflow.placeholders[name].max_length
        text = " ".join(value.split())
        if not text or len(text) > limit:
            raise ValueError(f"{name} must be 1 to {limit} characters")
        if find_secret(text):
            raise ValueError(f"{name} appears to contain a credential. Remove it and retry")
        values[name] = text
    return values


class FromWorkflow(Strict):
    workflow: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    values: dict[Key, str] = Field(max_length=6)


def router(engine):
    api = APIRouter(prefix="/api", dependencies=[Depends(guard)])

    @api.get("/workflows")
    def listing():
        try:
            return describe()
        except (OSError, ValueError):
            raise HTTPException(422, "A workflow template file is invalid.") from None

    @api.post("/projects/{project_id}/conversations/{cid}/plan/from-workflow")
    def from_workflow(request: Request, project_id: str, cid: str, data: FromWorkflow):
        spec = request.app.state.active.get(project_id)
        if spec is None:
            raise HTTPException(404)
        if not spec.permissions.planning:
            raise HTTPException(403, "Development planning is disabled for this project")
        try:
            chosen = workflows().get(data.workflow)
        except (OSError, ValueError):
            raise HTTPException(422, "A workflow template file is invalid.") from None
        if chosen is None:
            raise HTTPException(404, "Unknown workflow")
        workflow, digest = chosen
        try:
            values = checked_values(workflow, data.values)
            body = check_assignments(fill(workflow, values), dict.fromkeys(spec.team))
        except ValidationError:
            raise HTTPException(422, "Workflow does not make a valid plan") from None
        except (ValueError, PlanRejected) as exc:
            raise HTTPException(422, str(exc)) from None
        with Session(engine) as s:
            row = s.get(db.Conversation, cid)
            if row is None or row.project_id != project_id:
                raise HTTPException(404)
            if row.archived:
                raise HTTPException(409, "Conversation archived")
            if request.app.state.runs.busy(cid):
                raise HTTPException(409, "A response is still streaming")
            # Chat keeps one plan per conversation and changes it only by revising it. Any
            # existing plan counts as pending: a workflow only seeds a conversation that has none.
            if s.scalar(select(db.Plan.id).filter_by(conversation_id=cid)) is not None:
                raise HTTPException(409, "This conversation already has a plan")
            try:
                row.updated_at = db.now()
                number = (s.scalar(select(func.max(db.Message.revision)).filter_by(conversation_id=cid)) or 0) + 1
                reply = db.Message(conversation_id=cid, revision=number, role="system", route="workflow",
                                   content="", request={}, meta=dict(route="workflow", workflow=workflow.name))
                s.add(reply)
                s.flush()
                saved = save_plan(s, project_id, cid, body, reply.id)
                assert saved is not None  # the conversation had no plan, so a version is always stored
                version, changes = saved
                reply.content = (f"Started a plan from the **{workflow.name}** workflow. It awaits your approval; "
                                 "nothing runs until you approve it.")
                reply.meta = dict(route="workflow", workflow=workflow.name,
                                  plan=dict(version=version.version, changes=changes))
                audit.record(s, action="plan.from_workflow", actor=OPERATOR, project_id=project_id,
                             subject_type="plan", subject_id=version.plan_id,
                             data=dict(workflow=workflow.name, hash=digest, version=version.version,
                                       tasks=len(body.tasks)))
                s.commit()
            except PlanRejected as exc:
                s.rollback()  # save_plan refuses before adding anything; nothing is written
                raise HTTPException(422, str(exc)) from None
            except IntegrityError:
                # A concurrent request created the plan between the check and the insert.
                s.rollback()
                raise HTTPException(409, "This conversation already has a plan") from None
            except StaleDataError:
                s.rollback()
                raise HTTPException(409, "Conversation changed") from None
            return dict(version=version.version, changes=changes, message_id=reply.id)

    return api
