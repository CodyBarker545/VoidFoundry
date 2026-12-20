"""T-DIR-3a: the whiteboard behind a session's chat, and its storage.

One board per session: the human's own Excalidraw scene (stored as given, saved with an optimistic
revision so a stale tab cannot overwrite a newer save) and item cards (notes, code, diffs, documents
now; files and models from T-DIR-4). Items are never deleted: hiding is the delete. Past (ended)
sessions keep a rearrangeable board.
"""
import io
import json
import math
import os
import re
import logging
import subprocess
import tempfile
import threading
from email.message import Message
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from PIL import Image, ImageOps, ImageSequence
from sqlalchemy import func, select, update
from fastapi import Query, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from . import attachments, board_mcp
from . import database as db
from .chat import guard
from .gitsafe import GitError
from .local import _safe_relative, blob_ids, blob_info, changed_paths, object_exists, path_diff, read_blob
from .scope import protected
from .worker import REV

log = logging.getLogger(__name__)

MAX_SCENE_BYTES = 1024 * 1024
MAX_ITEMS = 500
MAX_CLOSED_LIST = 500
MAX_TEXT = 200_000
INLINE_KINDS = ("note", "code", "diff", "document")
KINDS = INLINE_KINDS + ("model", "image", "compare")  # every kind a card can have (compare: T-DIR-5 before and after)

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
            found.append(dict(number=data["checkpoint"], sequence=event.sequence,
                              turn=data.get("turn") if isinstance(data.get("turn"), int)
                              else None, tree=data["tree"], prompt=prompt,
                              at=event.created_at.isoformat() if event.created_at else None))
    return sorted(found, key=lambda c: c["number"])


def post_card(data: dict, c: dict, start: str | None):
    """(kind, title, content, source) for one `board.posted` event at checkpoint `c`, or None when the
    recorded post does not hold up (it was validated by the adapter, but the record is read as data)."""
    try:
        fields = board_mcp.validate_call(data.get("tool"), {k: v for k, v in data.items() if k != "tool"})
    except ValueError:
        return None
    title, tree = fields["title"][:200], c["tree"]
    source = dict(turn=c["turn"], prompt=c["prompt"], path=None, revision=tree)
    if "before" in fields:
        origin = start if fields["before_from"] == "session_start" else tree
        if not origin or not REV.fullmatch(origin) or protected(fields["before"]) or protected(fields["after"]):
            return None
        source["path"] = fields["after"]
        return ("compare", title, dict(before=dict(path=fields["before"], revision=origin), before_from=fields["before_from"],
                                       after=dict(path=fields["after"], revision=tree)), source)
    if "text" in fields:
        return "note", title, dict(text=fields["text"]), source
    path = fields["path"]
    if protected(path):
        return None
    given = fields.get("kind")
    kind = given if given in ("code", "document", "image", "model") else kind_for(path) or "document"
    source["path"] = path
    return kind, title, dict(path=path, revision=tree, previous=None), source


