import json
import os
import re
import subprocess
import threading
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .policy import ROOT, approve_scratch
from .process import lines


# Fixed system prompt for chat turns. Never built from project or model text.
CHAT_SYSTEM = (
    "You are the Void Foundry project orchestrator. You have no tools, files or shell. "
    "Answer only from the context supplied in the user turn and follow its response protocol."
)
# Codex features that expose shell, browser, app, agent or plugin tools. Names verified
# against `codex features list` for codex-cli 0.130.0.
CODEX_CHAT_DISABLED = (
    "shell_tool", "unified_exec", "shell_snapshot", "apps", "browser_use",
    "browser_use_external", "in_app_browser", "computer_use", "image_generation",
    "multi_agent", "plugins", "hooks", "tool_search", "tool_suggest",
    "workspace_dependencies", "skill_mcp_dependency_install",
)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    prompt: str = Field(min_length=1, max_length=96000)
    cwd: Path
    timeout: int = Field(default=30, ge=1, le=180)
    ephemeral: bool = False
    session: UUID | None = None
    chat: bool = False
    model: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


class Event(BaseModel):
    kind: Literal[
        "started", "session", "delta", "message", "completed", "failed", "cancelled",
        "timed_out"
    ]
    session: UUID | None = None
    model: str | None = Field(default=None, max_length=80)
    text: str | None = Field(default=None, max_length=65536)
    usage: dict[str, int] | None = None
    error: Literal["provider", "protocol", "unavailable", "denied", "auth"] | None = None


class Status(BaseModel):
    name: str
    available: bool
    auth: Literal["signed in", "signed out", "unknown", "not required"] = "unknown"
    version: str | None = None
    capabilities: list[str]


class Provider(Protocol):
    def status(self) -> Status: ...
    def stream(
        self, request: Request, cancel: threading.Event, *, approved: bool = False
    ) -> Iterator[Event]: ...


class Mock:
    def status(self):
        return Status(
            name="mock", available=True, auth="not required", capabilities=["stream"]
        )

    def stream(self, request, cancel, *, approved=False):
        yield Event(kind="started")
        if cancel.is_set():
            yield Event(kind="cancelled")
        elif request.session:
            yield Event(kind="failed", error="denied")
        else:
            yield Event(kind="message", text="Mock execution")
            yield Event(kind="completed", text="Mock execution")


def usage(data):
    if not isinstance(data, dict):
        return None
    return {
        k: v
        for k, v in data.items()
        if k
        in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        )
        and type(v) is int
        and v >= 0
    } or None


AUTH = re.compile(r"(?i)\b(401|unauthori[sz]ed|not logged in|log ?in|/login|authenticat\w*|"
                  r"invalid api key|credential\w*|expired token)\b")

_FAILURE_MESSAGES = (
    ({"usagelimit", "usagelimitexceeded", "ratelimit", "ratelimitexceeded", "ratelimiterror",
      "quotaexceeded", "quotalimitexceeded", "insufficientquota", "toomanyrequests"},
     "{provider} usage limit reached; try again later or assign another provider."),
    ({"auth", "authenticationerror", "authenticationfailed", "authenticationrequired",
      "loginrequired", "signinrequired", "notauthenticated", "unauthorized", "unauthorised",
      "invalidapikey", "invalidtoken", "tokenexpired"},
     "{provider} needs you to sign in again."),
    ({"contextlengthexceeded", "contextlimitexceeded", "contextwindowexceeded", "contextwindowfull",
      "modelcontextwindowexceeded"},
     "{provider} ran out of context for this task."),
)
_PROVIDER_LABELS = {"codex": "Codex", "claude": "Claude", "mock": "Mock"}


def provider_failure_message(provider: str, reason: object) -> str | None:
    """Use only allowlisted reason codes and fixed display labels in operator messages."""
    if not isinstance(reason, str) or len(reason) > 80:
        return None
    code = reason.lower().replace("_", "").replace("-", "")
    for codes, message in _FAILURE_MESSAGES:
        if code in codes:
            return message.format(provider=_PROVIDER_LABELS.get(provider, "The provider"))
    return None


def failure(*texts):
    """Classify a provider failure without retaining its text."""
    blob = " ".join(t for t in texts if isinstance(t, str))[:4000]
    return Event(kind="failed", error="auth" if AUTH.search(blob) else "provider")


def model_name(value):
    return value if isinstance(value, str) and re.fullmatch(r"[\w.:\[\]-]{1,80}", value) else None


def parse(name, data):
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise TypeError
    t = data["type"]
    if t in ("error", "turn.failed"):
        error = data.get("error")
        return failure(data.get("message"), error.get("message") if isinstance(error, dict) else error)
    if name == "codex":
        if t == "thread.started":
            return Event(kind="session", session=data["thread_id"])
        if t == "item.completed" and data["item"]["type"] == "agent_message":
            return Event(kind="message", text=data["item"]["text"])
        if t == "turn.completed":
            return Event(kind="completed", usage=usage(data.get("usage")))
    else:
        if t == "system" and data.get("subtype") == "init":
            return Event(kind="session", session=data["session_id"],
                         model=model_name(data.get("model")))
        if t == "stream_event":
            inner = data["event"]
            if inner.get("type") == "content_block_delta" and inner["delta"].get("type") == "text_delta":
                return Event(kind="delta", text=inner["delta"]["text"])
            return None
        if t == "assistant":
            text = "".join(
                p["text"] for p in data["message"]["content"] if p["type"] == "text"
            )
            if text:
                return Event(kind="message", text=text)
        if t == "result":
            if data.get("is_error") or data.get("subtype") != "success":
                return failure(data.get("result"))
            return Event(
                kind="completed", text=data["result"], usage=usage(data.get("usage"))
            )


