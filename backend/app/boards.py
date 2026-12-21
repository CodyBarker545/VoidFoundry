"""T-DIR-3a: the whiteboard behind a session's chat, and its storage.

One board per session: the human's own Excalidraw scene (stored as given, saved with an optimistic
revision so a stale tab cannot overwrite a newer save) and item cards (notes, code, diffs, documents
now; files and models from T-DIR-4). Items are never deleted: hiding is the delete. Past (ended)
sessions keep a rearrangeable board.
"""
import copy
import io
import json
import math
import os
import re
import logging
import subprocess
import tempfile
import threading
import zipfile
import zlib
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from PIL import Image, ImageOps
from sqlalchemy import func, select, update
from fastapi import Query, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from . import attachments, board_mcp
from .assets import glb_problem
from . import database as db
from .chat import guard
from .gitsafe import GitError
from .local import _safe_relative, blob_ids, blob_info, changed_paths, object_exists, path_diff, read_blob
from .scope import protected
from .worker import REV

log = logging.getLogger(__name__)

MAX_SCENE_BYTES = 1024 * 1024
MAX_ITEMS = 500
MIN_SQLITE_INT, MAX_SQLITE_INT = -(2**63), 2**63 - 1
MAX_CLOSED_LIST = 500
MAX_TEXT = 200_000
MAX_NOTE_TEXT = 20_000  # what the board's note form allows, and what an edit may hold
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
PDF_MEDIA = "application/pdf"
DOCX_MEDIA = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
DOCUMENT_EXT = {".md", ".markdown", ".txt", ".pdf", ".docx"}
# Source and config files shown read-only as text (never run or rendered). A dropped file must carry one of these names.
SOURCE_EXT = {".cs", ".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".gd", ".tscn", ".tres", ".gdshader", ".shader", ".hlsl",
              ".glsl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".xml", ".html", ".css", ".scss", ".sql", ".sh", ".ps1",
              ".bat", ".lua", ".java", ".kt", ".go", ".rs", ".c", ".h", ".cpp", ".hpp", ".rb", ".php", ".swift"}
CODE_EXT = SOURCE_EXT | {".svg"}
OLD_DOC = "Old .doc files can't be shown; save it as .docx"
SERVED_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp", ".glb": "model/gltf-binary", ".gltf": "model/gltf+json",
                ".pdf": PDF_MEDIA, ".docx": DOCX_MEDIA}
MAX_DOCX_EXPANDED = 200 * 1024 * 1024  # what a .docx may unpack to; a zip bomb is refused before the browser opens it