def derive(engine, session_id: str, repo) -> None:
    """Turn checkpoints after `auto_checkpoint` into board items, in one transaction. The advance is a
    compare-and-set: of two readers at once one wins and the other leaves its work, then re-reads."""
    with Session(engine) as s:
        row = s.get(db.AgentSession, session_id)
        board = s.scalar(select(db.SessionBoard).filter_by(session_id=session_id))
        last = board.auto_checkpoint if board else 0
        cps = checkpoints(s, session_id)
        start = row.start_tree if row else None
        # T-DIR-5: the agent's own posts, in recorded order (id and sequence of the event)
        posts = [(e.id, e.sequence, e.data) for e in s.scalars(
            select(db.SessionEvent).filter_by(session_id=session_id, kind="board.posted")
            .order_by(db.SessionEvent.sequence)) if isinstance(e.data, dict)]
    pending = [(i, c) for i, c in enumerate(cps) if c["number"] > last]
    if not pending:
        return
    plan = []  # (checkpoint, previous tree, [(status, path)], [posts of this turn])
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
        before = cps[i - 1]["sequence"] if i else 0
        plan.append((c, previous, paths, [p for p in posts if before < p[1] <= c["sequence"]]))
    if not plan:
        return
    newest = max(c["number"] for c, _, _, _ in plan)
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
            for c, previous, paths, made in plan:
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
                    if item is not None:  # keeps its place, size, hidden and closed state: only what it shows changes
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
                for event_id, _, data in made:  # the agent's posts go below this turn's automatic cards
                    key = f"post:{event_id}"
                    if key in by_key:
                        continue
                    shown = post_card(data, c, start)
                    if shown is None:
                        continue
                    if len(by_key) >= MAX_AUTO_ITEMS:
                        if not warned:
                            log.warning("board: session %s has %d automatic items; more are skipped",
                                        session_id, MAX_AUTO_ITEMS)
                            warned = True
                        continue
                    kind, title, content, source = shown
                    if turn not in columns:
                        columns[turn] = [0.0 if right is None else right + GAP, 0.0]
                    column = columns[turn]
                    width = 360 if kind in ("model", "image") else 400
                    z += 1
                    item = db.BoardItem(session_id=session_id, kind=kind, title=title, origin="agent",
                                        source=source, content=content, x=column[0], y=column[1],
                                        width=width, height=CARD_HEIGHT, z=z, hidden=False, auto_key=key)
                    column[1] += CARD_HEIGHT + GAP
                    right = column[0] + width if right is None else max(right, column[0] + width)
                    s.add(item)
                    by_key[key] = item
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
    closed: StrictBool | None = None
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


# ---- T-DIR-5: files the human drops onto the board. Stored by Foundry beside the database, never in the project.
MAX_UPLOAD = 25 * 1024 * 1024
MAX_UPLOADS = 200
MAX_UPLOAD_TOTAL = 500 * 1024 * 1024
MAX_PARTS = 8
# What an item's `content.upload` file is served as, by the type its content proved to be.
UPLOAD_TYPES = {"image/png": ("png", "image"), "image/jpeg": ("jpg", "image"), "image/gif": ("gif", "image"),
                "image/webp": ("webp", "image"), "model/gltf-binary": ("glb", "model"),
                "text/markdown": ("md", "document"), "text/plain": ("txt", "document")}
SERVED_AS = {"text/markdown": "text/plain; charset=utf-8", "text/plain": "text/plain; charset=utf-8"}
NAME_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
            ".webp": "image/webp", ".glb": "model/gltf-binary", ".md": "text/markdown", ".txt": "text/plain"}
SHA = re.compile(r"[0-9a-f]{64}")


class UploadError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


