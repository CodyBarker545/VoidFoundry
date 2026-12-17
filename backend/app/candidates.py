"""Evidence comparison, and the operator's pick, for two kept attempts of the same task contract."""
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from . import audit, database as db
from .chat import guard
from .execution import OPERATOR
from .gitsafe import GitError
from .local import branch_patch, branch_tip, revision_patch
from .planning import Strict
from .projects import ProjectSpec
from .sessions import KEPT, SessionError, SessionManager


class Candidate(Strict):
    execution_id: str
    session_id: str
    provider: str
    branch: str
    revision: str
    patch_sha256: str
    validation: Literal["passed", "failed", "missing"]
    review: Literal["passed", "findings", "failed", "missing"]


class Decision(Strict):
    winner_execution_id: str
    decided_at: datetime


class Comparison(Strict):
    candidates: tuple[Candidate, Candidate]
    decision: Decision | None = None


REVISION = r"^[0-9a-f]{40}$"


class DecisionRequest(Strict):
    other_execution_id: str = Field(min_length=1, max_length=64)
    winner_execution_id: str = Field(min_length=1, max_length=64)
    expected_winner_revision: str = Field(pattern=REVISION)
    expected_loser_revision: str = Field(pattern=REVISION)


class Loser(Strict):
    execution_id: str
    session_id: str
    branch: str
    revision: str
    outcome: Literal["discarded"]


class Decided(Strict):
    winner: Candidate
    loser: Loser
    decided_by: str
    decided_at: datetime


def compatible(left: db.TaskExecution, right: db.TaskExecution) -> bool:
    return (left.project_id == right.project_id and left.contract_sha == right.contract_sha
            and left.contract["base_revision"] == right.contract["base_revision"]
            and left.provider != right.provider)


def candidate(session: Session, manager: SessionManager, spec: ProjectSpec,
              execution: db.TaskExecution, decided: db.CandidateDecision | None = None) -> Candidate:
    sid = (execution.output or {}).get("session_id")
    if not sid:
        raise SessionError("candidate_unavailable", "A candidate has no kept task branch")
    recorded = None
    if decided is not None:
        # A decided attempt is read at the revision the decision recorded, whatever its branch is
        # now (the loser's is deleted, the winner's may since have been merged or discarded).
        recorded = {decided.winner_execution_id: decided.winner_revision,
                    decided.loser_execution_id: decided.loser_revision}.get(execution.id)
    if recorded:
        row = manager.row(sid)
        branch = (row.workspace or {}).get("branch") if row else None
        if row is None or row.execution_id != execution.id or not branch:
            raise SessionError("candidate_unavailable", "A candidate has no matching task branch")
        revision = recorded
        patch = revision_patch(spec.root, row.base_revision, revision)
    else:
        row, ref = manager.kept(sid, execution.project_id)
        if row.execution_id != execution.id or row.provider != execution.provider or not ref.branch:
            raise SessionError("candidate_unavailable", "A candidate has no matching task branch")
        branch = ref.branch
        revision, patch = branch_patch(spec.root, row.base_revision, branch)
    validated = session.scalar(select(db.ValidationRun).filter_by(
        execution_id=execution.id, session_id=sid, revision=revision).order_by(db.ValidationRun.attempt.desc()).limit(1))
    reviewed = session.scalar(select(db.ReviewRun).filter_by(
        execution_id=execution.id, session_id=sid, revision=revision).order_by(db.ReviewRun.attempt.desc()).limit(1))
    regressed = (validated.regression and validated.regression["findings"] and
                 not validated.regression["accepted_by"]) if validated else False
    return Candidate(execution_id=execution.id, session_id=sid, provider=row.provider, branch=branch,
                     revision=revision, patch_sha256=patch, review=reviewed.status if reviewed else "missing",
                     validation=("passed" if validated.passed and not regressed else "failed") if validated else "missing")


def decision_for(session: Session, *ids: str) -> db.CandidateDecision | None:
    return session.scalar(select(db.CandidateDecision).where(or_(
        db.CandidateDecision.winner_execution_id.in_(ids), db.CandidateDecision.loser_execution_id.in_(ids))).limit(1))


