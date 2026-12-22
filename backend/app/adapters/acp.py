"""ACP v1 over the worker's bounded JSONL transport."""
import base64
import json
from collections.abc import Callable, Generator, Iterator, Mapping
from difflib import unified_diff
from hashlib import sha256
from typing import Any

from ..events import MAX_ITEMS, MAX_TEXT, REDACTED, SessionEvent, event
from ..local import is_push, same_path
from ..scope import normalize, protected
from ..secretscan import find_secret
from ..worker_agents import WorkerAgent
from .base import SessionContext, push_details
from .wire import ProtocolError, Wire, counts, identifier, relative, require, string


MODES = ("plan", "ask", "auto")
IMAGES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
TOOLS = {"read": "read", "edit": "edit", "delete": "edit", "move": "edit", "search": "search",
         "execute": "shell", "fetch": "web", "think": "other", "switch_mode": "other"}
STOP_REASONS = {"end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled"}
TOKENS = {"inputTokens": "input_tokens", "outputTokens": "output_tokens", "totalTokens": "total_tokens",
          "cachedInputTokens": "cached_input_tokens", "reasoningOutputTokens": "reasoning_output_tokens"}
HISTORY_UPDATES = {"user_message_chunk", "agent_message_chunk", "agent_thought_chunk", "tool_call",
                   "tool_call_update", "plan", "usage_update"}
Message = dict[str, Any]


def object_value(value: Any) -> Message:
    require(isinstance(value, dict))
    return value


def text_value(value: Any) -> str:
    require(isinstance(value, str))
    value.encode("utf8")
    return value


def safe_text(value: Any) -> str:
    text = text_value(value)
    return REDACTED if find_secret(text) else text


def items(value: Any) -> list:
    require(isinstance(value, list))
    return value


def file_change(ctx: SessionContext, block: Message) -> SessionEvent:
    path = relative(ctx, block["path"])
    before, after = block.get("oldText"), text_value(block["newText"])
    if before is not None:
        text_value(before)
    old = before or ""
    details = {}
    if find_secret(old) or find_secret(after):
        details["diff"] = REDACTED
    elif len(old) + len(after) <= MAX_TEXT:
        details["diff"] = "\n".join(unified_diff(old.splitlines(), after.splitlines(), lineterm=""))
    return event("file.changed", path=safe_text(path), change="add" if before is None else "update", **details)


def mode_option(data: Message) -> Message | None:
    options = [object_value(option) for option in items(data.get("configOptions") or [])]
    modes = [option for option in options if option.get("category") == "mode"]
    require(len(modes) <= 1)
    return modes[0] if modes else None


def reported_model(data: Message) -> str | None:
    options = items(data.get("configOptions") or [])
    models = [entry["currentValue"] for entry in options if entry.get("category") == "model"]
    require(len(models) <= 1)
    return string(models[0]) if models else None


def option_values(options: list) -> Iterator[str]:
    for entry in options:
        if "options" in entry:
            for option in items(entry["options"]):
                yield identifier(option["value"])
        else:
            yield identifier(entry["value"])