def sniff(name: str, data: bytes) -> str:
    """The media type the bytes prove, never the client's declared type; UploadError(415) otherwise."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        found = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        found = "image/jpeg"
    elif data[:6] in (b"GIF87a", b"GIF89a"):
        found = "image/gif"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        found = "image/webp"
    elif data[:4] == b"glTF":
        if len(data) < 12 or int.from_bytes(data[4:8], "little") != 2 or int.from_bytes(data[8:12], "little") > len(data):
            raise UploadError(415, "unsupported_type")
        found = "model/gltf-binary"
    else:
        found = NAME_EXT.get(PurePosixPath(name.lower()).suffix)
        if found not in ("text/markdown", "text/plain") or b"\x00" in data:
            raise UploadError(415, "unsupported_type")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise UploadError(415, "unsupported_type") from None
        return found
    named = NAME_EXT.get(PurePosixPath(name.lower()).suffix)
    if named is not None and named != found:  # a .png that is not a PNG, a .glb that is an image
        raise UploadError(415, "type_mismatch")
    return found


def clean_name(raw: str | None) -> str:
    base = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(ch for ch in base if ch.isprintable()).strip()
    return base or "upload"  # not cut here: the extension still decides what a text file is


def multipart(content_type: str, body: bytes) -> list[tuple[dict, bytes]]:
    """[(Content-Disposition fields, bytes)] of a multipart/form-data body, parsed with the standard
    library (python-multipart is not a dependency). Strict: anything odd is a 422."""
    head = Message()
    head["content-type"] = content_type
    boundary = head.get_param("boundary")
    if head.get_content_type() != "multipart/form-data" or not isinstance(boundary, str) \
            or not 1 <= len(boundary) <= 70:
        raise UploadError(422, "not_multipart")
    marker = b"--" + boundary.encode("latin-1", "replace")
    pieces = body.split(marker)
    if len(pieces) < 3 or not pieces[-1].startswith(b"--") or len(pieces) - 2 > MAX_PARTS:
        raise UploadError(422, "malformed")
    parts = []
    for piece in pieces[1:-1]:
        if not piece.startswith(b"\r\n"):
            raise UploadError(422, "malformed")
        piece = piece[2:]
        raw, gap, value = piece.partition(b"\r\n\r\n")
        if not gap or not value.endswith(b"\r\n"):
            raise UploadError(422, "malformed")
        part = Message()
        for line in raw.decode("utf-8", "replace").split("\r\n"):
            key, colon, text = line.partition(":")
            if colon and key.strip().lower() == "content-disposition":
                part["content-disposition"] = text.strip()
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str):
            raise UploadError(422, "malformed")
        parts.append((dict(name=name, filename=part.get_filename()), value[:-2]))
    return parts


class UploadStorage:
    """Content-addressed files under `var/board-uploads/<session id>/<sha256>.<ext>`, beside the database."""

    def __init__(self, engine, session_id: str):
        name = engine.url.database
        if not name or name == ":memory:":
            raise RuntimeError("board uploads need a file database")
        self.root = Path(name).resolve().parent / "board-uploads" / session_id

    def path(self, sha256: str, media_type: str) -> Path:
        if not SHA.fullmatch(sha256) or media_type not in UPLOAD_TYPES:
            raise ValueError("bad upload key")
        return self.root / f"{sha256}.{UPLOAD_TYPES[media_type][0]}"

    def save(self, sha256: str, media_type: str, data: bytes) -> None:
        target = self.path(sha256, media_type)
        if self.load(sha256, media_type) is not None:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=self.root, prefix="save-", suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def load(self, sha256: str, media_type: str) -> bytes | None:
        try:
            data = self.path(sha256, media_type).read_bytes()
        except (OSError, ValueError):
            return None
        return data if attachments.digest(data) == sha256 else None


MAX_IMAGE_PIXELS = 50_000_000  # width x height, read from the header before anything is decoded
MAX_FRAME_PIXELS = 50_000_000  # all frames of an animation together: the same cap as a still
IMAGE_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF", "image/webp": "WEBP"}


def clean_image(media: str, raw: bytes) -> bytes:
    """The same image, in the same format and at its original size, without metadata (EXIF, ICC, text
    chunks, comments): the EXIF orientation is applied first, alpha is kept, and an animation keeps all
    its frames. UploadError 413 above 50 megapixels, 415 for anything Pillow cannot read."""
    kind = IMAGE_FORMATS[media]
    try:
        with Image.open(io.BytesIO(raw), formats=[kind]) as image:
            if image.format != kind:
                raise UploadError(415, "type_mismatch")
            if image.size[0] * image.size[1] > MAX_IMAGE_PIXELS:
                raise UploadError(413, "too_many_pixels")
            count = getattr(image, "n_frames", 1)
            out = io.BytesIO()
            if count > 1:
                if image.size[0] * image.size[1] * count > MAX_FRAME_PIXELS:
                    raise UploadError(413, "too_many_pixels")
                durations = []  # a first pass reads timings only; the frames are copied one at a time below
                for number in range(count):
                    image.seek(number)
                    durations.append(image.info.get("duration", 100))
                image.seek(0)
                each = (frame.copy() for frame in ImageSequence.Iterator(image))
                first = next(each)
                options = dict(save_all=True, append_images=each, loop=image.info.get("loop", 0),
                               duration=durations)
                if kind == "WEBP":
                    options["lossless"] = True
                first.save(out, kind, **options)
                return out.getvalue()
            image.load()
            upright = ImageOps.exif_transpose(image)
            turned = upright is not image
            if kind == "PNG" and upright.mode == "P" and "transparency" in upright.info:
                upright = upright.convert("RGBA")
            transparency = upright.info.get("transparency") if kind == "GIF" else None
            upright.info.clear()
            if kind == "JPEG":
                options = dict(quality=95) if turned else dict(quality="keep", subsampling="keep")
                upright.save(out, "JPEG", **options)
            elif kind == "PNG":
                upright.save(out, "PNG", optimize=True)
            elif kind == "WEBP":
                upright.save(out, "WEBP", lossless=True)
            else:
                upright.save(out, "GIF", **({} if transparency is None else dict(transparency=transparency)))
            return out.getvalue()
    except UploadError:
        raise
    except Image.DecompressionBombError:
        raise UploadError(413, "too_many_pixels") from None
    except Exception:  # noqa: BLE001 - Pillow raises many types for hostile or truncated files
        raise UploadError(415, "unsupported_type") from None


def prepare_upload(name: str, raw: bytes) -> tuple[str, bytes]:
    """(media type, bytes to store): images are cleaned of metadata at full quality, everything else as sent."""
    media = sniff(name, raw)
    return (media, clean_image(media, raw)) if media in IMAGE_FORMATS else (media, raw)


HISTORY_CHECKPOINTS, HISTORY_SESSIONS, HISTORY_CHANGES = 200, 20, 20


def path_changes(root: Path, start: str | None, cps: list[dict], path: str):
    """(changes oldest first, truncated) for `path` across one session's checkpoints, comparing blob ids;
    None when a tree object is missing or the path is unsafe. Each change is (status, checkpoint or None
    for the session start, revision, previous revision). The baseline is the start tree; when the 200
    checkpoint window cuts the list it is the checkpoint just before the window (no start entry); with no
    start tree the first checkpoint's own state is the baseline and is reported as "start" at that checkpoint."""
    cut = len(cps) > HISTORY_CHECKPOINTS
    window = cps[-HISTORY_CHECKPOINTS:]
    base = cps[-HISTORY_CHECKPOINTS - 1]["tree"] if cut else start
    ids = blob_ids(root, ([base] if base else []) + [c["tree"] for c in window], path)
    if ids is None:
        return None
    previous_id, previous_tree, changes = None, None, []
    if base:
        previous_id, previous_tree = ids.pop(0), base
        if previous_id and not cut:
            changes.append(("start", None, base, None))
    elif window:  # no start tree: the first checkpoint is the baseline, never an invented "added"
        previous_id, previous_tree = ids[0], window[0]["tree"]
        if previous_id:
            changes.append(("start", window[0], previous_tree, None))
        window, ids = window[1:], ids[1:]
    for c, oid in zip(window, ids):
        if oid != previous_id:
            status = "added" if previous_id is None else "deleted" if oid is None else "changed"
            changes.append((status, c, c["tree"], previous_tree if previous_id else None))
            previous_id, previous_tree = oid, c["tree"]
    return changes, cut


