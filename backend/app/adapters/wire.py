"""Transport shared by the worker-only JSONL adapters."""
import json
import re
import threading
import time
from collections.abc import Iterator

from ..events import SessionEvent, event
from ..secretscan import find_secret
from ..worker import MAX_LINE, WorkerUnavailable, require_ready
from .base import SessionContext


class ProtocolError(ValueError):
    """Fixed categories only. Never propagate a raw frame or provider error."""


def require(condition):
    if not condition:
        raise ProtocolError("protocol")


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
        line = json.dumps(data, allow_nan=False, separators=(",", ":"))
        require(len(line) <= MAX_LINE)
        self.process.send(line)

    def receive(self, ctx, *, interrupt=None):
        try:
            for line in self.process.lines(ctx.cancel, ctx.deadline):
                yield frame(line)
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
            yield event("turn.failed", error=category)
