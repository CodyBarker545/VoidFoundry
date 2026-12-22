"""Agent session manager (docs/AGENT_RUNTIME.md §2, §6, §8, §10; Milestone C6-C9 core).

One runtime, two drivers. A "task" session is driven by an approved task contract, which
answers every approval request (anything it does not cover is denied). A "human" session
(the C.5 workbench) waits for the operator's decision. In both, the session manager alone
decides; adapters and model output can only ask.

Deterministic guards before anything starts: agent execution enabled, provider allowed,
mode at or below the operator ceiling, contract bound to the current policy, worker ready
(every isolation check passed). During a session: turn, tool-call, wall-clock, call-budget
and repeated-denial limits. At the end: Discard deletes the workspace; Propose runs the
exit gate on the diff computed in the worker and keeps the patch only if it is clean.

Trusted local mode (C20-C25, additive): with `execution.mode: local` the session uses the
LocalWorker (a Git worktree on branch vf/<id>). Propose commits to that branch, runs the same
review checks and keeps the worktree; the operator then merges or discards it explicitly.
In an attended human-driven local session a recognised push waits for the operator every time (no session
grant answers it or comes from it); everywhere else the platform denies it. Full access exists only for human sessions
in local mode when the catalog sets `allow_full_access`.

Review sessions (Milestone D, review.py): driver "review" is a read-only Plan-mode session in
its own worktree, started from a task branch's commit. Every approval request is denied; the
platform checks afterwards that it changed nothing and always discards it.

Change approval (Milestone D): a human approval of a kept branch binds the branch tip, the
patch hash of its diff against the session base, the merge target and its tip, the policy hash
and the profile version. For projects with a `validation` section, merge and integration need a
current approval, re-checked here at merge time.
"""
import functools
import json
import logging
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from . import database as db
from . import assets, attachments, audit, exitgate
from .adapters.acp import AcpAdapter
from .adapters.base import EFFORTS, Adapter, SessionContext, standard_models
from .adapters.wire import InputTooLarge
from .events import event
from .execution import CONTRACT_POLICY_CHANGED, OPERATOR, TaskContract, policy_hash
from .gitsafe import GitError, head
from . import local as localmode
from .projects import ProjectSpec
from .providers import provider_failure_message
from . import baselines, integration, review
from .telemetry import accumulate, normalize
from .scope import writable
from .secretscan import find_secret
from .worker import Worker, WorkerUnavailable, WorkspaceRef, project_user, require_ready, workspace_path
from .worker_agents import AgentBinding, RegistryError, WorkerAgent, WorkerAgents

MODES = ("plan", "ask", "auto")
FULL = "full"  # local mode only, human sessions only, allow_full_access only
PLATFORM = "platform"
SESSION_GRANT = "operator-session-grant"
DECISIONS = ("allow", "allow_session", "deny")
KEPT = ("proposed", "blocked")  # local-mode outcomes whose branch waits for merge or discard
# A Keep whose gate did not complete (T-BE-35). The branch and worktree stay, but it is NOT in KEPT:
# kept() refuses it, so review, approval and merge refuse it; only discard (and recovery) know it.
UNCHECKED = "keep_failed"
ESCALATION_DECISIONS = ("accept_and_hold", "discard", "resume_with_note")
CONTRACT = "task-contract"
MAX_DENIALS = 10
# After the tool-call limit the adapter is asked to stop and its remaining events are drained for
# at most this long; a provider that still has not finished is aborted (T-WB-1 review).
SETTLE_SECONDS = 15.0
LIVE_STATES = ("starting", "active")
# What a change approval binds. Integration checks the approval's own target and its tip too.
APPROVAL_BINDING = ("branch", "revision", "patch_sha256", "base_revision", "target", "target_revision",
                    "policy_hash", "profile_version")


log = logging.getLogger(__name__)


def keep_reason(exc: Exception) -> str:
    """A short code for row.error, the session.ended event and the UI. Never the exception text:
    a database error starts with SQL and parameters and other messages can hold paths."""
    if isinstance(exc, SessionError):
        return exc.code
    if isinstance(exc, GitError):
        return "git_output_limit" if str(exc) == "git output limit" else "git"
    return type(exc).__name__


class SessionError(Exception):
    def __init__(self, code, detail="", changed=None):
        super().__init__(f"{code}: {detail}" if detail else code)
        # changed: for a failed rewind, whether files may have changed (None: not applicable).
        self.code, self.detail, self.changed = code, detail, changed


def contract_decision(contract: TaskContract, kind: str, details: dict) -> tuple[str, str]:
    """Task runs have no human in the loop: the contract answers, default deny."""
    if kind == "file_change":
        paths = details.get("paths")
        if isinstance(paths, list) and paths and all(
                isinstance(p, str) and writable(p, contract.write_allow, contract.write_task, contract.write_deny)[0]
                for p in paths):
            return "allow", "inside the task write scope"
        return "deny", "outside the task write scope"
    return "deny", f"{kind} requests are not covered by the task contract"


def _plan_exit(kind: str, details: dict) -> bool:
    """The Claude ExitPlanMode request (T-PLAN-APPROVE): approving it changes the session's mode."""
    return kind == "mode_change" and details.get("tool") == "ExitPlanMode"


UNSYNCHRONIZED = "Session settings could not be synchronized. End this session."
KEEP_PLANNING = "The user wants to keep planning. Stay in Plan mode and revise the plan."


def _grant_keys(kind: str, details: dict) -> list:
    if kind == "command" and isinstance(details.get("command"), str) and details["command"]:
        # A grant for a command does not carry to a different named environment (Codex).
        environment = details.get("environment")
        return [details["command"] if environment is None else (details["command"], environment)]
    if kind == "file_change" and isinstance(details.get("paths"), list) and details["paths"] \
            and all(isinstance(p, str) for p in details["paths"]):
        return list(details["paths"])
    return [json.dumps(details, sort_keys=True, default=str)]


def _granted(grants: dict[str, set[str]], kind: str, details: dict) -> bool:
    held = grants.get(kind)
    return bool(held) and all(key in held for key in _grant_keys(kind, details))


class _Live:
    def __init__(self, adapter, ctx, driver, contract, spec, execution_id):
        self.adapter, self.ctx, self.driver, self.contract = adapter, ctx, driver, contract
        # Keep the workspace binding independent of nested catalog data that may be edited.
        self.spec = spec.model_copy(deep=True) if driver == "human" else spec
        self.execution_id = execution_id
        self.sequence = 0
        self.pending: dict[str, tuple[threading.Event, list]] = {}
        # Workbench grants live in memory until the session ends or its authority changes:
        # exact command texts, file paths, and exact details of any other request kind.
        self.grants: dict[str, set[str]] = {}
        self.task_cancel: threading.Event | None = None
        self.failed_turn = False
        self.settings_desynchronized = False
        self.stored_model = ctx.model
        self.checkpoints = 0  # workbench checkpoints taken so far (T-WB-1)
        self.last_tree: str | None = None
        self.last_message: str | None = None  # the final assistant message of the latest turn
        # True when a tool-call-limit stop could not be confirmed: the provider may still be writing,
        # so no checkpoint is taken and no rewind runs (T-WB-1 review).
        self.provider_running = False
        self.write_attempts = 0  # edit or write tool calls, file changes and file_change requests
        self.lock = threading.Lock()


def session_failure_reason(s: Session, sid: str) -> str | None:
    """Read the latest recorded turn result, even after the session is discarded."""
    row = s.execute(
        select(db.SessionEvent.kind, db.SessionEvent.data, db.AgentSession.provider)
        .select_from(db.SessionEvent)
        .join(db.AgentSession, db.AgentSession.id == db.SessionEvent.session_id)
        .where(
            db.SessionEvent.session_id == sid,
            db.SessionEvent.kind.in_(("turn.started", "turn.completed", "turn.interrupted", "turn.failed")),
        )
        .order_by(db.SessionEvent.sequence.desc()).limit(1)
    ).first()
    if row is not None and row.kind == "turn.failed" and row.data.get("error") == "provider":
        return provider_failure_message(row.provider, row.data.get("reason"))
    return None


