"""Measure an operator-selected baseline on the current target using the configured checks."""
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import StringConstraints, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, database as db, validation
from .chat import guard
from .execution import OPERATOR
from .gitsafe import GitError, head
from .planning import Strict
from .projects import ProjectSpec
from .secretscan import find_secret


class Measurement(Strict):
    name: str
    passed: bool
    total: int | None
    seconds: float
    failed: list[str] | None = None  # failing test ids (sorted, capped); None: no parsed per-test data


class Finding(Strict):
    check: str
    kind: Literal["new_failure", "lost_tests", "slower"]
    baseline: float
    actual: float
    test: str | None = None


class Regression(Strict):
    baseline_id: str
    findings: list[Finding]
    accepted_by: Literal["local-operator"] | None = None
    accepted_at: datetime | None = None
    accepted_note: str | None = None


class AcceptRegressions(Strict):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]

    @field_validator("note")
    @classmethod
    def no_credential(cls, value: str) -> str:
        if find_secret(value):
            raise ValueError("note contains a credential value")
        return value


class Baseline(Strict):
    id: str
    revision: str
    profile: str
    checks: list[Measurement]
    created_at: datetime


class Baselines(Strict):
    baselines: list[Baseline]


MAX_FAILED = 500


def failed_tests(parsed: validation.Parsed) -> list[str] | None:
    if not parsed.failed and parsed.total is None:
        return None
    return sorted(set(parsed.failed))[:MAX_FAILED]


def measurements(report: validation.Report) -> list[Measurement]:
    return [Measurement(name=c.name, passed=c.ok, total=c.parsed.total, seconds=c.seconds,
                        failed=failed_tests(c.parsed)) for c in report.checks]


def compare(baseline: Baseline, actual: list[Measurement]) -> Regression:
    before = {check.name: check for check in baseline.checks}
    findings = []
    for check in actual:
        old = before[check.name]
        per_test = []
        if old.failed is not None and check.failed is not None:
            per_test = [Finding(check=check.name, kind="new_failure", baseline=1, actual=0, test=test)
                        for test in sorted(set(check.failed) - set(old.failed))]
            findings.extend(per_test)
        if old.passed and not check.passed and not per_test:
            findings.append(Finding(check=check.name, kind="new_failure", baseline=1, actual=0))
        if old.total is not None and (check.total is None or check.total < old.total):
            findings.append(Finding(check=check.name, kind="lost_tests", baseline=old.total, actual=check.total or 0))
        if check.seconds > max(old.seconds * 1.5, old.seconds + 2):
            findings.append(Finding(check=check.name, kind="slower", baseline=old.seconds, actual=check.seconds))
    findings.sort(key=lambda finding: finding.check)  # stable: tests stay sorted within a check
    return Regression(baseline_id=baseline.id, findings=findings)


def view(row: db.ValidationBaseline) -> Baseline:
    return Baseline(id=row.id, revision=row.revision, profile=row.profile, checks=row.checks,
                    created_at=row.created_at.replace(tzinfo=UTC))


def latest(session: Session, project_id: str, profile: str) -> db.ValidationBaseline | None:
    return session.scalar(select(db.ValidationBaseline).filter_by(project_id=project_id, profile=profile)
                          .order_by(db.ValidationBaseline.created_at.desc(), db.ValidationBaseline.id).limit(1))


def assess(engine, project_id: str, report: validation.Report) -> Regression | None:
    with Session(engine) as session:
        row = latest(session, project_id, report.profile)
        return compare(view(row), measurements(report)) if row else None


def acceptance_required(session: Session, project_id: str, sid: str, revision: str, profile: str) -> bool:
    baseline = latest(session, project_id, profile)
    if baseline is None:
        return False
    run = session.scalar(select(db.ValidationRun).filter_by(session_id=sid, revision=revision, profile=profile,
                         integration_id=None).order_by(db.ValidationRun.attempt.desc()).limit(1))
    if run is None or not run.regression or run.regression["baseline_id"] != baseline.id:
        return True
    return not run.passed or bool(run.regression["findings"] and not run.regression["accepted_by"])


def conflict(code: str, detail: str) -> HTTPException:
    return HTTPException(409, dict(code=code, detail=detail))


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}", dependencies=[Depends(guard)])

    def project(request: Request, project_id: str) -> ProjectSpec:
        spec = request.app.state.active.get(project_id)
        if spec is None:
            raise HTTPException(404)
        return spec

    @api.get("/validation-baselines")
    def listing(project_id: str, spec: ProjectSpec = Depends(project)) -> Baselines:
        with Session(engine) as session:
            rows = session.scalars(select(db.ValidationBaseline).filter_by(project_id=project_id)
                                   .order_by(db.ValidationBaseline.created_at.desc()).limit(100))
            return Baselines(baselines=[view(row) for row in rows])

    @api.post("/validation-baselines", status_code=201)
    def capture(request: Request, project_id: str, spec: ProjectSpec = Depends(project)) -> Baseline:
        if spec.validation is None:
            raise conflict("no_profile", "Configure a validation profile first")
        app = request.app.state
        try:
            revision = head(spec.root)
            report = validation.validate(spec.root, revision, spec.validation.profile)
            if any(check.missing or check.timed_out for check in report.checks):
                raise conflict("baseline_unavailable", "Every configured check must return a measurement")
            with app.sessions.merge_lock, Session(engine) as session, session.begin():
                if revision != head(spec.root) or app.active[project_id].validation != spec.validation:
                    raise conflict("baseline_unavailable", "The target or profile changed during validation")
                row = db.ValidationBaseline(project_id=project_id, revision=revision, profile=report.profile,
                                            checks=[check.model_dump() for check in measurements(report)])
                session.add(row)
                session.flush()
                return view(row)
        except (GitError, OSError, ValueError):
            raise conflict("baseline_unavailable", "The target could not be measured") from None

    @api.post("/validation-runs/{validation_id}/accept-regressions")
    def accept(request: Request, project_id: str, validation_id: str, body: AcceptRegressions,
               spec: ProjectSpec = Depends(project)) -> Regression:
        with request.app.state.sessions.merge_lock, Session(engine) as session, session.begin():
            run = session.scalar(select(db.ValidationRun).join(db.TaskExecution).where(
                db.ValidationRun.id == validation_id, db.TaskExecution.project_id == project_id))
            if run is None:
                raise HTTPException(404)
            if not run.regression or not run.regression["findings"]:
                raise conflict("no_regressions", "This task validation has no regressions to accept")
            result = Regression.model_validate(run.regression)
            if result.accepted_at is None:
                result = result.model_copy(update=dict(accepted_by=OPERATOR, accepted_at=db.now().replace(tzinfo=UTC),
                                                         accepted_note=body.note))
                run.regression = result.model_dump(mode="json")
                audit.record(session, action="regression.accept", actor=OPERATOR, project_id=project_id,
                             subject_type="validation_run", subject_id=run.id,
                             data=dict(baseline_id=result.baseline_id, revision=run.revision,
                                       note_length=len(body.note)))
            return result

    return api
