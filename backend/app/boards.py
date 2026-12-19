"""T-DIR-3a: the whiteboard behind a session's chat, and its storage.

One board per session: the human's own Excalidraw scene (stored as given, saved with an optimistic
revision so a stale tab cannot overwrite a newer save) and item cards (notes, code, diffs, documents
now; files and models from T-DIR-4). Items are never deleted: hiding is the delete. Past (ended)
sessions keep a rearrangeable board.
"""
import json
import logging
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import select, update
from fastapi import Query, Response
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from . import database as db
from .chat import guard
from .gitsafe import GitError
from .local import blob_info, changed_paths, object_exists, path_diff, read_blob
from .scope import protected
from .worker import REV

log = logging.getLogger(__name__)

MAX_SCENE_BYTES = 1024 * 1024
MAX_ITEMS = 500
MAX_TEXT = 200_000
INLINE_KINDS = ("note", "code", "diff", "document")

# T-DIR-4: items made from changed files, and serving those files.
MAX_AUTO_ITEMS = 300
MAX_FILE_BYTES = 50 * 1024 * 1024  # the asset limit
MAX_DIFF_BYTES = 2 * 1024 * 1024
MAX_PROMPT = 2000
GAP, CARD_HEIGHT = 24, 300  # a column is as wide as its cards (400), with a gap of 24 between columns
MODEL_EXT = {".glb", ".gltf"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
DOCUMENT_EXT = {".md", ".markdown", ".txt"}
CODE_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".css", ".html", ".gd", ".gdshader", ".tscn", ".tres",
            ".cs", ".cpp", ".h", ".rs", ".go", ".java", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".sh", ".ps1",
            ".sql", ".xml", ".svg"}
SERVED_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp", ".glb": "model/gltf-binary", ".gltf": "model/gltf+json"}
FILE_HEADERS = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'",
                "Content-Disposition": "inline", "Cache-Control": "private, max-age=3600"}


def kind_for(path: str) -> str | None:
    ext = PurePosixPath(path).suffix.lower()
    if ext in MODEL_EXT:
        return "model"
    if ext in IMAGE_EXT:
        return "image"
    if ext in DOCUMENT_EXT:
        return "document"
    return "code" if ext in CODE_EXT else None


def checkpoints(s: Session, session_id: str) -> list[dict]:
    """The session's recorded checkpoints in order, each with the prompt of the turn it closed."""
    found, prompt = [], None
    events = s.scalars(select(db.SessionEvent).filter_by(session_id=session_id)
                       .where(db.SessionEvent.kind.in_(("message.sent", "turn.checkpoint")))
                       .order_by(db.SessionEvent.sequence))
    for event in events:
        data = event.data if isinstance(event.data, dict) else {}
        if event.kind == "message.sent":
            text = data.get("text")
            prompt = text[:MAX_PROMPT] if isinstance(text, str) else None
        elif (isinstance(data.get("checkpoint"), int) and isinstance(data.get("tree"), str)
              and REV.fullmatch(data["tree"])):
            found.append(dict(number=data["checkpoint"], turn=data.get("turn") if isinstance(data.get("turn"), int)
                              else None, tree=data["tree"], prompt=prompt))
    return sorted(found, key=lambda c: c["number"])


