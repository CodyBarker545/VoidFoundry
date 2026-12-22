"""Claude Code Agent SDK stream-json messages via the isolated worker transport."""
import base64
import json
import logging
import os
import stat
import sys
import uuid
from hashlib import sha256
from pathlib import Path

from .. import board_mcp
from ..events import event
from ..local import is_push
from ..scope import normalize, protected
from ..secretscan import find_secret
from .base import EFFORTS, push_details
from .wire import ModeMismatch, ProtocolError, Wire, counts, identifier, model_name, relative, require, string

log = logging.getLogger(__name__)
MODES = {"plan": "plan", "ask": "default", "auto": "acceptEdits", "full": "bypassPermissions"}
# Local mode (C25): added to the operator's own permission rules, as deny rules, or as ask rules
# when the session may show a push card (never in Full mode). Both win over allow rules.
PUSH_DENY = ["Bash(git push)", "Bash(git push:*)", "Bash(git -C:* push:*)"]
TOOLS = {"Bash": "shell", "Read": "read", "Glob": "search", "Grep": "search", "Edit": "edit",
         "Write": "write", "MultiEdit": "edit", "TodoWrite": "todo", "Agent": "subagent",
         "Task": "subagent", "WebSearch": "web", "WebFetch": "web"}
TOKENS = {k: k for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                         "cache_read_input_tokens")}
IMAGES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
# T-DIR-5: the platform's own board tools (backend/app/board_mcp.py); posting changes nothing in the project.
BOARD_SERVER = "void_foundry_board"  # distinctive: an operator server of the same name would inherit the auto-allow
BOARD_PREFIX = f"mcp__{BOARD_SERVER}__"
BOARD_TOOLS = {BOARD_PREFIX + name for name in board_mcp.TOOLS}


def board_config() -> str:
    server = dict(command=sys.executable, args=["-I", "-S", str(Path(board_mcp.__file__).resolve())])
    return json.dumps(dict(mcpServers={BOARD_SERVER: server}), separators=(",", ":"))


MAX_PLAN = 30_000  # characters of plan text an operator is asked to approve
MAX_CLAUDE_CONFIG = 20 * 1024 * 1024
MAX_CONFIG_DEPTH = 64


_NOT_BRACKET = bytes(set(range(256)) - set(b"[]{}"))
_SAME_BRACKET = bytes.maketrans(b"{}", b"[]")


def _too_deep(raw: bytes) -> bool:
    """True when JSON bracket nesting in `raw` passes MAX_CONFIG_DEPTH (strings skipped).

    Built from C-speed bytes operations only (no per-byte Python loop): escaped backslashes and quotes
    are dropped, the text between quotes is cut out, only brackets are kept (both kinds as one), and
    empty pairs are then removed one level per pass. The bracket kind never mattered to the limit."""
    if raw.count(b"[") + raw.count(b"{") <= MAX_CONFIG_DEPTH:
        return False
    text = raw.replace(b"\\\\", b"").replace(b'\\"', b"")
    text = b"".join(text.split(b'"')[::2])  # an unterminated string runs to the end of the file
    text = text.translate(_SAME_BRACKET, _NOT_BRACKET)
    height = 0
    while height <= MAX_CONFIG_DEPTH:
        peeled = text.replace(b"[]", b"")
        if len(peeled) == len(text):
            break
        text, height = peeled, height + 1
    # Valid JSON leaves nothing behind, so `height` is its depth. Brackets that never close can only
    # add to the depth, so they count against the limit too (never fail open on odd input).
    return height + text.count(b"[") > MAX_CONFIG_DEPTH


def _board_scan(path: Path) -> dict | None:
    """An absent or invalid JSON config has no active servers. An incomplete scan disables the tool."""
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CLAUDE_CONFIG
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return None
        with path.open("rb") as file:
            raw = file.read(MAX_CLAUDE_CONFIG + 1)
        if len(raw) > MAX_CLAUDE_CONFIG:
            return None
        if _too_deep(raw):
            return None
        data = json.loads(raw)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        return {}
    except (OSError, RecursionError, ValueError):
        return None
    return data if isinstance(data, dict) else {}


