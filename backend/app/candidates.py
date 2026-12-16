"""Read-only evidence comparison for two kept attempts of the same task contract."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import database as db
from .chat import guard
from .gitsafe import GitError
from .local import branch_patch
from .planning import Strict
from .projects import ProjectSpec
from .sessions import SessionError, SessionManager


class Candidate(Strict):
    execution_id: str
    session_id: str
    provider: str
    branch: str
    revision: str
    patch_sha256: str
    validation: Literal["passed", "failed", "missing"]
    review: Literal["passed", "findings", "failed", "missing"]


class Comparison(Strict):
    candidates: tuple[Candidate, Candidate]


def compatible(left: db.TaskExecution, right: db.TaskExecution) -> bool:
    return (left.project_id == right.project_id and left.contract_sha == right.contract_sha
            and left.contract["base_revision"] == right.contract["base_revision"]
            and left.provider != right.provider)


def candidate(session: Session, manager: SessionManager, spec: ProjectSpec,
              execution: db.TaskExecution) -> Candidate:
    sid = (execution.output or {}).get("session_id")
    if not sid:
        raise SessionError("candidate_unavailable", "A candidate has no kept task branch")
    row, ref = manager.kept(sid, execution.project_id)
    if row.execution_id != execution.id or row.provider != execution.provider or not ref.branch:
        raise SessionError("candidate_unavailable", "A candidate has no matching task branch")
    revision, patch = branch_patch(spec.root, row.base_revision, ref.branch)
    validated = session.scalar(select(db.ValidationRun).filter_by(
        execution_id=execution.id, session_id=sid, revision=revision).order_by(db.ValidationRun.attempt.desc()).limit(1))
    reviewed = session.scalar(select(db.ReviewRun).filter_by(
        execution_id=execution.id, session_id=sid, revision=revision).order_by(db.ReviewRun.attempt.desc()).limit(1))
    regressed = (validated.regression and validated.regression["findings"] and
                 not validated.regression["accepted_by"]) if validated else False
    return Candidate(execution_id=execution.id, session_id=sid, provider=row.provider, branch=ref.branch,
                     revision=revision, patch_sha256=patch, review=reviewed.status if reviewed else "missing",
                     validation=("passed" if validated.passed and not regressed else "failed") if validated else "missing")


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}/tasks", dependencies=[Depends(guard)])

    @api.get("/{execution_id}/candidate-comparison")
    def compare(request: Request, project_id: str, execution_id: str,
                other_execution_id: str = Query(min_length=1, max_length=64)) -> Comparison:
        spec = request.app.state.active.get(project_id)
        if spec is None:
            raise HTTPException(404)
        with Session(engine) as session:
            left, right = [session.get(db.TaskExecution, key) for key in (execution_id, other_execution_id)]
            if any(row is None or row.project_id != project_id for row in (left, right)):
                raise HTTPException(404)
            if not compatible(left, right):
                raise HTTPException(409, dict(code="incompatible_candidates",
                                              detail="Candidates must share a task contract and use different providers"))
            try:
                manager = request.app.state.sessions
                return Comparison(candidates=(candidate(session, manager, spec, left),
                                              candidate(session, manager, spec, right)))
            except (SessionError, GitError, OSError, ValueError):
                raise HTTPException(409, dict(code="candidate_unavailable",
                                              detail="Both candidates must have kept task branches")) from None

    return api
