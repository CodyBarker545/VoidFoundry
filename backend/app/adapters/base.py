"""Adapter contract shared by the session manager and every provider adapter."""
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Protocol

from ..events import SessionEvent
from ..worker import Worker, WorkspaceRef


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
    mode_ceiling: str | None = None
    allowed_models: tuple[str, ...] = ()


class Adapter(Protocol):
    name: str
    real: bool  # real adapters spend VF_MODEL_CALL_BUDGET, one call per turn

    def start(self, ctx: SessionContext) -> Iterator[SessionEvent]: ...
    def turn(self, ctx: SessionContext, text: str) -> Iterator[SessionEvent]: ...
    def close(self, ctx: SessionContext) -> None: ...