def board_name_taken(worktree: str | None = None) -> bool:
    """Disable auto-allow when Claude may already own the board server name."""
    same = lambda p: str(p).replace("\\", "/").rstrip("/").casefold()  # noqa: E731
    project = _board_scan(Path(worktree) / ".mcp.json") if worktree else {}
    user = _board_scan(Path(os.path.expanduser("~")) / ".claude.json")
    if project is None or user is None:
        return True
    scopes = [project, user]
    projects = user.get("projects")
    if worktree and isinstance(projects, dict):
        scopes.extend(value for key, value in projects.items() if same(key) == same(worktree))
    return any(isinstance(scope, dict) and isinstance(scope.get("mcpServers"), dict)
               and BOARD_SERVER in scope["mcpServers"] for scope in scopes)


class ClaudeAdapter(Wire):
    name = "claude"
    efforts = EFFORTS
    # Aliases the CLI resolves itself; no model call is needed to list them.
    models = (("opus", "Opus"), ("sonnet", "Sonnet"), ("haiku", "Haiku"))
    version = "2.1.347"

    def __init__(self, *, resume=None, fork=False):
        self.resume = str(uuid.UUID(resume)) if resume else None
        require(not fork or self.resume)
        self.fork = fork
        self.sequence = 0
        self.seen = set()
        self.images = []
        self.early = []
        self.cli_version = None
        self.board = True  # the platform board tool is ours (False once its name is found taken)
        self.notices = []
        self.used = False  # True once a user message was written: only then can the CLI resume the session
        self.switching = None  # the mode set_mode is asking for, while its reply is outstanding
        self.plan_left = False  # a plan was approved and the CLI has not yet reported the new mode
        self.plan_seen = False  # "plan" was reported since: contradictory until the new mode is reported

    def control(self, subtype, **fields):
        self.sequence += 1
        key = f"vf-{self.sequence}"
        self.write(dict(type="control_request", request_id=key, request=dict(subtype=subtype, **fields)))
        return key

    def ack(self, ctx, subtype, **fields):
        key = self.control(subtype, **fields)
        for msg in self.receive(ctx):
            if msg.get("type") == "system":
                self.early.append(self.system(msg, ctx))
                continue
            require(msg["type"] == "control_response")
            reply = msg["response"]
            require(reply["request_id"] == key and reply["subtype"] == "success")
            return reply.get("response") or {}

    def start(self, ctx):
        self.ceiling = ctx.mode_ceiling or ctx.mode
        self.switching, self.plan_left, self.plan_seen = None, False, False
        self.session = self.resume if self.resume and not self.fork else str(uuid.UUID(ctx.ref.session_id))
        argv = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                "--verbose", "--include-partial-messages", "--permission-prompt-tool", "stdio",
                "--permission-mode", MODES[ctx.mode]]
        if ctx.local:
            # The operator's own settings, sign-in and MCP servers load as usual (C22); the
            # platform only adds the push rule on top. Claude has no OS sandbox on Windows. Full mode
            # keeps deny. Every mode change relaunches, except Plan to Ask after an approved plan,
            # and both of those use ask.
            settings = {"permissions": {"ask" if ctx.push_card and ctx.mode != "full" else "deny": PUSH_DENY}}
            # T-DIR-5: the Foundry board tools, added to (never replacing) the operator's MCP servers;
            # no --strict-mcp-config here. Inline JSON, so there is no file to clean up.
            self.board = not board_name_taken(getattr(ctx.ref, "path", None))
            if self.board:
                argv.extend(["--mcp-config", board_config()])
            else:
                self.notices.append(event("session.warning", code="board_tool_off",
                                          text=f"The board tool is off: an MCP server named {BOARD_SERVER} already exists."))
        else:
            require(ctx.mode != "full")
            settings = {"sandbox": {"enabled": True, "failIfUnavailable": True,
                                    "allowUnsandboxedCommands": False,
                                    "autoAllowBashIfSandboxed": ctx.mode == "auto"},
                        "disableAllHooks": True}
            argv.extend(["--setting-sources", "", "--strict-mcp-config"])
        argv.extend(["--settings", json.dumps(settings, separators=(",", ":"))])
        if ctx.model:
            argv.extend(["--model", model_name(ctx.model)])
        if ctx.effort:
            require(ctx.effort in EFFORTS)
            argv.extend(["--effort", ctx.effort])
        if self.resume:
            argv.extend(["--resume", self.resume])
        if self.fork:
            argv.append("--fork-session")
        if not self.resume or self.fork:
            argv.extend(["--session-id", self.session])
        self.launch(ctx, argv)
        try:
            self.ack(ctx, "initialize", hooks=None)
            yield event("session.resumed" if self.resume and not self.fork else "session.started",
                        provider=self.name, provider_session=self.session, model=ctx.model, mode=ctx.mode)
            yield from (e for e in self.early if e.kind == "session.cli")
            yield from self.notices
            self.notices.clear()
            self.early.clear()
        except Exception:
            self.abort()
            raise

    def apply_settings(self, ctx, changed):
        """Operator changed model, effort or mode between turns: the CLI takes these as launch flags, so
        the idle process is replaced by one that resumes the same conversation (a fresh start with the
        same session id when no message was sent yet). Not a model call."""
        self.close(ctx)
        self.failed, self.process, self.early = False, None, []
        if self.used:  # otherwise keep a constructor-given resume/fork id: nothing new exists to resume
            self.resume, self.fork = self.session, False
        yield from self.start(ctx)

    def set_mode(self, ctx, mode):
        require(mode in MODES and list(MODES).index(mode) <= list(MODES).index(self.ceiling))
        self.switching = mode
        try:
            reply = self.ack(ctx, "set_permission_mode", mode=MODES[mode])
        finally:
            self.switching = None
        require(reply.get("mode") in (("default", "manual") if mode == "ask" else (MODES[mode],)))
        ctx.mode = mode

    def set_model(self, ctx, model):
        require(model in ctx.allowed_models)
        self.ack(ctx, "set_model", model=model_name(model))
        ctx.model = model

    def attach(self, attachment_id: str, media_type: str, content: bytes):
        """Internal input only, after the caller's image validation and re-encoding."""
        require(media_type in IMAGES and isinstance(content, bytes) and 0 < len(content) <= 512 * 1024)
        require(len(self.images) < 4 and sum(len(i[2]) for i in self.images) + len(content) <= 512 * 1024)
        self.images.append((identifier(attachment_id), media_type, content))

    def permission(self, ctx, msg):
        key, req = identifier(msg["request_id"]), msg["request"]
        require(key not in self.seen)
        self.seen.add(key)
        if self.plan_seen:  # no decision is asked while the CLI may still be in Plan mode
            raise ModeMismatch
        if req["subtype"] != "can_use_tool":
            self.write(dict(type="control_response", response=dict(
                subtype="error", request_id=key, error="Unsupported control request")))
            return event("provider.other", method=string(req["subtype"]), denied=True)
        tool, data = string(req["tool_name"]), req["input"]
        require(isinstance(data, dict))
        if ctx.local and self.board and tool in BOARD_TOOLS:
            # Posting to the board changes nothing in the project: allowed without asking, in every
            # mode (Plan too). The call is still validated by the server and again before it is recorded.
            result = (dict(behavior="deny", message="Denied: the session is being cancelled") if ctx.cancel.is_set()
                      else dict(behavior="allow", updatedInput=data))
            self.write(dict(type="control_response", response=dict(subtype="success", request_id=key,
                                                                  response=result)))
            return None
        details = {"call_id": identifier(req["tool_use_id"])}
        secret = bool(find_secret(json.dumps(data)))
        eligible = ctx.mode != "plan" and not ctx.cancel.is_set() and not secret
        message = "Denied by platform policy"
        if req.get("blocked_path") is not None and tool != "Bash":
            kind, eligible = "other", False
            details["tool"] = tool[:80]
        elif tool in ("Edit", "Write", "MultiEdit"):
            kind = "file_change"
            path = relative(ctx, data["file_path"])
            try:
                eligible = eligible and normalize(path) == path
            except ValueError:
                eligible = False
            details["paths"] = [path] if eligible else []
        elif tool == "Bash":
            kind = "command"
            command = string(data["command"])
            # A push (C25) is declined unless this session shows push cards and the operator allows it.
            # A Bash request carrying blocked_path (a redirect such as `cat > Docs/x <<'EOF'`) is still
            # a command: the CLI only adds the path it wants to touch (T-BE-37).
            reason = ("command too long to review" if len(command) > 4000 else
                      "sandbox bypass is refused" if data.get("dangerouslyDisableSandbox") else None)
            if req.get("blocked_path") is not None and reason is None:
                # The path must stay inside the session workspace, resolved like the Write tool's.
                raw = req["blocked_path"]
                try:
                    if not isinstance(raw, str) or "\x00" in raw:
                        raise ValueError("not a path")
                    inside = normalize(relative(ctx, raw))
                    if find_secret(raw):
                        reason = "path withheld (looks like a secret)"
                        message = "Denied: path withheld (looks like a secret)"
                    elif protected(inside):
                        reason = f"protected path: {inside[:200]}"
                        message = "Denied: protected path"
                    else:
                        details["paths"] = [inside]
                except (ValueError, KeyError, TypeError, ProtocolError):
                    shown = ("path withheld (looks like a secret)" if isinstance(raw, str) and find_secret(raw)
                             else f"path outside the session workspace: {str(raw)[:200]}")
                    reason = shown
                    message = "Denied: path outside the session workspace"
            eligible = eligible and reason is None
            if is_push(command):
                problem = (None if reason is None else
                           reason if reason == "sandbox bypass is refused" else
                           "it would touch a path that is not allowed")
                details.update(push_details(ctx, command, problem, secret=secret))
                eligible = ctx.push_card and "push_refused" not in details
            else:
                details["command"] = command if eligible else "[unavailable]"
                if reason:
                    details["reason"] = reason
                    if reason in ("command too long to review", "sandbox bypass is refused"):
                        message = f"Denied: {reason}"
        elif tool == "ExitPlanMode":
            # T-PLAN-APPROVE: Claude's plan is shown to the operator, who approves it (Claude leaves Plan
            # mode in this turn) or keeps planning. Only a session that really is in Plan mode can leave it.
            kind = "mode_change"
            plan = data.get("plan")
            details.update(tool="ExitPlanMode", to="ask")
            if not isinstance(plan, str) or not plan.strip():
                eligible, details["plan"], message = False, "", "Denied: the plan is empty"
            elif find_secret(json.dumps(data)):
                eligible, details["plan"] = False, "[withheld: looks like a secret]"
                message = "Denied: the plan looks like it holds a secret"
            elif len(plan) > MAX_PLAN:
                eligible, details["plan"] = False, "[unavailable: too long to review]"
                message = f"Denied: the plan is too long to review (over {MAX_PLAN} characters); shorten it"
            else:
                details["plan"] = plan
                eligible = ctx.mode == "plan" and not ctx.cancel.is_set()
                if not eligible:
                    message = "Denied: the session is not in Plan mode or is being cancelled"
            if not eligible:  # the card shows why Approve is off; the manager refuses an allow too
                details["blocked"] = message.removeprefix("Denied: ")[:200]
        elif ctx.local and tool.startswith("mcp__"):
            # Your own MCP servers (Blender, Godot) in local mode: the approver decides (C22).
            kind = "mcp"
            details["tool"] = tool
        else:
            kind = ("mode_change" if tool in ("EnterPlanMode", "ExitPlanMode") else
                    "mcp" if tool.startswith("mcp__") else "network" if tool in ("WebFetch", "WebSearch")
                    else "other")
            eligible = False
            if kind == "other":
                details["tool"] = tool[:80]
        if kind == "other" and req.get("blocked_path") is not None and tool != "Bash":
            message = f"Denied: {tool[:80]} wants a path outside the session's allowed paths"
        elif kind == "other":
            # The tool NAME only, never its input, so the next live run shows what was unrecognised.
            log.warning("claude permission request for unsupported tool %r", tool[:80])
            message = f"Tool {tool[:80]} is not supported for approval"
        decision = ctx.decide(kind, details)
        delivery, ctx.on_delivery = ctx.on_delivery, None
        spoken, ctx.deny_message = ctx.deny_message, None
        if tool == "ExitPlanMode" and spoken and decision != "allow":
            message = spoken[:1200]
        result = (dict(behavior="allow", updatedInput=data)
                  if eligible and decision == "allow" and not ctx.cancel.is_set()
                  else dict(behavior="deny", message=message))
        delivered, process = None, self.process
        try:
            self.write(dict(type="control_response", response=dict(subtype="success", request_id=key,
                                                                  response=result)))
            # Only the process that was written to, still running, proves the write got through.
            if delivery is None or (process is not None and self.process is process and process.poll() is None):
                delivered = result["behavior"] == "allow"
        finally:
            if delivery:
                delivery(delivered)
        if delivery and delivered is None:
            raise ProtocolError("exit")
        if delivery and delivered:
            self.plan_left = True

    def check_mode(self, ctx, msg):
        """A mode the CLI reports (system/init, and system/status when it changes) must be the session's.
        Two reports may still name the old mode: during set_mode's own request, and "plan" between an
        approved plan and the first report of the new mode (at most until the turn ends). Such a "plan"
        report must then be followed by one of the new mode: until it is, a permission request or a
        result raises ModeMismatch. No report at all after the approval is accepted."""
        if "permissionMode" not in msg:
            return
        reported = msg["permissionMode"]
        names = lambda mode: ("default", "manual") if mode == "ask" else (MODES[mode],)  # noqa: E731
        if reported in names(ctx.mode):
            self.plan_left = self.plan_seen = False
        elif self.switching and reported in names(self.switching):
            return
        elif self.plan_left and ctx.mode == "ask" and reported == "plan":
            self.plan_seen = True
        else:
            raise ModeMismatch

    def system(self, msg, ctx):
        if msg["subtype"] == "init":
            require(msg["session_id"] == self.session)
            self.check_mode(ctx, msg)
            if "claude_code_version" in msg:
                version = string(msg["claude_code_version"])
                if not ctx.local:
                    require(version == self.version)
                elif self.cli_version is None:
                    # Local mode uses your installed CLI: record it, warn if fixtures do not cover it.
                    self.cli_version = version
                    return event("session.cli", provider=self.name, version=version,
                                 verified=version == self.version, fixture_version=self.version)
        # Also the statuses read while waiting for a control reply. Another session's status says nothing
        # about this session's mode, either way. No session id counts as ours, as in the turn loop.
        if msg["subtype"] == "status" and msg.get("session_id", self.session) == self.session:
            self.check_mode(ctx, msg)
        if msg["subtype"] == "compact_boundary":
            return event("context.usage", compacted=True)
        if msg["subtype"] == "status":
            return self.status_notice(msg)
        return event("provider.other", method=string(msg["subtype"]))

    @staticmethod
    def status_notice(msg):
        error = msg.get("error")
        if (isinstance(error, (str, dict)) and error) or msg.get("status") in ("error", "failed"):
            return event("provider.other", method="status", error="provider error")
        return event("provider.other", method="status")

    def assistant(self, ctx, msg, calls):
        require(not msg.get("error"))
        for block in msg["message"]["content"]:
            kind = block["type"]
            if kind == "text":
                yield event("message.completed", text=string(block["text"]))
            elif kind == "tool_use":
                key, name, data = identifier(block["id"]), string(block["name"]), block["input"]
                require(key not in calls and isinstance(data, dict))
                tool = "mcp" if name.startswith("mcp__") else TOOLS.get(name, "other")
                calls[key] = (tool, data, name)
                yield event("tool.started", tool=tool, call_id=key, summary=data.get("command") or name)
                if tool == "todo":
                    yield event("plan.updated", items=[dict(content=i["content"], status=i["status"])
                                                       for i in data["todos"]])
            elif kind not in ("thinking", "redacted_thinking"):
                yield event("provider.other", method=string(kind))

    def results(self, ctx, msg, calls):
        blocks = msg["message"]["content"]
        if isinstance(blocks, str):
            return
        for block in blocks:
            if block["type"] != "tool_result":
                continue
            key = identifier(block["tool_use_id"])
            tool, data, name = calls.pop(key)
            content = block.get("content", "")
            if isinstance(content, list):
                content = "\n".join(i["text"] for i in content if i["type"] == "text")
            require(isinstance(content, str))
            yield event("tool.output", call_id=key, text=content)
            failed = block.get("is_error", False)
            require(type(failed) is bool)
            yield event("tool.completed", call_id=key, status="failed" if failed else "completed")
            if not failed and tool in ("edit", "write"):
                yield event("file.changed", path=relative(ctx, data["file_path"]), change=tool)
            if not failed and ctx.local and self.board and name in BOARD_TOOLS:
                try:  # only validated fields; a call the server refused already told the agent
                    yield event("board.posted", **board_mcp.validate_call(name.removeprefix(BOARD_PREFIX), data))
                except ValueError:
                    pass

    @staticmethod
    def rate_limit(msg):
        """The user-relevant part of a rate-limit notice: status, reset time and kind, as plain values."""
        info = msg.get("rate_limit_info")
        info = info if isinstance(info, dict) else {}
        fields = {}
        for key, name in (("status", "status"), ("resetsAt", "resets_at"), ("rateLimitType", "limit_type")):
            value = info.get(key)
            if isinstance(value, str) and 0 < len(value) <= 60 and "\0" not in value:
                fields[name] = value
            elif type(value) in (int, float) and 0 <= value < 2**53:
                fields[name] = value
        return event("provider.other", method="rate_limit_event", **fields)

    def clear_images(self):
        self.images.clear()

    def exchange(self, ctx, text):
        try:
            yield from self._exchange(ctx, text)
        finally:
            self.images.clear()  # whether the turn ended, failed or was closed early: nothing rides to the next

    def _exchange(self, ctx, text):
        turn = str(uuid.uuid4())
        blocks = [{"type": "text", "text": text}]
        for key, mime, data in self.images:
            blocks.append(dict(type="image", source=dict(type="base64", media_type=mime,
                                                          data=base64.b64encode(data).decode("ascii"))))
            yield event("attachment.added", attachment_id=key, media_type=mime, sha256=sha256(data).hexdigest())
        self.images.clear()
        self.used = True
        self.plan_left = False  # anything reported from here on was sent after the approval
        self.write(dict(type="user", uuid=turn, session_id=self.session, parent_tool_use_id=None,
                        message=dict(role="user", content=blocks)))
        calls, interrupted, requests = {}, None, 0

        def interrupt():
            nonlocal interrupted
            interrupted = self.control("interrupt")

        yield event("turn.started", turn_id=turn)
        for msg in self.receive(ctx, interrupt=interrupt):
            kind = string(msg["type"])
            require(msg.get("session_id", self.session) == self.session)
            if kind == "control_request":
                other = self.permission(ctx, msg)
                if other:
                    yield other
            elif kind == "control_response":
                reply = msg["response"]
                require(interrupted and reply["request_id"] == interrupted and reply["subtype"] == "success")
            elif kind == "system":
                yield self.system(msg, ctx)
            elif kind == "stream_event":
                part = msg["event"]
                if part["type"] == "content_block_delta":
                    delta = part["delta"]
                    # Streamed chunks may be empty (Claude sends empty thinking deltas when its
                    # reasoning is redacted or summarized): skip those, still require a string.
                    if delta["type"] == "text_delta":
                        require(isinstance(delta["text"], str))
                        if delta["text"]:
                            yield event("message.delta", text=string(delta["text"]))
                    elif delta["type"] == "thinking_delta":
                        require(isinstance(delta["thinking"], str))
                        if delta["thinking"]:
                            yield event("reasoning.delta", text=string(delta["thinking"]))
                    else:
                        yield event("provider.other", method=string(delta["type"]))
                elif part["type"] == "message_start":
                    requests += 1  # one per model request in this turn
                    usage = counts(part["message"].get("usage", {}), TOKENS)
                    if usage:
                        yield event("context.usage", **usage)
                else:
                    yield event("provider.other", method=string(part["type"]))
            elif kind == "assistant":
                yield from self.assistant(ctx, msg, calls)
            elif kind == "user":
                yield from self.results(ctx, msg, calls)
            elif kind == "result":
                require(msg["session_id"] == self.session and type(msg["is_error"]) is bool
                        and msg.get("user_message_uuid") in (None, turn))
                if msg.get("usage") is not None:
                    usage = counts(msg["usage"], TOKENS)
                    if usage:
                        cost = msg.get("total_cost_usd")
                        if type(cost) in (int, float) and 0 <= cost < 10_000:
                            usage["cli_cost_usd"] = float(cost)  # the CLI's own estimate
                        yield event("usage", **usage, requests=requests)
                if self.plan_seen:  # the turn may not end while the CLI may still be in Plan mode
                    raise ModeMismatch
                failed = msg["is_error"] or string(msg["subtype"]) != "success"
                if interrupted:
                    yield event("turn.interrupted", turn_id=turn)
                elif failed or calls:
                    yield event("turn.failed", turn_id=turn, error="provider")
                else:
                    yield event("turn.completed", turn_id=turn, reason=msg.get("stop_reason"))
                return
            elif kind == "rate_limit_event":
                yield self.rate_limit(msg)
            elif kind == "status":
                yield self.status_notice(msg)
            else:
                yield event("provider.other", method=kind)
