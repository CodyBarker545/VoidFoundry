"""Milestone D (local mode): integration records, post-integration validation and rollback.

Every merge of a session branch into a project branch, and every run integration branch, that
writes a commit is recorded in `integrations` (state `merged`). For projects with a `validation`
section the operator's profile then runs on a fresh detached checkout of the merge commit (the
same runner and isolation as task validation: validation.validate, failures classified against
the target tip before the merge), stored in `validation_runs` with `integration_id`; the state
becomes `validated` or `validation_failed`.

Rollback is a human action (POST /integrations/{id}/revert) or, when the project's validation
section sets `revert_on_failure`, automatic after a failed post-integration validation. A merge
is rolled back with `git revert -m 1 <merge commit>` built in a temporary worktree detached at
the target tip and moved by compare-and-swap (local.revert), only while the merge commit is the
tip or an ancestor of it; a conflict with later commits aborts and changes nothing (state
`revert_failed`). A run integration branch, which Void Foundry created, is rolled back by
deleting it by compare-and-swap while its tip is still the integration commit.

No route here accepts provider output, and `apply_changes` stays False: merging remains the
operator's explicit action.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import audit, database as db
from . import local as localmode
from . import baselines, validation
from .gitsafe import GitError, git

log = logging.getLogger(__name__)
State = Literal["merged", "validated", "validation_failed", "reverted", "revert_failed"]
REVERTIBLE = ("merged", "validated", "validation_failed", "revert_failed")
PLATFORM = "platform"  # reverted_by for revert_on_failure; human reverts record the operator


class IntegrationError(Exception):
    def __init__(self, code: str, detail: str = "", **extra):
        super().__init__(code)
        self.code, self.detail, self.extra = code, detail, extra


# ------------------------------------------------------------------ typed views (API contract)
class Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Member(Out):
    session_id: str
    branch: str
    revision: str
    patch_sha256: str | None
    approval_id: str | None


class CheckOut(Out):
    name: str
    kind: str
    exit_code: int | None
    total: int | None
    timed_out: bool
    missing: bool
    evidence: str | None          # bounded tail, failing checks only


class FailureOut(Out):
    check: str
    cls: str
    detail: str
    test: str | None
    route: str


class ValidationRunOut(Out):
    id: str
    attempt: int
    passed: bool
    revision: str
    base_revision: str
    seconds: int
    checks: list[CheckOut]
    failures: list[FailureOut]
    created_at: datetime
    regression: baselines.Regression | None


class ValidationOut(Out):
    required: bool                # the project has a validation section right now
    revert_on_failure: bool
    runs: list[ValidationRunOut]


class IntegrationOut(Out):
    id: str
    kind: Literal["merge", "integrate"]
    state: State
    reason: str | None
    revert_reason: str | None     # why the last revert attempt was refused (state may stay validation_failed)
    session_id: str | None
    run_id: str | None
    target: str
    target_before: str
    merge_commit: str
    patch_sha256: str | None
    approval_id: str | None
    members: list[Member]
    revert_commit: str | None
    reverted_by: str | None
    reverted_at: datetime | None
    validated_at: datetime | None
    can_revert: bool
    validation: ValidationOut
    created_at: datetime
    updated_at: datetime


class IntegrationList(Out):
    integrations: list[IntegrationOut]


class RevertOut(Out):
    reverted: bool
    commit: str | None
    integration: IntegrationOut


def view(s, row: db.Integration, spec=None) -> IntegrationOut:
    setup = getattr(spec, "validation", None)
    runs = s.scalars(select(db.ValidationRun).filter_by(integration_id=row.id)
                     .order_by(db.ValidationRun.attempt)).all()
    return IntegrationOut(
        id=row.id, kind=row.kind, state=row.state, reason=row.reason, revert_reason=row.revert_reason, session_id=row.session_id, run_id=row.run_id,
        target=row.target, target_before=row.target_before, merge_commit=row.merge_commit,
        patch_sha256=row.patch_sha256, approval_id=row.approval_id,
        members=[Member(**{k: m.get(k) for k in Member.model_fields}) for m in row.members],
        revert_commit=row.revert_commit, reverted_by=row.reverted_by, reverted_at=row.reverted_at,
        validated_at=row.validated_at, can_revert=row.state in REVERTIBLE,
        validation=ValidationOut(
            required=setup is not None, revert_on_failure=bool(setup and setup.revert_on_failure),
            runs=[ValidationRunOut(
                id=r.id, attempt=r.attempt, passed=r.passed, revision=r.revision, base_revision=r.base_revision,
                seconds=r.seconds, created_at=r.created_at, regression=r.regression,
                checks=[CheckOut(name=c["name"], kind=c["kind"], exit_code=c["exit_code"], total=c["total"],
                                 timed_out=c["timed_out"], missing=c["missing"],
                                 evidence=c["output"][-2000:] if c["exit_code"] != 0 else None) for c in r.checks],
                failures=[FailureOut(**{k: f.get(k) for k in ("check", "cls", "detail", "test", "route")})
                          for f in r.failures]) for r in runs]),
        created_at=row.created_at, updated_at=row.updated_at)


# ------------------------------------------------------------------ records
def record(engine, *, project_id: str, kind: str, target: str, target_before: str, merge_commit: str,
           members: list[dict], session_id: str | None = None, run_id: str | None = None) -> str:
    """One integration row for a merge or an integration branch that wrote a commit."""
    single = members[0] if len(members) == 1 else {}
    with Session(engine) as s, s.begin():
        row = db.Integration(project_id=project_id, kind=kind, session_id=session_id, run_id=run_id,
                             target=target, target_before=target_before, merge_commit=merge_commit,
                             patch_sha256=single.get("patch_sha256"), approval_id=single.get("approval_id"),
                             members=members, state="merged")
        s.add(row)
        s.flush()
        return row.id


def _patch_lines(root: Path, before: str, commit: str) -> int:
    total = 0
    for line in git(["diff", "--numstat", "--no-renames", "--no-textconv", "--no-ext-diff", before, commit],
                    cwd=root, check=False).splitlines():
        added, removed, *_ = (line.split("\t") + ["", ""])[:3]
        total += (int(added) if added.isdigit() else 0) + (int(removed) if removed.isdigit() else 0)
    return total


class Integrations:
    """Post-integration validation (in the background after a merge) and rollback. Reverts and
    merges share the session manager's merge lock, so they never interleave."""

    def __init__(self, engine, manager):
        self.engine, self.manager = engine, manager
        self.threads: list[threading.Thread] = []

    def _set(self, iid: str, when: tuple[str, ...], **values) -> bool:
        """Conditional state change: only from the states in `when` (a revert meanwhile wins)."""
        with Session(self.engine) as s, s.begin():
            return bool(s.execute(update(db.Integration).where(
                db.Integration.id == iid, db.Integration.state.in_(when)).values(**values)).rowcount)

    def _event(self, sid: str | None, **data):
        if sid:
            from .events import event
            self.manager._record(sid, event("session.warning", **data))

    def validate_later(self, iid: str | None, spec) -> None:
        if iid is None or getattr(spec, "validation", None) is None:
            return
        thread = threading.Thread(target=self.post_validate, args=(iid, spec), daemon=True,
                                  name=f"vf-post-validation-{iid[:8]}")
        self.threads = [t for t in self.threads if t.is_alive()] + [thread]
        thread.start()

    def join(self, timeout: float | None = None) -> None:
        for thread in list(self.threads):
            thread.join(timeout)

    def post_validate(self, iid: str, spec) -> str | None:
        """Run the project's validation profile on the merge commit; returns the new state."""
        setup = spec.validation
        root = Path(spec.root)
        with Session(self.engine) as s:
            row = s.get(db.Integration, iid)
            if row is None or setup is None:
                return None
            commit, before, sid, project_id = row.merge_commit, row.target_before, row.session_id, row.project_id
            attempt = (s.scalar(select(func.count()).select_from(db.ValidationRun)
                                .filter_by(integration_id=iid)) or 0) + 1
        try:
            report = validation.validate(root, commit, setup.profile, base_revision=before)
        except (GitError, OSError, PermissionError, ValueError):
            # An environment problem (missing checkout, refused program): never a pass.
            self._set(iid, ("merged",), state="validation_failed", reason="validation_error",
                      validated_at=db.now())
            self._event(sid, code="post_integration_validation", state="validation_failed", reason="validation_error")
            return self._after_failure(iid, project_id, root, setup)
        from .validation_loop import _checks  # lazy: validation_loop imports the session manager
        regression = baselines.assess(self.engine, project_id, report)
        passed = report.passed and not (regression and regression.findings)
        with Session(self.engine) as s, s.begin():
            s.add(db.ValidationRun(
                execution_id=None, session_id=sid, integration_id=iid, attempt=attempt, revision=commit,
                base_revision=before, profile=report.profile, passed=passed, checks=_checks(report),
                failures=[dict(f.model_dump(), signature=f.signature) for f in report.failures],
                integrity=[], gate=[], patch_lines=_patch_lines(root, before, commit),
                seconds=round(report.seconds), regression=regression.model_dump(mode="json") if regression else None))
        state = "validated" if passed else "validation_failed"
        reason = ("regressions" if report.passed and not passed else "checks_failed") if not passed else None
        self._set(iid, ("merged",), state=state, reason=reason,
                  validated_at=db.now())
        self._event(sid, code="post_integration_validation", state=state)
        if passed:
            return state
        return self._after_failure(iid, project_id, root, setup)

    def _after_failure(self, iid, project_id, root, setup) -> str:
        if setup.revert_on_failure:
            try:
                self.revert(iid, project_id, root, by=PLATFORM)
            except IntegrationError:
                pass  # recorded as revert_failed with its reason
        with Session(self.engine) as s:
            return s.get(db.Integration, iid).state

    def revert(self, iid: str, project_id: str, root, *, by: str) -> dict:
        """Roll back one integration. Refusals that leave the target unchanged are recorded as
        revert_failed with a fixed reason and raised as IntegrationError."""
        root = Path(root)
        with self.manager.merge_lock:
            with Session(self.engine) as s:
                row = s.get(db.Integration, iid)
                if row is None or row.project_id != project_id:
                    raise IntegrationError("missing")
                if row.state not in REVERTIBLE:
                    raise IntegrationError("state", f"the integration is {row.state}")
                kind, target, commit, sid = row.kind, row.target, row.merge_commit, row.session_id
                earlier = row.reason
            try:
                if kind == "merge":
                    result = localmode.revert(root, target, commit)
                else:
                    dropped = localmode.drop_branch(root, target, commit)
                    result = dict(reverted=dropped, commit=None, conflicts=[], reason=None if dropped else "moved")
            except localmode.Moved:
                result = dict(reverted=False, commit=None, conflicts=[], reason="moved")
            except localmode.NotRestored:
                result = dict(reverted=False, commit=None, conflicts=[], reason="not_restored")
            except PermissionError:
                result = dict(reverted=False, commit=None, conflicts=[], reason="target_checked_out")
            except GitError as exc:
                reason = "dirty_target" if "uncommitted" in str(exc) else "git"
                result = dict(reverted=False, commit=None, conflicts=[], reason=reason)
            except ValueError:
                result = dict(reverted=False, commit=None, conflicts=[], reason="git")
            if result["reverted"]:
                self._set(iid, REVERTIBLE, state="reverted", reason=None, revert_reason=None,
                          revert_commit=result["commit"], reverted_by=by, reverted_at=db.now())
            else:
                # A failed revert keeps a validation outcome: validation_failed stays (reason
                # checks_failed or validation_error) and the refusal goes to revert_reason only.
                self._set(iid, ("merged", "validated", "revert_failed"), state="revert_failed",
                          reason=result["reason"], revert_reason=result["reason"])
                self._set(iid, ("validation_failed",), revert_reason=result["reason"])
            self._event(sid, code="integration_reverted" if result["reverted"] else "integration_revert_refused",
                        reason=result["reason"], by=by, conflicts=result["conflicts"][:100])
        if not result["reverted"]:
            raise IntegrationError(result["reason"], conflicts=result["conflicts"][:100])
        # Post-commit audit (T-BE-17 rule): a failed append keeps the success and is flagged.
        auto = by == PLATFORM
        try:
            audit.record(self.engine, action="integration.auto_revert" if auto else "integration.revert",
                         actor=by, project_id=project_id, subject_type="integration", subject_id=iid,
                         data=dict(integration_id=iid, kind=kind, merge_commit=commit,
                                   revert_commit=result["commit"], reason=earlier))
        except Exception as exc:
            log.error("audit record failed after commit: action=integration.revert project_id=%s subject_id=%s (%s)",
                      project_id, iid, type(exc).__name__)
            result = dict(result, audit_record_failed=True)
        return result


