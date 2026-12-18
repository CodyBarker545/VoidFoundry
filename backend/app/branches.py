"""Local-mode branch actions (Milestone C24): review, merge, discard, integration branch.

Every route is a human decision from the local UI: the same origin and header guard as the
Tasks API. Nothing here pushes. Merging runs `git merge --no-ff` only on these explicit
requests, stops on conflicts and reports them; review-gate findings need `confirm`.

Change approval (Milestone D): the operator approves a kept branch exactly as shown (the patch
hash from GET review must still be current) or revokes the approval. The request carries only
the patch hash and the merge target; no route accepts provider output. For projects with a
`validation` section, merge and integrate need a current approval (409, code `approval_missing`,
`approval_stale` with the changed fields, or `approval_revoked`); other projects keep the
confirm-on-blocked behaviour.
"""
from graphlib import TopologicalSorter
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session

from .telemetry import normalize
from . import audit, database as db
from .chat import guard
from .execution import OPERATOR, resolve_rows
from .gitsafe import GitError, git
from . import local as localmode
from .local import NotRestored
from .planning import Strict
from .plans import PlanBody
from .sessions import SessionError


log = logging.getLogger(__name__)


class MergeRequest(Strict):
    target: str | None = Field(default=None, max_length=100)
    confirm: bool = False


class IntegrateRequest(Strict):
    confirm: bool = False


class ResolveEscalation(Strict):
    """The operator's decision on an escalation. Only this human route resolves one."""
    decision: Literal["accept_and_hold", "discard", "resume_with_note"]
    note: str | None = Field(default=None, max_length=2000)


class ManualReviewRequest(Strict):
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    # Optional reviewer choice; it must be a permitted, available provider (checked in the manager).
    provider: Literal["claude", "codex"] | None = None


