"""Tasks and Changes API: human controls for supervised execution.

Every mutating route is a human decision from the local UI (origin and header checked).
No route accepts provider output, and none applies a patch to a project.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ConfigDict, Field, JsonValue
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit, database as db
from .chat import guard
from .execution import ACTIVE, ERRORS, OPERATOR, resolve_rows
from .planning import Key, Strict
from .reexecution import ReexecutionError, ReexecutionPreview
from .telemetry import normalize


log = logging.getLogger(__name__)


class Start(Strict):
    conversation_id: str = Field(min_length=1, max_length=64)
    version: int
    tasks: tuple[Key, ...] = Field(default=(), max_length=24)


class Reexecute(Strict):
    model_config = ConfigDict(str_strip_whitespace=False)

    selection_hash: str = Field(strict=True, pattern=r"^[0-9a-fA-F]{64}$")


def reexecution_conflict(exc: ReexecutionError) -> HTTPException:
    detail = dict(code=exc.code, detail=exc.detail)
    if exc.problems:
        detail["problems"] = exc.problems
    return HTTPException(409, detail)


def execution_view(ex, patch=None, events=None):
    from .execution import task_session_failure_text

    contract = ex.contract
    error_text = task_session_failure_text(ex) or ERRORS.get(ex.error)
    data = dict(id=ex.id, run_id=ex.run_id, plan_id=ex.plan_id, plan_version=ex.plan_version,
                task_key=ex.task_key, attempt=ex.attempt, state=ex.state, role=contract["role"],
                title=contract["title"], provider=ex.provider, model=ex.model,
                error=ex.error, error_text=error_text,
                usage=ex.usage, telemetry=normalize(ex.provider, ex.usage), output=ex.output, created_at=ex.created_at, started_at=ex.started_at,
                finished_at=ex.finished_at, base_revision=contract["base_revision"],
                patch=dict(id=patch.id, sha256=patch.sha256, files=len(patch.manifest["files"]),
                           status=patch.status) if patch else None)
    if events is not None:
        data["contract"] = contract
        data["contract_sha"] = ex.contract_sha
        data["events"] = [dict(sequence=e.sequence, kind=e.kind, summary=e.summary, data=e.data,
                               at=e.created_at) for e in events]
    return data


def validation_view(s, execution_id: str):
    """Milestone D record of one task attempt: validation attempts, correction rounds and any
    escalation. Evidence tails only for failing checks, bounded."""
    runs = s.scalars(select(db.ValidationRun).filter_by(execution_id=execution_id)
                     .order_by(db.ValidationRun.attempt)).all()
    if not runs:
        return None
    rounds = s.scalars(select(db.CorrectionRequest).filter_by(execution_id=execution_id)
                       .order_by(db.CorrectionRequest.round)).all()
    escalation = s.scalar(select(db.Escalation).filter_by(execution_id=execution_id)
                          .order_by(db.Escalation.created_at.desc()))
    return dict(
        attempts=[dict(id=r.id, attempt=r.attempt, passed=r.passed, revision=r.revision[:12], seconds=r.seconds,
                       regression=r.regression,
                       patch_lines=r.patch_lines, gate=len(r.gate),
                       checks=[dict(name=c["name"], kind=c["kind"], exit_code=c["exit_code"], total=c["total"],
                                    timed_out=c["timed_out"], missing=c["missing"],
                                    evidence=c["output"][-2000:] if c["exit_code"] != 0 else None)
                               for c in r.checks],
                       failures=[{k: f[k] for k in ("check", "cls", "detail", "test", "route")} for f in r.failures],
                       integrity=[{k: f.get(k) for k in ("rule", "path", "detail", "test")} for f in r.integrity])
                  for r in runs],
        corrections=[dict(round=c.round, reason=c.reason, items=len(c.items)) for c in rounds],
        escalation=dict(id=escalation.id, trigger=escalation.trigger, reason=escalation.reason,
                        options=escalation.package["options"], resolution=escalation.resolution,
                        note=escalation.note, resolved_by=escalation.resolved_by,
                        resolved_at=escalation.resolved_at) if escalation else None)


def run_view(run):
    return dict(id=run.id, plan_id=run.plan_id, plan_version=run.plan_version, state=run.state,
                tasks=run.selection["tasks"], base_revision=run.selection["base_revision"],
                source_run_id=run.selection.get("source_run_id"), detail=run.detail,
                created_at=run.created_at, updated_at=run.updated_at)


LIVE = ("starting", "active")


def session_view(s, row):
    """Live state of an agent session for the run view (C19)."""
    last = s.scalar(select(db.SessionEvent).filter_by(session_id=row.id)
                    .order_by(db.SessionEvent.sequence.desc()).limit(1))
    waiting = s.scalar(select(func.count()).select_from(db.SessionApproval)
                       .filter_by(session_id=row.id, decision=None)) or 0
    return dict(id=row.id, state=row.state, outcome=row.outcome, live=row.state in LIVE, driver=row.driver,
                provider=row.provider, model=row.model, mode=row.mode, turns=row.turns,
                tool_calls=row.tool_calls, denials=row.denials, waiting_approvals=waiting,
                branch=(row.workspace or {}).get("branch"), error=row.error,
                last_event=dict(sequence=last.sequence, kind=last.kind, at=last.created_at) if last else None,
                telemetry=normalize(row.provider, row.usage), created_at=row.created_at, ended_at=row.ended_at)


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}", dependencies=[Depends(guard)])

    def project(request: Request, project_id: str):
        spec = request.app.state.active.get(project_id)
        if not spec:
            raise HTTPException(404)
        return spec

    def record_after_commit(*, action: str, project_id: str, run_id: str,
                            data: dict[str, JsonValue]) -> dict[str, bool]:
        """Return a response flag if the audit append fails after the run action has committed."""
        try:
            audit.record(engine, action=action, actor=OPERATOR, project_id=project_id,
                         subject_type="run", subject_id=run_id, data=data)
        except Exception as exc:
            log.error("audit record failed after commit: action=%s project_id=%s subject_id=%s (%s)",
                      action, project_id, run_id, type(exc).__name__)
            return {"audit_record_failed": True}
        return {}

    def run_response(run_id: str, project_id: str, action: str, **data: JsonValue):
        with Session(engine) as s:
            run = s.get(db.PlanRun, run_id)
            view = run_view(run)
            fields = dict(run_id=run.id, plan_version=run.plan_version, **data)
            if action in ("run.create", "run.reexecute"):
                fields["task_count"] = len(run.selection["tasks"])
        return dict(view, **record_after_commit(action=action, project_id=project_id, run_id=run_id, data=fields))

    def patches_for(s, ids):
        return {p.execution_id: p for p in s.scalars(select(db.Patch).where(db.Patch.execution_id.in_(ids)))}

    @api.get("/tasks")
    def listing(project_id: str, conversation_id: str | None = None, spec=Depends(project)):
        with Session(engine) as s:
            q = select(db.TaskExecution).filter_by(project_id=project_id)
            rq = select(db.PlanRun).filter_by(project_id=project_id)
            if conversation_id:
                plan = s.scalar(select(db.Plan).filter_by(project_id=project_id, conversation_id=conversation_id))
                if plan is None:
                    return dict(executions=[], runs=[], policy=policy(spec))
                q, rq = q.filter_by(plan_id=plan.id), rq.filter_by(plan_id=plan.id)
            rows = s.scalars(q.order_by(db.TaskExecution.created_at.desc()).limit(200)).all()
            runs = s.scalars(rq.order_by(db.PlanRun.created_at.desc()).limit(50)).all()
            plans = {p.id: p.conversation_id for p in s.scalars(select(db.Plan).filter_by(project_id=project_id))}
            patches = patches_for(s, [r.id for r in rows])
            return dict(executions=[dict(execution_view(r, patches.get(r.id)), conversation_id=plans.get(r.plan_id))
                                    for r in rows],
                        runs=[dict(run_view(r), conversation_id=plans.get(r.plan_id)) for r in runs],
                        policy=policy(spec))

    def policy(spec):
        pol = spec.execution
        setup = spec.validation
        review = setup.review_policy() if setup else None
        return dict(agent_execution=spec.permissions.agent_execution, apply_changes=False,
                    roles=list(pol.roles), role_write={r: list(c) for r, c in pol.role_write.items()},
                    path_classes={k: v.model_dump(mode="json") for k, v in pol.path_classes.items()},
                    concurrency=pol.concurrency, max_attempts=pol.max_attempts, timeout=pol.timeout,
                    mode=pol.mode, allow_full_access=pol.allow_full_access,
                    validation_profile=setup.profile.name if setup else None,
                    correction_rounds=setup.correction.max_rounds if setup else None,
                    review_policy=dict(review.model_dump(mode="json"),
                                       review_all=setup.review is not None and review.mode == "on") if review else None)

    @api.get("/tasks/{execution_id}")
    def detail(project_id: str, execution_id: str, spec=Depends(project)):
        with Session(engine) as s:
            ex = s.get(db.TaskExecution, execution_id)
            if ex is None or ex.project_id != project_id:
                raise HTTPException(404)
            events = s.scalars(select(db.TaskEvent).filter_by(execution_id=ex.id)
                               .order_by(db.TaskEvent.sequence)).all()
            return execution_view(ex, s.scalar(select(db.Patch).filter_by(execution_id=ex.id)), events)

    @api.post("/runs", status_code=201)
    def start(request: Request, project_id: str, data: Start, spec=Depends(project)):
        try:
            run_id = request.app.state.executor.create_run(project_id, data.conversation_id, data.version,
                                                          list(data.tasks))
        except LookupError:
            raise HTTPException(404, "No plan in this conversation") from None
        except ValueError as exc:
            problems = exc.args[0] if exc.args and isinstance(exc.args[0], list) else [str(exc)]
            raise HTTPException(409, dict(problems=problems)) from None
        return run_response(run_id, project_id, "run.create", conversation_id=data.conversation_id)

    def own_run(s, project_id, run_id):
        run = s.get(db.PlanRun, run_id)
        if run is None or run.project_id != project_id:
            raise HTTPException(404)
        return run

    @api.get("/runs/{run_id}")
    def run_detail(project_id: str, run_id: str, spec=Depends(project)):
        """Every task of a run with its latest attempt and that attempt's live session (C19)."""
        with Session(engine) as s:
            run = own_run(s, project_id, run_id)
            rows = s.scalars(select(db.TaskExecution).filter_by(run_id=run.id)
                             .order_by(db.TaskExecution.created_at)).all()
            latest, awaiting = resolve_rows(s, sorted(rows, key=lambda r: r.attempt))  # the attempt that stands for each task
            sessions = {a.execution_id: a for a in s.scalars(select(db.AgentSession).where(
                db.AgentSession.execution_id.in_([r.id for r in rows])))} if rows else {}
            patches = patches_for(s, [r.id for r in rows])
            entries = []
            for key in run.selection["tasks"]:
                ex = latest.get(key)
                agent = sessions.get(ex.id) if ex else None
                both = [r for r in rows if r.task_key == key]
                entries.append(dict(task_key=key, execution=execution_view(ex, patches.get(ex.id)) if ex else None,
                                    awaiting_decision=key in awaiting,
                                    # every attempt of a task that has more than one (best of two, or re-runs), with its provider
                                    attempts=[execution_view(r, patches.get(r.id)) for r in both] if len(both) > 1 else [],
                                    session=session_view(s, agent) if agent else None,
                                    validation=validation_view(s, ex.id) if ex else None))
            return dict(run_view(run), entries=entries, concurrency=spec.execution.concurrency,
                        mode=spec.execution.mode)

    @api.get("/sessions/{session_id}/events")
    def session_events(project_id: str, session_id: str, after: int = 0, spec=Depends(project)):
        """A session's timeline, read-only and incremental: events after `after`."""
        with Session(engine) as s:
            row = s.get(db.AgentSession, session_id)
            if row is None or row.project_id != project_id:
                raise HTTPException(404)
            events = s.scalars(select(db.SessionEvent).where(db.SessionEvent.session_id == row.id,
                                                             db.SessionEvent.sequence > max(after, 0))
                               .order_by(db.SessionEvent.sequence).limit(500)).all()
            return dict(session=session_view(s, row),
                        events=[dict(sequence=e.sequence, kind=e.kind, data=e.data, at=e.created_at)
                                for e in events])

    @api.post("/runs/{run_id}/cancel")
    def cancel_run(request: Request, project_id: str, run_id: str, spec=Depends(project)):
        with Session(engine) as s:
            own_run(s, project_id, run_id)
        if not request.app.state.executor.cancel_run(run_id):
            raise HTTPException(409, "Run is not active")
        return run_response(run_id, project_id, "run.cancel")

    @api.post("/runs/{run_id}/resume")
    def resume_run(request: Request, project_id: str, run_id: str, spec=Depends(project)):
        if not spec.permissions.agent_execution:
            raise HTTPException(403, "Agent execution is disabled for this project")
        with Session(engine) as s:
            own_run(s, project_id, run_id)
        if not request.app.state.executor.resume_run(run_id):
            raise HTTPException(409, "Only an interrupted run without another active run can resume")
        return run_response(run_id, project_id, "run.resume")

    def execution_project(spec=Depends(project)):
        if not spec.permissions.agent_execution:
            raise HTTPException(403, "Agent execution is disabled for this project")

    @api.get("/runs/{run_id}/reexecute-preview", dependencies=[Depends(execution_project)])
    def reexecute_preview(request: Request, project_id: str, run_id: str) -> ReexecutionPreview:
        try:
            return request.app.state.executor.preview_reexecution(project_id, run_id)
        except LookupError:
            raise HTTPException(404) from None
        except ReexecutionError as exc:
            raise reexecution_conflict(exc) from None

    @api.post("/runs/{run_id}/reexecute", status_code=201, dependencies=[Depends(execution_project)])
    def reexecute(request: Request, project_id: str, run_id: str, data: Reexecute | None = None):
        try:
            next_id = request.app.state.executor.reexecute_run(
                project_id, run_id, data.selection_hash if data is not None else None)
        except LookupError:
            raise HTTPException(404) from None
        except ReexecutionError as exc:
            raise reexecution_conflict(exc) from None
        return run_response(next_id, project_id, "run.reexecute", source_run_id=run_id)

    @api.post("/tasks/{execution_id}/cancel")
    def cancel_task(request: Request, project_id: str, execution_id: str, spec=Depends(project)):
        with Session(engine) as s:
            ex = s.get(db.TaskExecution, execution_id)
            if ex is None or ex.project_id != project_id:
                raise HTTPException(404)
            if ex.state not in ACTIVE:
                raise HTTPException(409, "Task is not running")
        request.app.state.executor.cancel_execution(execution_id)
        return dict(id=execution_id, cancelling=True)

    @api.get("/changes")
    def changes(project_id: str, spec=Depends(project)):
        with Session(engine) as s:
            rows = s.execute(select(db.Patch, db.TaskExecution).join(
                db.TaskExecution, db.TaskExecution.id == db.Patch.execution_id)
                .where(db.Patch.project_id == project_id)
                .order_by(db.Patch.created_at.desc()).limit(200)).all()
            return dict(apply_enabled=False, apply_note="Applying patches to a project is disabled until Milestone D.",
                        changes=[dict(id=p.id, sha256=p.sha256, status=p.status, base_revision=p.base_revision,
                                      files=p.manifest["files"], unclaimed=p.manifest["unclaimed"],
                                      claimed_unchanged=p.manifest["claimed_unchanged"],
                                      created_at=p.created_at, execution=execution_view(ex))
                                 for p, ex in rows])

    @api.get("/changes/{patch_id}")
    def change(project_id: str, patch_id: str, spec=Depends(project)):
        with Session(engine) as s:
            p = s.get(db.Patch, patch_id)
            if p is None or p.project_id != project_id:
                raise HTTPException(404)
            ex = s.get(db.TaskExecution, p.execution_id)
            return dict(id=p.id, sha256=p.sha256, status=p.status, base_revision=p.base_revision,
                        manifest=p.manifest, diff=p.diff, violations=p.violations, apply_enabled=False,
                        execution=execution_view(ex))

    @api.post("/changes/{patch_id}/apply")
    def apply(project_id: str, patch_id: str, spec=Depends(project)):
        # Deliberately unavailable: authoritative application arrives with Milestone D.
        raise HTTPException(403, "Applying changes is disabled until Milestone D")

    return api
