"""Transport shared by the worker-only JSONL adapters."""
import json
import re
import threading
import time
import traceback
from pathlib import Path
from collections.abc import Iterator

from ..events import SessionEvent, event
from ..secretscan import find_secret
from ..worker import MAX_LINE, WorkerUnavailable, require_ready
from .base import SessionContext


class ProtocolError(ValueError):
    """Fixed categories only. Never propagate a raw frame or provider error."""


class ModeMismatch(ProtocolError):
    """The CLI reported a permission mode other than the one Foundry holds for the session."""

    def __init__(self):
        super().__init__("mode_mismatch")


class InputTooLarge(ProtocolError):
    """The operator's message does not fit in one frame: refused before the turn starts."""


def require(condition):
    if not condition:
        raise ProtocolError("protocol")


def encode_frame(data) -> str:
    line = json.dumps(data, allow_nan=False, separators=(",", ":"))
    require(len(line) <= MAX_LINE)
    return line


def string(value):
    require(isinstance(value, str) and value and "\0" not in value)
    value.encode("utf8")
    return value


def identifier(value):
    require(re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", string(value)) and not find_secret(value))
    return value


def relative(ctx, path):
    path = string(path)
    if not ctx.local:
        return path.removeprefix(ctx.ref.path + "/")
    # Windows: either separator, drive letter in any case.
    norm, root = path.replace("\\", "/"), ctx.ref.path.replace("\\", "/").rstrip("/")
    return norm[len(root) + 1:] if norm.lower().startswith(root.lower() + "/") else norm


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def shape(msg) -> str:
    """Type and subtype of a provider message, for diagnosis. Never any content."""
    if not isinstance(msg, dict):
        return type(msg).__name__
    parts = [msg.get("type"), msg.get("subtype"), msg.get("method")]
    inner = msg.get("event") if isinstance(msg.get("event"), dict) else None
    if inner:
        parts.append(inner.get("type"))
        delta = inner.get("delta") if isinstance(inner.get("delta"), dict) else None
        block = inner.get("content_block") if isinstance(inner.get("content_block"), dict) else None
        parts.append((delta or block or {}).get("type"))
    words = [p for p in parts if isinstance(p, str) and re.fullmatch(r"[A-Za-z0-9_./-]{1,60}", p)]
    return ":".join(words)[:200] or "unknown"


def diagnosis(exc, last) -> dict:
    """Where an adapter rejected a message (C6): exception type, adapter file and line, and the
    message's shape. No provider text is recorded."""
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if Path(f.filename).parent.name == "adapters"]
    where = f"{Path(frames[-1].filename).name}:{frames[-1].lineno}:{frames[-1].name}" if frames else None
    result = dict(exception=type(exc).__name__)
    if where:
        result["where"] = where
    if last:
        result["message"] = last
    return result


def invalid(_):
    raise ProtocolError("protocol")


def frame(line):
    require(len(line.encode("utf8")) <= MAX_LINE)
    value = json.loads(line, object_pairs_hook=unique, parse_constant=invalid)
    require(isinstance(value, dict))
    return value


def model_name(value):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,63}", string(value)) and not find_secret(value))
    return value


def counts(data, mapping):
    require(isinstance(data, dict))
    out = {}
    for source, key in mapping.items():
        if source in data:
            n = data[source]
            require(type(n) is int and 0 <= n < 2**63)
            out[key] = n
    return out


class Wire:
    real = True
    name: str
    version: str
    process = None
    failed = False

    def launch(self, ctx: SessionContext, argv: list[str]):
        status = require_ready(ctx.worker)
        if ctx.local:
            # Trusted local mode: no isolation evidence exists or is claimed (§2).
            require(getattr(ctx.worker, "local", False) and self.process is None and not self.failed)
            self.process = ctx.worker.spawn(ctx.ref, argv)
            return
        if not (status.proxy and status.versions.get(self.name) == self.version and
                all(status.checks.get(k) for k in ("escape_tests", "native_sandbox", "platform_settings"))):
            raise WorkerUnavailable("provider isolation or version unverified")
        require(self.process is None and not self.failed)
        self.process = ctx.worker.spawn(ctx.ref, argv)

    def write(self, data):
        self.process.send(encode_frame(data))

    def receive(self, ctx, *, interrupt=None):
        try:
            for line in self.process.lines(ctx.cancel, ctx.deadline):
                self.last_shape = None
                msg = frame(line)
                self.last_shape = shape(msg)
                yield msg
        except InterruptedError:
            if not interrupt:
                raise
            interrupt()
            deadline = min(ctx.deadline, time.monotonic() + 3)
            for line in self.process.lines(threading.Event(), deadline):
                yield frame(line)
        raise ProtocolError("exit" if self.process.poll() else "missing_terminal")

    def abort(self):
        self.failed = True
        if self.process is not None:
            process, self.process = self.process, None
            process.kill()

    def close(self, ctx):
        if self.process is None:
            return
        try:
            if self.process.finish() != 0:
                raise ProtocolError("exit")
        finally:
            self.abort()

    def turn(self, ctx: SessionContext, text: str) -> Iterator[SessionEvent]:
        try:
            require(self.process is not None and not self.failed and not find_secret(string(text)))
            for ev in self.exchange(ctx, text):
                if ev.kind in ("turn.completed", "turn.interrupted", "turn.failed"):
                    if self.process.poll() not in (None, 0):
                        raise ProtocolError("exit")
                    if ctx.cancel.is_set() and ev.kind == "turn.completed":
                        raise ProtocolError("late_completion")
                    yield ev
                    return
                yield ev
            raise ProtocolError("missing_terminal")
        except Exception as exc:
            self.abort()
            category = str(exc) if isinstance(exc, ProtocolError) else (
                "timed_out" if isinstance(exc, TimeoutError) else "protocol")
            yield event("turn.failed", error=category, **diagnosis(exc, getattr(self, "last_shape", None)))
