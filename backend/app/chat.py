"""Local project notebook. No provider or execution entry point."""
from hashlib import sha256
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import TypeAdapter, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.exc import IntegrityError

from . import database as db
from .planning import Label, Strict, Turn, Key
from .projects import GLOBAL_PROFILES, ROOT


class Profile(Strict):
    name: Label
    mission: str
    instructions: str
    version: str


def profiles():
    items = TypeAdapter(dict[Key, Profile]).validate_json((ROOT / "backend/profiles.json").read_bytes())
    for item in items.values():
        if sha256(item.instructions.encode()).hexdigest() != item.version:
            raise ValueError("profile checksum mismatch")
    return items


class Title(Strict):
    title: Label


class Edit(Strict):
    revision: int
    title: Label | None = None
    archived: StrictBool | None = None


class Append(Turn):
    revision: int


def summary(row):
    return dict(id=row.id, title=row.title, archived=row.archived,
                revision=row.revision, updated_at=row.updated_at)


def guard(request: Request):
    if request.headers.get("origin") not in (
        None, "http://127.0.0.1:5173", "http://localhost:5173"
    ) or request.headers.get("x-void-foundry") != "local":
        raise HTTPException(403)
    if request.method != "GET" and not request.headers.get("origin"):
        raise HTTPException(403)


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}/chat", dependencies=[Depends(guard)])

    def scope(request: Request, project_id: str):
        spec = request.app.state.active.get(project_id)
        if not spec:
            raise HTTPException(404)
        return {k: request.app.state.profiles[k] for k in (*GLOBAL_PROFILES, *spec.profiles)}

    def thread(s, pid, cid, revision=None):
        row = s.scalar(select(db.Conversation).filter_by(project_id=pid, id=cid))
        if row is None:
            raise HTTPException(404)
        if revision is not None and row.revision != revision:
            raise HTTPException(409)
        return row

    def save(s, row):
        try:
            s.commit()
        except (StaleDataError, IntegrityError):
            raise HTTPException(409) from None
        return summary(row)

    @api.get("")
    def listing(project_id: str, team=Depends(scope)):
        with Session(engine) as s:
            rows = s.scalars(select(db.Conversation).filter_by(project_id=project_id)
                             .order_by(db.Conversation.updated_at.desc()))
            return dict(team=team, conversations=[summary(row) for row in rows])

    @api.post("")
    def create(project_id: str, data: Title, team=Depends(scope)):
        with Session(engine) as s:
            row = db.Conversation(project_id=project_id, title=data.title)
            s.add(row)
            return save(s, row)

    @api.get("/{cid}")
    def read(project_id: str, cid: str, team=Depends(scope)):
        with Session(engine) as s:
            row = thread(s, project_id, cid)
            messages = s.scalars(select(db.Message).filter_by(conversation_id=cid)
                                 .order_by(db.Message.revision))
            return dict(**summary(row), messages=[dict(id=m.id, request=m.request,
                        route=m.route, proposal=m.proposal) for m in messages])

    @api.patch("/{cid}")
    def edit(project_id: str, cid: str, data: Edit, team=Depends(scope)):
        with Session(engine) as s:
            row = thread(s, project_id, cid, data.revision)
            if data.title is not None:
                row.title = data.title
            if data.archived is not None:
                row.archived = data.archived
            return save(s, row)

    @api.post("/{cid}")
    def append(project_id: str, cid: str, data: Append, team=Depends(scope)):
        with Session(engine) as s:
            row = thread(s, project_id, cid, data.revision)
            if row.archived:
                raise HTTPException(409)
            try:
                route, proposal = data.route(project_id, cid, team)
            except ValueError:
                raise HTTPException(422, "Invalid route or role") from None
            row.revision += 1
            row.updated_at = db.now()
            s.add(db.Message(conversation_id=cid, revision=row.revision,
                             request=data.model_dump(exclude={"revision"}),
                             route=route, proposal=proposal))
            return save(s, row)

    return api
