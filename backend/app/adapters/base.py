"""Adapter contract shared by the session manager and every provider adapter."""
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Protocol

from ..events import SessionEvent
from ..secretscan import find_secret
from ..worker import Worker, WorkspaceRef


# Reasoning effort levels both Claude Code (`--effort`) and Codex (`turn/start` `effort`)
# accept; None keeps the provider's own default.
EFFORTS = ("low", "medium", "high", "xhigh")


@dataclass
class SessionContext:
    """What an adapter may use. `decide` is the only way to get an approval, and the session
    manager alone answers it (task contract or operator); an adapter cannot approve itself."""
    worker: Worker
    ref: WorkspaceRef
    mode: str
    deadline: float
    decide: Callable[[str, dict], str]
    cancel: threading.Event = field(default_factory=threading.Event)
    model: str | None = None
    effort: str | None = None
    mode_ceiling: str | None = None
    allowed_models: tuple[str, ...] = ()
    # Trusted local mode (C20, C22): the operator's own CLI configuration, sign-ins and MCP
    # servers on Windows, in a Git worktree. False means the isolated worker.
    local: bool = False
    # A reason the session manager sets with a deny, for the one request that wants it spoken back to
    # the agent (ExitPlanMode: "keep planning" and its note). Read once by the adapter, then cleared.
    deny_message: str | None = None
    # Set by the session manager with an allow whose effect must wait until the CLI has it. The adapter
    # takes it once and reports: True, the allow was written; False, a deny was written instead; None,
    # the write failed or the process is gone, so what the CLI received is unknown.
    on_delivery: Callable[[bool | None], None] | None = None
    # An attended human-driven local session: a recognised push may be shown to the operator, who allows it
    # once or denies it. False (task, review, isolated and unattended sessions): every push is refused.
    push_card: bool = False


def push_details(ctx: SessionContext, command: str, problem: str | None = None, *, secret: bool = False) -> dict:
    """What an adapter passes to `decide` for a recognised push. `push_refused` (a fixed reason) is set
    when this session may show push cards but this request's Allow could not be honoured: the manager
    then denies and records it without a card. The command is only kept when it can be shown."""
    secret = secret or bool(find_secret(command))
    shown = not secret and len(command) <= 4000 and "\0" not in command
    details = {"command": command if shown else "[unavailable]", "push": True}
    if ctx.push_card:
        reason = ("Plan mode is read-only" if ctx.mode == "plan" else
                  "the session is being cancelled" if ctx.cancel.is_set() else
                  "the request looks like it holds a secret" if secret else
                  "the command is too long to review" if len(command) > 4000 else
                  "the command cannot be shown" if not shown else problem)
        if reason:
            details["push_refused"] = reason
    return details


class Adapter(Protocol):
    name: str
    real: bool  # real adapters spend VF_MODEL_CALL_BUDGET, one call per turn
    efforts: tuple[str, ...]  # reasoning effort levels it can apply; () when none

    def start(self, ctx: SessionContext) -> Iterator[SessionEvent]: ...
    def turn(self, ctx: SessionContext, text: str) -> Iterator[SessionEvent]: ...
    def close(self, ctx: SessionContext) -> None: ...


def standard_models(adapter) -> tuple[tuple[str, str], ...]:
    """(id, label) pairs an adapter (class or instance) offers without a model call."""
    ask = getattr(adapter, "list_models", None)
    return tuple(ask()) if callable(ask) else tuple(getattr(adapter, "models", ()))
