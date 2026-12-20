"""Interactive human sessions over the existing supervised session runtime."""
import asyncio
import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from subprocess import TimeoutExpired
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field, StrictInt, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, database as db
from .adapters.base import EFFORTS, standard_models
from .attachments import MAX_BASE64, AttachmentError
from .chat import guard
from .execution import OPERATOR
from .gitsafe import GitError, git_bytes
from .scope import matches, normalize as normalize_path, protected
from .secretscan import find_secret
from .worker import REV, UUID
from .planning import Key, Strict
from .sessions import KEPT, MODES, UNCHECKED, SessionError, SessionManager
from .telemetry import accumulate, normalize


log = logging.getLogger(__name__)


class Start(Strict):
    provider: Key
    model: str | None = Field(default=None, min_length=1, max_length=128)
    effort: Literal["low", "medium", "high", "xhigh"] | None = None
    mode: Literal["plan", "ask", "auto"] = "plan"


class Settings(Strict):
    model: str | None = Field(default=None, min_length=1, max_length=128)
    effort: Literal["low", "medium", "high", "xhigh"] | None = None
    mode: Literal["plan", "ask", "auto"] | None = None


class Message(Strict):
    text: str = Field(min_length=1, max_length=90_000)
    attachments: list[str] = Field(default_factory=list, max_length=4)


class Upload(Strict):
    media_type: Literal["image/png", "image/jpeg", "image/webp", "image/gif"]
    data: str = Field(min_length=1)  # base64; the size is checked in attachments.decode (413, not 422)
    name: str | None = Field(default=None, max_length=120)


class Approval(Strict):
    decision: Literal["allow", "allow_session", "deny"]
    note: str | None = Field(default=None, max_length=500)  # "Keep planning" only: told to the agent


class End(Strict):
    outcome: Literal["keep", "discard"]


class Rewind(Strict):
    checkpoint: StrictInt = Field(ge=1, le=100_000)  # no booleans, numeric strings or floats


@dataclass
class Operation:
    initial_turns: int | None = None  # None reserves an end operation
    resolved: set[str] = field(default_factory=set)

    def interruptible(self, turns: int) -> bool:
        # send() clears cancellation before incrementing the turn counter.
        return self.initial_turns is not None and turns > self.initial_turns


def fail(exc: SessionError):
    raise HTTPException(413 if exc.code == "too_large" else 409, dict(code=exc.code, detail=exc.detail)) from None


def owned(row, project_id):
    if row is None or row.project_id != project_id or row.driver != "human":
        raise HTTPException(404)
    return row


def view(row, operation=None):
    branch = (row.workspace or {}).get("branch") if row.state == "active" or row.outcome in KEPT + (UNCHECKED,) else None
    return dict(id=row.id, provider=row.provider, model=row.model, effort=row.effort, mode=row.mode,
                state=row.state, outcome=row.outcome, branch=branch, turns=row.turns, error=row.error,
                tool_calls=row.tool_calls, denials=row.denials,
                running=operation is not None and operation.initial_turns is not None,
                interruptible=operation is not None and operation.interruptible(row.turns),
                telemetry=normalize(row.provider, row.usage), created_at=row.created_at, ended_at=row.ended_at)


