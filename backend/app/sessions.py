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
"""
import threading
import time
import uuid
from collections.abc import Callable

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from . import database as db
from . import exitgate
from .adapters.base import Adapter, SessionContext
from .events import event
from .execution import OPERATOR, TaskContract, policy_hash
from .gitsafe import GitError, head
from .scope import writable
from .secretscan import find_secret
from .worker import Worker, WorkerUnavailable, WorkspaceRef, project_user, require_ready, workspace_path

MODES = ("plan", "ask", "auto")
CONTRACT = "task-contract"
MAX_DENIALS = 10
LIVE_STATES = ("starting", "active")


class SessionError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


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


class _Live:
    def __init__(self, adapter, ctx, driver, contract, spec, execution_id):
        self.adapter, self.ctx, self.driver, self.contract = adapter, ctx, driver, contract
        self.spec, self.execution_id = spec, execution_id
        self.sequence = 0
        self.pending: dict[str, tuple[threading.Event, list]] = {}
        self.task_cancel: threading.Event | None = None
        self.failed_turn = False
        self.lock = threading.Lock()


class SessionManager:
    def __init__(self, engine, worker: Worker, adapters: dict[str, Callable[[], Adapter]], budget=None):
        self.engine, self.worker, self.adapters, self.budget = engine, worker, adapters, budget
        self.live: dict[str, _Live] = {}
        self.lock = threading.Lock()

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

    def _update(self, sid, **values):
        with Session(self.engine) as s, s.begin():
            s.execute(update(db.AgentSession).where(db.AgentSession.id == sid).values(**values))

    def row(self, sid):
        with Session(self.engine) as s:
            return s.get(db.AgentSession, sid)

    # ------------------------------------------------------------ start
    def start(self, *, spec, project_id: str, provider: str, mode: str, driver: str,
              contract: TaskContract | None = None, execution_id: str | None = None,
              upstream: tuple[str, ...] = (), model: str | None = None) -> str:
        pol = spec.execution
        if not spec.permissions.agent_execution:
            raise SessionError("disabled", "agent execution is disabled for this project")
        if provider not in spec.permissions.providers or provider not in self.adapters:
            raise SessionError("provider", "provider not allowed for this project")
        if mode not in MODES or MODES.index(mode) > MODES.index(pol.mode_ceiling):
            raise SessionError("mode", f"mode {mode!r} is above the operator ceiling {pol.mode_ceiling!r}")
        if driver == "task":
            if contract is None or contract.project_id != project_id:
                raise SessionError("contract", "task sessions need the task's contract")
            if contract.policy_hash != policy_hash(spec):
                raise SessionError("contract", "execution policy changed since the contract was bound")
            base = contract.base_revision
        elif driver == "human" and contract is None:
            try:
                base = head(spec.root)
            except (GitError, OSError, ValueError):
                raise SessionError("base", "project has no committed base revision") from None
        else:
            raise SessionError("driver", "unknown driver")
        try:
            require_ready(self.worker)
        except WorkerUnavailable as exc:
            raise SessionError("worker", str(exc)) from None

        sid = str(uuid.uuid4())
        with Session(self.engine) as s, s.begin():
            s.add(db.AgentSession(id=sid, project_id=project_id, execution_id=execution_id, driver=driver,
                                  provider=provider, model=model, mode=mode, state="starting",
                                  base_revision=base, policy_hash=policy_hash(spec), turns=0,
                                  tool_calls=0, denials=0))
        ref = None
        try:
            ref = self.worker.create_workspace(spec.root, project_id, sid, base)
            for diff in upstream:
                self.worker.apply_patch(ref, diff)
            start_tree = self.worker.start_tree(ref)
            self._update(sid, workspace=ref.model_dump(), start_tree=start_tree)
            adapter = self.adapters[provider]()
            ctx = SessionContext(worker=self.worker, ref=ref, mode=mode, model=model,
                                 mode_ceiling=pol.mode_ceiling,
                                 allowed_models=tuple(p.model for p in spec.preferences.values()
                                                      if p.provider == provider and p.model),
                                 deadline=time.monotonic() + pol.session_timeout,
                                 decide=lambda kind, details: self._decide(sid, kind, details))
            if contract is not None:
                ctx.deadline = min(ctx.deadline, time.monotonic() + contract.limits.timeout)
            live = _Live(adapter, ctx, driver, contract, spec, execution_id)
            with self.lock:
                self.live[sid] = live
            for ev in adapter.start(ctx):
                if ev.kind == "session.resumed":
                    self._update(sid, provider_session=ev.data.get("provider_session"),
                                 model=ev.data.get("model") or model)
                if ev.kind == "session.started":
                    self._update(sid, provider_session=ev.data.get("provider_session"),
                                 model=ev.data.get("model") or model)
                self._record(sid, ev)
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
            raise SessionError("start", "the session could not be started") from exc

    def _fail(self, sid, ref, error):
        with self.lock:
            self.live.pop(sid, None)
        if ref is not None:
            try:
                self.worker.discard(ref)
            except OSError:
                pass
        self._update(sid, state="failed", error=error, ended_at=db.now())

    # ------------------------------------------------------------ approvals
    def _decide(self, sid, kind, details) -> str:
        live = self.live[sid]
        request_id = str(uuid.uuid4())
        with Session(self.engine) as s, s.begin():
            s.add(db.SessionApproval(session_id=sid, request_id=request_id, kind=kind, details=details))
        self._record(sid, event("approval.requested", request_id=request_id, kind=kind, details=details))
        if live.driver == "task":
            decision, reason = contract_decision(live.contract, kind, details)
            decided_by = CONTRACT
        else:
            waiter, box = threading.Event(), []
            live.pending[request_id] = (waiter, box)
            while not waiter.wait(0.05):
                if live.ctx.cancel.is_set() or time.monotonic() > live.ctx.deadline:
                    break
            live.pending.pop(request_id, None)
            decision, decided_by = box[0] if box else ("deny", "platform-timeout")
            reason = "operator" if box else "no decision before interrupt or deadline"
        with Session(self.engine) as s, s.begin():
            row = s.scalar(select(db.SessionApproval).filter_by(session_id=sid, request_id=request_id))
            row.decision, row.decided_by, row.decided_at = decision, decided_by, db.now()
            if decision == "deny":
                s.execute(update(db.AgentSession).where(db.AgentSession.id == sid)
                          .values(denials=db.AgentSession.denials + 1))
        self._record(sid, event("approval.resolved", request_id=request_id, decision=decision,
                                decided_by=decided_by, reason=reason))
        return decision

    def resolve(self, sid: str, request_id: str, decision: str, decided_by: str = OPERATOR) -> bool:
        """Operator decision for a human-driven session. Returns False if nothing is waiting."""
        if decision not in ("allow", "deny"):
            raise ValueError("decision")
        live = self.live.get(sid)
        if live is None or live.driver != "human" or request_id not in live.pending:
            return False
        waiter, box = live.pending[request_id]
        box.append((decision, decided_by))
        waiter.set()
        return True

    # ------------------------------------------------------------ turns
    def send_task(self, sid: str, text: str, cancel: threading.Event) -> str:
        """Connect an Executor cancellation signal for exactly one task turn."""
        live = self.live.get(sid)
        if live is None or live.driver != "task" or live.task_cancel is not None:
            raise SessionError("state")
        original = live.ctx.cancel
        live.task_cancel = cancel
        try:
            return self.send(sid, text)
        finally:
            live.ctx.cancel = original
            live.task_cancel = None

    def send(self, sid: str, text: str) -> str:
        """Runs one turn to its end. Returns completed, interrupted, failed or ended."""
        live = self.live.get(sid)
        if live is None:
            raise SessionError("state", "session is not active")
        pol, row = live.spec.execution, self.row(sid)
        if find_secret(text):
            raise SessionError("secret")
        if live.task_cancel is not None and live.task_cancel.is_set():
            return "interrupted"
        if row.turns >= pol.max_turns:
            raise SessionError("turns", "turn limit reached")
        if time.monotonic() > live.ctx.deadline:
            raise SessionError("time", "session time limit reached")
        if live.adapter.real and (self.budget is None or not self.budget.take()):
            raise SessionError("budget", "no approved model calls remain")
        live.ctx.cancel.clear()
        if live.task_cancel is not None:
            live.ctx.cancel = live.task_cancel
        self._update(sid, turns=row.turns + 1)
        tool_calls, scope = row.tool_calls, self._scope(live)
        try:
            if cancel := live.task_cancel:
                if cancel.is_set():
                    return "interrupted"
            outcome = self._turn(sid, live, text, tool_calls, pol, scope)
        except Exception:  # noqa: BLE001 - an adapter or worker fault fails the turn, closed
            self._record(sid, event("turn.failed", error="adapter"))
            outcome = "failed"
        if outcome == "failed":
            live.failed_turn = True
        if live.driver == "task" and self.row(sid).denials >= MAX_DENIALS:
            self.end(sid, "discard", error="denials")
            return "ended"
        return outcome

    def _turn(self, sid, live, text, tool_calls, pol, scope):
        outcome = "failed"
        for ev in live.adapter.turn(live.ctx, text):
            if ev.kind == "file.changed":
                ok, rule = writable(str(ev.data.get("path", "")), *scope)
                ev = event("file.changed", **ev.data, in_scope=ok, rule=rule)
            self._record(sid, ev)
            if ev.kind == "tool.started":
                tool_calls += 1
                self._update(sid, tool_calls=tool_calls)
                if tool_calls > pol.max_tool_calls:
                    live.ctx.cancel.set()
                    self._record(sid, event("turn.failed", error="tool_call_limit"))
                    outcome = "failed"
                    break
            if ev.kind in ("turn.completed", "turn.interrupted", "turn.failed"):
                outcome = ev.kind.split(".")[1]
            if ev.kind == "usage":
                self._update(sid, usage=ev.data)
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

    # ------------------------------------------------------------ end
    def end(self, sid: str, outcome: str, *, claimed=(), error: str | None = None) -> dict | None:
        """Discard, or Propose through the exit gate. The workspace is always deleted."""
        if outcome not in ("discard", "propose"):
            raise ValueError("outcome")
        with self.lock:
            live = self.live.pop(sid, None)
        if live is None:
            raise SessionError("state", "session is not active")
        live.ctx.cancel.set()
        result, final = None, "discarded"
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
                raw, numstat, diff = self.worker.changes(live.ctx.ref, row.start_tree)
                allow, task, deny = self._scope(live)
                pol = live.spec.execution
                limits = live.contract.limits if live.contract else pol
                result = exitgate.review(raw, numstat, diff, allow=allow, task=task, deny=deny,
                                         max_files=limits.max_files, max_file_bytes=limits.max_file_bytes,
                                         claimed=claimed, base_revision=row.base_revision,
                                         start_tree=row.start_tree)
                final = "rejected" if result["violations"] else "proposed"
                self._record(sid, event("checkpoint.created", tree=row.start_tree,
                                        patch_sha256=result["manifest"]["patch_sha256"],
                                        files=len(result["manifest"]["files"]),
                                        violations=result["violations"]))
                if final == "proposed" and live.execution_id and result["manifest"]["files"]:
                    with Session(self.engine) as s, s.begin():
                        s.add(db.Patch(execution_id=live.execution_id, project_id=row.project_id,
                                       base_revision=row.base_revision,
                                       sha256=result["manifest"]["patch_sha256"], manifest=result["manifest"],
                                       diff=result["diff"], violations=[], status="proposed"))
        finally:
            try:
                self.worker.discard(live.ctx.ref)
            except OSError:
                error = error or "cleanup"
            self._record(sid, event("session.ended", outcome=final, error=error))
            self._update(sid, state="failed" if error else "ended", outcome=final, error=error,
                         ended_at=db.now())
        return result

    # ------------------------------------------------------------ restart
    def recover(self, project_ids=()) -> None:
        """After a restart no session is live: mark them interrupted and remove every
        workspace the worker still holds for these projects."""
        with Session(self.engine) as s, s.begin():
            s.execute(update(db.AgentSession).where(db.AgentSession.state.in_(LIVE_STATES))
                      .values(state="interrupted", error="interrupted", ended_at=db.now()))
            known = set(project_ids) | set(s.scalars(select(db.AgentSession.project_id).distinct()))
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