def stale(changed: list[str]) -> HTTPException:
    return refuse(409, "stale_revision", "A branch moved since you looked; nothing was changed", changed=changed)


def stored(session: Session, manager: SessionManager, spec: ProjectSpec, winner_row: db.TaskExecution,
           loser_row: db.TaskExecution, found: db.CandidateDecision) -> Decided:
    """An identical repeat: the recorded decision, read at the recorded revisions (so it still
    answers after the winner was merged or discarded)."""
    winner, loser = (candidate(session, manager, spec, winner_row, found),
                     candidate(session, manager, spec, loser_row, found))
    return Decided(winner=winner, loser=Loser(execution_id=loser.execution_id, session_id=loser.session_id,
                                              branch=loser.branch, revision=loser.revision, outcome="discarded"),
                   decided_by=found.decided_by, decided_at=utc(found.created_at))


def half_decided(manager: SessionManager, spec: ProjectSpec, execution: db.TaskExecution) -> bool:
    """The attempt's session still waits for review but its branch is gone: a decision deleted it
    and then failed to record."""
    row = manager.row((execution.output or {}).get("session_id") or "")
    branch = (row.workspace or {}).get("branch") if row else None
    try:
        return bool(row and branch and row.outcome in KEPT and branch_tip(spec.root, branch) is None)
    except (GitError, OSError, ValueError):
        return False


def pending(session: Session, manager: SessionManager, spec: ProjectSpec,
            left: db.TaskExecution, right: db.TaskExecution) -> dict | None:
    """What repeats an interrupted decision, or None when it is ambiguous. Exactly one attempt must
    have lost its branch (the loser); the other must still have one (the winner, at its tip). The
    loser's revision is the one its latest validation evidence names: a decision needs passing
    evidence at the tip, so that is the revision the operator decided on."""
    gone = [row for row in (left, right) if half_decided(manager, spec, row)]
    if len(gone) != 1:
        return None
    loser = gone[0]
    winner = right if loser is left else left
    try:
        sid = (winner.output or {}).get("session_id") or ""
        row = manager.row(sid)
        branch = (row.workspace or {}).get("branch") if row else None
        tip = branch_tip(spec.root, branch) if branch and row.outcome in KEPT else None
    except (GitError, OSError, ValueError):
        return None
    evidence = session.scalar(select(db.ValidationRun).filter_by(
        execution_id=loser.id, session_id=(loser.output or {}).get("session_id")).order_by(
        db.ValidationRun.attempt.desc()).limit(1))
    if not tip or evidence is None:
        return None
    return dict(winner_execution_id=winner.id, loser_execution_id=loser.id,
                expected_winner_revision=tip, expected_loser_revision=evidence.revision)


def utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def refuse(status: int, code: str, detail: str, **extra) -> HTTPException:
    return HTTPException(status, dict(code=code, detail=detail, **extra))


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
            manager = request.app.state.sessions
            found = decision_for(session, left.id, right.id)
            try:
                decision = Decision(winner_execution_id=found.winner_execution_id,
                                    decided_at=utc(found.created_at)) if found else None
                return Comparison(candidates=(candidate(session, manager, spec, left, found),
                                              candidate(session, manager, spec, right, found)),
                                  decision=decision)
            except (SessionError, GitError, OSError, ValueError):
                if found is None and any(half_decided(manager, spec, row) for row in (left, right)):
                    extra = pending(session, manager, spec, left, right)
                    raise refuse(409, "decision_incomplete",
                                 "A decision deleted one branch but did not finish recording; "
                                 "repeat the same decision to complete it",
                                 **(dict(pending=extra) if extra else {})) from None
                raise HTTPException(409, dict(code="candidate_unavailable",
                                              detail="Both candidates must have kept task branches")) from None

    @api.post("/{execution_id}/candidate-decision")
    def decide(request: Request, project_id: str, execution_id: str, body: DecisionRequest) -> Decided:
        """Keep the winner and discard the loser. One lock, the one merges take: nothing can merge
        or discard either branch between the checks and the compare-and-swap delete."""
        spec = request.app.state.active.get(project_id)
        if spec is None:
            raise HTTPException(404)
        other_id, winner_id = body.other_execution_id, body.winner_execution_id
        if other_id == execution_id or winner_id not in (execution_id, other_id):
            raise HTTPException(422, "The winner must be one of two different attempts")
        loser_id = other_id if winner_id == execution_id else execution_id
        manager = request.app.state.sessions
        with manager.merge_lock, Session(engine) as session:
            rows = {key: session.get(db.TaskExecution, key) for key in (winner_id, loser_id)}
            if any(row is None or row.project_id != project_id for row in rows.values()):
                raise HTTPException(404)
            winner_row, loser_row = rows[winner_id], rows[loser_id]
            found = decision_for(session, winner_id, loser_id)
            try:
                if found is not None:
                    if ((found.winner_execution_id, found.loser_execution_id) != (winner_id, loser_id)
                            or (found.winner_revision, found.loser_revision) !=
                            (body.expected_winner_revision, body.expected_loser_revision)):
                        raise refuse(409, "already_decided", "A different decision was already recorded for these attempts")
                    return stored(session, manager, spec, winner_row, loser_row, found)
                if not compatible(winner_row, loser_row):
                    raise refuse(409, "incompatible_candidates",
                                 "Candidates must share a task contract and use different providers")
                winner = candidate(session, manager, spec, winner_row)
                # An earlier call may have deleted the loser branch and failed to record: a repeat of
                # the same request (the loser at the revision it names) completes it.
                resumed = half_decided(manager, spec, loser_row)
                loser = candidate(session, manager, spec, loser_row,
                                  db.CandidateDecision(winner_execution_id="", loser_execution_id=loser_id,
                                                       winner_revision="", loser_revision=body.expected_loser_revision)
                                  if resumed else None)
            except (SessionError, GitError, OSError, ValueError):
                raise refuse(409, "candidate_unavailable", "Both candidates must have kept task branches") from None
            # Both tips are compared first: a moved branch is stale_revision whatever evidence it has.
            changed = [name for name, seen, expected in (
                ("winner", winner.revision, body.expected_winner_revision),
                ("loser", loser.revision, body.expected_loser_revision)) if seen != expected]
            if changed:
                raise stale(changed)
            if any(c.validation != "passed" or c.review == "failed" for c in (winner, loser)):
                raise refuse(409, "candidate_not_validated",
                             "Both candidates need passing validation and no failed review at their current tips")
            written = {}

            def record(writer: Session):
                row = db.CandidateDecision(project_id=project_id, winner_execution_id=winner_id,
                                           loser_execution_id=loser_id, winner_revision=winner.revision,
                                           loser_revision=loser.revision, decided_by=OPERATOR)
                writer.add(row)
                writer.flush()
                audit.record(writer, action="candidate.decide", actor=OPERATOR, project_id=project_id,
                             subject_type="candidate_decision", subject_id=row.id,
                             data=dict(winner_execution_id=winner_id, loser_execution_id=loser_id,
                                       winner_revision=winner.revision, loser_revision=loser.revision,
                                       outcome="discarded"))
                written["at"] = utc(row.created_at)

            try:
                manager.discard_loser(loser.session_id, project_id, loser.revision, record,
                                      verify=(winner.branch, winner.revision), already_deleted=resumed)
            except SessionError as exc:
                if exc.code == "stale_revision":
                    # The atomic delete refused: say which branch is no longer at the revision seen.
                    now = [name for name, c in (("winner", winner), ("loser", loser))
                           if branch_tip(spec.root, c.branch) != c.revision]
                    raise stale(now or ["loser"]) from None
                if exc.code == "decision_record_failed":
                    raise refuse(500, exc.code, exc.detail) from None
                raise refuse(409, "candidate_unavailable", "Both candidates must have kept task branches") from None
            return Decided(winner=winner, loser=Loser(execution_id=loser_id, session_id=loser.session_id,
                                                       branch=loser.branch, revision=loser.revision,
                                                       outcome="discarded"),
                           decided_by=OPERATOR, decided_at=written["at"])

    return api
