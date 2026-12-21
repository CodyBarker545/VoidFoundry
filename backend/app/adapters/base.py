"""Adapter contract shared by the session manager and every provider adapter."""
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Protocol

from ..events import SessionEvent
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
