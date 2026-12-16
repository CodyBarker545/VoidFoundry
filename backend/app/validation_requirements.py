"""Stack inventory proposes check kinds. Only the operator supplies a command and approves it."""
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import model_validator
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from . import database as db, stack
from .chat import guard
from .execution import OPERATOR
from .planning import Strict
from .projects import ProjectSpec, ValidationSetup
from .secretscan import find_secret
from .validation import Check, ValidationProfile

RECOMMENDED = {
    "Python": ("python-tests", "Python test suite", "test"),
    "Node": ("node-tests", "Node test suite", "test"),
    ".NET": ("dotnet-tests", ".NET test suite", "test"),
    "Godot": ("godot-smoke", "Godot headless smoke check", "test"),
    "Rust": ("rust-tests", "Rust test suite", "test"),
    "Go": ("go-tests", "Go test suite", "test"),
    "Java": ("java-build", "Java build", "build"),
}


class Proposal(Strict):
    id: str
    key: str
    label: str
    kind: Literal["test", "build"]
    state: Literal["proposed", "approved", "rejected"]
    check_name: str | None
    decided_by: Literal["local-operator"] | None
    decided_at: datetime | None


class Proposals(Strict):
    proposals: list[Proposal]


class Decision(Strict):
    decision: Literal["approve", "reject"]
    check: Check | None = None

    @model_validator(mode="after")
    def validate_check(self):
        if (self.decision == "approve") != (self.check is not None):
            raise ValueError("Supply an operator check only when approving")
        if self.check and find_secret(self.check.model_dump_json()):
            raise ValueError("Check settings contain a credential value")
        return self


def add_check(spec: ProjectSpec, key: str, check: Check) -> ProjectSpec:
    setup = spec.validation
    if setup is None:
        setup = ValidationSetup(profile=ValidationProfile(checks=(check,)))
    elif check not in setup.profile.checks:
        profile = ValidationProfile(name=setup.profile.name, checks=(*setup.profile.checks, check),
                                    flakes=setup.profile.flakes)
        setup = setup.model_copy(update=dict(profile=profile))
    return spec.model_copy(update=dict(validation=setup.with_approved_requirement(key)))


def load_approved(session: Session, active: dict[str, ProjectSpec]) -> None:
    for row in session.scalars(select(db.ValidationRequirement).filter_by(state="approved")
                               .order_by(db.ValidationRequirement.decided_at, db.ValidationRequirement.id)):
        if row.project_id in active:
            active[row.project_id] = add_check(active[row.project_id], row.key, Check.model_validate(row.check))


def view(row: db.ValidationRequirement) -> Proposal:
    return Proposal(id=row.id, key=row.key, label=row.label, kind=row.kind, state=row.state,
                    check_name=row.check["name"] if row.check else None, decided_by=row.decided_by,
                    decided_at=row.decided_at.replace(tzinfo=UTC) if row.decided_at else None)


def conflict(code: str, detail: str) -> HTTPException:
    return HTTPException(409, dict(code=code, detail=detail))


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}/validation-requirements", dependencies=[Depends(guard)])

    def project(request: Request, project_id: str) -> ProjectSpec:
        spec = request.app.state.active.get(project_id)
        if spec is None:
            raise HTTPException(404)
        return spec

    @api.get("")
    def listing(project_id: str, spec: ProjectSpec = Depends(project)) -> Proposals:
        with Session(engine) as session:
            rows = session.scalars(select(db.ValidationRequirement).filter_by(project_id=project_id)
                                   .order_by(db.ValidationRequirement.key))
            return Proposals(proposals=[view(row) for row in rows])

    @api.post("/discover")
    def discover(project_id: str, spec: ProjectSpec = Depends(project)) -> Proposals:
        try:
            inventory = stack.detect(spec)
        except (OSError, ValueError):
            raise conflict("scan_unavailable", "The project stack could not be inventoried") from None
        with Session(engine) as session, session.begin():
            for language in sorted(set(inventory["stack"]) & RECOMMENDED.keys()):
                key, label, kind = RECOMMENDED[language]
                session.execute(insert(db.ValidationRequirement).values(
                    project_id=project_id, key=key, label=label, kind=kind, state="proposed"
                ).on_conflict_do_nothing(index_elements=["project_id", "key"]))
        return listing(project_id, spec)

    @api.post("/{proposal_id}/decision")
    def decide(request: Request, project_id: str, proposal_id: str, data: Decision,
               spec: ProjectSpec = Depends(project)) -> Proposal:
        app = request.app.state
        with app.sessions.merge_lock:
            effective = app.active[project_id]
            with Session(engine) as session, session.begin():
                row = session.get(db.ValidationRequirement, proposal_id)
                if row is None or row.project_id != project_id:
                    raise HTTPException(404)
                if row.state != "proposed":
                    raise conflict("already_decided", "This requirement already has an operator decision")
                if data.check:
                    if data.check.kind != row.kind:
                        raise conflict("kind_mismatch", "The check kind must match the requirement")
                    try:
                        effective = add_check(effective, row.key, data.check)
                    except ValueError:
                        raise conflict("check_conflict", "The profile has a conflicting check or is full") from None
                    row.check = data.check.model_dump(mode="json")
                row.state = "approved" if data.decision == "approve" else "rejected"
                row.decided_by, row.decided_at = OPERATOR, db.now()
                result = view(row)
            app.active[project_id] = effective
        return result

    return api
