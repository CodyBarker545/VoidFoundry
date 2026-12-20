"""Project-scoped review API. No mutation accepts provider configuration."""
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import analysis, configuration as config, database as db, onboarding, requirements, stack, teams
from .chat import guard
from .roadmaps import Trace


@contextmanager
def operation(state):
    if not state.review_lock.acquire(blocking=False):
        raise HTTPException(409, "A project review operation is running")
    try:
        yield
    except (OSError, ValueError, IntegrityError):
        raise HTTPException(422, "Invalid project, source or proposal. Check paths, references and limits.") from None
    finally:
        state.review_lock.release()


def overview(s, state, pid):
    spec = state.active[pid]
    jobs = s.scalars(select(db.AnalysisJob).filter_by(project_id=pid)
                     .order_by(db.AnalysisJob.created_at.desc()).limit(30)).all()
    latest = s.scalar(select(db.AnalysisJob).filter_by(project_id=pid)
                      .where(db.AnalysisJob.kind.in_(["analyze", "refresh"]))
                      .where(db.AnalysisJob.state.in_(["complete", "unchanged"]))
                      .order_by(db.AnalysisJob.created_at.desc()))
    report = latest.report if latest else {}
    row, body = config.current(s, pid, "requirements")
    items = body.items if body else ()
    kind, suggestion = teams.suggest(spec, report.get("stack", []), items)
    index = state.indexes[pid]
    sections = s.scalars(select(db.KnowledgeSection).filter_by(project_id=pid)).all()
    view = config.review(s, pid, state.profiles, spec.excluded_roles)
    return dict(**view, inventory=report, kind=kind, suggestion=suggestion,
                roles={k: v.name for k, v in state.profiles.items() if k not in spec.excluded_roles},
                affected_roles=teams.impact(items, row.changes, kind) if row and row.version > 1 else [],
                questions=requirements.questions(body, teams.rules()["checklists"][kind]) if body else [],
                advice=stack.advice(kind, report, items) if report else None,
                sources=list(index.authority),
                sections=[dict(citation=r.anchor + "@" + r.digest, stale=r.stale) for r in sections],
                providers=spec.permissions.providers if spec.permissions.conversation else [],
                plans=[dict(id=p.id, version=p.version, objective=p.body["objective"],
                            tasks=[t["key"] for t in p.body["tasks"]]) for p in config.plans(s, pid)],
                jobs=[dict(id=j.id, kind=j.kind, provider=j.provider, state=j.state, usage=j.usage) for j in jobs])


def submit(engine, state, pid, document):
    with Session(engine) as s, s.begin():
        index = state.indexes[pid]
        source = onboarding.store_document(s, pid, index, document)
    index.approve(source, document.text)
    return dict(source=source)


def router(engine):
    api = APIRouter(prefix="/api/projects", dependencies=[Depends(guard)])

    def refusal(exc):
        body = dict(code=exc.code, detail=exc.detail)
        if exc.files is not None:
            body["files"] = exc.files
        return HTTPException(exc.status, body)

    @api.post("/register")
    def register(request: Request, data: onboarding.Registration):
        with operation(request.app.state), Session(engine) as s:
            try:
                return onboarding.register(s, request.app.state, data)
            except onboarding.Refusal as exc:
                raise refusal(exc) from None

    @api.post("/register/preview")
    def register_preview(request: Request, data: onboarding.Registration):
        """Read-only: the same checks as register, nothing is created or written."""
        if data.mode not in ("link", "new"):
            raise HTTPException(422, dict(code="mode", detail="preview supports link and new only"))
        with operation(request.app.state), Session(engine) as s:
            return onboarding.preview(s, request.app.state, data)

    @api.get("/templates")
    def templates():
        try:
            return onboarding.describe_templates()
        except (OSError, ValueError):
            raise HTTPException(422, "A project template file is invalid.") from None

    def active(request: Request, pid: str):
        state = request.app.state
        if pid not in state.active:
            raise HTTPException(404)
        return state

    @api.get("/{pid}/intelligence")
    def read(pid: str, state=Depends(active)):
        with Session(engine) as s:
            return overview(s, state, pid)

    @api.post("/{pid}/documents")
    def document(pid: str, data: onboarding.Document, state=Depends(active)):
        with operation(state):
            return submit(engine, state, pid, data)

    @api.post("/{pid}/jobs")
    def analyze(pid: str, data: analysis.Job, state=Depends(active)):
        with operation(state):
            return analysis.run(engine, state, pid, data)

    @api.post("/{pid}/refresh")
    def refresh(pid: str, state=Depends(active)):
        with operation(state), Session(engine) as s, s.begin():
            onboarding.refresh(s, pid, state.indexes[pid])
            s.add(db.AnalysisJob(project_id=pid, kind="refresh", provider="local",
                                 report=stack.detect(state.active[pid]), state="complete"))
            return {"refreshed": True}

    @api.post("/{pid}/edit")
    def edit(pid: str, data: config.Edit, state=Depends(active)):
        with operation(state), Session(engine) as s, s.begin():
            sections = onboarding.refresh(s, pid, state.indexes[pid])
            config.edit(s, pid, data, state.profiles, state.active[pid], sections)
            return {"saved": True}

    @api.post("/{pid}/decisions")
    def decide(pid: str, data: config.Decision, state=Depends(active)):
        with operation(state), Session(engine) as s:
            onboarding.refresh(s, pid, state.indexes[pid])
            s.commit()
            config.decide(s, pid, state.profiles, data, state.active[pid].excluded_roles)
            s.commit()
            return {"saved": True}

    @api.post("/{pid}/trace")
    def trace(pid: str, data: Trace, state=Depends(active)):
        with operation(state), Session(engine) as s, s.begin():
            config.trace(s, pid, data)
            return {"saved": True}

    return api
