"""T-DIR-3a: the whiteboard behind a session's chat, and its storage.

One board per session: the human's own Excalidraw scene (stored as given, saved with an optimistic
revision so a stale tab cannot overwrite a newer save) and item cards (notes, code, diffs, documents
now; files and models from T-DIR-4). Items are never deleted: hiding is the delete. Past (ended)
sessions keep a rearrangeable board.
"""
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import database as db
from .chat import guard

MAX_SCENE_BYTES = 1024 * 1024
MAX_ITEMS = 500
MAX_TEXT = 200_000
INLINE_KINDS = ("note", "code", "diff", "document")
Number = Field(allow_inf_nan=False)


class Viewport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float = Number
    y: float = Number
    zoom: float = Field(allow_inf_nan=False, gt=0)


class SceneSave(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene: list[dict[str, Any]]
    viewport: Viewport | None = None
    revision: StrictInt = Field(ge=0)


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn: int | None = None
    prompt: str | None = Field(default=None, max_length=2000)
    path: str | None = Field(default=None, max_length=400)
    revision: str | None = Field(default=None, max_length=200)


class Content(BaseModel):
    """Inline content only; file-backed content ({path, revision}) is refused until T-DIR-4."""
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=MAX_TEXT)
    language: str | None = Field(default=None, max_length=50)


class ItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[INLINE_KINDS]
    title: str = Field(min_length=1, max_length=200)
    content: Content
    source: Source = Field(default_factory=Source)
    x: float = Number
    y: float = Number
    width: float = Field(allow_inf_nan=False, ge=40, le=4000)
    height: float = Field(allow_inf_nan=False, ge=40, le=4000)


class ItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float | None = Field(default=None, allow_inf_nan=False)
    y: float | None = Field(default=None, allow_inf_nan=False)
    width: float | None = Field(default=None, allow_inf_nan=False, ge=40, le=4000)
    height: float | None = Field(default=None, allow_inf_nan=False, ge=40, le=4000)
    z: StrictInt | None = None
    hidden: StrictBool | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)


def item_view(row):
    return dict(id=row.id, kind=row.kind, title=row.title, origin=row.origin, source=row.source,
                content=row.content, x=row.x, y=row.y, width=row.width, height=row.height, z=row.z,
                hidden=row.hidden, created_at=row.created_at, updated_at=row.updated_at)


def reject_non_finite(value):
    raise ValueError(value)


async def finite_json(request: Request):
    """422 for NaN or Infinity anywhere in a JSON body. Checked before validation: pydantic would
    echo the value in its error, and a non-finite number cannot be serialized into that response."""
    body = await request.body()
    if body:
        try:
            json.loads(body, parse_constant=reject_non_finite)
        except ValueError as exc:
            if isinstance(exc, json.JSONDecodeError):
                return  # malformed JSON: left to the normal 422
            raise HTTPException(422, "numbers must be finite") from None


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}/sessions/{session_id}/board",
                    dependencies=[Depends(guard), Depends(finite_json)])

    def check(request: Request, s: Session, project_id: str, session_id: str):
        if project_id not in request.app.state.active:
            raise HTTPException(404)
        row = s.get(db.AgentSession, session_id)
        if row is None or row.project_id != project_id:
            raise HTTPException(404)

    @api.get("")
    def read(request: Request, project_id: str, session_id: str):
        with Session(engine) as s:
            check(request, s, project_id, session_id)
            board = s.scalar(select(db.SessionBoard).filter_by(session_id=session_id))
            items = s.scalars(select(db.BoardItem).filter_by(session_id=session_id)
                              .order_by(db.BoardItem.z, db.BoardItem.created_at, db.BoardItem.id))
            return dict(scene=board.scene if board else [], viewport=board.viewport if board else None,
                        revision=board.revision if board else 0, items=[item_view(i) for i in items])

    @api.put("/scene")
    def save_scene(request: Request, project_id: str, session_id: str, data: SceneSave):
        try:  # NaN and Infinity are not JSON: stored, they would make every later GET fail
            size = len(json.dumps(data.scene, separators=(",", ":"), ensure_ascii=False,
                                  allow_nan=False).encode("utf-8"))
        except ValueError:
            raise HTTPException(422, "scene numbers must be finite") from None
        if size > MAX_SCENE_BYTES:
            raise HTTPException(413, dict(code="too_large", limit=MAX_SCENE_BYTES))
        viewport = data.viewport.model_dump() if data.viewport else None
        with Session(engine) as s:
            check(request, s, project_id, session_id)
            saved = False
            try:
                if data.revision == 0:  # the unique session_id makes a second first save fail
                    s.add(db.SessionBoard(session_id=session_id, scene=data.scene, viewport=viewport, revision=1))
                    s.flush()
                    saved = True
                else:  # compare and set in one statement: of two saves from one revision, one matches
                    saved = s.execute(update(db.SessionBoard).where(
                        db.SessionBoard.session_id == session_id, db.SessionBoard.revision == data.revision
                    ).values(scene=data.scene, viewport=viewport, revision=data.revision + 1,
                             updated_at=db.now())).rowcount == 1
                if saved:
                    s.commit()
            except IntegrityError:
                s.rollback()
            if not saved:
                s.rollback()
                current = s.scalar(select(db.SessionBoard.revision).filter_by(session_id=session_id)) or 0
                raise HTTPException(409, dict(code="stale", revision=current))
            return dict(revision=data.revision + 1)

    @api.post("/items", status_code=201)
    def add_item(request: Request, project_id: str, session_id: str, data: ItemCreate):
        with Session(engine) as s:
            check(request, s, project_id, session_id)
            if data.content.language is not None and data.kind != "code":
                raise HTTPException(422, "language applies to code items only")
            count = len(s.scalars(select(db.BoardItem.id).filter_by(session_id=session_id)).all())
            if count >= MAX_ITEMS:
                raise HTTPException(409, dict(code="too_many", limit=MAX_ITEMS))
            top = s.scalars(select(db.BoardItem.z).filter_by(session_id=session_id)).all()
            row = db.BoardItem(
                session_id=session_id, kind=data.kind, title=data.title, origin="human",
                source=data.source.model_dump(), content=data.content.model_dump(exclude_none=True),
                x=data.x, y=data.y, width=data.width, height=data.height, z=max(top, default=-1) + 1,
                hidden=False)
            s.add(row)
            s.commit()
            return item_view(row)

    @api.patch("/items/{item_id}")
    def patch_item(request: Request, project_id: str, session_id: str, item_id: str, data: ItemPatch):
        with Session(engine) as s:
            check(request, s, project_id, session_id)
            row = s.get(db.BoardItem, item_id)
            if row is None or row.session_id != session_id:
                raise HTTPException(404)
            for name, value in data.model_dump(exclude_unset=True).items():
                if value is None:
                    raise HTTPException(422, f"{name} cannot be null")
                setattr(row, name, value)
            s.commit()
            return item_view(row)

    return api