class AcpAdapter(Wire):
    name = "acp"
    efforts = ()  # ACP has no standard reasoning-effort setting

    def __init__(self, *, argv: tuple[str, ...], version: str, mode_ids: Mapping[str, str],
                 resume: str | None = None, agent_id: str = "acp", pinned: bool = False,
                 enable_images: bool = True):
        # All launch and mode bindings are supplied by platform code. ACP IDs have no
        # standardized permission semantics, and full access can bypass push approvals.
        require(bool(argv) and all(isinstance(arg, str) and "\0" not in arg for arg in argv))
        require(bool(argv[0]) and set(mode_ids) <= set(MODES))
        self.argv = tuple(argv)
        self.name = identifier(agent_id)
        self.version = identifier(version)
        self.pinned = pinned
        self.enable_images = enable_images
        self.mode_ids = {mode: identifier(value) for mode, value in mode_ids.items()}
        require(len(set(self.mode_ids.values())) == len(self.mode_ids))
        self.resume = identifier(resume) if resume is not None else None
        self.session = self.resume
        self.sequence = 0
        self.image_support = False
        self.images: list[tuple[str, str, bytes]] = []
        self.requests: set[int | str] = set()
        self.calls: dict[str, Message | None] = {}
        self.diffs: dict[str, list[SessionEvent]] = {}
        self.config_mode: str | None = None
        self.mode: str | None = None

    @classmethod
    def for_agent(cls, agent: WorkerAgent):
        launch = agent.local
        require(agent.adapter == "acp" and launch is not None)
        return cls(argv=launch.command, version=launch.version, mode_ids=agent.mode_ids,
                   agent_id=agent.id, pinned=True, enable_images="images" in agent.features)

    def send(self, **fields: Any) -> None:
        self.write({"jsonrpc": "2.0", **fields})

    def rpc(self, ctx: SessionContext, method: str, params: Message, *,
            interrupt: Callable[[], None] | None = None) -> Generator[SessionEvent, None, Message]:
        self.sequence += 1
        self.send(id=self.sequence, method=method, params=params)
        return self.responses(ctx, self.sequence, interrupt)

    def responses(self, ctx: SessionContext, request_id: int,
                  interrupt: Callable[[], None] | None) -> Generator[SessionEvent, None, Message]:
        for msg in self.receive(ctx, interrupt=interrupt):
            if interrupt and ctx.cancel.is_set():
                interrupt()
            require(msg.get("jsonrpc") == "2.0")
            if "method" not in msg:
                require(type(msg.get("id")) is int and msg["id"] == request_id)
                if "error" in msg:
                    require("result" not in msg)
                    raise ProtocolError("provider")
                return object_value(msg.get("result"))
            require("result" not in msg and "error" not in msg)
            yield from self.incoming(ctx, msg, active=interrupt is not None)

    def select_mode(self, ctx: SessionContext, reply: Message) -> Generator[SessionEvent, None, Message]:
        target = self.mode_ids[ctx.mode]
        config = mode_option(reply)
        if config is not None:
            require(config.get("type") == "select")
            self.config_mode = identifier(config["id"])
            current = config["currentValue"]
            available = set(option_values(items(config["options"])))
        else:
            modes = object_value(reply.get("modes"))
            current = modes["currentModeId"]
            available = {identifier(mode["id"]) for mode in items(modes["availableModes"])}
        # Never prompt in an unverified mode. Even the startup mode must be within
        # the operator ceiling, including when loading an existing session.
        ceiling = MODES.index(ctx.mode_ceiling or ctx.mode)
        require(identifier(current) in available and target in available and current in {
            self.mode_ids.get(mode) for mode in MODES[:ceiling + 1]
        })
        if current == target:
            return reply
        if config is not None:
            changed = yield from self.rpc(ctx, "session/set_config_option", {
                "sessionId": self.session, "configId": self.config_mode, "value": target,
            })
            applied = mode_option(changed)
            require(applied and applied.get("id") == self.config_mode and applied.get("type") == "select"
                    and applied.get("currentValue") == target)
            return changed
        changed = yield from self.rpc(ctx, "session/set_mode", {"sessionId": self.session, "modeId": target})
        require(changed.get("currentModeId", target) == target)
        # The legacy mode method can acknowledge with an empty object. In that case
        # the model reported during session setup is still the last reported model.
        return changed if "configOptions" in changed else reply

    def start(self, ctx: SessionContext) -> Iterator[SessionEvent]:
        ceiling = ctx.mode_ceiling or ctx.mode
        require(ctx.mode in self.mode_ids and ceiling in MODES and MODES.index(ctx.mode) <= MODES.index(ceiling))
        self.launch(ctx, list(self.argv))
        try:
            init = yield from self.rpc(ctx, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
            require(type(init.get("protocolVersion")) is int and init["protocolVersion"] == 1)
            caps = object_value(init.get("agentCapabilities") or {})
            self.image_support = (self.enable_images and
                                  object_value(caps.get("promptCapabilities") or {}).get("image") is True)
            version = object_value(init.get("agentInfo") or {}).get("version")
            if not ctx.local or self.pinned:
                require(version == self.version)
            params = {"cwd": ctx.ref.path, "mcpServers": []}
            method = "session/new"
            if self.resume is not None:
                session_caps = object_value(caps.get("sessionCapabilities") or {})
                if isinstance(session_caps.get("resume"), dict):
                    method = "session/resume"
                else:
                    require(caps.get("loadSession") is True)
                    method = "session/load"
                params["sessionId"] = self.resume
            reply = yield from self.rpc(ctx, method, params)
            self.session = identifier(reply.get("sessionId", self.resume))
            require(self.resume is None or self.session == self.resume)
            configured = yield from self.select_mode(ctx, reply)
            model = reported_model(configured)
            if ctx.model is not None:
                require(model == ctx.model and (not ctx.allowed_models or model in ctx.allowed_models))
            self.mode = ctx.mode
            yield event("session.resumed" if self.resume else "session.started", provider=self.name,
                        provider_session=self.session, mode=ctx.mode, model=safe_text(model) if model else None)
            if version is not None:
                yield event("session.cli", provider=self.name, version=safe_text(version),
                            verified=version == self.version, fixture_version=self.version)
        except Exception:
            self.abort()
            raise ProtocolError("protocol") from None

    def attach(self, attachment_id: str, media_type: str, content: bytes) -> None:
        """Accept images after the caller has validated and re-encoded them."""
        require(self.image_support and media_type in IMAGES and isinstance(content, bytes) and content)
        require(len(self.images) < 4 and sum(len(data) for _, _, data in self.images) + len(content) <= 512 * 1024)
        self.images.append((identifier(attachment_id), media_type, content))

    def clear_images(self) -> None:
        self.images.clear()

    def incoming(self, ctx: SessionContext, msg: Message, *, active: bool) -> Iterator[SessionEvent]:
        method = string(msg["method"])
        if "id" in msg:
            request_id = msg["id"]
            require(type(request_id) is int or isinstance(request_id, str) and len(request_id) <= 160)
            require(request_id not in self.requests and len(self.requests) < 4096)
            self.requests.add(request_id)
            if active and method == "session/request_permission":
                self.permission(ctx, request_id, object_value(msg.get("params")))
            else:
                self.send(id=request_id, error={"code": -32601, "message": "Unsupported request"})
                yield event("provider.other", message="unknown_request", denied=True)
        elif method == "session/update":
            params = object_value(msg.get("params"))
            require(self.session is not None and params.get("sessionId") == self.session)
            update = object_value(params["update"])
            kind = string(update["sessionUpdate"])
            if kind == "current_mode_update":
                require(update.get("currentModeId") == self.mode_ids[ctx.mode])
            elif kind == "config_option_update":
                config = mode_option(update)
                if self.config_mode is not None or config is not None:
                    require(config and config.get("id") == self.config_mode
                            and config.get("type") == "select" and config.get("currentValue") == self.mode_ids[ctx.mode])
                if ctx.model is not None:
                    require(reported_model(update) == ctx.model)
            elif active or kind not in HISTORY_UPDATES:
                yield from self.update(ctx, kind, update)
            # session/load replays history. The platform already has its own event log.
        else:
            yield event("provider.other", message="unknown_notification")

    def permission(self, ctx: SessionContext, request_id: int | str, params: Message) -> None:
        require(params.get("sessionId") == self.session)
        patch = object_value(params["toolCall"])
        call_id = identifier(patch["toolCallId"])
        known = self.calls.get(call_id, {})
        require(known is not None)
        call = known | {key: value for key, value in patch.items() if value is not None}
        raw_input = call.get("rawInput")
        raw = raw_input if isinstance(raw_input, dict) else {}
        kind, eligible, details = "other", False, {"call_id": call_id}
        options = items(params["options"])
        require(len(options) <= MAX_ITEMS)
        choices: dict[str, str] = {}
        seen = set()
        for option in options:
            key = identifier(option["optionId"])
            require(key not in seen)
            seen.add(key)
            choices.setdefault(string(option["kind"]), key)
        if call.get("kind") == "execute":
            kind = "command"
            command = raw.get("command")
            cwd = raw.get("cwd")
            valid = (isinstance(command, str) and 0 < len(command) <= 4000
                     and "\0" not in command and not find_secret(text_value(command)))
            arguments_ok = raw.keys() <= {"command", "cwd"}
            cwd_ok = cwd is None or isinstance(cwd, str) and not find_secret(cwd) and (
                same_path(cwd, ctx.ref.path) if ctx.local else cwd == ctx.ref.path)
            if isinstance(command, str) and is_push(command):  # C25
                problem = ("it carried arguments that cannot be shown" if not arguments_ok else
                           "it would not run in the session folder" if not cwd_ok else
                           "the request could not be verified" if known.get("unverified") else
                           "a plain approval was not offered" if "allow_once" not in choices else None)
                details.update(push_details(ctx, command, problem))
                eligible = ctx.push_card and "push_refused" not in details
            else:
                eligible = valid and arguments_ok and cwd_ok
                details.update(command=command if valid else "[unavailable]", push=False)
        elif call.get("kind") in ("edit", "delete", "move"):
            kind = "file_change"
            locations = items(call.get("locations") or [])
            content = items(call.get("content") or [])
            require(len(locations) <= MAX_ITEMS and len(content) <= MAX_ITEMS)
            paths = [relative(ctx, loc["path"]) for loc in locations]
            for block in content:
                if block["type"] == "diff":
                    paths.append(relative(ctx, block["path"]))
            input_paths = [relative(ctx, raw[key]) for key in ("path", "file_path", "filePath") if key in raw]
            paths.extend(input_paths)
            paths = list(dict.fromkeys(paths))
            try:
                minimum = 2 if call.get("kind") == "move" else 1
                known_input = raw_input is None or isinstance(raw_input, dict) and (not raw or bool(input_paths))
                eligible = known_input and minimum <= len(paths) <= MAX_ITEMS and all(
                    not find_secret(path) and normalize(path) == path and not protected(path) for path in paths)
            except ValueError:
                eligible = False
            details["paths"] = paths if eligible else []
        elif call.get("kind") == "switch_mode":
            kind = "mode_change"
        elif call.get("kind") == "fetch":
            kind = "network"
        eligible = eligible and not known.get("unverified") and ctx.mode != "plan" and not ctx.cancel.is_set()
        decision = ctx.decide(kind, details)
        if ctx.cancel.is_set():
            self.send(id=request_id, result={"outcome": {"outcome": "cancelled"}})
            return
        choice = choices.get("allow_once") if eligible and decision == "allow" else None
        choice = choice or choices.get("reject_once")
        if choice is None:
            self.send(id=request_id, error={"code": -32000, "message": "Permission denied"})
        else:
            self.send(id=request_id, result={"outcome": {"outcome": "selected", "optionId": choice}})

    def update(self, ctx: SessionContext, kind: str, update: Message) -> Iterator[SessionEvent]:
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            block = object_value(update["content"])
            if block.get("type") == "text":
                yield event("message.delta" if kind == "agent_message_chunk" else "reasoning.delta",
                            text=safe_text(block["text"]))
            else:
                yield event("provider.other", message="unknown_content")
        elif kind in ("tool_call", "tool_call_update"):
            yield from self.tool_update(ctx, kind, update)
        elif kind == "plan":
            plan = [{"step": safe_text(entry["content"]), "status": safe_text(entry["status"])}
                    for entry in items(update["entries"])[:MAX_ITEMS]]
            yield event("plan.updated", items=plan)
        elif kind == "usage_update":
            usage = counts(update, {"used": "tokens", "size": "window"})
            require(len(usage) == 2)
            yield event("context.usage", **usage)
        elif kind != "user_message_chunk":
            yield event("provider.other", message="unknown_update")

    def tool_update(self, ctx: SessionContext, kind: str, update: Message) -> Iterator[SessionEvent]:
        key = identifier(update["toolCallId"])
        status = update.get("status")
        require(status in (None, "pending", "in_progress", "completed", "failed"))
        if kind == "tool_call":
            require(key not in self.calls and len(self.calls) < 400)
            yield event("tool.started", call_id=key, tool=TOOLS.get(update.get("kind"), "other"),
                        summary=safe_text(update["title"]))
        else:
            require(key in self.calls and self.calls[key] is not None)
        cached = self.calls.get(key) or {}
        for field in ("kind", "rawInput", "locations"):
            value = update.get(field)
            if value is not None:
                # Oversized metadata may be displayed, but can't authorize a later request.
                if len(json.dumps(value)) > 2 * MAX_TEXT:
                    cached["unverified"] = True
                    cached.pop(field, None)
                else:
                    cached[field] = value
        self.calls[key] = cached
        blocks = items(update.get("content") or [])
        require(len(blocks) <= MAX_ITEMS)
        if update.get("content") is not None:
            diffs = [block for block in blocks if block["type"] == "diff"]
            require(all(len(string(block["path"])) <= 1024 for block in diffs))
            cached["content"] = [{"type": "diff", "path": block["path"]} for block in diffs]
            self.diffs[key] = [file_change(ctx, block) for block in diffs]
        for block in blocks:
            if block["type"] == "content" and block["content"].get("type") == "text":
                yield event("tool.output", call_id=key, text=safe_text(block["content"]["text"]))
        if status in ("completed", "failed"):
            self.calls[key] = None
            changes = self.diffs.pop(key, [])
            if status == "completed":
                yield from changes
            yield event("tool.completed", call_id=key, status=status)

    def exchange(self, ctx: SessionContext, text: str) -> Iterator[SessionEvent]:
        require(self.session is not None and self.mode == ctx.mode)
        self.calls.clear()
        self.diffs.clear()
        prompt = [{"type": "text", "text": text}]
        images, self.images = self.images, []
        for key, mime, data in images:
            prompt.append({"type": "image", "mimeType": mime, "data": base64.b64encode(data).decode("ascii")})
            yield event("attachment.added", attachment_id=key, media_type=mime, sha256=sha256(data).hexdigest())

        cancelled = False
        turn_id = f"vf-{self.sequence + 1}"
        if ctx.cancel.is_set():
            yield event("turn.interrupted", turn_id=turn_id, reason="cancelled")
            return

        def interrupt():
            nonlocal cancelled
            if not cancelled:
                self.send(method="session/cancel", params={"sessionId": self.session})
                cancelled = True

        rpc = self.rpc(ctx, "session/prompt", {"sessionId": self.session, "prompt": prompt}, interrupt=interrupt)
        yield event("turn.started", turn_id=turn_id)
        message = ""
        while True:
            try:
                ev = next(rpc)
            except StopIteration as done:
                reply = done.value
                break
            if ev.kind == "message.delta":
                message += ev.data["text"][:MAX_TEXT - len(message)]
            yield ev
        reason = reply.get("stopReason")
        require(reason in STOP_REASONS)
        if reply.get("usage") is not None:
            usage = counts(reply["usage"], TOKENS)
            if usage:
                yield event("usage", **usage)
        if message and reason != "cancelled" and not ctx.cancel.is_set():
            yield event("message.completed", text=message)
        yield event("turn.interrupted" if reason == "cancelled" else "turn.completed", turn_id=turn_id,
                    reason=reason)

    def turn(self, ctx: SessionContext, text: str) -> Iterator[SessionEvent]:
        for ev in super().turn(ctx, text):
            if ev.kind == "turn.interrupted":
                self.abort()
            yield ev
