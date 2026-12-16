"""Local-mode branch actions (Milestone C24): review, merge, discard, integration branch.

Every route is a human decision from the local UI: the same origin and header guard as the
Tasks API. Nothing here pushes. Merging runs `git merge --no-ff` only on these explicit
requests, stops on conflicts and reports them; review-gate findings need `confirm`.
"""
from graphlib import TopologicalSorter

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .telemetry import normalize
from . import database as db
from .chat import guard
from .gitsafe import GitError, git
from .planning import Strict
from .plans import PlanBody
from .sessions import SessionError


class MergeRequest(Strict):
    target: str | None = Field(default=None, max_length=100)
    confirm: bool = False


class IntegrateRequest(Strict):
    confirm: bool = False


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}", dependencies=[Depends(guard)])

    def project(request: Request, project_id: str):
        spec = request.app.state.active.get(project_id)
        if not spec:
            raise HTTPException(404)
        if not spec.permissions.agent_execution or spec.execution.mode != "local":
            raise HTTPException(409, "Branch actions need agent execution in local mode")
        return spec

    def fail(exc):
        if isinstance(exc, SessionError):
            raise HTTPException(409, dict(code=exc.code, detail=exc.detail)) from None
        code = ("dirty_target" if "uncommitted" in str(exc) else
                "exists" if "already exists" in str(exc) else "git")
        raise HTTPException(409, dict(code=code)) from None  # never echo Git output

    @api.get("/branches")
    def targets(project_id: str, spec=Depends(project)):
        """Merge targets: the project's own branches (Void Foundry's vf/ branches excluded)."""
        current = git(["symbolic-ref", "-q", "--short", "HEAD"], cwd=spec.root, check=False).strip() or None
        names = [n for n in git(["for-each-ref", "--format=%(refname:short)", "refs/heads/"], cwd=spec.root).split()
                 if not n.startswith("vf/")]
        return dict(current=current, branches=names[:200])

    @api.get("/sessions/{session_id}/review")
    def review(request: Request, project_id: str, session_id: str, spec=Depends(project)):
        manager = request.app.state.sessions
        row = manager.row(session_id)
        if row is None or row.project_id != project_id:
            raise HTTPException(404)
        with Session(engine) as s:
            last = s.scalar(select(db.SessionEvent).filter_by(session_id=session_id, kind="checkpoint.created")
                            .order_by(db.SessionEvent.sequence.desc()).limit(1))
        return dict(session_id=session_id, outcome=row.outcome, state=row.state,
                    branch=(row.workspace or {}).get("branch"), base_revision=row.base_revision,
                    files=last.data.get("files") if last else 0,
                    findings=last.data.get("violations", []) if last else [],
                    provider=row.provider, telemetry=normalize(row.provider, row.usage))

    @api.post("/sessions/{session_id}/merge")
    def merge(request: Request, project_id: str, session_id: str, data: MergeRequest, spec=Depends(project)):
        try:
            target = data.target or git(["symbolic-ref", "--short", "HEAD"], cwd=spec.root).strip()
            return request.app.state.sessions.merge(session_id, project_id, spec.root, target, confirm=data.confirm)
        except (SessionError, GitError, ValueError, PermissionError) as exc:
            fail(exc)

    @api.post("/sessions/{session_id}/discard")
    def discard(request: Request, project_id: str, session_id: str, spec=Depends(project)):
        try:
            request.app.state.sessions.discard_branch(session_id, project_id)
        except (SessionError, GitError, OSError) as exc:
            fail(exc)
        return dict(session_id=session_id, outcome="discarded")

    @api.post("/runs/{run_id}/integrate")
    def integrate(request: Request, project_id: str, run_id: str, data: IntegrateRequest, spec=Depends(project)):
        with Session(engine) as s:
            run = s.get(db.PlanRun, run_id)
            if run is None or run.project_id != project_id:
                raise HTTPException(404)
            body = PlanBody.model_validate(s.scalar(select(db.PlanVersion.body).filter_by(
                plan_id=run.plan_id, version=run.plan_version)))
            selected = set(run.selection["tasks"])
            deps = {t.key: [d for d in t.dependencies if d in selected] for t in body.tasks if t.key in selected}
            rows = s.scalars(select(db.TaskExecution).filter_by(run_id=run_id)
                             .order_by(db.TaskExecution.attempt)).all()
            latest = {r.task_key: r for r in rows}
            sids = []
            for key in TopologicalSorter(deps).static_order():
                ex = latest.get(key)
                output = (ex.output or {}) if ex else {}
                if ex is None or ex.state != "completed" or output.get("status") not in ("proposed", "blocked"):
                    continue  # nothing to merge for this task
                sids.append(output["session_id"])
        if not sids:
            raise HTTPException(409, dict(code="empty"))
        try:
            return request.app.state.sessions.integrate(project_id, spec.root, f"vf/run-{run_id}",
                                                        run.selection["base_revision"], sids, confirm=data.confirm)
        except (SessionError, GitError, ValueError, PermissionError) as exc:
            fail(exc)

    return api
