"""Append and verify the local operator audit chain."""
from datetime import UTC, datetime
from hashlib import sha256
import json
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import JsonValue
from sqlalchemy import Engine, String, cast, insert, select, text
from sqlalchemy.orm import Session
from typing_extensions import TypedDict

from .database import AuditLog
from .secretscan import find_secret

GENESIS = "0" * 64
REDACTED = "[redacted]"
_append_lock = Lock()


class AuditPayload(TypedDict):
    seq: int
    created_at: str
    project_id: str | None
    actor: str
    action: str
    subject_type: str
    subject_id: str
    data: dict[str, JsonValue]
    prev_hash: str


class AuditEntry(AuditPayload):
    id: str
    hash: str


class Verification(TypedDict):
    ok: bool
    rows: int
    first_bad_seq: int | None
    reason: str | None


def _utc_iso(moment: datetime) -> str:
    # SQLite returns naive datetimes for the application's UTC DateTime columns.
    return (moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)).isoformat()


def _canonical(value: JsonValue | AuditPayload) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest(payload: AuditPayload) -> str:
    return sha256(_canonical(payload)).hexdigest()


def _screen(value: JsonValue, key: str = "") -> JsonValue:
    if isinstance(value, str):
        return REDACTED if find_secret(value) or find_secret(f"{key}={value}") else value
    if isinstance(value, list):
        return [_screen(item, key) for item in value]
    if isinstance(value, dict):
        return _screen_data(value)
    return value


def _screen_data(data: dict[str, JsonValue]) -> dict[str, JsonValue]:
    screened: dict[str, JsonValue] = {}
    for key, value in data.items():
        if find_secret(key):
            screened[REDACTED] = REDACTED
        else:
            screened[key] = _screen(value, key)
    return screened


def record(session_or_engine: Session | Engine, *, action: str, actor: str, project_id: str | None,
           subject_type: str, subject_id: str, data: dict[str, JsonValue]) -> None:
    """Append metadata supplied by trusted callers. A caller-owned session owns the commit."""
    if isinstance(session_or_engine, Engine):
        with Session(session_or_engine) as session, session.begin():
            record(session, action=action, actor=actor, project_id=project_id,
                   subject_type=subject_type, subject_id=subject_id, data=data)
        return

    session = session_or_engine
    screened = _screen_data(data)
    if len(_canonical(screened)) > 4096:
        raise ValueError("Audit data exceeds 4096 bytes")

    # A zero-row INSERT reserves SQLite's writer slot until the caller commits or rolls
    # back. Take it before the process lock, since a caller may already have written.
    session.execute(text("INSERT INTO audit_log (seq) SELECT 0 WHERE 0"))
    with _append_lock, session.no_autoflush:
        tail = session.execute(select(AuditLog.seq, AuditLog.hash).order_by(AuditLog.seq.desc()).limit(1)).one_or_none()
        created = datetime.now(UTC)
        payload = AuditPayload(
            seq=tail.seq + 1 if tail else 1, created_at=_utc_iso(created), project_id=project_id,
            actor=actor, action=action, subject_type=subject_type, subject_id=subject_id,
            data=screened, prev_hash=tail.hash if tail else GENESIS,
        )
        # A Core INSERT executes immediately on the session's connection while the lock is held,
        # exactly what the old Session.flush([row]) did for this one row (flush(objects) is
        # deprecated). It also avoids flushing unrelated pending caller objects.
        session.execute(insert(AuditLog).values(**{**payload, "created_at": created}, hash=_digest(payload)))


def verify(engine: Engine) -> Verification:
    """Verify the stored chain. Anyone with database file access can drop the append-only triggers.

    The row id is outside the hash. Detecting tail truncation requires an external anchor.
    """
    previous = GENESIS
    rows = 0
    first_bad_seq = reason = None
    # Read the serialized fields so malformed on-disk JSON or dates can be reported at
    # the affected sequence instead of breaking SQLAlchemy's result decoding.
    query = select(AuditLog.seq, cast(AuditLog.created_at, String).label("created_at"),
                   AuditLog.project_id, AuditLog.actor, AuditLog.action, AuditLog.subject_type,
                   AuditLog.subject_id, cast(AuditLog.data, String).label("data"),
                   AuditLog.prev_hash, AuditLog.hash).order_by(AuditLog.seq)
    with engine.connect() as connection:
        for row in connection.execute(query):
            rows += 1
            if reason is not None:
                continue
            if row.seq != rows:
                reason = "sequence_gap"
            elif row.prev_hash != previous:
                reason = "previous_hash_mismatch"
            else:
                fields = dict(row._mapping)
                stored_hash = fields.pop("hash")
                try:
                    fields["created_at"] = _utc_iso(datetime.fromisoformat(fields["created_at"]))
                    fields["data"] = json.loads(fields["data"])
                    if _digest(AuditPayload(**fields)) != stored_hash:
                        reason = "hash_mismatch"
                except (ValueError, TypeError, RecursionError):
                    reason = "invalid_payload"
            if reason is not None:
                first_bad_seq = row.seq
            previous = row.hash
    return Verification(ok=reason is None, rows=rows, first_bad_seq=first_bad_seq, reason=reason)


def router(engine: Engine) -> APIRouter:
    from .chat import guard

    api = APIRouter(prefix="/api/audit", dependencies=[Depends(guard)])

    @api.get("")
    def listing(project_id: str | None = None, action: str | None = None,
                limit: Annotated[int, Query(ge=1, le=500)] = 100,
                before_seq: Annotated[int | None, Query(ge=1)] = None) -> list[AuditEntry]:
        query = select(AuditLog).order_by(AuditLog.seq.desc()).limit(limit)
        if project_id is not None:
            query = query.where(AuditLog.project_id == project_id)
        if action is not None:
            query = query.where(AuditLog.action == action)
        if before_seq is not None:
            query = query.where(AuditLog.seq < before_seq)
        with Session(engine) as session:
            return [AuditEntry(id=row.id, seq=row.seq, created_at=_utc_iso(row.created_at),
                               project_id=row.project_id, actor=row.actor, action=row.action,
                               subject_type=row.subject_type, subject_id=row.subject_id, data=row.data,
                               prev_hash=row.prev_hash, hash=row.hash) for row in session.scalars(query)]

    @api.get("/verify")
    def verification() -> Verification:
        return verify(engine)

    return api