def item_path(row) -> str | None:
    content = row.content if isinstance(row.content, dict) else {}
    holder = content.get("after") if isinstance(content.get("after"), dict) else content
    path = holder.get("path")
    return path if isinstance(path, str) else None


def item_history(engine, root: Path, session_id: str, project_id: str, row) -> dict:
    source = row.source if isinstance(row.source, dict) else {}
    content = row.content if isinstance(row.content, dict) else {}
    after = content.get("after") if isinstance(content.get("after"), dict) else content
    turn, prompt = source.get("turn"), source.get("prompt")
    out = dict(item_id=row.id, path=None, versions=[], other_sessions=[], truncated=False,
               origin=dict(by="agent" if row.origin == "agent" else "auto" if row.auto_key else "human",
                           turn=turn if isinstance(turn, int) else None,
                           prompt=prompt if isinstance(prompt, str) else None,
                           at=row.created_at.isoformat() if row.created_at else None))
    path = item_path(row)
    if path is None or len(path) > 1000 or "\x00" in path or "\r" in path or "\n" in path or protected(path) \
            or not _safe_relative(path):
        return out  # a protected or unsafe path reveals nothing, not even that it exists
    out["path"] = path
    with Session(engine) as s:
        mine = s.get(db.AgentSession, session_id)
        start = mine.start_tree if mine and mine.start_tree and REV.fullmatch(mine.start_tree) else None
        cps = checkpoints(s, session_id)
        others = []
        have = select(db.SessionEvent.session_id).where(db.SessionEvent.kind == "turn.checkpoint").distinct()
        rows = list(s.scalars(select(db.AgentSession).where(
            db.AgentSession.project_id == project_id, db.AgentSession.id != session_id,
            db.AgentSession.id.in_(have)).order_by(db.AgentSession.created_at.desc(), db.AgentSession.id)
            .limit(HISTORY_SESSIONS + 1)))
        if len(rows) > HISTORY_SESSIONS:
            out["truncated"] = True
        for other in rows[:HISTORY_SESSIONS]:
            others.append((other, other.start_tree if other.start_tree and REV.fullmatch(other.start_tree) else None,
                           checkpoints(s, other.id)))
    wanted = after.get("revision") if isinstance(after.get("revision"), str) else None
    found = path_changes(root, start, cps, path)
    if found is not None:
        changes, cut = found
        out["truncated"] = out["truncated"] or cut
        out["versions"] = [dict(revision=rev, previous=prev, status=status, turn=c["turn"] if c else None,
                                prompt=c["prompt"] if c else None, at=c["at"] if c else None,
                                current=rev == wanted) for status, c, rev, prev in reversed(changes)]
        if out["versions"] and not any(v["current"] for v in out["versions"]):
            out["versions"][0]["current"] = True  # the card's own revision is not a version: the newest stands for it
    for other, other_start, other_cps in others:
        try:
            found = path_changes(root, other_start, other_cps, path)
        except Exception:  # noqa: BLE001  one session's trouble never fails the route
            found = None
        if not found:
            continue
        changes, cut = found
        turns = [c for c in reversed(changes) if c[1] is not None and c[0] != "start"]
        if not turns:
            continue
        if cut or len(turns) > HISTORY_CHANGES:
            out["truncated"] = True
        out["other_sessions"].append(dict(
            session_id=other.id, provider=other.provider, model=other.model,
            started_at=other.created_at.isoformat() if other.created_at else None,
            changes=[dict(turn=c["turn"], prompt=c["prompt"], status=status)
                     for status, c, _, _ in turns[:HISTORY_CHANGES]]))
    return out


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
            items = s.scalars(select(db.BoardItem).filter_by(session_id=session_id, closed=False)
                              .order_by(db.BoardItem.z, db.BoardItem.created_at, db.BoardItem.id))
            closed = s.scalar(select(func.count()).select_from(db.BoardItem)
                              .filter_by(session_id=session_id, closed=True))
            return dict(scene=board.scene if board else [], viewport=board.viewport if board else None,
                        revision=board.revision if board else 0, items=[item_view(i) for i in items],
                        closed_count=closed)

    @api.get("/closed")
    def read_closed(request: Request, project_id: str, session_id: str):
        """T-DIR-11: the closed cards, newest change first, without content. closed_at is null: there is no
        column or event for it, so the order is the item's last update."""
        with Session(engine) as s:
            check(request, s, project_id, session_id)
            rows = s.scalars(select(db.BoardItem).filter_by(session_id=session_id, closed=True)
                             .order_by(db.BoardItem.updated_at.desc(), db.BoardItem.id.desc())
                             .limit(MAX_CLOSED_LIST))
            return dict(items=[dict(id=r.id, kind=r.kind, title=r.title, origin=r.origin, source=r.source,
                                    closed_at=None) for r in rows])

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
            if data.closed is False and data.hidden is None:
                row.hidden = False  # a reopened card is visible
            s.commit()
            return item_view(row)

    @api.get("/items/{item_id}/history")
    def item_history_route(request: Request, project_id: str, session_id: str, item_id: str):
        """T-DIR-6: where an item came from, its versions across this session's turns and the other
        sessions of the project that changed the same path. Ids and prompts only, never file content."""
        with Session(engine) as s:
            check(request, s, project_id, session_id)
            row = s.get(db.BoardItem, item_id)
            if row is None or row.session_id != session_id:
                raise HTTPException(404)
            s.expunge(row)
        return item_history(engine, Path(request.app.state.active[project_id].root), session_id, project_id, row)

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

    # No finite_json here: that dependency reads the whole body as JSON, and this body is a file.
    locks, locks_guard = {}, threading.Lock()

    def session_lock(session_id: str) -> threading.Lock:
        with locks_guard:
            return locks.setdefault(session_id, threading.Lock())

    uploads = APIRouter(prefix="/api/projects/{project_id}/sessions/{session_id}/board/uploads",
                        dependencies=[Depends(guard)])

    def store_upload(project_id: str, session_id: str, request: Request, content_type: str, body: bytes):
        fields, file = {}, None
        for info, value in multipart(content_type, body):
            name = info["name"]
            if name in ("x", "y") and name not in fields:
                try:
                    fields[name] = float(value.decode("ascii"))
                except (UnicodeDecodeError, ValueError):
                    raise UploadError(422, "bad_position") from None
                if not math.isfinite(fields[name]) or abs(fields[name]) > 1e7:
                    raise UploadError(422, "bad_position")
            elif name == "file" and file is None:
                file = (clean_name(info["filename"]), value)
            else:
                raise UploadError(422, "unexpected_field")
        if file is None:
            raise UploadError(422, "no_file")
        name, raw = file
        if len(raw) > MAX_UPLOAD:
            raise UploadError(413, "too_large")
        media, data = prepare_upload(name, raw)
        name = name[:200]
        sha = attachments.digest(data)
        storage = UploadStorage(engine, session_id)
        with session_lock(session_id):  # count, store and insert as one step: two uploads cannot both take the last slot
            with Session(engine) as s:
                check(request, s, project_id, session_id)
                rows = list(s.scalars(select(db.BoardItem).filter_by(session_id=session_id)))
                used = [i.content for i in rows if isinstance(i.content, dict) and "upload" in i.content]
                total = sum(c.get("bytes", 0) for c in used if isinstance(c.get("bytes"), int))
                if len(rows) >= MAX_ITEMS or len(used) >= MAX_UPLOADS or total + len(data) > MAX_UPLOAD_TOTAL:
                    raise UploadError(409, "too_many")
                storage.save(sha, media, data)
                right = max((i.x + i.width for i in rows), default=None)
                kind = UPLOAD_TYPES[media][1]
                width = 360 if kind in ("image", "model") else 400
                row = db.BoardItem(
                    session_id=session_id, kind=kind, title=name, origin="human",
                    source=dict(turn=None, prompt=None, path=None, revision=None),
                    content=dict(upload=sha, media_type=media, name=name, bytes=len(data)),
                    x=fields.get("x", 0.0 if right is None else right + GAP), y=fields.get("y", 0.0),
                    width=width, height=CARD_HEIGHT, z=max((i.z for i in rows), default=-1) + 1, hidden=False)
                s.add(row)
                s.commit()
                return item_view(row)

    @uploads.post("", status_code=201)
    async def upload(request: Request, project_id: str, session_id: str):
        with Session(engine) as s:
            check(request, s, project_id, session_id)
        content_type = request.headers.get("content-type", "")
        try:
            declared = int(request.headers.get("content-length", "0"))
        except ValueError:
            raise HTTPException(400) from None
        limit = MAX_UPLOAD + 64 * 1024  # the file plus the multipart framing
        if declared > limit:
            raise HTTPException(413, dict(code="too_large", limit=MAX_UPLOAD))
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > limit:
                raise HTTPException(413, dict(code="too_large", limit=MAX_UPLOAD))
        try:
            return await run_in_threadpool(store_upload, project_id, session_id, request, content_type, bytes(body))
        except UploadError as exc:
            detail = dict(code=exc.code, limit=MAX_UPLOAD) if exc.status == 413 else exc.code
            if exc.code == "too_many":
                detail = dict(code="too_many", limit=MAX_UPLOADS)
            raise HTTPException(exc.status, detail) from None

    @uploads.get("/{sha256}")
    def upload_bytes(request: Request, project_id: str, session_id: str, sha256: str):
        if not SHA.fullmatch(sha256):
            raise HTTPException(404)
        with Session(engine) as s:
            check(request, s, project_id, session_id)
            media = next((i.content.get("media_type") for i in s.scalars(
                select(db.BoardItem).filter_by(session_id=session_id))
                if isinstance(i.content, dict) and i.content.get("upload") == sha256), None)
        data = UploadStorage(engine, session_id).load(sha256, media) if media in UPLOAD_TYPES else None
        if data is None:
            raise HTTPException(404)
        return Response(data, headers={**FILE_HEADERS, "Content-Type": SERVED_AS.get(media, media)})

    outer = APIRouter()
    outer.include_router(api)
    outer.include_router(files)
    outer.include_router(uploads)
    return outer