def is_docx(data: bytes) -> bool:
    """A real .docx: a zip holding the content-types part and word/document.xml, no macro project, and members
    that really unpack to what they declare, MAX_DOCX_EXPANDED in all.

    The declared sizes are not trusted, because the browser's unzipper inflates the whole stream whatever they
    say, while zipfile stops at the declared size (and, with a CRC forged to match that prefix, reports no
    error). So every member is inflated here, in chunks that are counted and dropped. Guarded: the real size of
    each member as listed in the central directory zipfile reads, its CRC, and the total work (entries may not
    share compressed bytes; only stored and deflated members, the ones that inflate in bounded steps)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            names = {i.filename for i in infos}
            return ("[Content_Types].xml" in names and "word/document.xml" in names and "word/vbaProject.bin" not in names
                    and len(infos) <= 5000 and sum(i.file_size for i in infos) <= MAX_DOCX_EXPANDED
                    and sum(i.compress_size for i in infos) <= len(data)
                    and all(_unpacks_as_declared(z, i) for i in infos))
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError, NotImplementedError, RuntimeError):
        return False


def _unpacks_as_declared(z: zipfile.ZipFile, info: zipfile.ZipInfo) -> bool:
    """Read one member through, never holding more than a chunk; False or an error when it is not as declared."""
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        return False
    probe = copy.copy(info)
    probe.file_size = info.file_size + 1  # zipfile cuts at this size: one byte of room shows a longer stream
    size = 0
    with z.open(probe) as member:
        while chunk := member.read(65536):
            size += len(chunk)
    return size == info.file_size


def served_problem(path: str, data: bytes) -> bool:
    """True when the bytes are not what the file's name says, for the types the board checks by content."""
    ext = PurePosixPath(path).suffix.lower()
    if ext == ".pdf":
        return not data.startswith(b"%PDF-")
    if ext == ".docx":
        return not is_docx(data)
    if ext in SOURCE_EXT or ext in (".md", ".markdown", ".txt"):
        return b"\x00" in data
    return False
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
            unkeyed = [i for i in items if not i.auto_key and i.origin in ("auto", "agent")]
            # Downgrading the automatic-item schema preserves cards but drops their keys.
            for item in unkeyed:
                path = item.source.get("path") if isinstance(item.source, dict) else None
                if item.origin == "auto" and isinstance(path, str) and path not in by_key:
                    item.auto_key = path
                    by_key[path] = item
            count = len(items)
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
                    if count >= MAX_ITEMS or len(by_key) >= MAX_AUTO_ITEMS:
                        if not warned:
                            log.warning("board: session %s has %d automatic items; more are skipped",
                                        session_id, MAX_AUTO_ITEMS)
                            warned = True
                        continue
                    if turn not in columns:
                        columns[turn] = [0.0 if right is None else right + GAP, 0.0]
                    column = columns[turn]
                    width = 360 if kind in ("model", "image") else 400
                    z = min(z + 1, MAX_SQLITE_INT)
                    item = db.BoardItem(session_id=session_id, kind=kind, title=PurePosixPath(path).name,
                                        origin="auto", source=source, content=content, x=column[0], y=column[1],
                                        width=width, height=CARD_HEIGHT, z=z, hidden=False, auto_key=path)
                    column[1] += CARD_HEIGHT + GAP
                    right = column[0] + width if right is None else max(right, column[0] + width)
                    s.add(item)
                    count += 1
                    by_key[path] = item
                for event_id, _, data in made:  # the agent's posts go below this turn's automatic cards
                    key = f"post:{event_id}"
                    if key in by_key:
                        continue
                    shown = post_card(data, c, start)
                    if shown is None:
                        continue
                    kind, title, content, source = shown
                    preserved = next((item for item in unkeyed if item.auto_key is None and item.origin == "agent"
                                      and (item.kind, item.content, item.source) == (kind, content, source)), None)
                    if preserved is not None:
                        preserved.auto_key = key
                        by_key[key] = preserved
                        continue
                    if count >= MAX_ITEMS or len(by_key) >= MAX_AUTO_ITEMS:
                        if not warned:
                            log.warning("board: session %s has %d automatic items; more are skipped",
                                        session_id, MAX_AUTO_ITEMS)
                            warned = True
                        continue
                    if turn not in columns:
                        columns[turn] = [0.0 if right is None else right + GAP, 0.0]
                    column = columns[turn]
                    width = 360 if kind in ("model", "image") else 400
                    z = min(z + 1, MAX_SQLITE_INT)
                    item = db.BoardItem(session_id=session_id, kind=kind, title=title, origin="agent",
                                        source=source, content=content, x=column[0], y=column[1],
                                        width=width, height=CARD_HEIGHT, z=z, hidden=False, auto_key=key)
                    column[1] += CARD_HEIGHT + GAP
                    right = column[0] + width if right is None else max(right, column[0] + width)
                    s.add(item)
                    count += 1
                    by_key[key] = item
            s.commit()
        except (IntegrityError, OperationalError):
            s.rollback()  # another reader got there first: the caller re-reads what it wrote
Number = Field(strict=True, allow_inf_nan=False)


class Viewport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float = Number
    y: float = Number
    zoom: float = Field(strict=True, allow_inf_nan=False, gt=0)