class CLI:
    def __init__(self, name):
        if name not in {"codex", "claude"}:
            raise ValueError
        self.name = name
        if name == "claude":
            self.exe = (
                ROOT / "tools/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
            )
        else:
            # The npm package moved its executable from vendor/<target>/codex/ (0.130) to
            # vendor/<target>/bin/ (0.178): use whichever exists, newest layout first.
            vendor = (Path(os.environ["APPDATA"])
                      / "npm/node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc")
            candidates = [vendor / "bin/codex.exe", vendor / "codex/codex.exe"]
            default = next((c for c in candidates if c.is_file()), candidates[0])
            self.exe = Path(os.environ.get("VF_CODEX_EXE", default))
        if not self.exe.is_absolute() or self.exe.suffix.lower() != ".exe":
            raise ValueError("expected native executable")

    def status(self):
        import re

        s = Status(
            name=self.name,
            available=False,
            capabilities=["stream", "resume", "usage", "read-only"],
        )
        if not self.exe.is_file():
            return s

        def probe(*args, timeout=8):
            return list(
                lines(
                    [str(self.exe), *args], ROOT, "", timeout, threading.Event(), probe=True
                )
            )

        try:
            for line in probe("--version"):
                match = re.fullmatch(
                    r"(?:codex-cli )?(\d+\.\d+\.\d+)(?: \(Claude Code\))?", line
                )
                if match:
                    s.available = True
                    s.version = match[1]
            if self.name == "claude":
                output = probe("auth", "status", "--json", timeout=20)
                account = json.loads("\n".join(output))
                state = account["loggedIn"]
                if state is False:
                    s.auth = "signed out"
                elif (state is True and account.get("authMethod") == "claude.ai"
                      and account.get("apiKeySource") in (None, "none")):
                    s.auth = "signed in"
            else:
                for line in probe("login", "status"):
                    if line.startswith("Logged in"):
                        s.auth = "signed in"
                    elif line.startswith("Not logged"):
                        s.auth = "signed out"
        except (
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ):
            pass
        return s

    def command(self, session, *, ephemeral=False, chat=False, model=None):
        if self.name == "codex":
            args = ["exec", "--sandbox", "read-only", "--ignore-user-config", "--json"]
            if chat:
                args += ["--ignore-rules", "-c", 'web_search="disabled"']
                for feature in CODEX_CHAT_DISABLED:
                    args += ["--disable", feature]
            if model:
                args += ["--model", model]
            if ephemeral:
                args += ["--ephemeral"]
            if session:
                args += ["resume", str(session)]
            args += ["-"]
        else:
            args = [
                "-p",
                "--output-format",
                "stream-json",
                "--verbose",
                "--restricted",
                "--tools",
                "",
                "--permission-mode",
                "dontAsk",
                "--strict-mcp-config",
                "--disable-slash-commands",
                "--setting-sources",
                "",
                "--max-budget-usd",
                "0.25",
            ]
            if chat:
                args += ["--include-partial-messages", "--no-session-persistence",
                         "--system-prompt", CHAT_SYSTEM]
            if model:
                args += ["--model", model]
            if session:
                args += ["--resume", str(session)]
        return [str(self.exe), *args]

    def stream(self, request, cancel, *, approved=False):
        if approved is not True:
            yield Event(kind="failed", error="denied")
            return
        try:
            approve_scratch(request.cwd)
        except OSError:
            yield Event(kind="failed", error="denied")
            return
        if not self.exe.is_file():
            yield Event(kind="failed", error="unavailable")
            return
        if cancel.is_set():
            yield Event(kind="cancelled")
            return
        yield Event(kind="started")
        final = Event(kind="failed", error="protocol")
        last = None
        try:
            with closing(
                lines(
                    self.command(request.session, ephemeral=request.ephemeral,
                                 chat=request.chat, model=request.model),
                    request.cwd,
                    request.prompt,
                    request.timeout,
                    cancel,
                )
            ) as output:
                terminal = False
                for line in output:
                    if not line:
                        continue
                    event = parse(self.name, json.loads(line))
                    if event is None:
                        continue
                    if terminal:
                        raise ValueError
                    if event.kind in {"failed", "completed"}:
                        terminal = True
                        final = event
                        if event.kind == "completed" and event.text is None:
                            final.text = last
                    else:
                        if event.kind == "message":
                            last = event.text
                        yield event
        except InterruptedError:
            final = Event(kind="cancelled")
        except TimeoutError:
            final = Event(kind="timed_out")
        except (ValueError, KeyError, TypeError, RecursionError):
            final = Event(kind="failed", error="protocol")
        except (OSError, RuntimeError, subprocess.SubprocessError):
            final = Event(kind="failed", error="provider")
        yield final


PROVIDERS = {"mock": Mock(), "codex": CLI("codex"), "claude": CLI("claude")}