def choices(manager: SessionManager, spec):
    modes = MODES[:MODES.index(spec.execution.mode_ceiling) + 1]
    if not spec.permissions.agent_execution:
        return []
    options = {}
    if not spec.permissions.local_models_only:
        for name in spec.permissions.providers:
            if name not in manager.adapters:
                continue
            factory = manager.adapters[name]
            models = sorted({p.model for p in spec.preferences.values() if p.provider == name and p.model})
            catalog_pending = getattr(factory, "model_catalog_pending", None)
            # Check before reading the models so a completing refresh can only trigger an extra refetch.
            pending = not models and callable(catalog_pending) and catalog_pending()
            labels = dict(standard_models(factory))
            # Project policy determines the choices when it lists explicit models.
            models = models or list(labels)
            entry = manager.runtime_agents.get(name) if manager.runtime_agents else None
            options[name] = dict(id=name, name=entry.name if entry else name,
                                 efforts=[level for level in getattr(factory, "efforts", ()) if level in EFFORTS],
                                 models=[dict(id=model, label=labels.get(model, model or "Provider default"), modes=modes)
                                         for model in (None, *models)])
            if pending:
                options[name]["model_catalog_pending"] = True
    for binding in dict.fromkeys((b.agent, b.model) for b in spec.execution.agent_bindings.values()):
        name, model = binding
        allowed = []
        for mode in modes:
            try:
                manager._adapter_for(spec, name, model, mode, None)  # the same preflight used by start()
            except SessionError:
                continue
            allowed.append(mode)
        if allowed:
            entry = manager.runtime_agents.get(name) if manager.runtime_agents else None
            option = options.setdefault(name, dict(id=name, name=entry.name if entry else name,
                                                  efforts=[], models=[]))
            option["models"].append(dict(id=model, label=model, modes=allowed))
    return list(options.values())