class SceneSave(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scene: list[dict[str, Any]]
    viewport: Viewport | None = None
    revision: StrictInt = Field(ge=0, lt=MAX_SQLITE_INT)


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
    width: float = Field(strict=True, allow_inf_nan=False, ge=40, le=4000)
    height: float = Field(strict=True, allow_inf_nan=False, ge=40, le=4000)


class ItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float | None = Field(default=None, strict=True, allow_inf_nan=False)
    y: float | None = Field(default=None, strict=True, allow_inf_nan=False)
    width: float | None = Field(default=None, strict=True, allow_inf_nan=False, ge=40, le=4000)
    height: float | None = Field(default=None, strict=True, allow_inf_nan=False, ge=40, le=4000)
    z: StrictInt | None = Field(default=None, ge=MIN_SQLITE_INT, le=MAX_SQLITE_INT)
    hidden: StrictBool | None = None
    closed: StrictBool | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    text: str | None = Field(default=None, max_length=MAX_NOTE_TEXT)  # a note's text; refused for any other kind


def item_view(row):
    return dict(id=row.id, kind=row.kind, title=row.title, origin=row.origin, source=row.source,
                content=row.content, x=row.x, y=row.y, width=row.width, height=row.height, z=row.z,
                hidden=row.hidden, created_at=row.created_at, updated_at=row.updated_at)


class BoardRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def redacted_validation(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "invalid board data") from None

        return redacted_validation


def parse_finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number


def reject_non_finite(value):
    raise ValueError(value)


async def finite_json(request: Request):
    """422 for NaN or Infinity anywhere in a JSON body. Checked before validation: pydantic would
    echo the value in its error, and a non-finite number cannot be serialized into that response."""
    body = await request.body()
    if body:
        try:
            json.loads(body, parse_constant=reject_non_finite, parse_float=parse_finite_float)
        except (ValueError, RecursionError):
            raise HTTPException(422, "invalid board data") from None


# ---- T-DIR-5: files the human drops onto the board. Stored by Foundry beside the database, never in the project.
MAX_UPLOAD = 25 * 1024 * 1024
MAX_UPLOADS = 200
MAX_UPLOAD_TOTAL = 500 * 1024 * 1024
MAX_PARTS = 8
# What an item's `content.upload` file is served as, by the type its content proved to be.
UPLOAD_TYPES = {"image/png": ("png", "image"), "image/jpeg": ("jpg", "image"), "image/gif": ("gif", "image"),
                "image/webp": ("webp", "image"), "model/gltf-binary": ("glb", "model"),
                "text/markdown": ("md", "document"), "text/plain": ("txt", "document"),
                PDF_MEDIA: ("pdf", "document"), DOCX_MEDIA: ("docx", "document"), "text/x-source": ("txt", "code")}
SERVED_AS = {"text/markdown": "text/plain; charset=utf-8", "text/plain": "text/plain; charset=utf-8",
             "text/x-source": "text/plain; charset=utf-8"}
NAME_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
            ".webp": "image/webp", ".glb": "model/gltf-binary", ".md": "text/markdown", ".txt": "text/plain",
            ".pdf": PDF_MEDIA, ".docx": DOCX_MEDIA, **{ext: "text/x-source" for ext in SOURCE_EXT}}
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
        if glb_problem(data) is not None:
            raise UploadError(415, "unsupported_type")
        found = "model/gltf-binary"
    elif data.startswith(b"%PDF-"):
        found = PDF_MEDIA
    elif data[:4] == b"PK\x03\x04":
        if not is_docx(data):  # some other zip (.xlsx, .zip, a macro document): not shown
            raise UploadError(415, "unsupported_type")
        found = DOCX_MEDIA
    elif data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" and PurePosixPath(name.lower()).suffix == ".doc":
        raise UploadError(415, "old_doc")
    else:
        found = NAME_EXT.get(PurePosixPath(name.lower()).suffix)
        if found not in ("text/markdown", "text/plain", "text/x-source") or b"\x00" in data:
            raise UploadError(415, "old_doc" if PurePosixPath(name.lower()).suffix == ".doc" else "unsupported_type")
        try:
            text = data.decode("utf-8-sig").lstrip()
        except UnicodeDecodeError:
            raise UploadError(415, "unsupported_type") from None
        # Source files are only ever shown as text (served as text/plain under a sandbox), so markup in them is just text.
        if found != "text/x-source" and re.match(r"(?is)(?:<\?xml[^>]*\?>\s*)?(?:<!--.*?-->\s*)*"
                    r"<(?:!doctype\s+(?:html|svg)\b|/?(?:html|head|body|script|iframe|svg)\b)", text):
            raise UploadError(415, "unsupported_type")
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
    if not re.fullmatch(r"[A-Za-z0-9'()+_,./:=? -]{1,70}", boundary) or boundary.endswith(" "):
        raise UploadError(422, "not_multipart")
    marker = b"--" + boundary.encode("ascii")
    opening = marker + b"\r\n"
    if not body.startswith(opening):
        raise UploadError(422, "malformed")
    delimiter = re.compile(b"\r\n" + re.escape(marker) + rb"(?=\r\n|--(?:\r\n|\Z))")
    parts, cursor = [], len(opening)
    for _ in range(MAX_PARTS):
        header_end = body.find(b"\r\n\r\n", cursor, cursor + 8192)
        if header_end == -1:
            raise UploadError(422, "malformed")
        part, seen = Message(), set()
        for line in body[cursor:header_end].decode("utf-8", "replace").split("\r\n"):
            key, colon, text = line.partition(":")
            key = key.lower()
            if not colon or not re.fullmatch(r"[a-z0-9-]+", key) or key in seen:
                raise UploadError(422, "malformed")
            seen.add(key)
            if key == "content-disposition":
                part[key] = text.strip()
        params = part.get_params(header="content-disposition") or []
        names = [key for key, _ in params[1:]]
        name = part.get_param("name", header="content-disposition")
        if (part.get_content_disposition() != "form-data" or len(set(names)) != len(names)
                or not isinstance(name, str) or not name):
            raise UploadError(422, "malformed")
        start = header_end + 4
        match = delimiter.search(body, start)
        if match is None:
            raise UploadError(422, "malformed")
        parts.append((dict(name=name, filename=part.get_filename()), body[start:match.start()]))
        cursor = match.end()
        if body.startswith(b"--", cursor):
            if body[cursor + 2:] not in (b"", b"\r\n"):
                raise UploadError(422, "malformed")
            return parts
        cursor += 2
    raise UploadError(422, "malformed")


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

    def save(self, sha256: str, media_type: str, data: bytes) -> bool:
        target = self.path(sha256, media_type)
        if self.load(sha256, media_type) is not None:
            return False
        self.root.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=self.root, prefix="save-", suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return True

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
                durations, pixels = [], 0
                loop = image.info.get("loop", 0)
                default_image = kind == "PNG" and image.info.get("default_image", False)
                for number in range(count):
                    image.seek(number)
                    width, height = image.size
                    pixels += width * height
                    if width * height > MAX_IMAGE_PIXELS or pixels > MAX_FRAME_PIXELS:
                        raise UploadError(413, "too_many_pixels")
                    if not default_image or number:
                        durations.append(image.info.get("duration", 100))

                class CleanFrames:
                    """Frames after the first, converted one at a time. Re-iterable: Pillow's PNG writer
                    walks the appended images twice, and a plain generator would be empty the second time."""
                    def __iter__(self):
                        for number in range(1, count):
                            image.seek(number)
                            yield flat()

                def flat():
                    # PNG frames are rebuilt in RGBA so no chunk survives; GIF and WebP frames stay as decoded
                    frame = image.convert("RGBA") if kind == "PNG" else image.copy()
                    for key in [k for k in frame.info if k not in ("transparency", "duration", "disposal")]:
                        del frame.info[key]  # comments, ICC, text chunks; transparency and timing are not metadata
                    return frame

                image.seek(0)
                first = flat()
                each = CleanFrames()
                options = dict(save_all=True, append_images=each, loop=loop, duration=durations)
                if default_image:
                    options["default_image"] = True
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
    edited = content.get("edited")
    if isinstance(edited, dict) and edited.get("by") == "human":  # a person changed this item's text after it was made
        out["edited"] = dict(by="human", at=edited.get("at") if isinstance(edited.get("at"), str) else None,
                             count=edited.get("count") if isinstance(edited.get("count"), int) else 1)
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
                    dependencies=[Depends(guard), Depends(finite_json)], route_class=BoardRoute)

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

    def lock_item_writes(s: Session, session_id: str):
        # SQLite serializes writers. Take the write lock before inspecting the quota,
        # including when a separate process is deriving cards through the board CAS.
        row = db.AgentSession
        s.execute(update(row).where(row.id == session_id).values(updated_at=row.updated_at))

    @api.post("/items", status_code=201)
    def add_item(request: Request, project_id: str, session_id: str, data: ItemCreate):
        with Session(engine) as s:
            check(request, s, project_id, session_id)
            if data.content.language is not None and data.kind != "code":
                raise HTTPException(422, "language applies to code items only")
            lock_item_writes(s, session_id)
            count = s.scalar(select(func.count()).select_from(db.BoardItem).filter_by(session_id=session_id))
            if count >= MAX_ITEMS:
                raise HTTPException(409, dict(code="too_many", limit=MAX_ITEMS))
            top = s.scalar(select(func.max(db.BoardItem.z)).filter_by(session_id=session_id))
            row = db.BoardItem(
                session_id=session_id, kind=data.kind, title=data.title, origin="human",
                source=data.source.model_dump(), content=data.content.model_dump(exclude_none=True),
                x=data.x, y=data.y, width=data.width, height=data.height, z=min((-1 if top is None else top) + 1, MAX_SQLITE_INT),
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
            changes = data.model_dump(exclude_unset=True)
            for name, value in changes.items():
                if value is None:
                    raise HTTPException(422, f"{name} cannot be null")
            text = changes.pop("text", None)
            if text is not None:
                if row.kind != "note":
                    raise HTTPException(422, "text can be edited on notes only")
                content = row.content if isinstance(row.content, dict) else {}
                backed = item_path(row) is not None or isinstance(content.get("upload"), str)
                if backed or not text.strip():
                    raise HTTPException(422, "text edits require an inline note and nonblank text")
                old = content.get("text")
                derived = isinstance(old, str) and row.title == (old.split("\n")[0][:60] or "Note")
                if derived and "title" not in changes:
                    row.title = text.split("\n")[0][:60] or "Note"  # the title was the first line: it follows the text
                edited = content.get("edited") if isinstance(content.get("edited"), dict) else {}
                row.content = {**content, "text": text, "edited": dict(
                    by="human", at=datetime.now(timezone.utc).isoformat(), count=min(int(edited.get("count", 0)) + 1, 1_000_000))}
            for name, value in changes.items():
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
        except (GitError, OSError, ValueError, subprocess.SubprocessError):
            raise HTTPException(404) from None
        if served_problem(path, data):
            raise HTTPException(415, dict(code="unsupported_type"))
        kind = SERVED_TYPES.get(PurePosixPath(path).suffix.lower(), "text/plain; charset=utf-8")
        return Response(data, headers={**FILE_HEADERS, "Content-Type": kind})

    @files.get("/diff")
    def file_diff(request: Request, project_id: str, session_id: str, path: str,
                  to: str, source: str = Query(default="", alias="from")):
        root, known = session_revisions(request, project_id, session_id)
        old = None if source in ("", "empty") else source
        before, after = (file_info(root, known, rev, path) for rev in (old, to))
        if to not in known or (old is not None and old not in known) or not (before or after):
            raise HTTPException(404)
        if any(f[1] > MAX_FILE_BYTES for f in (before, after) if f):
            raise HTTPException(413, dict(code="too_large", limit=MAX_FILE_BYTES))
        try:
            data, cut = path_diff(root, old, to, path, MAX_DIFF_BYTES, before, after)
        except (GitError, OSError, ValueError, subprocess.SubprocessError):
            raise HTTPException(404) from None
        encoded = data.decode("utf-8", errors="replace").encode("utf-8")
        if cut or len(encoded) > MAX_DIFF_BYTES:
            notice = b"\n[diff truncated]\n"[:MAX_DIFF_BYTES]
            prefix = encoded[:MAX_DIFF_BYTES - len(notice)].decode("utf-8", errors="ignore").encode("utf-8")
            encoded = prefix + notice
        return Response(encoded, headers={**FILE_HEADERS, "Content-Type": "text/plain; charset=utf-8"})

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
                lock_item_writes(s, session_id)
                rows = list(s.scalars(select(db.BoardItem).filter_by(session_id=session_id)))
                used = [i.content for i in rows if isinstance(i.content, dict) and "upload" in i.content]
                total = sum(c.get("bytes", 0) for c in used if isinstance(c.get("bytes"), int))
                if len(rows) >= MAX_ITEMS or len(used) >= MAX_UPLOADS or total + len(data) > MAX_UPLOAD_TOTAL:
                    raise UploadError(409, "too_many")
                right = max((i.x + i.width for i in rows), default=None)
                kind = UPLOAD_TYPES[media][1]
                width = 360 if kind in ("image", "model") else 400
                row = db.BoardItem(
                    session_id=session_id, kind=kind, title=name, origin="human",
                    source=dict(turn=None, prompt=None, path=None, revision=None),
                    content=dict(upload=sha, media_type=media, name=name, bytes=len(data)),
                    x=fields.get("x", 0.0 if right is None else right + GAP), y=fields.get("y", 0.0),
                    width=width, height=CARD_HEIGHT, hidden=False,
                    z=min(max((i.z for i in rows), default=-1) + 1, MAX_SQLITE_INT))
                created = storage.save(sha, media, data)
                try:
                    s.add(row)
                    s.commit()
                except Exception:
                    if created and not any(c.get("upload") == sha and c.get("media_type") == media for c in used):
                        storage.path(sha, media).unlink(missing_ok=True)
                    raise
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