class ValidateBranch(Strict):
    revision: str = Field(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")


class ValidationOverrideRequest(Strict):
    revision: str = Field(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")
    reason: str = Field(min_length=1, max_length=500)


class ApproveChange(Strict):
    patch_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    target: str | None = Field(default=None, max_length=100)


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}", dependencies=[Depends(guard)])

    def record_after_commit(*, action: str, project_id: str, subject_type: str, subject_id: str,
                            data: dict[str, JsonValue]) -> dict[str, bool]:
        """Return a response flag if the audit append fails after the action has committed."""
        try:
            audit.record(engine, action=action, actor=OPERATOR, project_id=project_id,
                         subject_type=subject_type, subject_id=subject_id, data=data)
        except Exception as exc:
            log.error("audit record failed after commit: action=%s project_id=%s subject_id=%s (%s)",
                      action, project_id, subject_id, type(exc).__name__)
            return {"audit_record_failed": True}
        return {}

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
        code = ("not_restored" if isinstance(exc, NotRestored) else
                "dirty_target" if "uncommitted" in str(exc) else
                "exists" if "already exists" in str(exc) else "git")
        raise HTTPException(409, dict(code=code)) from None  # never echo Git output

    @api.get("/branches")
    def targets(project_id: str, spec=Depends(project)):
        """Merge targets: the project's own branches (Void Foundry's vf/ branches excluded)."""
        current = git(["symbolic-ref", "-q", "--short", "HEAD"], cwd=spec.root, check=False).strip() or None
        names = [n for n in git(["for-each-ref", "--format=%(refname:short)", "refs/heads/"], cwd=spec.root).split()
                 if not n.startswith("vf/")]
        return dict(current=current, branches=names[:200])

    def current_target(spec):
        return git(["symbolic-ref", "-q", "--short", "HEAD"], cwd=spec.root, check=False).strip() or None

    def approval_view(request, project_id, session_id, spec):
        """Additive (Milestone D): None unless the branch waits for review."""
        try:
            state = request.app.state.sessions.approval_state(
                session_id, project_id, spec, request.app.state.profiles, current_target(spec))
        except (SessionError, GitError, ValueError):
            return None
        current = state["current"]
        return dict(required=spec.validation is not None, state=state["state"], stale=state["stale"],
                    patch_sha256=current["patch_sha256"], revision=current["revision"], target=current["target"],
                    approved=state["approved"])

    def validation_view(request, session_id, spec):
        """Additive (T-BE-34): evidence for the workbench branch's current tip; None otherwise."""
        manager = request.app.state.sessions
        row = manager.row(session_id)
        if spec.validation is None or row is None or row.driver == "task":
            return None
        try:
            _, ref = manager.kept(session_id, row.project_id)
            tip = localmode.branch_tip(spec.root, ref.branch)
            return manager.workbench_validation(session_id, spec, tip)
        except (SessionError, GitError, ValueError, OSError):
            return None

    def review_view(s, session_id):
        runs = s.scalars(select(db.ReviewRun).filter_by(session_id=session_id)
                         .order_by(db.ReviewRun.attempt)).all()
        manual = s.scalars(select(db.ManualReview).filter_by(session_id=session_id)
                           .order_by(db.ManualReview.created_at)).all()
        if not runs and not manual:
            return None
        found = {}
        for f in s.scalars(select(db.ReviewFinding).where(db.ReviewFinding.review_id.in_([r.id for r in runs]))
                           .order_by(db.ReviewFinding.created_at)):
            found.setdefault(f.review_id, []).append(dict(severity=f.severity, path=f.path, line=f.line,
                                                          evidence=f.evidence, rule=f.rule))
        out = [dict(attempt=r.attempt, status=r.status, reason=r.reason, provider=r.provider, model=r.model,
                    same_provider=r.same_provider, revision=r.revision[:12], seconds=r.seconds,
                    telemetry=normalize(r.provider, r.usage), findings=found.get(r.id, []),
                    review_id=r.id, trigger="automatic", validation_attempt=r.attempt) for r in runs]
        # Manual reviews (T-BE-9) carry no correction-loop attempt number.
        out += [dict(attempt=None, status=m.state, reason=m.reason, provider=m.provider, model=m.model,
                     same_provider=m.same_provider, revision=m.revision[:12], seconds=m.seconds or 0,
                     telemetry=normalize(m.provider, m.usage) if m.provider else None, findings=m.findings,
                     review_id=m.id, trigger="manual", validation_attempt=m.validation_attempt) for m in manual]
        return out

    @api.post("/sessions/{session_id}/review", status_code=202)
    def start_review(request: Request, project_id: str, session_id: str, data: ManualReviewRequest,
                     spec=Depends(project)):
        """Human only: review the kept branch's current tip in the background (contract section 8)."""
        manager = request.app.state.sessions
        row = manager.row(session_id)
        if row is None or row.project_id != project_id:
            raise HTTPException(404)
        try:
            started = manager.start_manual_review(session_id, project_id, spec, data.revision, data.provider)
        except (SessionError, GitError, OSError, ValueError) as exc:
            fail(exc)
        with Session(engine) as s:
            review_row = s.get(db.ManualReview, started["review_id"])
            provider, same_provider = (review_row.provider, review_row.same_provider) if review_row else (None, None)
        # Metadata only: the reviewer's output is never recorded. `workbench` appears only for workbench sessions.
        return dict(started, **record_after_commit(
            action="review.request", project_id=project_id, subject_type="session", subject_id=session_id,
            data=dict(review_id=started["review_id"], revision=data.revision, reviewer_provider=provider,
                      same_provider=same_provider, **({} if row.execution_id else dict(workbench=True)))))

    @api.post("/sessions/{session_id}/validate", status_code=202)
    def validate_branch(request: Request, project_id: str, session_id: str, data: ValidateBranch, spec=Depends(project)):
        """Human only: validate a kept workbench branch at its exact tip, in the background."""
        manager = request.app.state.sessions
        row = manager.row(session_id)
        if row is None or row.project_id != project_id:
            raise HTTPException(404)
        try:
            started = manager.start_workbench_validation(session_id, project_id, spec, data.revision)
        except (SessionError, GitError, OSError, ValueError) as exc:
            fail(exc)
        return dict(started, **record_after_commit(
            action="branch.validate", project_id=project_id, subject_type="session", subject_id=session_id,
            data=dict(revision=data.revision)))

    @api.post("/sessions/{session_id}/validation-override", status_code=201)
    def validation_override(request: Request, project_id: str, session_id: str, data: ValidationOverrideRequest,
                            spec=Depends(project)):
        """Human only: merge this exact commit without validation. Never replaces a failed or
        running validation, a required review, change approval or the merge confirmation."""
        manager = request.app.state.sessions
        row = manager.row(session_id)
        if row is None or row.project_id != project_id:
            raise HTTPException(404)
        try:
            made = manager.record_validation_override(session_id, project_id, spec, data.revision, data.reason)
        except (SessionError, GitError, OSError, ValueError) as exc:
            fail(exc)
        # The reason text is not copied to the audit log (it is free text); its length is.
        return dict(made, **record_after_commit(
            action="merge.validation_override", project_id=project_id, subject_type="session",
            subject_id=session_id, data=dict(revision=data.revision, reason_length=made["reason_length"],
                                             override_id=made["id"])))

    @api.get("/sessions/{session_id}/reviews/{review_id}")
    def review_state(request: Request, project_id: str, session_id: str, review_id: str, spec=Depends(project)):
        row = request.app.state.sessions.row(session_id)
        if row is None or row.project_id != project_id:
            raise HTTPException(404)
        with Session(engine) as s:
            m = s.get(db.ManualReview, review_id)
            if m is not None and m.session_id == session_id:
                return dict(review_id=m.id, session_id=session_id, revision=m.revision,
                            validation_attempt=m.validation_attempt, trigger="manual", state=m.state,
                            reason=m.reason, findings=m.findings, provider=m.provider,
                            started_at=m.created_at, finished_at=m.finished_at)
            r = s.get(db.ReviewRun, review_id)
            if r is None or r.session_id != session_id:
                raise HTTPException(404)
            found = [dict(severity=f.severity, path=f.path, line=f.line, evidence=f.evidence, rule=f.rule)
                     for f in s.scalars(select(db.ReviewFinding).filter_by(review_id=r.id)
                                        .order_by(db.ReviewFinding.created_at))]
            return dict(review_id=r.id, session_id=session_id, revision=r.revision, validation_attempt=r.attempt,
                        trigger="automatic", state=r.status, reason=r.reason, findings=found, provider=r.provider,
                        started_at=r.created_at, finished_at=r.updated_at)

    @api.get("/sessions/{session_id}/review")
    def review(request: Request, project_id: str, session_id: str, spec=Depends(project)):
        manager = request.app.state.sessions
        row = manager.row(session_id)
        if row is None or row.project_id != project_id:
            raise HTTPException(404)
        with Session(engine) as s:
            last = s.scalar(select(db.SessionEvent).filter_by(session_id=session_id, kind="checkpoint.created")
                            .order_by(db.SessionEvent.sequence.desc()).limit(1))
            reviews = review_view(s, session_id)
        # Existing fields keep their names and shapes (the workbench reads them); D adds
        # `reviews` (independent review runs with findings) and `approval` (change approval state).
        return dict(session_id=session_id, outcome=row.outcome, state=row.state,
                    branch=(row.workspace or {}).get("branch"), base_revision=row.base_revision,
                    files=last.data.get("files") if last else 0,
                    findings=last.data.get("violations", []) if last else [],
                    provider=row.provider, telemetry=normalize(row.provider, row.usage),
                    reviews=reviews, approval=approval_view(request, project_id, session_id, spec),
                    workbench_validation=validation_view(request, session_id, spec),
                    escalation=escalation_view(request, session_id))

    def escalation_view(request, session_id):
        """Additive (Milestone D): the latest escalation of this session, with its resolution."""
        with Session(engine) as s:
            esc = s.scalar(select(db.Escalation).filter_by(session_id=session_id)
                           .order_by(db.Escalation.created_at.desc()).limit(1))
            if esc is None:
                return None
            return escalation_out(request, esc)

    def escalation_out(request, esc):
        return dict(id=esc.id, execution_id=esc.execution_id, session_id=esc.session_id, trigger=esc.trigger,
                    reason=esc.reason, options=esc.package.get("options", []), resolution=esc.resolution,
                    note=esc.note, resolved_by=esc.resolved_by, resolved_at=esc.resolved_at,
                    branch=request.app.state.sessions.branch_state(esc.session_id, esc.resolution))

    @api.post("/escalations/{escalation_id}/resolve")
    def resolve_escalation(request: Request, project_id: str, escalation_id: str, data: ResolveEscalation,
                           spec=Depends(project)):
        """Human only: the operator's decision on a held branch's escalation."""
        try:
            result = request.app.state.sessions.resolve_escalation(escalation_id, project_id, data.decision, data.note)
        except SessionError as exc:
            if exc.code == "missing":
                raise HTTPException(404) from None
            fail(exc)
        except (GitError, OSError) as exc:
            fail(exc)
        audit_status = record_after_commit(action="escalation.resolve", project_id=project_id,
                                           subject_type="escalation", subject_id=escalation_id,
                                           data=dict(decision=result["resolution"], outcome=result["branch"]))
        with Session(engine) as s:
            return dict(escalation=escalation_out(request, s.get(db.Escalation, escalation_id)), **audit_status)

    @api.post("/sessions/{session_id}/approval")
    def approve(request: Request, project_id: str, session_id: str, data: ApproveChange, spec=Depends(project)):
        """Human change approval bound to the patch hash the operator saw."""
        manager = request.app.state.sessions
        with manager.merge_lock:
            try:
                target = data.target or current_target(spec)
                state = manager.approve_change(
                    session_id, project_id, spec, request.app.state.profiles, target, data.patch_sha256)
            except (SessionError, GitError, ValueError) as exc:
                fail(exc)
            audit_status = record_after_commit(action="change.approve", project_id=project_id,
                                               subject_type="session", subject_id=session_id,
                                               data=dict(patch_sha256=data.patch_sha256,
                                                         revision=state["approved"]["revision"], outcome="approved"))
        return dict(session_id=session_id, state=state["state"], patch_sha256=state["current"]["patch_sha256"],
                    target=state["current"]["target"], **audit_status)

    @api.post("/sessions/{session_id}/approval/revoke")
    def revoke(request: Request, project_id: str, session_id: str, spec=Depends(project)):
        try:
            count = request.app.state.sessions.revoke_change(session_id, project_id)
        except (SessionError, GitError) as exc:
            fail(exc)
        response = dict(session_id=session_id, revoked=count)
        if count:
            response.update(record_after_commit(action="change.revoke", project_id=project_id,
                                                subject_type="session", subject_id=session_id,
                                                data=dict(revoked=count)))
        return response

    @api.post("/sessions/{session_id}/merge")
    def merge(request: Request, project_id: str, session_id: str, data: MergeRequest, spec=Depends(project)):
        try:
            target = data.target or git(["symbolic-ref", "--short", "HEAD"], cwd=spec.root).strip()
            result = request.app.state.sessions.merge(session_id, project_id, spec.root, target,
                                                      confirm=data.confirm, spec=spec,
                                                      profiles=request.app.state.profiles)
        except (SessionError, GitError, ValueError, PermissionError) as exc:
            fail(exc)
        try:
            if result["merged"]:
                result.update(record_after_commit(
                    action="branch.merge", project_id=project_id, subject_type="session", subject_id=session_id,
                    data=dict(outcome="already_merged" if result.get("already") else "merged",
                              commit=result["commit"], revision=result.get("revision"),
                              integration_id=result.get("integration_id"))))
        finally:
            # The Git merge is already done, so its validation still runs if the audit write fails.
            request.app.state.integrations.validate_later(result.get("integration_id"),
                                                          request.app.state.active[project_id])
        return result

    @api.post("/sessions/{session_id}/discard")
    def discard(request: Request, project_id: str, session_id: str, spec=Depends(project)):
        try:
            request.app.state.sessions.discard_branch(session_id, project_id)
        except (SessionError, GitError, OSError) as exc:
            fail(exc)
        audit_status = record_after_commit(action="branch.discard", project_id=project_id,
                                           subject_type="session", subject_id=session_id,
                                           data=dict(outcome="discarded"))
        return dict(session_id=session_id, outcome="discarded", **audit_status)

    @api.post("/runs/{run_id}/integrate")
    def integrate(request: Request, project_id: str, run_id: str, data: IntegrateRequest, spec=Depends(project)):
        with Session(engine) as s:
            run = s.get(db.PlanRun, run_id)
            if run is None or run.project_id != project_id:
                raise HTTPException(404)
            body = PlanBody.model_validate(s.scalar(select(db.PlanVersion.body).filter_by(
                plan_id=run.plan_id, version=run.plan_version)))
            retained = run.selection.get("retained_executions", {})
            selected = set(run.selection["tasks"]) | retained.keys()
            deps = {t.key: [d for d in t.dependencies if d in selected] for t in body.tasks if t.key in selected}
            rows = s.scalars(select(db.TaskExecution).filter_by(run_id=run_id)
                             .order_by(db.TaskExecution.attempt)).all()
            kept = s.scalars(select(db.TaskExecution).where(db.TaskExecution.project_id == project_id,
                             db.TaskExecution.id.in_(retained.values()))).all() if retained else []
            # Best of two: the attempt that stands for a task (decided winner or survivor), and
            # nothing integrates while a task still awaits the operator's pick between two candidates.
            standing, awaiting = resolve_rows(s, rows)
            pending = sorted(key for key in awaiting if key in selected)
            if pending:
                raise HTTPException(409, dict(code="decision_pending", detail=(
                    "Decide between the two candidates before integrating: " + ", ".join(pending)), tasks=pending))
            latest = {**{r.task_key: r for r in kept}, **standing}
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
            result = request.app.state.sessions.integrate(
                project_id, spec.root, f"vf/run-{run_id}", run.selection["base_revision"], sids,
                confirm=data.confirm, spec=spec, profiles=request.app.state.profiles, run_id=run_id)
        except (SessionError, GitError, ValueError, PermissionError) as exc:
            fail(exc)
        request.app.state.integrations.validate_later(result.get("integration_id"), request.app.state.active[project_id])
        return result

    return api