def turn_telemetry(s, row):
    records = s.execute(select(db.SessionEvent.sequence, db.SessionEvent.kind, db.SessionEvent.data)
                        .where(db.SessionEvent.session_id == row.id,
                               db.SessionEvent.kind.in_(("turn.started", "usage", "turn.completed",
                                                         "turn.failed", "turn.interrupted")))
                        .order_by(db.SessionEvent.sequence))
    current, totals = None, {}
    for sequence, kind, data in records:
        if kind == "turn.started":
            current = sequence
        elif kind == "usage" and current is not None:
            totals[current] = accumulate(totals.get(current), data)
        elif kind != "usage":
            current = None
    return {key: normalize(row.provider, value) for key, value in totals.items()}


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}/sessions", dependencies=[Depends(guard)])
    operations: dict[str, Operation] = {}
    lock = threading.Lock()

    def audited(action, project_id, sid, data):
        """Operator audit entry for a committed action; a failed append is flagged, not raised."""
        try:
            audit.record(engine, action=action, actor=OPERATOR, project_id=project_id,
                         subject_type="session", subject_id=sid, data=data)
        except Exception as exc:  # noqa: BLE001 - the rewind itself has already happened
            log.error("audit record failed after commit: action=%s project_id=%s subject_id=%s (%s)",
                      action, project_id, sid, type(exc).__name__)
            return {"audit_record_failed": True}
        return {}

    def project(request: Request, project_id: str):
        spec = request.app.state.active.get(project_id)
        if spec is None:
            raise HTTPException(404)
        return spec

    def captured(row):
        with lock:
            return view(row, operations.get(row.id))

    def idle(sid):
        if sid in operations:
            raise HTTPException(409, dict(code="busy", detail="This session already has an operation in progress"))

    @api.get("")
    def listing(request: Request, project_id: str, spec=Depends(project)):
        with Session(engine) as s:
            rows = s.scalars(select(db.AgentSession).filter_by(project_id=project_id, driver="human")
                             .order_by(db.AgentSession.created_at.desc()).limit(100)).all()
        return dict(sessions=[captured(row) for row in rows], providers=choices(request.app.state.sessions, spec),
                    enabled=spec.permissions.agent_execution)

    @api.post("", status_code=201)
    def start(request: Request, project_id: str, data: Start, spec=Depends(project)):
        manager = request.app.state.sessions
        try:
            if not spec.permissions.agent_execution:
                raise SessionError("disabled", "agent execution is disabled for this project")
            if MODES.index(data.mode) > MODES.index(spec.execution.mode_ceiling):
                raise SessionError("mode", "mode is above the operator ceiling")
            if not any(option["id"] == data.provider and any(
                item["id"] == data.model and data.mode in item["modes"] for item in option["models"]
            ) for option in choices(manager, spec)):
                raise SessionError("provider", "provider or model is not allowed for this project")
            sid = manager.start(spec=spec, project_id=project_id, provider=data.provider, model=data.model,
                                effort=data.effort, mode=data.mode, driver="human")
        except SessionError as exc:
            fail(exc)
        return captured(manager.row(sid))

    @api.get("/{sid}")
    def detail(request: Request, project_id: str, sid: str, spec=Depends(project)):
        with Session(engine) as s:
            row = owned(s.get(db.AgentSession, sid), project_id)
            live = request.app.state.sessions.live.get(sid)
            images = row.state == "active" and live is not None and SessionManager.images_supported(live.adapter)
            return dict(captured(row), turn_telemetry=turn_telemetry(s, row), images=images)

    @api.post("/{sid}/messages")
    async def send(request: Request, project_id: str, sid: str, data: Message, spec=Depends(project)):
        manager = request.app.state.sessions
        with lock:
            row = owned(manager.row(sid), project_id)
            idle(sid)
            try:
                manager.check_human_turn(sid, row, project(request, project_id))
            except SessionError as exc:
                fail(exc)
            operations[sid] = Operation(row.turns)

        def run():
            try:
                return dict(outcome=manager.send(sid, data.text, data.attachments))
            except SessionError as exc:
                fail(exc)
            finally:
                with lock:
                    operations.pop(sid, None)

        # The request can disconnect while its author reattaches to the event log.
        # Keep the reservation until the runtime thread finishes.
        return await asyncio.shield(asyncio.to_thread(run))

    @api.post("/{sid}/attachments", status_code=201)
    async def upload(request: Request, project_id: str, sid: str, spec=Depends(project)):
        """One image: checked by content, re-encoded without metadata and stored by SHA-256.
        The body is read here, with a cap, so an oversized upload is refused (413) before it is buffered."""
        manager = request.app.state.sessions
        limit = MAX_BASE64 + 4096  # base64 plus the JSON around it
        too_large = HTTPException(413, dict(code="too_large", detail="The image is larger than 5 MiB"))
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0  # unparseable: the streamed body cap below still applies
        if declared > limit:
            raise too_large
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > limit:
                raise too_large
        try:
            data = Upload.model_validate_json(bytes(body))
        except ValidationError as exc:
            raise HTTPException(422, json.loads(exc.json(include_url=False, include_context=False, include_input=False))) from None

        def run():
            with lock:
                owned(manager.row(sid), project_id)
                idle(sid)
                operations[sid] = Operation()  # a send, rewind or end meanwhile gets 409 busy
            try:
                return manager.upload_image(sid, data.media_type, data.data, data.name)  # re-checks the state
            except SessionError as exc:
                fail(exc)
            except AttachmentError as exc:
                raise HTTPException(exc.status, dict(code=exc.code, detail=exc.detail)) from None
            finally:
                with lock:
                    operations.pop(sid, None)

        return await asyncio.to_thread(run)

    @api.get("/{sid}/attachments/{attachment_id}")
    def attachment(request: Request, project_id: str, sid: str, attachment_id: str, spec=Depends(project)):
        manager = request.app.state.sessions
        owned(manager.row(sid), project_id)
        found = manager.stored_image(sid, attachment_id)
        if found is None:
            raise HTTPException(404)
        return Response(found[1], media_type=found[0], headers={"X-Content-Type-Options": "nosniff",
                                                                         "Cache-Control": "private, max-age=3600"})

    @api.post("/{sid}/approvals/{approval_id}")
    def resolve(request: Request, project_id: str, sid: str, approval_id: str, data: Approval, spec=Depends(project)):
        manager = request.app.state.sessions
        owned(manager.row(sid), project_id)
        if data.note and find_secret(data.note):
            raise HTTPException(422, dict(code="secret", detail="The note looks like it holds a secret"))
        with lock:
            operation = operations.get(sid)
            if operation is not None and approval_id not in operation.resolved:
                try:
                    accepted = manager.resolve(sid, approval_id, data.decision, note=data.note)
                except KeyError:  # the request expired or was interrupted while resolving it
                    accepted = False
                if accepted:
                    operation.resolved.add(approval_id)
                    return dict(accepted=True)
        raise HTTPException(409, dict(code="approval", detail="Approval is no longer pending"))

    @api.post("/{sid}/interrupt")
    def interrupt(request: Request, project_id: str, sid: str, spec=Depends(project)):
        manager = request.app.state.sessions
        with lock:
            row = owned(manager.row(sid), project_id)
            operation = operations.get(sid)
            if operation is not None and operation.interruptible(row.turns) and manager.interrupt(sid):
                return dict(interrupted=True)
        raise HTTPException(409, dict(code="state", detail="There is no turn to interrupt"))

    @api.post("/{sid}/rewind")
    def rewind(request: Request, project_id: str, sid: str, data: Rewind, spec=Depends(project)):
        """Files-only rewind to a checkpoint. The agent's memory of later turns is not rewound."""
        manager = request.app.state.sessions
        with lock:
            owned(manager.row(sid), project_id)
            idle(sid)  # refused while a turn or another operation runs
            operations[sid] = Operation()
        try:
            result = manager.rewind(sid, data.checkpoint)
            return {**result, **audited("workbench.rewind", project_id, sid,
                                        dict(checkpoint=data.checkpoint, restored=result["restored"],
                                             removed=result["removed"], before=result["before"], outcome="done"))}
        except SessionError as exc:
            if exc.code == "checkpoint":
                raise HTTPException(404, dict(code=exc.code, detail=exc.detail)) from None
            # Every rewind that got as far as trying is recorded, with whether files may have changed.
            audited("workbench.rewind_failed", project_id, sid,
                    dict(checkpoint=data.checkpoint, code=exc.code, outcome="failed",
                         files_changed={True: "possibly", False: "no"}.get(exc.changed, "unknown")))
            fail(exc)
        finally:
            with lock:
                operations.pop(sid, None)

    @api.patch("/{sid}/settings")
    def settings(request: Request, project_id: str, sid: str, data: Settings, spec=Depends(project)):
        """Change model, effort or mode between turns. Same checks as start; applies from the next turn."""
        manager = request.app.state.sessions
        changes = {key: getattr(data, key) for key in data.model_fields_set}
        with lock:
            row = owned(manager.row(sid), project_id)
            idle(sid)  # refused while a turn or another operation runs
            spec = project(request, project_id)
            operations[sid] = Operation()
        try:
            if not spec.permissions.agent_execution:
                raise SessionError("disabled", "agent execution is disabled for this project")
            if not changes:
                raise SessionError("settings", "send model, effort or mode")
            if "mode" in changes and changes["mode"] is None:
                raise SessionError("mode", "mode cannot be cleared")
            target = changes.get("model", row.model)
            if target != row.model and not any(  # a model the session already runs stays, wherever it came from
                    option["id"] == row.provider and any(item["id"] == target for item in option["models"])
                    for option in choices(manager, spec)):
                raise SessionError("provider", "model is not allowed for this project")
            return manager.change_settings(sid, changes, spec)
        except SessionError as exc:
            audit_status = audited("workbench.settings_failed", project_id, sid,
                                   dict(attempted=changes, code=exc.code))
            if audit_status:
                raise HTTPException(409, dict(code=exc.code, detail=exc.detail, **audit_status)) from None
            fail(exc)
        finally:
            with lock:
                operations.pop(sid, None)

    @api.post("/{sid}/end")
    def end(request: Request, project_id: str, sid: str, data: End, spec=Depends(project)):
        manager = request.app.state.sessions
        with lock:
            row = owned(manager.row(sid), project_id)
            idle(sid)
            operations[sid] = Operation()
        try:
            if data.outcome == "keep":
                if not (row.workspace or {}).get("branch"):
                    raise SessionError("branch", "This session does not have a local branch to keep")
                live = manager.live.get(sid)
                if live is not None and live.failed_turn:
                    raise SessionError("failed_turn", "A failed turn prevents branch review. The session is still open.")
                manager.end(sid, "propose")
            elif row.outcome in KEPT + (UNCHECKED,):
                manager.discard_branch(sid, project_id)
            else:
                manager.end(sid, "discard")
        except SessionError as exc:
            after = manager.row(sid)
            if data.outcome == "keep" and after is not None and after.outcome == UNCHECKED:
                # The gate did not complete: the work is kept, never deleted.
                why = (after.error or "").removeprefix("keep_failed: ").replace("_", " ") or exc.code
                raise HTTPException(409, dict(code="keep_failed", detail=(
                    f"The branch could not be checked ({why}). Your work is kept on branch "
                    f"{(after.workspace or {}).get('branch')}; discard it when you are done."))) from None
            fail(exc)
        except (OSError, GitError):
            raise HTTPException(409, dict(code="git", detail="The branch operation failed")) from None
        finally:
            with lock:
                operations.pop(sid, None)
        return captured(manager.row(sid))

    def committed_git(args, *, root, limit):
        return git_bytes(args, cwd=root, limit=limit, timeout=10).decode("utf-8", errors="replace")

    def committed_session(project_id, sid, spec):
        with Session(engine) as s:
            row = s.get(db.AgentSession, sid)
            if row is None or row.project_id != project_id:
                raise HTTPException(404)
            branch = (row.workspace or {}).get("branch")
            base = row.base_revision
        if not UUID.fullmatch(sid) or branch != "vf/" + sid or not REV.fullmatch(base):
            raise HTTPException(409, "A committed local session branch is unavailable")
        return base, "refs/heads/" + branch

    def visible(path, spec):
        deny = [g for c in spec.execution.path_classes.values() if c.protection == "denied" for g in c.globs]
        try:
            return normalize_path(path) == path and not protected(path) and not find_secret(path) and not any(
                matches(part, deny) for part in (*(parent.as_posix() for parent in PurePosixPath(path).parents), path)
            )
        except ValueError:
            return False

    @api.get("/{sid}/tree")
    def tree(project_id: str, sid: str, q: str = Query("", max_length=120), spec=Depends(project)):
        _, ref = committed_session(project_id, sid, spec)
        try:
            records = committed_git(["ls-tree", "-r", "-t", "-z", ref], root=spec.root, limit=1 << 20)
        except (GitError, OSError, TimeoutExpired):
            raise HTTPException(409, "The committed tree is unavailable or too large") from None
        paths = []
        for record in records.split("\0"):
            meta, _, path = record.partition("\t")
            mode, _, _ = meta.partition(" ")
            if mode in ("040000", "100644", "100755") and q.casefold() in path.casefold() and visible(path, spec):
                paths.append(dict(path=path, folder=mode == "040000"))
                if len(paths) == 100:
                    break
        return dict(entries=paths)

    @api.get("/{sid}/diff")
    def diff(project_id: str, sid: str, spec=Depends(project)):
        base, ref = committed_session(project_id, sid, spec)
        try:
            paths = committed_git(["diff", "--no-renames", "--name-only", "-z", base, ref, "--"],
                        root=spec.root, limit=1 << 20).split("\0")
            paths = [":(literal)" + path for path in paths if path and visible(path, spec)]
            if len(paths) > 100:
                raise GitError("too many paths")
            patch = committed_git(["diff", "--no-ext-diff", "--no-textconv", "--no-renames", base, ref, "--", *paths],
                        root=spec.root, limit=256 * 1024) if paths else ""
        except (GitError, OSError, TimeoutExpired):
            raise HTTPException(409, "The committed diff is unavailable or too large") from None
        return dict(diff="[Diff withheld because it contains a credential]" if find_secret(patch) else patch)

    return api