class SessionManager:
    def __init__(self, engine, worker: Worker, adapters: dict[str, Callable[[], Adapter]], budget=None,
                 local: Worker | None = None, runtime_agents: WorkerAgents | None = None, projects=None):
        self.engine, self.worker, self.adapters, self.budget = engine, worker, adapters, budget
        self.local = local
        self.runtime_agents = runtime_agents
        self.projects = projects if projects is not None else {}
        self.has_project_catalog = projects is not None
        self.live: dict[str, _Live] = {}
        self.lock = threading.Lock()
        # Serializes approve, revoke and the approval check plus merge or integration (D).
        self.merge_lock = threading.RLock()
        # Manual review workers by review id (daemon threads owned by the manager, T-BE-9).
        self.manual_workers: dict[str, threading.Thread] = {}
        # "Validate this branch" workers of workbench sessions, by (session id, revision) (T-BE-34).
        self.validating: dict[tuple[str, str], threading.Thread] = {}

    # ------------------------------------------------------------ image attachments (T-WB-2a)
    @staticmethod
    def images_supported(adapter) -> bool:
        """True when the adapter can take image input (Claude, and ACP once the agent advertises it)."""
        return callable(getattr(adapter, "attach", None)) and getattr(adapter, "image_support", True) is True

    def upload_image(self, sid: str, declared: str, data: str, name: str | None) -> dict:
        """Validate, re-encode and store one image, and link it to the session. Raises SessionError for
        session refusals and attachments.AttachmentError for content refusals."""
        live = self.live.get(sid)
        row = self.row(sid)
        if live is None or row is None or row.state != "active" or live.driver != "human":
            raise SessionError("state", "session is not active")
        if live.settings_desynchronized:  # quarantined: nothing new is stored for it
            raise SessionError("settings_sync", UNSYNCHRONIZED)
        if not self.images_supported(live.adapter):
            raise SessionError("images_unsupported", "This provider does not accept image input")
        stored = attachments.process(declared, attachments.decode(data))
        attachments.Storage.beside(self.engine).save(stored)
        record = dict(attachment_id=str(uuid.uuid4()), sha256=stored.sha256, media_type=stored.media_type,
                      width=stored.width, height=stored.height, bytes=len(stored.data))
        self._record(sid, event("attachment.uploaded", **record, name=name))
        return record

    def _linked(self, sid: str) -> tuple[dict[str, dict], set[str]]:
        """Uploaded attachments of this session by id, and the ids already sent."""
        with Session(self.engine) as s:
            rows = s.execute(select(db.SessionEvent.kind, db.SessionEvent.data).where(
                db.SessionEvent.session_id == sid,
                db.SessionEvent.kind.in_(("attachment.uploaded", "message.sent"))).order_by(
                db.SessionEvent.sequence)).all()
        uploaded, sent = {}, set()
        for kind, data in rows:
            if kind == "attachment.uploaded":
                uploaded[data.get("attachment_id")] = data
            else:
                sent.update(data.get("attachments") or ())
        return uploaded, sent

    def stored_image(self, sid: str, attachment_id: str) -> tuple[str, bytes] | None:
        """(media type, bytes) of an attachment linked to this session, else None."""
        data = self._linked(sid)[0].get(attachment_id)
        content = data and attachments.Storage.beside(self.engine).load(str(data["sha256"]), str(data["media_type"]))
        return (data["media_type"], content) if content else None

    def _images(self, sid: str, live, ids) -> list[tuple[str, str, bytes]]:
        """Resolve the ids of one send, or refuse it. Nothing is recorded or consumed here."""
        if len(ids) > attachments.MAX_COUNT:
            raise SessionError("too_large", "At most 4 images can be sent with one message")
        if not self.images_supported(live.adapter):
            raise SessionError("images_unsupported", "This provider does not accept image input")
        uploaded, sent = self._linked(sid)
        if len(set(ids)) != len(ids) or any(i not in uploaded or i in sent for i in ids):
            raise SessionError("attachment_unknown", "An attachment is unknown or was already sent")
        storage, images = attachments.Storage.beside(self.engine), []
        for i in ids:
            content = storage.load(str(uploaded[i]["sha256"]), str(uploaded[i]["media_type"]))
            if content is None:
                raise SessionError("attachment_unknown", "An attachment is unknown or was already sent")
            images.append((i, uploaded[i]["media_type"], content))
        if sum(len(c) for _, _, c in images) > attachments.MAX_TOTAL:
            raise SessionError("too_large", "The images together are larger than 512 KiB")
        return images

    def worker_for(self, spec) -> Worker:
        """execution.mode picks the worker. Without a local worker everything uses `worker`."""
        if spec.execution.mode == "local" and self.local is not None:
            return self.local
        return self.worker

    def _worker_of(self, ref) -> Worker:
        return self.local if ref is not None and ref.user == localmode.LOCAL_USER and self.local else self.worker

    def _agent(self, spec, binding: AgentBinding, mode: str) -> WorkerAgent:
        if self.runtime_agents is None:
            raise SessionError("provider", "runtime agent registry is unavailable")
        try:
            worker = self.worker_for(spec)
            local = spec.execution.mode == "local" and getattr(worker, "local", False)
            agent = self.runtime_agents.authorize(binding, mode, local=local,
                                                  local_models_only=spec.permissions.local_models_only)
            route = self.runtime_agents.route_for(agent)
            if route is not None and (not isinstance(worker, localmode.LocalWorker) or agent.local is None
                                      or worker.model_routes.get(agent.local.command) != route):
                raise RegistryError("local worker is missing the authorized model route")
            return agent
        except RegistryError as exc:
            raise SessionError("provider", str(exc)) from None

    def agent_available(self, spec, binding: AgentBinding) -> bool:
        try:
            self._agent(spec, binding, spec.execution.task_mode)
        except SessionError:
            return False
        return True

    def _adapter_for(self, spec, provider: str, model: str | None, mode: str,
                     role: str | None) -> tuple[Callable[[], Adapter], tuple[str, ...]]:
        bindings = spec.execution.agent_bindings
        if role is not None:
            bound = bindings.get(role)
        else:
            bound = next((item for item in bindings.values()
                          if (item.agent, item.model) == (provider, model)), None)
        if bound is not None:
            if (bound.agent, bound.model) != (provider, model):
                raise SessionError("provider", "provider and model must match the role binding")
            agent = self._agent(spec, bound, mode)
            return lambda: AcpAdapter.for_agent(agent), agent.models
        if spec.permissions.local_models_only:
            raise SessionError("provider", "this project requires a bound local-model agent")
        if provider not in spec.permissions.providers or provider not in self.adapters:
            raise SessionError("provider", "provider not allowed for this project")
        allowed = tuple(p.model for p in spec.preferences.values() if p.provider == provider and p.model)
        return self.adapters[provider], allowed

    # ------------------------------------------------------------ persistence
    def _record(self, sid, ev, s=None):
        live = self.live.get(sid)
        own = s is None
        s = s or Session(self.engine)
        try:
            if live:
                with live.lock:
                    live.sequence += 1
                    seq = live.sequence
            else:
                seq = (s.scalar(select(db.SessionEvent.sequence).filter_by(session_id=sid)
                                .order_by(db.SessionEvent.sequence.desc()).limit(1)) or 0) + 1
            s.add(db.SessionEvent(session_id=sid, sequence=seq, kind=ev.kind, data=ev.data))
            if own:
                s.commit()
        finally:
            if own:
                s.close()

    def _update(self, sid, *, transaction: Session | None = None, **values):
        statement = update(db.AgentSession).where(db.AgentSession.id == sid).values(**values)
        if transaction is not None:
            transaction.execute(statement)
            return
        with Session(self.engine) as s, s.begin():
            s.execute(statement)

    def row(self, sid):
        with Session(self.engine) as s:
            return s.get(db.AgentSession, sid)

    # ------------------------------------------------------------ start
    def start(self, *, spec, project_id: str, provider: str, mode: str, driver: str,
              contract: TaskContract | None = None, execution_id: str | None = None,
              upstream: tuple[str, ...] = (), model: str | None = None,
              upstream_branches: tuple[str, ...] = (), effort: str | None = None,
              timeout: int | None = None, attended: bool = True) -> str:
        """`attended` is False for a "human" session nobody is watching (benchmarks): no push cards."""
        pol = spec.execution
        if effort is not None and effort not in EFFORTS:
            raise SessionError("effort", f"effort must be one of {', '.join(EFFORTS)}")
        worker = self.worker_for(spec)
        local = getattr(worker, "local", False)
        if not spec.permissions.agent_execution:
            raise SessionError("disabled", "agent execution is disabled for this project")
        if mode == FULL:
            if not (pol.allow_full_access and local and driver == "human"):
                raise SessionError("mode", "full access is not enabled for this project")
        elif mode not in MODES or MODES.index(mode) > MODES.index(pol.mode_ceiling):
            raise SessionError("mode", f"mode {mode!r} is above the operator ceiling {pol.mode_ceiling!r}")
        if driver == "task":
            if contract is None or contract.project_id != project_id:
                raise SessionError("contract", "task sessions need the task's contract")
            if contract.policy_hash != policy_hash(spec):
                raise SessionError("contract", CONTRACT_POLICY_CHANGED)
            factory, allowed_models = self._adapter_for(spec, provider, model, mode, contract.role)
            base = contract.base_revision
        elif driver == "review":
            # A reviewer reads one task branch in its own worktree: Plan mode, local mode, bound
            # to the task's contract; the provider may differ from the implementer's (review.py).
            if contract is None or contract.project_id != project_id:
                raise SessionError("contract", "review sessions need the task's current contract")
            if contract.policy_hash != policy_hash(spec):
                raise SessionError("contract", CONTRACT_POLICY_CHANGED)
            if mode != "plan" or not local or len(upstream_branches) != 1 or upstream:
                raise SessionError("driver", "review sessions are read-only Plan-mode sessions on one local branch")
            factory, allowed_models = self._adapter_for(spec, provider, model, mode, None)
            base = contract.base_revision
        elif driver == "human" and contract is None:
            factory, allowed_models = self._adapter_for(spec, provider, model, mode, None)
            try:
                base = head(spec.root)
            except (GitError, OSError, ValueError):
                raise SessionError("base", "project has no committed base revision") from None
        else:
            raise SessionError("driver", "unknown driver")
        if upstream_branches and not local:
            raise SessionError("driver", "upstream branches need local mode")
        try:
            require_ready(worker)
        except WorkerUnavailable as exc:
            raise SessionError("worker", str(exc)) from None

        sid = str(uuid.uuid4())
        with Session(self.engine) as s, s.begin():
            s.add(db.AgentSession(id=sid, project_id=project_id, execution_id=execution_id, driver=driver,
                                  provider=provider, model=model, effort=effort, mode=mode, state="starting",
                                  base_revision=base, policy_hash=policy_hash(spec), turns=0,
                                  tool_calls=0, denials=0))
        ref = None
        try:
            if upstream_branches:
                ref = worker.create_workspace(spec.root, project_id, sid, base, upstream=upstream_branches)
            else:
                ref = worker.create_workspace(spec.root, project_id, sid, base)
            for diff in upstream:
                worker.apply_patch(ref, diff)
            assets = None
            if local:
                try:
                    assets = worker.provide_assets(ref, spec.assets)
                except localmode.AssetError as exc:
                    raise SessionError("assets", str(exc)) from None
            start_tree = worker.start_tree(ref)
            self._update(sid, workspace=ref.model_dump(), start_tree=start_tree)
            adapter = factory()
            if effort is not None and effort not in getattr(adapter, "efforts", ()):
                raise SessionError("effort", f"{provider} does not support a reasoning effort setting")
            ctx = SessionContext(worker=worker, ref=ref, mode=mode, model=model, effort=effort, local=local,
                                 mode_ceiling=pol.mode_ceiling,
                                 allowed_models=allowed_models, push_card=driver == "human" and local and attended,
                                 deadline=time.monotonic() + pol.session_timeout,
                                 decide=lambda kind, details: self._decide(sid, kind, details))
            if contract is not None:
                ctx.deadline = min(ctx.deadline, time.monotonic() + contract.limits.timeout)
            if timeout is not None:
                ctx.deadline = min(ctx.deadline, time.monotonic() + timeout)
            live = _Live(adapter, ctx, driver, contract, spec, execution_id)
            with self.lock:
                self.live[sid] = live
            for ev in adapter.start(ctx):
                if ev.kind in ("session.started", "session.resumed"):
                    # A start can report a resolved model or alias even when ctx.model is the default.
                    live.stored_model = ev.data.get("model") or model
                    self._update(sid, provider_session=ev.data.get("provider_session"), model=live.stored_model)
                self._record(sid, ev)
            if local:
                self._local_warnings(sid, spec, mode)
            if assets and assets["mode"] != "none" and assets["folders"]:
                self._record(sid, event("session.warning", code=f"assets_{assets['mode']}", **assets, text=(
                    "Live asset folders are linked: the agent's changes there are immediate and Git cannot undo them."
                    if assets["mode"] == "link" else
                    f"{assets['files']} git-ignored asset file(s) copied read-only into the worktree.")))
            self._update(sid, state="active")
            return sid
        except Exception as exc:
            if sid in self.live:
                try:
                    self.live[sid].adapter.close(self.live[sid].ctx)
                except Exception:
                    pass  # Still discard the workspace and mark the start failed.
            self._fail(sid, ref, "start")
            if isinstance(exc, SessionError):
                raise
            missing = re.fullmatch(r"(claude|codex) executable not found", str(exc)) if isinstance(
                exc, FileNotFoundError) else None
            if missing:  # local.resolve_cli: say what is missing and how to fix it
                name = missing.group(1)
                raise SessionError("cli_missing", (
                    f"{name.title()} was not found. Install it with `npm ci --prefix tools` (see the README) "
                    f"or set VF_{name.upper()}_EXE to its native .exe.")) from exc
            raise SessionError("start", "the session could not be started") from exc

    def _local_warnings(self, sid, spec, mode):
        try:
            if localmode.dirty(spec.root):
                self._record(sid, event("session.warning", code="dirty_checkout",
                                        text="The main checkout has uncommitted changes; the agent "
                                             "starts from the last commit and will not see them."))
        except GitError:
            pass
        if mode == FULL:
            self._record(sid, event("session.warning", code="full_access",
                                    text="Full access: nothing asks for approval in this session."))

    def _fail(self, sid, ref, error):
        with self.lock:
            self.live.pop(sid, None)
        if ref is not None:
            try:
                self._worker_of(ref).discard(ref)
            except OSError:
                pass
        self._update(sid, state="failed", error=error, ended_at=db.now())

    # ------------------------------------------------------------ approvals
    def _plan_exit_check(self, sid, live) -> tuple[str | None, tuple[str, tuple[str, ...]] | None]:
        """(why this session may not leave Plan mode right now, or None; the CURRENT project policy's
        mode ceiling and allowed models when it may). Leaving Plan mode lands in `ask`, the CLI's default."""
        row = self.row(sid)
        if live.ctx.cancel.is_set():
            return "the session is being cancelled", None
        if row is None or live.ctx.mode != "plan" or row.mode != "plan":
            return "the session is not in Plan mode", None
        current = self.projects.get(row.project_id) if self.has_project_catalog else live.spec
        if current is None:
            return "the session project is no longer active", None
        try:
            allowed = self._human_authority(live, current, row.provider, live.ctx.model, "ask")
        except SessionError as exc:
            return exc.detail or "project policy does not allow leaving Plan mode", None
        return None, (current.execution.mode_ceiling, allowed)

    def _plan_delivery(self, sid, live, request_id, plan_chars, authority, delivered: bool | None) -> None:
        """The adapter's report on an approved plan's allow. Only a written allow moves the session to
        `ask`: the CLI leaves Plan mode for `default` when it gets it. It runs on the adapter's thread
        before the CLI's next request is read, so that request already sees `ask`."""
        if delivered:
            try:
                with Session(self.engine) as s, s.begin():
                    agent = s.get(db.AgentSession, sid)
                    self._update(sid, transaction=s, mode="ask")
                    self._record(sid, event("settings.changed", model=agent.model, effort=agent.effort,
                                            mode="ask"), s)
                    audit.record(s, action="workbench.plan_approved", actor=OPERATOR, project_id=agent.project_id,
                                 subject_type="session", subject_id=sid,
                                 data=dict(request_id=request_id, mode="ask", previous="plan",
                                           plan_chars=plan_chars))
            except Exception:
                # The CLI has left Plan mode and Foundry could not record it: no further turn.
                live.settings_desynchronized = live.failed_turn = True
                live.grants.clear()
                raise
            live.ctx.mode = "ask"
            live.ctx.mode_ceiling, live.ctx.allowed_models = authority
            live.grants.clear()
            return
        unknown = delivered is None
        if unknown:  # part of the allow may have reached the CLI: this process takes no more turns
            live.settings_desynchronized = live.failed_turn = True
            live.grants.clear()
        text = ("The plan approval may not have reached Claude, so the session stays in Plan mode here. "
                "End this session and start a new one." if unknown else
                "The plan approval was not sent to Claude because the turn was cancelled. "
                "The session stays in Plan mode.")
        row = self.row(sid)
        with Session(self.engine) as s, s.begin():
            self._record(sid, event("session.warning", code="plan_approve_failed", text=text), s)
            audit.record(s, action="workbench.plan_approve_failed", actor=PLATFORM, project_id=row.project_id,
                         subject_type="session", subject_id=sid,
                         data=dict(request_id=request_id, mode="plan",
                                   reason="delivery_unknown" if unknown else "cancelled"))

    def _mode_mismatch(self, sid, live) -> None:
        """The CLI reports another permission mode than the session's: stop using this process."""
        live.settings_desynchronized = live.failed_turn = True
        live.grants.clear()
        row = self.row(sid)
        with Session(self.engine) as s, s.begin():
            self._record(sid, event("session.warning", code="mode_mismatch",
                                    text="Claude reports a different permission mode than this session. "
                                         "The session was stopped: end it and start a new one."), s)
            audit.record(s, action="workbench.mode_mismatch", actor=PLATFORM, project_id=row.project_id,
                         subject_type="session", subject_id=sid, data=dict(mode=row.mode))

    def _decide(self, sid, kind, details) -> str:
        live = self.live[sid]
        live.ctx.on_delivery = None
        if kind == "file_change":
            live.write_attempts += 1
        plan_exit = _plan_exit(kind, details) and live.driver == "human"
        if plan_exit and "blocked" not in details:
            refusal, _ = self._plan_exit_check(sid, live)
            if refusal:  # the card is still shown, with Approve off and the reason
                details = {**details, "blocked": refusal[:200]}
        push = kind == "command" and bool(details.get("push") or localmode.is_push(str(details.get("command", ""))))
        if push:
            details = {**details, "push": True}
        request_id = str(uuid.uuid4())
        with Session(self.engine) as s, s.begin():
            s.add(db.SessionApproval(session_id=sid, request_id=request_id, kind=kind, details=details))
        self._record(sid, event("approval.requested", request_id=request_id, kind=kind, details=details))
        note = None
        if push and (not live.ctx.push_card or "push_refused" in details):
            decision, decided_by = "deny", PLATFORM
            reason = str(details["push_refused"]) if live.ctx.push_card else "agents never push"
        elif live.driver == "review":
            decision, decided_by, reason = "deny", PLATFORM, "reviewers are read-only"
        elif live.driver == "task":
            decision, reason = contract_decision(live.contract, kind, details)
            decided_by = CONTRACT
        elif not plan_exit and not push and _granted(live.grants, kind, details):
            decision, decided_by, reason = "allow", SESSION_GRANT, "allowed for this session earlier"
        else:
            waiter, box = threading.Event(), []
            live.pending[request_id] = (waiter, box)
            while not waiter.wait(0.05):
                if live.ctx.cancel.is_set() or time.monotonic() > live.ctx.deadline:
                    break
            live.pending.pop(request_id, None)
            decision, decided_by, *rest = box[0] if box else ("deny", "platform-timeout")
            note = rest[0] if rest else None
            reason = "operator" if box else "no decision before interrupt or deadline"
            if decision == "allow_session":
                if plan_exit:  # a plan is approved once, never for the session
                    decision, reason = "allow", "operator"
                elif push:  # every push is asked again
                    decision, reason = "allow", "operator, once: a push is never allowed for the session"
                else:
                    for key in _grant_keys(kind, details):
                        live.grants.setdefault(kind, set()).add(key)
                    decision, reason = "allow", "operator, until session authority changes or the session ends"
        leave_plan = False
        if plan_exit:
            if decision == "allow":
                # Re-checked now: the policy, the mode or a cancel may have changed while the card was open.
                refusal, authority = ((details["blocked"], None) if "blocked" in details
                                      else self._plan_exit_check(sid, live))
                if refusal:
                    decision, decided_by, reason = "deny", PLATFORM, refusal[:200]
                    live.ctx.deny_message = f"Denied: {refusal[:200]}"
                else:
                    leave_plan = True
            elif box:
                live.ctx.deny_message = KEEP_PLANNING + (f" The user's note: {note}" if note else "")
        with Session(self.engine) as s, s.begin():
            row = s.scalar(select(db.SessionApproval).filter_by(session_id=sid, request_id=request_id))
            row.decision, row.decided_by, row.decided_at = decision, decided_by, db.now()
            if decision == "deny":
                s.execute(update(db.AgentSession).where(db.AgentSession.id == sid)
                          .values(denials=db.AgentSession.denials + 1))
        # The decision is recorded now; a plan's mode change waits for the adapter's delivery report.
        self._record(sid, event("approval.resolved", request_id=request_id, decision=decision,
                                decided_by=decided_by, reason=reason))
        if leave_plan:
            live.ctx.on_delivery = functools.partial(self._plan_delivery, sid, live, request_id,
                                                     len(str(details.get("plan", ""))), authority)
        return decision

    def resolve(self, sid: str, request_id: str, decision: str, decided_by: str = OPERATOR,
                note: str | None = None) -> bool:
        """Operator decision for a human-driven session. Returns False if nothing is waiting.
        `allow_session` also allows later requests of the same kind with the same command text,
        within the same file paths, or with identical details, until authority changes or the session ends. For a
        push it counts as a single allow; no grant ever answers a push."""
        if decision not in DECISIONS:
            raise ValueError("decision")
        live = self.live.get(sid)
        if live is None or live.driver != "human" or request_id not in live.pending:
            return False
        waiter, box = live.pending[request_id]
        box.append((decision, decided_by, note[:500] if note and decision == "deny" else None))
        waiter.set()
        return True

    # ------------------------------------------------------------ turns
    def send_task(self, sid: str, text: str, cancel: threading.Event) -> str:
        """Connect an Executor cancellation signal for exactly one task turn."""
        live = self.live.get(sid)
        if live is None or live.driver not in ("task", "review") or live.task_cancel is not None:
            raise SessionError("state")
        original = live.ctx.cancel
        live.task_cancel = cancel
        try:
            return self.send(sid, text)
        finally:
            live.ctx.cancel = original
            live.task_cancel = None

    def _human_session(self, sid: str, row: db.AgentSession | None) -> _Live:
        live = self.live.get(sid)
        if live is None or live.driver != "human" or row is None or row.state != "active":
            raise SessionError("state", "session is not active")
        if (live.settings_desynchronized or live.stored_model != row.model
                or live.ctx.effort != row.effort or live.ctx.mode != row.mode):
            raise SessionError("settings_sync", UNSYNCHRONIZED)
        if live.provider_running:
            raise SessionError("provider_running", "The provider may still be running. End this session.")
        return live

    def _human_authority(self, live: _Live, spec: ProjectSpec, provider: str,
                         model: str | None, mode: str) -> tuple[str, ...]:
        if not spec.permissions.agent_execution:
            raise SessionError("disabled", "agent execution is disabled for this project")
        pol, original = spec.execution, live.spec.execution
        if mode == FULL:
            if not (pol.allow_full_access and live.ctx.local):
                raise SessionError("mode", "full access is not enabled for this project")
        elif mode not in MODES or MODES.index(mode) > MODES.index(pol.mode_ceiling):
            raise SessionError("mode", "mode is above the operator ceiling")
        # A running workspace and adapter are bound to their launch scope and runtime limits.
        bound = ("mode", "path_classes", "agent_bindings", "max_turns", "max_tool_calls",
                 "session_timeout", "max_files", "max_file_bytes")
        if (spec.root != live.spec.root or spec.assets != live.spec.assets
                or any(getattr(pol, key) != getattr(original, key) for key in bound)):
            raise SessionError("policy_changed", "The project execution scope changed. Start a new session.")
        _, allowed = self._adapter_for(spec, provider, model, mode, None)
        if model is not None and allowed and model not in allowed:
            raise SessionError("provider", "model is not allowed for this project")
        return allowed

    def check_human_turn(self, sid: str, row: db.AgentSession | None, spec: ProjectSpec | None) -> None:
        live = self._human_session(sid, row)
        try:
            if spec is None:
                raise SessionError("policy_changed", "The session project is no longer active.")
            allowed = self._human_authority(live, spec, row.provider, live.ctx.model, row.mode)
            if (spec.execution.mode_ceiling != live.ctx.mode_ceiling
                    or allowed != live.ctx.allowed_models):
                raise SessionError("policy_changed", "Review the session settings under the current project policy.")
        except SessionError:
            live.grants.clear()
            raise

    def send(self, sid: str, text: str, attachment_ids=()) -> str:
        """Runs one turn to its end. Returns completed, interrupted, failed or ended."""
        live = self.live.get(sid)
        if live is None:
            raise SessionError("state", "session is not active")
        pol, row = live.spec.execution, self.row(sid)
        if live.driver == "human":
            current = self.projects.get(row.project_id) if self.has_project_catalog and row else live.spec
            self.check_human_turn(sid, row, current)
        if find_secret(text):
            raise SessionError("secret")
        if live.task_cancel is not None and live.task_cancel.is_set():
            return "interrupted"
        if row.turns >= pol.max_turns:
            raise SessionError("turns", "turn limit reached")
        if time.monotonic() > live.ctx.deadline:
            raise SessionError("time", "session time limit reached")
        images = self._images(sid, live, list(attachment_ids)) if attachment_ids else []
        clear = getattr(live.adapter, "clear_images", lambda: None)
        try:  # An unsendable message is refused before the turn counts or a model call is spent.
            for image in images:
                live.adapter.attach(*image)
            if live.adapter.real and (validate := getattr(live.adapter, "validate_turn_input", None)):
                validate(live.ctx, text)
        except InputTooLarge:
            clear()  # the images stay unsent and can be sent again
            raise SessionError("message_too_large", "This message is too large to send to the agent, so nothing "
                               "was sent. Shorten the text" + (" or attach fewer images" if images else "")
                               + ", then send it again.") from None
        except Exception as exc:  # noqa: BLE001
            clear()
            log.warning("turn input could not be prepared: session_id=%s (%s)", sid, type(exc).__name__)
            raise SessionError("input", "The message could not be prepared for the agent, so nothing was sent. "
                               "Edit it or remove the images, then send it again.") from None
        if live.adapter.real and (self.budget is None or not self.budget.take()):
            clear()
            raise SessionError("budget", "no approved model calls remain")
        live.ctx.cancel.clear()
        if live.task_cancel is not None:
            live.ctx.cancel = live.task_cancel
        try:
            self._update(sid, turns=row.turns + 1)
            tool_calls, scope = row.tool_calls, self._scope(live)
        except Exception:
            clear()  # a database error is not an agent failure, but must not leave images queued
            raise

        def sent(ids):  # an image counts as sent only once the adapter has it
            if live.driver == "human":
                self._record(sid, event("message.sent", text=text, attachments=ids))

        try:
            if cancel := live.task_cancel:
                if cancel.is_set():
                    sent([])
                    clear()
                    return "interrupted"
            sent([i for i, _, _ in images])
            outcome = self._turn(sid, live, text, tool_calls, pol, scope)
        except Exception:  # noqa: BLE001 - an adapter or worker fault fails the turn, closed
            clear()  # a turn that failed before the exchange must not leave images for the next one
            self._record(sid, event("turn.failed", error="adapter"))
            outcome = "failed"
        if outcome == "failed":
            live.failed_turn = True
        if live.driver == "human" and live.ctx.local and outcome in ("completed", "interrupted", "failed"):
            # Every outcome is snapshotted: an interrupted or failed turn can still have changed
            # files, and those are the ones the operator may want to undo.
            self.snapshot(sid, live, "turn_end")
        if live.driver in ("task", "review") and self.row(sid).denials >= MAX_DENIALS:
            self.end(sid, "discard", error="denials")
            return "ended"
        return outcome

    def change_settings(self, sid: str, changes: dict, spec: ProjectSpec) -> dict:
        '''Apply operator settings to an idle session and commit their metadata together.'''
        row = self.row(sid)
        live = self._human_session(sid, row)
        ctx = live.ctx
        if not changes or set(changes) - {"model", "effort", "mode"}:
            raise SessionError("settings", "send model, effort or mode")
        provider = row.provider
        new = {key: changes.get(key, getattr(row, key)) for key in ("model", "effort", "mode")}
        model = changes.get("model", ctx.model)
        if any((b.agent, b.model) in ((provider, ctx.model), (provider, model))
               for b in spec.execution.agent_bindings.values()):
            raise SessionError("provider", "this session is bound to a role's model; its settings cannot change")
        if new["mode"] == FULL or row.mode == FULL:
            raise SessionError("mode", "full access sessions cannot change their mode")
        allowed = self._human_authority(live, spec, provider, model, new["mode"])
        if new["effort"] is not None and (new["effort"] not in EFFORTS
                                          or new["effort"] not in getattr(live.adapter, "efforts", ())):
            raise SessionError("effort", f"{provider} does not support the effort {new['effort']!r}")
        if model is not None and model != ctx.model and model not in (
                allowed or tuple(m for m, _ in standard_models(live.adapter))):
            raise SessionError("provider", "model is not allowed for this project")

        preflight = getattr(live.adapter, "settings_preflight", None)
        if preflight:
            refusal = preflight(ctx, model=model, effort=new["effort"])
            if refusal:
                raise SessionError("provider_default", refusal)

        changed = {key for key in new if new[key] != getattr(row, key)}
        if model != ctx.model:
            changed.add("model")
        ceiling = spec.execution.mode_ceiling
        policy_changed = (ceiling, allowed) != (ctx.mode_ceiling, ctx.allowed_models)
        apply = getattr(live.adapter, "apply_settings", None)
        if (changed or policy_changed) and apply is None and live.adapter.real:
            raise SessionError("settings", f"{provider} cannot change settings in a running session")

        before = (ctx.model, ctx.effort, ctx.mode, ctx.mode_ceiling, ctx.allowed_models)
        values, notices = dict(new), []
        if changed or policy_changed:
            ctx.model, ctx.effort, ctx.mode = model, new["effort"], new["mode"]
            ctx.mode_ceiling, ctx.allowed_models = ceiling, allowed
            if policy_changed or changed & {"mode", "model"}:
                live.grants.clear()
            try:
                for ev in apply(ctx, changed) if apply else ():
                    if ev.kind in ("session.started", "session.resumed"):
                        values["provider_session"] = ev.data.get("provider_session")
                    elif ev.kind == "session.warning":
                        notices.append(ev)
            except Exception as exc:  # noqa: BLE001 - a partially replaced provider cannot serve turns
                self._quarantine_settings(live, before)
                raise SessionError("adapter", "The provider could not apply the new settings. End this session.") from exc

        try:
            with Session(self.engine) as s, s.begin():
                if changed or policy_changed:
                    self._update(sid, transaction=s, **values)
                    for ev in notices:
                        self._record(sid, ev, s)
                    self._record(sid, event("settings.changed", **new), s)
                audit.record(s, action="workbench.settings", actor=OPERATOR, project_id=row.project_id,
                             subject_type="session", subject_id=sid, data=dict(**new, changed=sorted(changes)))
        except Exception as exc:  # noqa: BLE001 - a failed commit leaves the effective provider state uncertain
            log.error("settings persistence failed: session_id=%s (%s)", sid, type(exc).__name__)
            if changed or policy_changed:
                self._quarantine_settings(live, before)
                raise SessionError("settings_sync", "Session settings could not be synchronized. End this session.") from exc
            raise SessionError("settings_audit", "The settings audit could not be recorded.") from exc
        live.stored_model = new["model"]
        return new

    @staticmethod
    def _quarantine_settings(live: _Live, before: tuple) -> None:
        ctx = live.ctx
        ctx.model, ctx.effort, ctx.mode, ctx.mode_ceiling, ctx.allowed_models = before
        live.settings_desynchronized = live.failed_turn = True
        live.grants.clear()
        try:
            live.adapter.abort()
        except Exception:  # noqa: BLE001 - the session stays blocked even when abort fails
            pass

    def snapshot(self, sid, live, reason: str) -> int | None:
        """Checkpoint a local workbench worktree (T-WB-1): pin its tree and record turn.checkpoint.
        Returns the checkpoint number, or None (with a visible warning) when Git could not do it;
        a failed snapshot never fails the turn."""
        number, row = live.checkpoints + 1, self.row(sid)
        if live.provider_running:
            self._record(sid, event("session.warning", code="checkpoint_failed",
                                    text="The agent did not stop after the tool-call limit, so its files were not checkpointed."))
            return None
        try:
            worker, ref = live.ctx.worker, live.ctx.ref
            tree = worker.checkpoint(ref, number)
            files = worker.changed_files(ref, live.last_tree or row.start_tree or tree, tree)
        except localmode.RestoreRefused as exc:
            # The folder failed its own-worktree checks: say which, not the generic failure.
            reason = str(exc)
            reason = "a guard refused it" if find_secret(reason) else reason
            self._record(sid, event("session.warning", code="checkpoint_refused",
                                    text=f"The files were not checkpointed after this turn: {reason}."))
            return None
        except (OSError, GitError, ValueError, subprocess.SubprocessError):
            self._record(sid, event("session.warning", code="checkpoint_failed",
                                    text="The files could not be checkpointed after this turn."))
            return None
        live.checkpoints, live.last_tree = number, tree
        self._record(sid, event("turn.checkpoint", checkpoint=number, turn=row.turns, tree=tree,
                                files=files, reason=reason))
        return number

    def rewind(self, sid: str, checkpoint: int) -> dict:
        """Files-only rewind: the worktree's files become the checkpoint's. HEAD, the branch and
        the agent's own memory are untouched. The caller guarantees no turn is running."""
        live = self.live.get(sid)
        if live is None or live.driver != "human" or not live.ctx.local:
            raise SessionError("state", "session is not active")
        if live.settings_desynchronized:  # quarantined: its files stay as they are
            raise SessionError("settings_sync", UNSYNCHRONIZED, changed=False)
        if live.provider_running:
            raise SessionError("provider_running", "The agent did not stop after the tool-call limit, so the files "
                               "cannot be rewound. End the session.", changed=False)
        with Session(self.engine) as s:
            found = [e.data for e in s.scalars(select(db.SessionEvent).filter_by(session_id=sid, kind="turn.checkpoint"))
                     if e.data.get("checkpoint") == checkpoint]
        if not found:
            raise SessionError("checkpoint", "There is no such checkpoint")
        target = found[0]

        def failed(detail, changed):
            self._record(sid, event("session.warning", code="rewind_failed", text=detail[:300]))
            return SessionError("rewind_failed", detail, changed=changed)

        before = self.snapshot(sid, live, "before_rewind")  # so this rewind can itself be undone
        if before is None:
            raise failed("The current files could not be saved first, so nothing was changed.", False)
        deny = self._scope(live)[2]
        try:
            restored, removed = live.ctx.worker.restore(live.ctx.ref, target["tree"], deny)
        except localmode.RestoreRefused as exc:
            # Refused before any file was touched. The before-rewind checkpoint is kept: it is
            # only a saved copy of unchanged files, and dropping it would need a second ref step.
            reason = str(exc)
            reason = "a guard refused it" if find_secret(reason) else reason
            raise failed(f"The rewind was refused and nothing was changed: {reason}.", False) from None
        except localmode.RestoreUndone:
            raise failed("The rewind failed and the files were put back, so nothing was changed.", False) from None
        except (OSError, GitError, ValueError, subprocess.SubprocessError):
            raise failed("The files could not be fully restored and may be partly changed. The state from just before "
                         f"this rewind is saved as checkpoint {before}; rewind to it to put the files back.", True) from None
        live.last_tree = target["tree"]  # after a failed restore it stays at the before-rewind tree
        self._record(sid, event("workspace.rewound", checkpoint=checkpoint, turn=target.get("turn"),
                                tree=target["tree"], restored=restored, removed=removed, before=before))
        return dict(restored=restored, removed=removed, before=before)

    def _turn(self, sid, live, text, tool_calls, pol, scope):
        outcome = "failed"
        live.last_message = None
        limited, settled, settle_by = False, False, 0.0
        was_running = live.provider_running
        events = live.adapter.turn(live.ctx, text)
        try:
            for ev in events:
                terminal = ev.kind in ("turn.completed", "turn.interrupted", "turn.failed")
                if limited:
                    # Past the tool-call limit the adapter is only given time to stop (it sees the
                    # cancellation, interrupts the provider and finishes). What it still reports is
                    # recorded, but nothing more counts and its own ending is not the turn's outcome.
                    if not terminal:
                        if ev.kind == "file.changed":
                            ok, rule = writable(str(ev.data.get("path", "")), *scope)
                            ev = event("file.changed", **ev.data, in_scope=ok, rule=rule)
                        self._record(sid, ev)
                    if ev.kind == "usage":
                        self._update(sid, usage=accumulate(self.row(sid).usage, ev.data))
                    if terminal:
                        settled = True
                        if ev.data.get("error") == "mode_mismatch":
                            self._mode_mismatch(sid, live)
                        break
                    if time.monotonic() > settle_by:
                        break
                    continue
                if ev.kind == "file.changed":
                    ok, rule = writable(str(ev.data.get("path", "")), *scope)
                    ev = event("file.changed", **ev.data, in_scope=ok, rule=rule)
                self._record(sid, ev)
                if ev.kind == "message.completed":
                    live.last_message = ev.data.get("text") if isinstance(ev.data.get("text"), str) else None
                if (ev.kind == "tool.started" and ev.data.get("tool") in ("edit", "write")) or ev.kind == "file.changed":
                    live.write_attempts += 1
                if ev.kind == "tool.started":
                    tool_calls += 1
                    self._update(sid, tool_calls=tool_calls)
                    if tool_calls > pol.max_tool_calls:
                        live.provider_running = True
                        live.ctx.cancel.set()
                        self._record(sid, event("turn.failed", error="tool_call_limit"))
                        outcome = "failed"
                        limited, settle_by = True, time.monotonic() + SETTLE_SECONDS
                        continue
                if terminal:
                    outcome = ev.kind.split(".")[1]
                    if ev.data.get("error") == "mode_mismatch":
                        self._mode_mismatch(sid, live)
                if ev.kind == "usage":
                    # Sum over turns (previously the latest turn replaced earlier ones).
                    self._update(sid, usage=accumulate(self.row(sid).usage, ev.data))
        finally:
            close = getattr(events, "close", None)
            if callable(close):
                close()
        if limited and not settled:
            # The provider did not stop when asked. Kill it if the adapter can; otherwise it may
            # still be writing, so checkpoints and rewind stay off for this session.
            stop = getattr(live.adapter, "abort", None)
            try:
                if callable(stop):
                    settled = stop() is not False
            except Exception:  # noqa: BLE001 - the flag below keeps the worktree untouched
                log.warning("could not stop the provider of session %s", sid)
        if limited and settled:
            live.provider_running = was_running  # a prior unconfirmed turn still blocks snapshots
        return outcome

    def interrupt(self, sid: str) -> bool:
        live = self.live.get(sid)
        if live is None:
            return False
        live.ctx.cancel.set()
        return True

    def _scope(self, live):
        """(allow, task, deny) for in-scope flags and the exit gate."""
        if live.contract is not None:
            c = live.contract
            return c.write_allow, c.write_task, c.write_deny
        pol = live.spec.execution
        allow = tuple(g for c in pol.path_classes.values() if c.protection == "writable" for g in c.globs)
        deny = tuple(g for c in pol.path_classes.values() if c.protection != "writable" for g in c.globs)
        return allow, allow, deny

    def _gate(self, live, row, claimed=()):
        """Exit-gate review of everything the session changed since its start tree."""
        raw, numstat, diff = live.ctx.worker.changes(live.ctx.ref, row.start_tree)
        allow, task, deny = self._scope(live)
        limits = live.contract.limits if live.contract else live.spec.execution
        glb_check = None
        if live.ctx.local:  # local branches wait for the operator, so a valid .glb is a finding, not a refusal
            root = live.ctx.ref.path
            glb_check = lambda oid: assets.glb_blob_check(root, oid)  # noqa: E731
        return exitgate.review(raw, numstat, diff, allow=allow, task=task, deny=deny,
                               max_files=limits.max_files, max_file_bytes=limits.max_file_bytes,
                               claimed=claimed, base_revision=row.base_revision,
                               start_tree=row.start_tree, glb_check=glb_check), numstat

    # ------------------------------------------------------------ validation checkpoints (D)
    def checkpoint(self, sid: str) -> dict:
        """Commit a local task session's current attempt to its branch and re-run the exit gate,
        keeping the session live so a correction turn can follow. Platform validation then runs
        on the returned commit in a separate checkout, never in this worktree."""
        live = self.live.get(sid)
        if live is None or live.driver != "task" or not live.ctx.local:
            raise SessionError("state", "only a live local task session has a branch to validate")
        row = self.row(sid)
        revision = live.ctx.worker.commit_all(live.ctx.ref)
        result, numstat = self._gate(live, row)
        counts = exitgate.parse_numstat(numstat)
        lines = sum(added + removed for added, removed, _ in counts.values())
        return dict(revision=revision, violations=result["violations"], files=len(result["manifest"]["files"]),
                    paths=list(counts),
                    patch_sha256=result["manifest"]["patch_sha256"], patch_lines=lines,
                    denials=row.denials, base_revision=row.base_revision)

    def review_result(self, sid: str) -> dict:
        """After a review turn: whether the reviewer changed anything in its worktree (committed
        or not, tracked or untracked), whether it tried to (an edit or write tool call, a file
        change event or a file_change request, refused or not), and its final message. The
        caller then discards it."""
        live = self.live.get(sid)
        if live is None or live.driver != "review":
            raise SessionError("state", "not a live review session")
        raw, _, _ = live.ctx.worker.changes(live.ctx.ref, self.row(sid).start_tree)
        return dict(changed=bool(raw.strip("\0").strip()), attempted=live.write_attempts > 0,
                    message=live.last_message)

    # ------------------------------------------------------------ end
    def end(self, sid: str, outcome: str, *, claimed=(), error: str | None = None, hold: bool = False) -> dict | None:
        """Discard, or Propose through the exit gate. The workspace is deleted on a decided outcome
        (discard, no_changes, rejected). In local mode a propose that errors anywhere never deletes
        the branch: the session ends state "failed", outcome "keep_failed" with the error recorded,
        and SessionError is raised. `hold` (local mode): keep the branch blocked for a human, as
        after a validation escalation."""
        if outcome not in ("discard", "propose"):
            raise ValueError("outcome")
        with self.lock:
            live = self.live.pop(sid, None)
        if live is None:
            raise SessionError("state", "session is not active")
        live.ctx.cancel.set()
        result, final, keep = None, "discarded", False
        worker = live.ctx.worker
        failure = None
        if outcome == "propose" and live.ctx.local:
            # Mark the branch BEFORE anything that can fail: a crash or a failed write later leaves
            # outcome keep_failed on the row, and recover() keeps such a worktree instead of treating
            # it as an orphan. The final update below overwrites it on success. One UPDATE, best effort.
            try:
                with Session(self.engine) as s, s.begin():
                    s.execute(update(db.AgentSession).where(db.AgentSession.id == sid).values(outcome=UNCHECKED))
            except Exception as exc:
                log.error("could not mark session %s before Keep (%s)", sid, type(exc).__name__)
        try:
            live.adapter.close(live.ctx)
        except Exception:
            error = "adapter"
        try:
            if error == "adapter":
                raise SessionError("adapter")
            if outcome == "propose" and live.failed_turn:
                error = "failed_turn"
                raise SessionError("failed_turn")
            if outcome == "propose" and error is None:
                row = self.row(sid)
                result, _ = self._gate(live, row, claimed)
                final = "rejected" if result["violations"] else "proposed"
                if live.ctx.local:
                    # Review gate (C23): findings travel with the branch; out-of-scope or protected
                    # changes block the merge until the operator confirms them.
                    keep = bool(result["manifest"]["files"])
                    final = ("blocked" if result["violations"] or hold else "proposed") if keep else "no_changes"
                    result["branch"] = live.ctx.ref.branch
                    result["findings"] = result["violations"]
                    result["manifest"]["branch"] = live.ctx.ref.branch
                result["telemetry"] = normalize(row.provider, self.row(sid).usage)
                self._record(sid, event("checkpoint.created", tree=row.start_tree,
                                        patch_sha256=result["manifest"]["patch_sha256"],
                                        files=len(result["manifest"]["files"]),
                                        violations=result["violations"]))
                if final in KEPT and live.execution_id and result["manifest"]["files"]:
                    with Session(self.engine) as s, s.begin():
                        s.add(db.Patch(execution_id=live.execution_id, project_id=row.project_id,
                                       base_revision=row.base_revision,
                                       sha256=result["manifest"]["patch_sha256"], manifest=result["manifest"],
                                       diff=result["diff"], violations=result["violations"], status=final))
        except Exception as exc:
            if outcome != "propose" or not live.ctx.local:
                raise
            # Never delete the agent's work because the check failed: keep it, say why.
            keep, final, result = True, UNCHECKED, None
            reason = keep_reason(exc)
            log.warning("Keep failed for session %s: %s: %s", sid, type(exc).__name__, str(exc)[:300])
            error = f"keep_failed: {reason}"
            if isinstance(exc, SessionError):
                raise
            failure = SessionError("keep_failed", f"The branch could not be checked ({reason.replace('_', ' ')}). Your work is kept "
                                   f"on branch {live.ctx.ref.branch}; discard it from the session when you are done.")
            raise failure from exc
        finally:
            try:
                if not keep:
                    worker.discard(live.ctx.ref)
            except (OSError, GitError):
                error = error or "cleanup"
            if live.driver == "human" and live.ctx.local:
                try:  # kept or discarded: the pins end with the session. A leftover ref is harmless.
                    worker.drop_checkpoints(live.ctx.ref)
                except (OSError, GitError, subprocess.SubprocessError):
                    log.warning("could not remove checkpoint refs of session %s", sid)
            # State and outcome first, each step on its own: one failure must not skip the other.
            problems = []
            try:
                self._update(sid, state="failed" if error else "ended", outcome=final, error=error,
                             ended_at=db.now())
            except Exception as exc:
                log.error("could not record the end of session %s (%s)", sid, type(exc).__name__)
                problems.append(exc)
            try:
                self._record(sid, event("session.ended", outcome=final, error=error))
            except Exception as exc:
                log.error("could not record session.ended for %s (%s)", sid, type(exc).__name__)
                problems.append(exc)
            if problems and not keep:
                raise problems[0]
        return result

    # ------------------------------------------------------------ local branches (C24)
    def unchecked(self, sid: str, project_id: str):
        """A local session whose Keep failed before the gate completed: (row, ref). Only discard
        may use it; it is deliberately not `kept`."""
        row = self.row(sid)
        if (row is None or row.project_id != project_id or row.outcome != UNCHECKED
                or not row.workspace or row.workspace.get("user") != localmode.LOCAL_USER or self.local is None):
            raise SessionError("state", "no unchecked branch in this session")
        return row, WorkspaceRef.model_validate(row.workspace)

    def kept(self, sid: str, project_id: str):
        """A local session whose branch waits for the operator: (row, ref)."""
        row = self.row(sid)
        if (row is None or row.project_id != project_id or row.state != "ended" or row.outcome not in KEPT
                or not row.workspace or row.workspace.get("user") != localmode.LOCAL_USER or self.local is None):
            raise SessionError("state", "no branch is waiting for review in this session")
        return row, WorkspaceRef.model_validate(row.workspace)

    # ------------------------------------------------------------ manual review (T-BE-9, contract section 8)
    def start_manual_review(self, sid: str, project_id: str, spec, revision: str,
                            provider: str | None = None) -> dict:
        """Operator-requested review of the kept branch's current tip. Every precondition is checked
        and the "running" record created under `merge_lock` (the lock that already serializes the
        other branch actions, so a merge or discard cannot slip between the tip check and the
        record, and two requests cannot both start). The worker runs outside the lock."""
        from .projects import ReviewPolicy

        with self.merge_lock:
            spec = self.projects.get(project_id, spec)
            row, ref = self.kept(sid, project_id)
            # A workbench session (no execution) is reviewed too: it has no task contract and no
            # validation concept, so a read-only contract is synthesized (review.workbench_contract)
            # and "a passing validation" is not required for it.
            workbench = not row.execution_id
            if provider is not None and (provider not in spec.permissions.providers or provider not in self.adapters):
                raise SessionError("provider", f"{provider} is not a permitted and available provider for this project")
            try:
                tip = localmode.branch_tip(spec.root, ref.branch)
            except (GitError, ValueError):
                tip = None
            if tip != revision:
                raise SessionError("branch_changed", "the branch changed since it was shown; reload it")
            with Session(self.engine) as s:
                attempt = None
                if spec.validation is not None and not workbench:
                    attempt = s.scalar(select(db.ValidationRun.attempt).filter_by(
                        session_id=sid, revision=revision, passed=True).order_by(db.ValidationRun.attempt.desc()).limit(1))
                    if attempt is None:
                        raise SessionError("validation_missing", "this revision has no passing validation")
                if s.scalar(select(db.ManualReview.id).filter_by(session_id=sid, state="running").limit(1)):
                    raise SessionError("review_active", "a review of this branch is already running")
                done = ("passed", "findings")
                if (s.scalar(select(db.ManualReview.id).where(
                        db.ManualReview.session_id == sid, db.ManualReview.revision == revision,
                        db.ManualReview.state.in_(done)).limit(1))
                        or s.scalar(select(db.ReviewRun.id).where(
                            db.ReviewRun.session_id == sid, db.ReviewRun.revision == revision,
                            db.ReviewRun.status.in_(done)).limit(1))):
                    raise SessionError("already_reviewed", "this revision already has a completed review")
                if workbench:
                    contract = review.workbench_contract(spec, project_id, sid, row.base_revision)
                else:
                    execution = s.get(db.TaskExecution, row.execution_id)
                    contract = TaskContract.model_validate(execution.contract)
            policy = spec.validation.review_policy() if spec.validation is not None else ReviewPolicy().effective()
            choice = review.select(spec, row.provider, row.model, set(self.adapters), provider)
            if choice.same_provider:
                try:
                    _, files, lines = review.branch_diff(spec.root, row.base_revision, revision)
                except (GitError, OSError, ValueError):
                    raise SessionError("branch_changed", "the branch diff could not be computed") from None
                if review.needs_cross_provider(policy, files, lines):
                    raise SessionError("no_other_provider",
                                       "this change needs a reviewer from another provider and none is available")
            with Session(self.engine) as s, s.begin():
                record = db.ManualReview(project_id=project_id, session_id=sid, revision=revision, state="running",
                                         validation_attempt=attempt, provider=choice.provider, model=choice.model,
                                         same_provider=choice.same_provider, findings=[])
                s.add(record)
                s.flush()
                review_id = record.id
            worker = threading.Thread(
                target=self._manual_review, daemon=True, name=f"vf-review-{review_id[:8]}",
                args=(review_id, spec, contract, policy, ref.branch, revision, row.base_revision,
                      row.provider, row.model, sid, provider))
            self.manual_workers[review_id] = worker
            try:
                worker.start()
            except Exception:
                log.exception("manual review %s could not be started", review_id)
                self.manual_workers.pop(review_id, None)
                self._finish_manual_review(review_id, dict(state="failed", reason="the review could not be started"))
                raise SessionError("review_start_failed", "the review could not be started") from None
        return dict(review_id=review_id, session_id=sid, revision=revision, validation_attempt=attempt,
                    trigger="manual", state="running")

    def _manual_review(self, review_id, spec, contract, policy, branch, revision, base, implementer,
                       implementer_model, sid, provider=None) -> None:
        """Background worker. Whatever happens, the record ends in a terminal state."""
        try:
            outcome = review.run(self, spec, contract, policy=policy, task_sid=sid, branch=branch,
                                 revision=revision, base=base, implementer=implementer,
                                 implementer_model=implementer_model, cancel=threading.Event(),
                                 provider=provider)
            values = dict(state=outcome.status, reason=outcome.reason, provider=outcome.provider,
                          model=outcome.model, same_provider=outcome.same_provider,
                          review_session_id=outcome.session_id, seconds=outcome.seconds,
                          findings=[f.model_dump(mode="json") for f in outcome.findings],
                          usage=review.usage_of(self, outcome))
        except Exception:
            log.exception("manual review %s stopped unexpectedly", review_id)
            values = dict(state="failed", reason="the review stopped unexpectedly")
        try:
            self._finish_manual_review(review_id, values)
        except Exception:
            log.exception("manual review %s could not be recorded", review_id)
            try:
                self._finish_manual_review(review_id, dict(state="failed", reason="the review result could not be recorded"))
            except Exception:
                log.exception("manual review %s left running", review_id)
        finally:
            self.manual_workers.pop(review_id, None)

    def _finish_manual_review(self, review_id: str, values: dict) -> None:
        with Session(self.engine) as s, s.begin():
            s.execute(update(db.ManualReview).where(db.ManualReview.id == review_id,
                                                    db.ManualReview.state == "running")
                      .values(finished_at=db.now(), **values))

    # ------------------------------------------------------------ change approval (D)
    def profile_version(self, sid: str, profiles) -> str | None:
        """Current version of the task's specialist profile; None for workbench sessions."""
        with Session(self.engine) as s:
            row = s.get(db.AgentSession, sid)
            execution = s.get(db.TaskExecution, row.execution_id) if row and row.execution_id else None
        if execution is None:
            return None
        role = TaskContract.model_validate(execution.contract).role
        return profiles[role].version if role in profiles else "(missing)"

    def change_binding(self, sid: str, project_id: str, spec, profiles, target: str | None) -> dict:
        """What an approval of this kept branch binds right now (platform-computed only)."""
        row, ref = self.kept(sid, project_id)
        tip, patch = localmode.branch_patch(spec.root, row.base_revision, ref.branch)
        return dict(branch=ref.branch, revision=tip, patch_sha256=patch, base_revision=row.base_revision,
                    target=target, target_revision=localmode.branch_tip(spec.root, target) if target else None,
                    policy_hash=policy_hash(spec), profile_version=self.profile_version(sid, profiles))

    def approval_state(self, sid: str, project_id: str, spec, profiles, target: str | None, *,
                       integration: bool = False) -> dict:
        """missing | revoked | stale (with the changed fields) | approved, for the latest approval.
        Integration has no merge target of its own: it checks the approval's target and that
        target's tip, so a moved target invalidates the approval on that path too."""
        with Session(self.engine) as s:
            latest = s.scalar(select(db.ChangeApproval).filter_by(session_id=sid, project_id=project_id)
                              .order_by(db.ChangeApproval.created_at.desc()).limit(1))
        if integration:
            target = latest.target if latest is not None else None
        binding = self.change_binding(sid, project_id, spec, profiles, target)
        stale = []
        if latest is None:
            state = "missing"
        elif latest.revoked_at is not None:
            state = "revoked"
        else:
            stale = [f for f in APPROVAL_BINDING if getattr(latest, f) != binding[f]]
            if latest.target is None or latest.target_revision is None:
                stale = list(dict.fromkeys([*stale, "target"]))  # an approval must name its target
            state = "stale" if stale else "approved"
        return dict(state=state, stale=stale, current=binding,
                    approved=dict(id=latest.id, at=latest.created_at, revision=latest.revision,
                                  patch_sha256=latest.patch_sha256,
                                  target=latest.target, target_revision=latest.target_revision,
                                  revoked_at=latest.revoked_at) if latest else None)

    def approve_change(self, sid: str, project_id: str, spec, profiles, target: str | None, patch_sha256: str) -> dict:
        """The operator approves the branch exactly as shown: `patch_sha256` must still be current."""
        with self.merge_lock:
            spec = self.projects.get(project_id, spec)
            binding = self.change_binding(sid, project_id, spec, profiles, target)
            if binding["patch_sha256"] != patch_sha256:
                raise SessionError("changed", "the branch changed since it was shown; review it again")
            if not target or binding["target_revision"] is None:
                raise SessionError("target", "the merge target branch does not exist")
            self._require_cross_provider(sid, spec, binding)
            self._require_validation_evidence(sid, spec, binding)
            with Session(self.engine) as s, s.begin():
                s.add(db.ChangeApproval(project_id=project_id, session_id=sid, decided_by=OPERATOR, **binding))
        self._record(sid, event("session.warning", code="change_approved", patch_sha256=patch_sha256,
                                revision=binding["revision"], target=target))
        return self.approval_state(sid, project_id, spec, profiles, target)

    def _require_cross_provider(self, sid, spec, binding):
        if spec.validation is None:
            return  # T-BE-34: workbench rows now need the review too (no driver exemption)
        policy = spec.validation.review_policy()
        if policy.mode == "off":
            return
        error = SessionError("cross_provider_review_required", "A passing cross-provider review of this commit is required")
        try:
            _, files, lines = review.branch_diff(spec.root, binding["base_revision"], binding["revision"])
        except (GitError, OSError, ValueError):
            raise error from None
        if review.needs_cross_provider(policy, files, lines):
            with Session(self.engine) as s:
                # The most recent completed review of this exact revision decides, automatic or
                # manual ("running" never counts). It must have passed or found only non-blocking
                # issues, run on another provider than the implementer, and have no blocking finding.
                done = [(r.created_at, r.status, r.same_provider,
                         bool(s.scalar(select(db.ReviewFinding.id).filter_by(review_id=r.id, severity="blocking").limit(1))))
                        for r in s.scalars(select(db.ReviewRun).filter_by(session_id=sid, revision=binding["revision"]))]
                done += [(m.finished_at or m.created_at, m.state, bool(m.same_provider),
                          any(f.get("severity") == "blocking" for f in m.findings or ()))
                         for m in s.scalars(select(db.ManualReview).where(
                             db.ManualReview.session_id == sid, db.ManualReview.revision == binding["revision"],
                             db.ManualReview.state.in_(("passed", "findings", "failed"))))]
                if not done:
                    raise error
                _, status, same_provider, blocking = max(done, key=lambda item: item[0])
                if status == "failed" or same_provider or blocking:
                    raise error

    def _require_validation_evidence(self, sid, spec, binding):
        row = self.row(sid)
        if spec.validation is None:
            return
        if row.driver != "task":
            self._require_workbench_validation(sid, row, spec, binding["revision"])
            return
        with Session(self.engine) as s:
            profile = spec.validation.profile.digest()
            if spec.validation.approved_requirement_keys:
                current = s.scalar(select(db.ValidationRun).filter_by(session_id=sid, revision=binding["revision"],
                                   profile=profile, integration_id=None).order_by(db.ValidationRun.attempt.desc()).limit(1))
                if current is None or not current.passed:
                    raise SessionError("approval_stale", "Validate the current commit against the approved requirements")
            if baselines.acceptance_required(s, row.project_id, sid, binding["revision"],
                                            profile):
                raise SessionError("regression_review_required", "Current passing validation and any regression acceptance are required")

    # ------------------------------------------------------------ workbench validation (T-BE-34)
    def workbench_validation(self, sid: str, spec, revision: str) -> dict:
        """Evidence for one exact commit of a workbench branch: running | passed | regression |
        failed | overridden | missing. A failed or running validation is never replaced by an
        override; `moved_from` names the older commit evidence or an override was recorded for."""
        profile = spec.validation.profile.digest()
        runs = dict(session_id=sid, profile=profile, integration_id=None, execution_id=None)
        with Session(self.engine) as s:
            run = s.scalar(select(db.ValidationRun).filter_by(revision=revision, **runs)
                           .order_by(db.ValidationRun.attempt.desc()).limit(1))
            override = s.scalar(select(db.ValidationOverride).filter_by(session_id=sid, revision=revision)
                                .order_by(db.ValidationOverride.created_at.desc()).limit(1))
            other = s.scalar(select(db.ValidationRun.revision).filter_by(**runs)
                             .where(db.ValidationRun.revision != revision)
                             .order_by(db.ValidationRun.created_at.desc()).limit(1))
            other_override = s.scalar(select(db.ValidationOverride.revision).filter_by(session_id=sid)
                                      .where(db.ValidationOverride.revision != revision)
                                      .order_by(db.ValidationOverride.created_at.desc()).limit(1))
            regress = bool(run is not None and run.passed
                           and baselines.acceptance_required(s, self.row(sid).project_id, sid, revision, profile))
            thread = self.validating.get((sid, revision))
            if thread is not None and thread.is_alive():
                state = "running"
            elif run is not None:
                state = "failed" if not run.passed else "regression" if regress else "passed"
            elif override is not None:
                state = "overridden"
            else:
                state = "missing"
            return dict(state=state, revision=revision, attempt=run.attempt if run else None,
                        moved_from=other or other_override,
                        override=dict(id=override.id, revision=override.revision, decided_by=override.decided_by,
                                      reason=override.reason, created_at=override.created_at) if override else None)

    def _require_workbench_validation(self, sid, row, spec, revision: str) -> None:
        """The default for a workbench branch: a passing validation of this exact commit, or an
        override recorded for this exact commit when validation is missing. Never for failed or
        running validation, and never for another commit."""
        found = self.workbench_validation(sid, spec, revision)
        short = revision[:12]
        if found["state"] in ("passed", "overridden"):
            return
        if found["state"] == "running":
            raise SessionError("validation_running", f"validation is still running for {short}")
        if found["state"] == "failed":
            raise SessionError("validation_failed", f"validation failed for {short}; an override cannot bypass a failed check")
        if found["state"] == "regression":
            raise SessionError("regression_review_required", "Current passing validation and any regression acceptance are required")
        if found["moved_from"]:
            raise SessionError("validation_stale", f"the evidence or override was for {found['moved_from'][:12]}; the branch is now at "
                                                   f"{short}; validate it again or record a new override")
        raise SessionError("validation_missing", f"this workbench branch has no passing validation for {short}; "
                                                 "run validation or record an override")

    def _workbench_branch(self, sid: str, project_id: str, spec, revision: str):
        spec = self.projects.get(project_id, spec)
        row, ref = self.kept(sid, project_id)
        if row.driver == "task":
            raise SessionError("state", "only a workbench session branch is validated here")
        if spec.validation is None:
            raise SessionError("no_profile", "this project has no validation profile")
        try:
            tip = localmode.branch_tip(spec.root, ref.branch)
        except (GitError, ValueError):
            tip = None
        if tip != revision:
            raise SessionError("branch_changed", f"the branch is now at {(tip or 'unknown')[:12]}; reload it")
        return spec, row, ref

    def start_workbench_validation(self, sid: str, project_id: str, spec, revision: str) -> dict:
        """"Validate this branch": run the project's profile on the exact current tip in a fresh
        checkout (validation.validate, as task runs do), in the background. The result is a
        ValidationRun (execution_id null, session_id set, attempt = per-session count)."""
        with self.merge_lock:
            spec, row, ref = self._workbench_branch(sid, project_id, spec, revision)
            if any(t.is_alive() for (owner, _), t in self.validating.items() if owner == sid):
                raise SessionError("validation_running", f"validation is still running for {revision[:12]}")
            thread = threading.Thread(target=self._workbench_validate, args=(sid, spec, row.base_revision, revision),
                                      daemon=True, name=f"vf-validate-{sid[:8]}")
            self.validating[(sid, revision)] = thread
            thread.start()
        return dict(session_id=sid, revision=revision, state="running")

    def _workbench_validate(self, sid, spec, base_revision, revision) -> None:
        from pathlib import Path
        from . import validation
        from .integration import _patch_lines
        from .validation_loop import _checks  # lazy: validation_loop imports this module

        setup, root = spec.validation, Path(spec.root)
        try:
            try:
                report = validation.validate(root, revision, setup.profile, base_revision=base_revision)
                # Parity with task evidence: compare with the latest approved baseline of this
                # profile; any regression finding fails the run (regression acceptance is
                # still checked at approval and merge, as for task branches).
                regression = baselines.assess(self.engine, self.row(sid).project_id, report)
                passed = report.passed and not (regression and regression.findings)
                values = dict(profile=report.profile, passed=passed, checks=_checks(report),
                              failures=[dict(f.model_dump(), signature=f.signature) for f in report.failures],
                              regression=regression.model_dump(mode="json") if regression else None,
                              seconds=round(report.seconds))
            except (GitError, OSError, PermissionError, ValueError):
                # An environment problem is never a pass.
                values = dict(profile=setup.profile.digest(), passed=False, checks=[], regression=None, seconds=0,
                              failures=[dict(check="platform", cls="environment", detail="validation_error",
                                             route="operator", test=None,
                                             signature="environment|platform||validation_error")])
            with self.merge_lock, Session(self.engine) as s, s.begin():
                attempt = (s.scalar(select(func.count()).select_from(db.ValidationRun).filter_by(
                    session_id=sid, integration_id=None, execution_id=None)) or 0) + 1
                s.add(db.ValidationRun(execution_id=None, session_id=sid, integration_id=None, attempt=attempt,
                                       revision=revision, base_revision=base_revision, integrity=[], gate=[],
                                       patch_lines=_patch_lines(root, base_revision, revision), **values))
        except Exception:
            log.exception("workbench validation of %s could not be recorded", sid)
        finally:
            self.validating.pop((sid, revision), None)

    def record_validation_override(self, sid: str, project_id: str, spec, revision: str, reason: str) -> dict:
        """The operator merges without validation, bound to this exact commit. Only for MISSING
        validation: refused while it is running and when it failed for this commit."""
        reason = (reason or "").strip()
        if not 1 <= len(reason) <= 500:
            raise SessionError("reason", "give a reason of 1 to 500 characters")
        if find_secret(reason):
            raise SessionError("secret", "the reason contains a credential value")
        with self.merge_lock:
            spec, row, ref = self._workbench_branch(sid, project_id, spec, revision)
            state = self.workbench_validation(sid, spec, revision)["state"]
            short = revision[:12]
            if state == "running":
                raise SessionError("validation_running", f"validation is still running for {short}")
            if state in ("failed", "regression"):
                raise SessionError("validation_failed", f"validation failed for {short}; an override cannot bypass a failed check")
            with Session(self.engine) as s, s.begin():
                record = db.ValidationOverride(session_id=sid, project_id=project_id, revision=revision,
                                               decided_by=OPERATOR, reason=reason)
                s.add(record)
                s.flush()
                out = dict(id=record.id, session_id=sid, revision=revision, decided_by=OPERATOR,
                           created_at=record.created_at, reason_length=len(reason))
        self._record(sid, event("session.warning", code="validation_override", revision=revision))
        return out

    def revoke_change(self, sid: str, project_id: str) -> int:
        self.kept(sid, project_id)
        with self.merge_lock, Session(self.engine) as s, s.begin():
            count = s.execute(update(db.ChangeApproval).where(
                db.ChangeApproval.session_id == sid, db.ChangeApproval.project_id == project_id,
                db.ChangeApproval.revoked_at.is_(None)).values(revoked_at=db.now())).rowcount
        if count:
            self._record(sid, event("session.warning", code="change_approval_revoked"))
        return count

    def _require_approval(self, sid, project_id, spec, profiles, target, integration=False) -> dict | None:
        """The merge gate for projects with a validation section, checked at merge time under
        merge_lock. Returns the approved pins (commit and target tip) the merge must use."""
        if spec is None or getattr(spec, "validation", None) is None:
            return None
        state = self.approval_state(sid, project_id, spec, profiles, target, integration=integration)
        if state["state"] != "approved":
            row = self.row(sid)
            if row is not None and row.driver != "task" and "revision" in state["stale"]:
                # A moved workbench tip: say which evidence or override expired, not just "stale".
                self._require_validation_evidence(sid, spec, state["current"])
            raise SessionError(f"approval_{state['state']}", ",".join(state["stale"]))
        self._require_cross_provider(sid, spec, state["current"])
        self._require_validation_evidence(sid, spec, state["current"])
        return dict(revision=state["approved"]["revision"], target=state["approved"]["target"],
                    target_revision=state["approved"]["target_revision"], approval_id=state["approved"]["id"],
                    patch_sha256=state["approved"]["patch_sha256"])

    # ------------------------------------------------------------ escalation resolution (D)
    def _resume_pending(self, sid: str):
        """A human resolved this branch's escalation with resume_with_note: the current branch
        state is not what they want merged, so merge and integrate refuse it (discard still works)."""
        with Session(self.engine) as s:
            latest = s.scalar(select(db.Escalation).filter_by(session_id=sid)
                              .order_by(db.Escalation.created_at.desc()).limit(1))
        if latest is not None and latest.resolution == "resume_with_note":
            raise SessionError("escalation_resume", "the escalation was resolved with resume_with_note")

    def branch_state(self, sid: str, resolution: str | None) -> str:
        """held | resume_pending | discarded | merged | none: the branch after an escalation decision."""
        row = self.row(sid)
        if row is None or row.state != "ended" or self.local is None:
            return "none"
        if row.outcome in KEPT:
            return "resume_pending" if resolution == "resume_with_note" else "held"
        return row.outcome if row.outcome in ("discarded", "merged") else "none"

    def resolve_escalation(self, eid: str, project_id: str, decision: str, note: str | None) -> dict:
        """The operator's decision on an escalation (human only: the route is the only caller and
        no provider output reaches it). accept_and_hold keeps the branch held for the normal merge
        decision (confirm, and a change approval with a validation section); discard deletes the
        branch and its worktree; resume_with_note records the note and keeps the branch, which
        merge and integrate then refuse until it is discarded or worked on again."""
        if decision not in ESCALATION_DECISIONS:
            raise SessionError("decision", "unknown decision")
        note = (note or "").strip() or None
        if decision == "resume_with_note" and note is None:
            raise SessionError("note", "resume_with_note needs a note")
        if note is not None and find_secret(note):
            raise SessionError("secret", "the note contains a credential value")
        with self.merge_lock:
            with Session(self.engine) as s:
                esc = s.get(db.Escalation, eid)
                execution = s.get(db.TaskExecution, esc.execution_id) if esc is not None else None
                if esc is None or execution is None or execution.project_id != project_id:
                    raise SessionError("missing", "no such escalation")
                if esc.resolution is not None:
                    raise SessionError("resolved", "this escalation was already resolved")
                sid = esc.session_id
            row = self.row(sid)
            held = (row is not None and row.state == "ended" and row.outcome in KEPT and self.local is not None
                    and (row.workspace or {}).get("user") == localmode.LOCAL_USER)
            if decision == "discard" and held:
                self.discard_branch(sid, project_id)
            with Session(self.engine) as s, s.begin():
                esc = s.get(db.Escalation, eid)
                esc.resolution, esc.note, esc.resolved_by, esc.resolved_at = decision, note, OPERATOR, db.now()
        self._record(sid, event("session.warning", code="escalation_resolved", decision=decision))
        return dict(id=eid, resolution=decision, branch=self.branch_state(sid, decision))

    def merge(self, sid: str, project_id: str, root, target: str, *, confirm: bool = False,
              spec=None, profiles=None) -> dict:
        """Merge a reviewed session branch on the operator's explicit request (--no-ff).
        Blocked findings need `confirm`; projects with a validation section also need a current
        change approval (`spec`, `profiles`). Conflicts abort the merge and are reported."""
        with self.merge_lock:
            spec = self.projects.get(project_id, spec)
            row, ref = self.kept(sid, project_id)
            if row.outcome == "blocked" and not confirm:
                raise SessionError("findings", "review-gate findings must be confirmed before merging")
            self._resume_pending(sid)
            pins = self._require_approval(sid, project_id, spec, profiles, target) or {}
            try:
                # The approved commit is merged by SHA, and only if the target is still at its tip.
                result = localmode.merge(root, ref.branch, target, revision=pins.get("revision"),
                                         target_revision=pins.get("target_revision"))
            except localmode.Moved as exc:
                raise SessionError("approval_stale", exc.what) from None
            self._record(sid, event("session.warning", code="merged" if result["merged"] else "merge_conflict",
                                    target=target, conflicts=result["conflicts"][:100],
                                    confirmed_findings=row.outcome == "blocked"))
            if result["merged"] and not result.get("already"):
                # Milestone D: every merge that wrote a commit is recorded for post-integration
                # validation and rollback.
                member = dict(session_id=sid, branch=ref.branch, revision=result["revision"],
                              patch_sha256=pins.get("patch_sha256") or localmode.revision_patch(
                                  root, row.base_revision, result["revision"]),
                              approval_id=pins.get("approval_id"))
                self._record_integration(sid, result, project_id=project_id, kind="merge",
                                         session_id=sid, target=target, target_before=result["target_before"],
                                         merge_commit=result["commit"], members=[member])
            if result["merged"]:
                if pins and localmode.branch_tip(root, ref.branch) != pins["revision"]:
                    # The branch moved after the approved commit: keep it (its new commits were not
                    # merged and the approval is now stale) instead of deleting unreviewed work.
                    self._record(sid, event("session.warning", code="branch_moved_after_approval"))
                    return result
                try:
                    self.local.discard(ref)  # cleanup on merge: worktree and (merged) branch
                except (OSError, GitError) as exc:
                    # The merge is done and recorded; a worktree another process still holds is
                    # only left behind, so it is a warning, never a failed merge.
                    log.warning("worktree cleanup failed after a merge: session=%s (%s)", sid, type(exc).__name__)
                    self._record(sid, event("session.warning", code="worktree_cleanup_failed", path=str(ref.path),
                                            error=f"{type(exc).__name__}: {exc}"))
                self._update(sid, outcome="merged")
            return result

    def _record_integration(self, sid, result: dict, **fields) -> None:
        """Write the integration row for a merge or integration branch that already moved a ref.
        The commit exists before the row does, so a failed write must not look like a failed merge:
        it is logged and recorded as a session warning with the commit, and raised as
        SessionError("integration_record_failed") whose detail names the commit and target."""
        try:
            result["integration_id"] = integration.record(self.engine, **fields)
        except Exception as exc:  # any storage failure: the git change cannot be undone here
            commit, target = fields["merge_commit"], fields["target"]
            log.error("integration record failed after a commit was written: target=%s commit=%s (%s)",
                      target, commit, type(exc).__name__)
            if sid:
                self._record(sid, event("session.warning", code="integration_record_failed",
                                        target=target, merge_commit=commit))
            raise SessionError("integration_record_failed",
                               f"the change was written to {target} as {commit} but its integration record "
                               "could not be saved; it has no post-merge validation or revert button") from None

    def discard_branch(self, sid: str, project_id: str) -> None:
        # Under merge_lock, like merge and the best-of-two decision: a branch cannot be discarded
        # between that decision's checks and its return.
        with self.merge_lock:
            row = self.row(sid)
            _, ref = (self.unchecked if row is not None and row.outcome == UNCHECKED else self.kept)(sid, project_id)
            self.local.discard(ref)
            self._record(sid, event("session.warning", code="discarded"))
            self._update(sid, outcome="discarded")

    def discard_loser(self, sid: str, project_id: str, expected_revision: str, record: Callable[[Session], None],
                      *, verify: tuple[str, str] | None = None, already_deleted: bool = False) -> None:
        """Best-of-two loser (contract section 11). The caller holds `merge_lock`. The branch goes by
        compare-and-swap on `expected_revision`, together with a check that the winner (`verify`) is
        still at its revision (SessionError stale_revision, nothing changed, if either moved). Only
        after that, in ONE transaction: the outcome "discarded" and `record(session)` (the decision
        row); then the discard event. A failure of that transaction leaves the outcome as it was,
        the branch deleted, and is SessionError decision_record_failed; the worktree is removed
        either way (a failed removal is a worktree_cleanup_failed warning). `already_deleted`
        completes a decision whose branch an earlier, failed call already deleted."""
        _, ref = self.kept(sid, project_id)
        if not already_deleted:
            try:
                deleted = self.local.delete_branch(ref, expected_revision, verify)
            except ValueError:
                raise SessionError("candidate_unavailable", "the loser branch name is not valid") from None
            if not deleted:
                raise SessionError("stale_revision", "a branch moved or is gone; nothing was deleted")
        try:
            try:
                with Session(self.engine) as s, s.begin():
                    s.execute(update(db.AgentSession).where(db.AgentSession.id == sid).values(outcome="discarded"))
                    record(s)
            except Exception as exc:
                log.error("decision record failed after the loser branch was deleted: session=%s (%s)",
                          sid, type(exc).__name__)
                raise SessionError("decision_record_failed",
                                   f"the loser branch (was at {expected_revision}) is deleted but the decision "
                                   "was not recorded; repeat the same decision to complete it") from None
            self._record(sid, event("session.warning", code="discarded"))
        finally:
            try:
                self.local.discard(ref)
            except (OSError, GitError) as exc:
                log.warning("worktree cleanup failed after a discard: session=%s (%s)", sid, type(exc).__name__)
                self._record(sid, event("session.warning", code="worktree_cleanup_failed", path=str(ref.path),
                                        error=f"{type(exc).__name__}: {exc}"))

    def integrate(self, project_id: str, root, name: str, base: str, sids: list[str], *,
                  confirm: bool = False, spec=None, profiles=None, run_id: str | None = None) -> dict:
        """Integration branch for a run: session branches merged in the given (dependency) order.
        With a validation section every branch needs a current change approval."""
        with self.merge_lock:
            spec = self.projects.get(project_id, spec)
            branches, revisions, targets, members = [], [], [], []
            for sid in sids:
                row, ref = self.kept(sid, project_id)
                if row.outcome == "blocked" and not confirm:
                    raise SessionError("findings", "review-gate findings must be confirmed before merging")
                self._resume_pending(sid)
                pins = self._require_approval(sid, project_id, spec, profiles, None, integration=True) or {}
                branches.append(ref.branch)
                revisions.append(pins.get("revision"))
                members.append(dict(session_id=sid, branch=ref.branch, base_revision=row.base_revision,
                                    patch_sha256=pins.get("patch_sha256"), approval_id=pins.get("approval_id")))
                if pins:
                    # Re-verified inside the transaction that creates the integration branch.
                    targets.append((pins["target"], pins["target_revision"]))
            try:
                result = localmode.integrate(root, name, base, branches, revisions, targets)
            except localmode.Moved as exc:
                raise SessionError("approval_stale", exc.what) from None
            if not result["failed"]:
                for member, rev in zip(members, result["revisions"], strict=True):
                    member["revision"] = rev
                    member["patch_sha256"] = member["patch_sha256"] or localmode.revision_patch(
                        root, member.pop("base_revision"), rev)
                    member.pop("base_revision", None)
                self._record_integration(sids[0] if sids else None, result, project_id=project_id,
                                         kind="integrate", run_id=run_id, target=name, target_before=base,
                                         merge_commit=result["commit"], members=members)
            return result

    # ------------------------------------------------------------ restart
    def recover(self, project_ids=()) -> None:
        """After a restart no session is live: mark them interrupted and remove every
        workspace the worker still holds for these projects."""
        with Session(self.engine) as s, s.begin():
            s.execute(update(db.AgentSession).where(db.AgentSession.state.in_(LIVE_STATES))
                      .values(state="interrupted", error="interrupted", ended_at=db.now()))
            # A manual review has no worker after a restart: it can never finish, so it fails.
            s.execute(update(db.ManualReview).where(db.ManualReview.state == "running")
                      .values(state="failed", reason="interrupted", finished_at=db.now()))
            known = set(project_ids) | set(s.scalars(select(db.AgentSession.project_id).distinct()))
            kept = {}
            for pid, sid in s.execute(select(db.AgentSession.project_id, db.AgentSession.id).where(
                    or_(db.AgentSession.outcome == UNCHECKED,
                        (db.AgentSession.state == "ended") & db.AgentSession.outcome.in_(KEPT)))):
                kept.setdefault(pid, set()).add(sid)
        if self.local is not None:
            # Local mode: worktrees and vf/ branches of sessions not waiting for review are orphans.
            for pid in set(known) | set(self.local.roots):
                try:
                    self.local.orphans(pid, kept.get(pid, ()))
                except (GitError, OSError):
                    pass
        if not known:
            return
        if not self.worker.status().ready:
            return
        for pid in known:
            for sid in self.worker.workspaces(pid):
                if sid in self.live:
                    continue
                self.worker.discard(WorkspaceRef(project_id=pid, session_id=sid, user=project_user(pid),
                                                 path=workspace_path(pid, sid), base_revision="0" * 40))