def derive(engine, session_id: str, repo) -> None:
    """Turn checkpoints after `auto_checkpoint` into board items, in one transaction. The advance is a
    compare-and-set: of two readers at once one wins and the other leaves its work, then re-reads."""
    with Session(engine) as s:
        row = s.get(db.AgentSession, session_id)
        board = s.scalar(select(db.SessionBoard).filter_by(session_id=session_id))
        last = board.auto_checkpoint if board else 0
        cps = checkpoints(s, session_id)
        start = row.start_tree if row else None
    pending = [(i, c) for i, c in enumerate(cps) if c["number"] > last]
    if not pending:
        return
    plan = []  # (checkpoint, previous tree, [(status, path)])
    for i, c in pending:
        previous = cps[i - 1]["tree"] if i else start
        paths = []
        if previous and REV.fullmatch(previous) and previous != c["tree"]:
            try:
                paths = changed_paths(repo, previous, c["tree"])
            except (GitError, OSError, ValueError, subprocess.SubprocessError):
                try:
                    gone = not (object_exists(repo, previous) and object_exists(repo, c["tree"]))
                except (GitError, OSError, ValueError, subprocess.SubprocessError):
                    gone = False
                if not gone:  # a transient fault: stop here without advancing, the next read retries
                    log.warning("board: checkpoint %s of session %s could not be compared; will retry",
                                c["number"], session_id)
                    break
                log.warning("board: checkpoint %s of session %s has no tree any more; skipped",
                            c["number"], session_id)
        plan.append((c, previous, paths))
    if not plan:
        return
    newest = max(c["number"] for c, _, _ in plan)
    with Session(engine) as s:
        try:
            if board is None:
                s.add(db.SessionBoard(session_id=session_id, scene=[], revision=0, auto_checkpoint=0))
                s.flush()
            moved = s.execute(update(db.SessionBoard).where(
                db.SessionBoard.session_id == session_id, db.SessionBoard.auto_checkpoint == last
            ).values(auto_checkpoint=newest)).rowcount
            if moved != 1:
                s.rollback()
                return
            items = list(s.scalars(select(db.BoardItem).filter_by(session_id=session_id)))
            by_key = {i.auto_key: i for i in items if i.auto_key}
            right = max((i.x + i.width for i in items), default=None)
            z = max((i.z for i in items), default=-1)
            columns, warned = {}, False
            for c, previous, paths in plan:
                turn = c["turn"]
                for status, path in paths:
                    kind = kind_for(path)
                    if kind is None or protected(path):
                        continue
                    content = dict(path=path, revision=c["tree"], previous=None if status == "A" else previous,
                                   deleted=status == "D")
                    source = dict(turn=turn, prompt=c["prompt"], path=path, revision=c["tree"])
                    item = by_key.get(path)
                    if item is None and status == "D":
                        continue  # a deleted file that never had a card gets none
                    if item is not None:  # keeps its place, size and hidden state: only what it shows changes
                        item.content, item.source, item.title = content, source, PurePosixPath(path).name
                        continue
                    if len(by_key) >= MAX_AUTO_ITEMS:
                        if not warned:
                            log.warning("board: session %s has %d automatic items; more are skipped",
                                        session_id, MAX_AUTO_ITEMS)
                            warned = True
                        continue
                    if turn not in columns:
                        columns[turn] = [0.0 if right is None else right + GAP, 0.0]
                    column = columns[turn]
                    width = 360 if kind in ("model", "image") else 400
                    z += 1
                    item = db.BoardItem(session_id=session_id, kind=kind, title=PurePosixPath(path).name,
                                        origin="auto", source=source, content=content, x=column[0], y=column[1],
                                        width=width, height=CARD_HEIGHT, z=z, hidden=False, auto_key=path)
                    column[1] += CARD_HEIGHT + GAP
                    right = column[0] + width if right is None else max(right, column[0] + width)
                    s.add(item)
                    by_key[path] = item
            s.commit()
        except (IntegrityError, OperationalError):
            s.rollback()  # another reader got there first: the caller re-reads what it wrote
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
        try:  # T-DIR-4: automatic items from new checkpoints; a failure never fails the read
            derive(engine, session_id, Path(request.app.state.active[project_id].root))
        except Exception:  # noqa: BLE001
            log.exception("board: automatic items could not be derived for session %s", session_id)
        with Session(engine) as s:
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
                # compare and set in one statement: of two saves from one revision, one matches
                saved = s.execute(update(db.SessionBoard).where(
                    db.SessionBoard.session_id == session_id, db.SessionBoard.revision == data.revision
                ).values(scene=data.scene, viewport=viewport, revision=data.revision + 1,
                         updated_at=db.now())).rowcount == 1
                if not saved and data.revision == 0:
                    # No row yet (a row made by automatic items has revision 0 and was updated above):
                    # the unique session_id makes a second first save fail.
                    s.add(db.SessionBoard(session_id=session_id, scene=data.scene, viewport=viewport, revision=1))
                    s.flush()
                    saved = True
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

    files = APIRouter(prefix="/api/projects/{project_id}/sessions/{session_id}/files", dependencies=[Depends(guard)])

    def session_revisions(request: Request, project_id: str, session_id: str) -> tuple[Path, set[str]]:
        """The repository and the only revisions this session may read: its start tree, its base
        revision and the trees of its own checkpoints. Anything else is a 404."""
        with Session(engine) as s:
            check(request, s, project_id, session_id)
            row = s.get(db.AgentSession, session_id)
            known = {row.start_tree, row.base_revision} | {c["tree"] for c in checkpoints(s, session_id)}
        return Path(request.app.state.active[project_id].root), {r for r in known if r and REV.fullmatch(r)}

    def file_info(root: Path, known: set[str], revision: str | None, path: str):
        """(blob id, size) or None: a regular file, at a known revision, on a path nobody protects."""
        if revision not in known or not isinstance(path, str) or protected(path):
            return None
        return blob_info(root, revision, path)

    @files.get("")
    def file_bytes(request: Request, project_id: str, session_id: str, path: str,
                   revision: str):
        root, known = session_revisions(request, project_id, session_id)
        found = file_info(root, known, revision, path)
        if found is None:
            raise HTTPException(404)
        oid, size = found
        if size > MAX_FILE_BYTES:
            raise HTTPException(413, dict(code="too_large", limit=MAX_FILE_BYTES))
        try:
            data = read_blob(root, oid, MAX_FILE_BYTES + 1)
        except (GitError, OSError, ValueError):
            raise HTTPException(404) from None
        kind = SERVED_TYPES.get(PurePosixPath(path).suffix.lower(), "text/plain; charset=utf-8")
        return Response(data, headers={**FILE_HEADERS, "Content-Type": kind})

    @files.get("/diff")
    def file_diff(request: Request, project_id: str, session_id: str, path: str,
                  to: str, source: str = Query(default="", alias="from")):
        root, known = session_revisions(request, project_id, session_id)
        old = None if source in ("", "empty") else source
        found = [file_info(root, known, rev, path) for rev in (old, to) if rev is not None]
        if to not in known or (old is not None and old not in known) or not any(found):
            raise HTTPException(404)
        if any(f[1] > MAX_FILE_BYTES for f in found if f):
            raise HTTPException(413, dict(code="too_large", limit=MAX_FILE_BYTES))
        try:
            data, cut = path_diff(root, old, to, path, MAX_DIFF_BYTES)
        except (GitError, OSError, ValueError):
            raise HTTPException(404) from None
        text = data.decode("utf-8", errors="replace") + ("\n[diff truncated]\n" if cut else "")
        return Response(text, headers={**FILE_HEADERS, "Content-Type": "text/plain; charset=utf-8"})

    outer = APIRouter()
    outer.include_router(api)
    outer.include_router(files)
    return outer