# ------------------------------------------------------------------ routes
def router(engine):
    from .chat import guard
    api = APIRouter(prefix="/api/projects/{project_id}", dependencies=[Depends(guard)])

    def project(request: Request, project_id: str):
        spec = request.app.state.active.get(project_id)
        if not spec:
            raise HTTPException(404)
        return spec

    def own(s, project_id, integration_id):
        row = s.get(db.Integration, integration_id)
        if row is None or row.project_id != project_id:
            raise HTTPException(404)
        return row

    @api.get("/integrations")
    def listing(project_id: str, session_id: str | None = None, run_id: str | None = None,
                spec=Depends(project)) -> dict:
        with Session(engine) as s:
            q = select(db.Integration).filter_by(project_id=project_id)
            if session_id:
                q = q.filter_by(session_id=session_id)
            if run_id:
                q = q.filter_by(run_id=run_id)
            rows = s.scalars(q.order_by(db.Integration.created_at.desc()).limit(200)).all()
            return IntegrationList(integrations=[view(s, r, spec) for r in rows]).model_dump(mode="json")

    @api.get("/integrations/{integration_id}")
    def detail(project_id: str, integration_id: str, spec=Depends(project)) -> dict:
        with Session(engine) as s:
            return view(s, own(s, project_id, integration_id), spec).model_dump(mode="json")

    @api.post("/integrations/{integration_id}/revert")
    def revert(request: Request, project_id: str, integration_id: str, spec=Depends(project)) -> dict:
        """Human rollback of one merge or integration branch (local header and origin guard)."""
        if not spec.permissions.agent_execution or spec.execution.mode != "local":
            raise HTTPException(409, "Branch actions need agent execution in local mode")
        from .execution import OPERATOR
        try:
            result = request.app.state.integrations.revert(integration_id, project_id, spec.root, by=OPERATOR)
        except IntegrationError as exc:
            if exc.code == "missing":
                raise HTTPException(404) from None
            raise HTTPException(409, dict(code=exc.code, detail=exc.detail, **exc.extra)) from None
        with Session(engine) as s:
            out = view(s, own(s, project_id, integration_id), spec)
        body = RevertOut(reverted=True, commit=result["commit"], integration=out).model_dump(mode="json")
        return dict(body, audit_record_failed=True) if result.get("audit_record_failed") else body

    return api
