"""Normalized agent-session events (docs/AGENT_RUNTIME.md §5).

Every adapter emits these. Payloads are bounded and credential values are redacted before
an event is stored or shown. Events are records, never instructions: nothing in a payload
grants a permission, approves a request or changes a mode.
"""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from .secretscan import find_secret

Kind = Literal[
    "session.started", "session.resumed", "session.ended",
    "turn.started", "turn.completed", "turn.interrupted", "turn.failed",
    "message.delta", "message.completed", "reasoning.delta",
    "tool.started", "tool.output", "tool.completed",
    "file.changed", "approval.requested", "approval.resolved",
    "plan.updated", "context.usage", "usage", "attachment.added", "checkpoint.created",
    "provider.other",
    # The operator's own message from the workbench, recorded once after every refusal check.
    "message.sent",
    # An image the operator uploaded to the session (T-WB-2a). The platform's session link for it.
    "attachment.uploaded",
    # Workbench checkpoints (T-WB-1). Not checkpoint.created: branches.py reads that as the end result.
    "turn.checkpoint", "workspace.rewound",
    # Local mode (C21, C22): platform warnings (dirty main checkout, full access, unverified
    # CLI version) and the CLI version a session actually ran.
    "session.warning", "session.cli",
    # T-DIR-5: a completed show_on_board or show_comparison call (validated fields only).
    "board.posted",
    # The operator changed model, effort or mode between turns (applies from the next turn).
    "settings.changed",
]
ToolKind = Literal["shell", "read", "search", "edit", "write", "web", "mcp", "todo", "subagent", "other"]
ApprovalKind = Literal["command", "file_change", "network", "mode_change", "mcp", "other"]
Decision = Literal["allow", "deny"]

MAX_TEXT = 8000
MAX_ITEMS = 100
MAX_DEPTH = 4
# Screening is linear and stops here (one provider frame), far past the MAX_TEXT cut.
SCREEN_LIMIT = 1024 * 1024
REDACTED = "[redacted: credential value]"


def bounded(value: Any, depth: int = 0) -> Any:
    """JSON-safe copy with bounded strings, lists and depth, and credential values redacted."""
    if depth > MAX_DEPTH:
        return "[truncated]"
    if isinstance(value, str):
        # Screen before cutting: a credential straddling the cut must not be stored in part.
        if find_secret(value[:SCREEN_LIMIT]):
            return REDACTED
        return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "[truncated]"
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, dict):
        # Keys are screened before the cut too. A redacted key never takes an ordinary key's place.
        items = [(str(k), v) for k, v in list(value.items())[:MAX_ITEMS]]
        items = [(None if find_secret(k[:SCREEN_LIMIT]) else k[:80], v) for k, v in items]
        taken = {k for k, _ in items}
        spare = (name for n in range(1, 2 * MAX_ITEMS + 2)
                 if (name := "[redacted key]" if n == 1 else f"[redacted key {n}]") not in taken)
        return {next(spare) if k is None else k: bounded(v, depth + 1) for k, v in items}
    if isinstance(value, (list, tuple)):
        return [bounded(v, depth + 1) for v in list(value)[:MAX_ITEMS]]
    return bounded(repr(value), depth)


class SessionEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Kind
    data: dict


def event(kind: str, /, **data) -> SessionEvent:
    return SessionEvent(kind=kind, data=bounded(data))
