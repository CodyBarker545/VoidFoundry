"""Deterministic mock adapter. It plays a script of agent actions and makes its edits
through the worker exactly as an agent's own edit tool would, so the whole runtime
(modes, approvals, budgets, exit gate) runs without a model.

Script: one list of steps per turn. Steps:
  {"say": text}                      assistant message
  {"reasoning": text}                reasoning summary
  {"edit": path, "content": text}    write a file      (plan: refused; ask: approval; auto: direct)
  {"delete": path}                   delete a file     (same rules)
  {"shell": "command line"}          simulated command (plan: refused; ask: approval; auto/full: direct); nothing runs.
                                     `git push` needs a push card (human local sessions) or is
                                     refused, as in the real adapters
  {"mcp": "tool", "details": {...}}  MCP tool call: tool events plus an `mcp` approval in every mode but plan
  {"ask": kind, "details": {...}}    explicit approval request (network, mode_change, mcp, ...)
  {"todo": [items]}                  plan.updated
  {"usage": {...}}                   provider usage for the turn
  {"fail": category}                 turn fails
  {"hang": true}                     waits until interrupted or the deadline passes
"""
import hashlib
import time
import uuid

from ..events import event
from ..local import is_push
from .base import EFFORTS, push_details


class MockAdapter:
    name = "mock"
    real = False
    efforts = EFFORTS  # accepted and recorded, so workbench tests can cover effort

    def __init__(self, script=()):
        self.turns = [list(t) for t in script]
        self.session_id = str(uuid.uuid4())
        self.pending, self.received = [], []  # images given to attach(): for the next turn, and all (tests)

    def start(self, ctx):
        yield event("session.started", provider="mock", model="mock-agent", provider_session=self.session_id,
                    mode=ctx.mode)

    def close(self, ctx):
        return None

    def attach(self, attachment_id, media_type, content):
        """Records the image so tests can see exactly what the platform handed over."""
        self.pending.append((attachment_id, media_type, content))
        self.received.append((attachment_id, media_type, content))

    def clear_images(self):
        self.pending.clear()

    def _gated(self, ctx, kind, details):
        """None if the action may proceed, else the refusal reason."""
        if ctx.mode == "plan":
            return "plan mode is read-only"
        if ctx.mode == "ask" and ctx.decide(kind, details) != "allow":
            return "denied"
        return None

    def turn(self, ctx, text):
        turn_id = str(uuid.uuid4())
        yield event("turn.started", turn_id=turn_id)
        for key, mime, data in self.pending:
            yield event("attachment.added", attachment_id=key, media_type=mime, sha256=hashlib.sha256(data).hexdigest())
        self.pending.clear()
        steps = self.turns.pop(0) if self.turns else [{"say": "Nothing scripted for this turn."}]
        usage = None
        for step in steps:
            if ctx.cancel.is_set():
                yield event("turn.interrupted", turn_id=turn_id)
                return
            if "say" in step:
                for i in range(0, len(step["say"]), 40):
                    yield event("message.delta", text=step["say"][i:i + 40])
                yield event("message.completed", text=step["say"])
            elif "reasoning" in step:
                yield event("reasoning.delta", text=step["reasoning"])
            elif "edit" in step or "delete" in step:
                path = step.get("edit") or step["delete"]
                change = "write" if "edit" in step else "delete"
                call = str(uuid.uuid4())
                yield event("tool.started", call_id=call, tool="edit", summary=f"{change} {path}")
                refused = self._gated(ctx, "file_change", dict(paths=[path], action=change))
                if refused:
                    yield event("tool.completed", call_id=call, status="refused", reason=refused)
                    continue
                ctx.worker.agent_write(ctx.ref, path, step.get("content") if change == "write" else None)
                yield event("tool.completed", call_id=call, status="ok")
                yield event("file.changed", path=path, change="deleted" if change == "delete" else "written")
            elif "shell" in step:
                call = str(uuid.uuid4())
                yield event("tool.started", call_id=call, tool="shell", summary=step["shell"])
                if is_push(step["shell"]):
                    details = push_details(ctx, step["shell"])
                    decision = ctx.decide("command", details)
                    refused = None if (ctx.push_card and "push_refused" not in details and decision == "allow"
                                       and not ctx.cancel.is_set()) else "push denied"
                else:
                    refused = self._gated(ctx, "command", dict(command=step["shell"]))
                if refused:
                    yield event("tool.completed", call_id=call, status="refused", reason=refused)
                    continue
                yield event("tool.output", call_id=call, text="(mock: no command was run)")
                yield event("tool.completed", call_id=call, status="ok", exit_code=0)
            elif "mcp" in step:
                call = str(uuid.uuid4())
                yield event("tool.started", call_id=call, tool="mcp", summary=step["mcp"])
                if ctx.mode == "plan" or ctx.decide("mcp", dict(tool=step["mcp"], **step.get("details", {}))) != "allow":
                    yield event("tool.completed", call_id=call, status="refused", reason="denied")
                    continue
                yield event("tool.output", call_id=call, text="(mock MCP result)")
                yield event("tool.completed", call_id=call, status="ok")
            elif "ask" in step:
                decision = ctx.decide(step["ask"], step.get("details", {}))
                delivery, ctx.on_delivery = ctx.on_delivery, None
                if delivery:  # nothing to write: the mock has the decision as soon as it is returned
                    delivery(decision == "allow")
                yield event("message.completed", text=f"Request {step['ask']} was {decision}.")
            elif "todo" in step:
                yield event("plan.updated", items=step["todo"])
            elif "usage" in step:
                usage = step["usage"]
            elif "fail" in step:
                yield event("turn.failed", turn_id=turn_id, error=step["fail"])
                return
            elif step.get("hang"):
                while not ctx.cancel.is_set() and time.monotonic() < ctx.deadline:
                    time.sleep(0.02)
                yield event("turn.interrupted" if ctx.cancel.is_set() else "turn.failed", turn_id=turn_id,
                            error=None if ctx.cancel.is_set() else "timed_out")
                return
        if usage:
            yield event("usage", **usage)
        yield event("turn.completed", turn_id=turn_id)
