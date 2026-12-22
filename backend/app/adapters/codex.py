"""Codex app-server v2. IDs are correlated per process, thread, turn and item."""
import base64
import json
import os
import re
import subprocess
import tempfile
import threading
import tomllib
from contextlib import ExitStack
from hashlib import sha256
from itertools import chain
from pathlib import Path
from time import monotonic

from .. import board_mcp, policy
from ..events import event
from ..local import _plain, is_push, local_env, resolve_cli, same_path
from ..scope import normalize
from ..secretscan import find_secret
from ..worker import MAX_LINE
from .base import EFFORTS, SessionContext, push_details
from .claude import IMAGES
from .wire import InputTooLarge, ProtocolError, Wire, counts, encode_frame, frame, identifier, model_name, relative, require, string


def failure(error):
    """Codex's error category only (an enum such as usageLimitExceeded, plus an HTTP status),
    never its message text."""
    info = error.get("codexErrorInfo") if isinstance(error, dict) else None
    status = None
    if isinstance(info, dict) and len(info) == 1:
        [(info, detail)] = info.items()
        if isinstance(detail, dict) and type(detail.get("httpStatusCode")) is int:
            status = detail["httpStatusCode"]
    if not (isinstance(info, str) and info.isascii() and info.isalnum() and len(info) <= 40):
        return {}
    return dict(reason=info, **({"http_status": status} if status else {}))


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def local_root(root, worktree):
    """A writable root Codex may report in local mode: the worktree, or Codex's own home
    (your configuration can enable features such as memories that write there)."""
    if same_path(root, worktree):
        return True
    home = os.path.normcase(os.path.abspath(codex_home()))
    return Path(os.path.normcase(os.path.abspath(root))).is_relative_to(home)

def _line(value: str, limit: int = 200) -> str:
    """One bounded plain line from provider text, or "" when it looks like it holds a credential."""
    text = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    return "" if find_secret(text) else text[:limit]


def holds_secret(value) -> bool:
    """Screen every string in decoded arguments as written: JSON escaping can hide a quoted credential."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if find_secret(item):
                return True
        elif isinstance(item, dict):
            stack.extend(item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def widening(params) -> list[str]:
    """What "accept" would grant beyond what the approval card shows, in fixed words: never request content."""
    words = []
    extra = params.get("additionalPermissions")
    if extra is not None:
        if isinstance(extra, dict):
            words = [word for key, word in (("network", "network access"), ("fileSystem", "file access"))
                     if extra.get(key) is not None]
        words = words or ["additional permissions"]
    if params.get("networkApprovalContext") is not None and "network access" not in words:
        words.append("network access")
    if params.get("grantRoot") is not None:
        words.append("write access under another folder for the rest of the session")
    return words


def inside(cwd, root) -> bool:
    """Local mode only: whether a declared working folder is an existing directory in the session
    worktree (or the worktree itself). Missing or unreadable means no."""
    if not isinstance(cwd, str) or "\0" in cwd:
        return False
    try:
        base, path = _plain(Path(os.path.abspath(root))), _plain(Path(os.path.abspath(cwd)))
        real = _plain(Path(os.path.realpath(base)))
        # Lexical first, so an outside (possibly network) path is never touched.
        if not (path.is_relative_to(base) or path.is_relative_to(real)):
            return False
        found = os.path.realpath(_plain(Path(cwd)), strict=True)
        return os.path.isdir(found) and _plain(Path(found)).is_relative_to(real)
    except (OSError, ValueError):
        return False


def refusals(ctx, method, params) -> list[str]:
    """Why a request cannot be shown as a card whose Allow means what it says, in fixed words."""
    reasons = []
    if method == "item/commandExecution/requestApproval":
        # Absent is an ordinary command (older servers). requiredHumanApproval is not advertised.
        if params.get("kind") not in (None, "command"):
            reasons.append("it is not a new command (such as input to a running terminal)")
        offered = params.get("availableDecisions")
        if offered is not None and (not isinstance(offered, list) or "accept" not in offered):
            reasons.append("a plain approval was not offered")
        if (cwd := params.get("cwd")) is not None:
            # A worker path cannot be looked up on the host: only the session folder itself, as written.
            ok = inside(cwd, ctx.ref.path) if ctx.local else (
                isinstance(cwd, str) and cwd.rstrip("/") == ctx.ref.path.rstrip("/"))
            if not ok:
                reasons.append("it would not run in the session folder")
        if (environment := params.get("environmentId")) is not None:
            # There is no live evidence of what an ordinary request sends, so local mode does not decline
            # a readable one: the card shows it. An isolated worker's environment cannot be verified.
            if not ctx.local:
                reasons.append("it named an environment that cannot be verified")
            elif not (isinstance(environment, str) and 0 < len(environment) <= 200 and not find_secret(environment)):
                reasons.append("it named an environment that cannot be shown")
    if wider := widening(params):
        reasons.append("it also asked for " + " and ".join(wider))
    return reasons


BOARD_NAMESPACE = "void_foundry_board"
DYNAMIC_CALL = "item/tool/call"
BOARD_CLI_VERSION = "0.178.0"


MODES = {"plan": ("read-only", "readOnly", "on-request"),
         "ask": ("workspace-write", "workspaceWrite", "untrusted"),
         "auto": ("workspace-write", "workspaceWrite", "on-request"),
         "full": ("danger-full-access", "dangerFullAccess", "never")}
TOOLS = {"commandExecution": "shell", "fileChange": "edit", "mcpToolCall": "mcp",
         "webSearch": "web", "collabAgentToolCall": "subagent", "imageView": "read",
         "dynamicToolCall": "other", "imageGeneration": "other"}
TOKENS = {"inputTokens": "input_tokens", "cachedInputTokens": "cached_input_tokens",
          "outputTokens": "output_tokens", "reasoningOutputTokens": "reasoning_output_tokens",
          "totalTokens": "total_tokens"}
SCOPED = {"item/started", "item/completed", "item/fileChange/patchUpdated",
          "item/commandExecution/requestApproval", "item/fileChange/requestApproval",
          "item/agentMessage/delta", "item/reasoning/summaryTextDelta",
          "item/commandExecution/outputDelta", "item/fileChange/outputDelta",
          "turn/plan/updated", "thread/tokenUsage/updated", "thread/compacted", "error"}


def changes(ctx, data):
    require(isinstance(data, list))
    result = []
    for change in data:
        op = change["kind"]
        require(op["type"] in ("add", "delete", "update") and isinstance(change["diff"], str))
        result.append(dict(path=relative(ctx, change["path"]), change=op["type"], diff=change["diff"]))
        if op.get("move_path") is not None:
            result.append(dict(path=relative(ctx, op["move_path"]), change="move"))
    return result


_models: tuple[tuple[str, str], ...] | None = None
_model_fallback: tuple[tuple[str, str], ...] = ()
_model_lock = threading.Lock()
_model_refresh: threading.Thread | None = None
_model_retry_at = 0.0
MODEL_RETRY_SECONDS = 5.0


def _ask_models(timeout=5.0) -> list[tuple[str, str]]:
    """Ask app-server for its catalog in a neutral directory."""
    argv = [*resolve_cli("codex"), "app-server", "--listen", "stdio://"]
    with tempfile.TemporaryDirectory(dir=policy.WORKSPACES, prefix="codex-models-") as cwd, ExitStack() as pipes:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   cwd=cwd, env=local_env(), text=True, encoding="utf8",
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        pipes.callback(process.stdin.close)
        pipes.callback(process.stdout.close)
        expired = threading.Event()

        def expire():
            expired.set()
            process.kill()

        timer = threading.Timer(timeout, expire)
        try:
            timer.start()
            for message in (dict(id=1, method="initialize", params={"clientInfo": {"name": "void_foundry", "version": "1"}}),
                            dict(method="initialized"), dict(id=2, method="model/list", params={})):
                process.stdin.write(json.dumps(message) + "\n")
                process.stdin.flush()
            while not expired.is_set():
                line = process.stdout.readline(MAX_LINE + 1)
                if not line:
                    break
                reply = frame(line)
                if type(reply.get("id")) is int and reply["id"] == 2 and not expired.is_set():
                    return [(model_name(item["model"]), str(item.get("displayName") or item["model"])[:60])
                            for item in reply["result"]["data"] if not item.get("hidden")]
            if expired.is_set():
                raise TimeoutError("model catalog")
            raise ProtocolError("exit")
        finally:
            timer.cancel()
            if timer.ident is not None:
                timer.join()
            try:
                if process.poll() is None:
                    process.kill()
            finally:
                process.wait(timeout=timeout)


def _configured_model() -> list[tuple[str, str]]:
    """The `model = "..."` line of the user's own Codex config: the fallback when the CLI cannot be asked."""
    try:
        value = tomllib.loads((codex_home() / "config.toml").read_text(encoding="utf8")).get("model")
        return [(model_name(value), value)] if isinstance(value, str) else []
    except (OSError, ValueError):
        return []


def _refresh_models():
    global _models, _model_fallback, _model_refresh, _model_retry_at
    try:
        models = tuple(_ask_models())
    except Exception:  # Any probe failure leaves the provider default usable.
        models = ()
    fallback = ()
    if not models:
        try:
            fallback = tuple(_configured_model())
        except Exception:
            pass  # Even an unexpected fallback error must allow the next probe.
    with _model_lock:
        if models:
            ids = {model for model, _ in models}
            # Keep an already advertised fallback selectable across the refresh.
            _models = models + tuple(pair for pair in _model_fallback if pair[0] not in ids)
        else:
            _model_fallback = fallback or _model_fallback
            _model_retry_at = monotonic() + MODEL_RETRY_SECONDS
        _model_refresh = None


class CodexAdapter(Wire):
    name = "codex"
    efforts = EFFORTS
    version = "0.130.0"

    @classmethod
    def model_catalog_pending(cls) -> bool:
        with _model_lock:
            return _models is None

    @classmethod
    def list_models(cls) -> tuple[tuple[str, str], ...]:
        """Return cached options while one background probe fills the catalog."""
        global _model_refresh, _model_retry_at
        with _model_lock:
            if _models is not None:
                return _models
            if _model_refresh is None and monotonic() >= _model_retry_at:
                thread = threading.Thread(target=_refresh_models, name="codex-model-catalog", daemon=True)
                try:
                    thread.start()
                except RuntimeError:
                    _model_retry_at = monotonic() + MODEL_RETRY_SECONDS
                else:
                    _model_refresh = thread
            return _model_fallback

    def __init__(self, *, resume=None, fork=False):
        self.resume = identifier(resume) if resume else None
        require(not fork or self.resume)
        self.fork = fork
        self.awaiting_resumed_turn = False
        self.sequence = 0
        self.seen = set()
        self.turn_ids = set()
        self.used = False  # True once turn/start was sent: only then can the thread be resumed
        self.totals = {}  # cumulative thread usage at the end of the previous turn
        self.images = []
        self.board_calls = {}
        self.dynamic_board = False

    def side(self, msg) -> list | None:
        """Events for the notifications that are not part of a turn: Codex's configuration warnings and the
        `mcpServer/*` family. Other methods keep their usual handling."""
        method = string(msg["method"])
        p = msg.get("params", {})
        if method == "configWarning":
            require(isinstance(p, dict) and isinstance(p.get("summary"), str))
            text = _line(p["summary"])
            return [event("session.warning", code="config_warning", text="Codex configuration: " + text)
                    if text else event("provider.other", method=method)]
        if not method.startswith("mcpServer/"):
            return None
        require(isinstance(p, dict))
        if method != "mcpServer/startupStatus/updated":
            return [event("provider.other", method=method)]
        status = p.get("status")
        require(isinstance(p.get("name"), str) and status in ("starting", "ready", "failed", "cancelled"))
        return [event("provider.other", method=method, status=status)]

    def request(self, method, params):
        self.sequence += 1
        self.write(dict(id=self.sequence, method=method, params=params))
        return self.sequence

    def rpc(self, ctx, method, params, pending=None):
        expected = self.request(method, params)
        for msg in self.receive(ctx):
            if msg.get("method") == DYNAMIC_CALL and "id" in msg:
                call_params = msg.get("params")
                require(isinstance(call_params, dict))
                yield self.dynamic_call(ctx, msg["id"], call_params, None)
                continue
            if "method" in msg and "id" not in msg:
                if (notes := self.side(msg)) is not None:  # never buffered: servers announce themselves in bulk
                    yield from notes
                    continue
                if pending is not None:
                    require(len(pending) < 16)
                    pending.append(msg)
                    continue
                yield event("provider.other", method=string(msg["method"]))
                continue
            require(type(msg.get("id")) is int and msg["id"] == expected and "error" not in msg
                    and "method" not in msg and isinstance(msg.get("result"), dict))
            return msg["result"]

    def start(self, ctx):
        sandbox, policy, approval = MODES[ctx.mode]
        params = dict(cwd=ctx.ref.path, sandbox=sandbox, approvalPolicy=approval,
                      approvalsReviewer="user", config={"web_search": "disabled"})
        if ctx.model:
            params["model"] = model_name(ctx.model)
        method = "thread/start"
        if self.resume:
            method = "thread/fork" if self.fork else "thread/resume"
            params["threadId"] = self.resume
        argv = ["codex", "app-server", "--listen", "stdio://"]
        if not ctx.local:
            require(ctx.mode != "full")
            argv.extend(["--disable", "hooks", "--disable", "plugins", "--disable", "apps"])
        # Local mode: your own Codex configuration, sign-in and MCP servers (C22).
        self.launch(ctx, argv)
        try:
            self.seen.clear()
            init_params = {"clientInfo": {"name": "void_foundry", "version": "1"}}
            if ctx.local:
                init_params["capabilities"] = {"experimentalApi": True}
            init = yield from self.rpc(ctx, "initialize", init_params)
            agent = string(init["userAgent"])
            self.dynamic_board = ctx.local and bool(re.search(
                rf"/{re.escape(BOARD_CLI_VERSION)}(?=$|[^0-9A-Za-z_.-])", agent))
            if self.dynamic_board and method == "thread/start":
                params["dynamicTools"] = [dict(type="namespace", name=BOARD_NAMESPACE,
                                               description="Post to this Void Foundry session board.",
                                               tools=[dict(spec, type="function") for spec in board_mcp.schemas()])]
            self.write({"method": "initialized"})
            reply = yield from self.rpc(ctx, method, params)
            box = reply["sandbox"]
            version = string(reply["thread"]["cliVersion"])
            if ctx.local:
                # Your installed Codex: network is normal, the version is recorded, not pinned.
                require(same_path(reply["cwd"], ctx.ref.path) and reply["approvalPolicy"] == approval
                        and reply["approvalsReviewer"] == "user" and box["type"] == policy
                        and all(local_root(r, ctx.ref.path) for r in box.get("writableRoots", [])))
            else:
                require(reply["cwd"] == ctx.ref.path and reply["approvalPolicy"] == approval
                        and version == self.version
                        and reply["approvalsReviewer"] == "user" and box["type"] == policy
                        and box.get("networkAccess", False) is False
                        and not set(box.get("writableRoots", [])) - {ctx.ref.path})
            self.thread = identifier(reply["thread"]["id"])
            if self.resume:
                require((self.thread != self.resume) == self.fork)
            self.awaiting_resumed_turn = method == "thread/resume"
            yield event("session.resumed" if self.awaiting_resumed_turn else "session.started",
                        provider=self.name, provider_session=self.thread, model=string(reply["model"]), mode=ctx.mode)
            if ctx.local:
                yield event("session.cli", provider=self.name, version=version,
                            verified=version == self.version, fixture_version=self.version)
            if ctx.local and not self.dynamic_board:
                found = re.search(r"/(\d[0-9A-Za-z_.+-]*)", agent)
                yield event("session.warning", code="board_tool_off", text=(
                    f"The board tool is off: it needs Codex CLI {BOARD_CLI_VERSION}, "
                    f"found {(found and _line(found[1], 40)) or 'an unknown version'}."))
        except Exception:
            self.abort()
            raise

    @staticmethod
    def settings_preflight(ctx: SessionContext, *, model: str | None, effort: str | None) -> str | None:
        # TurnStartParams documents persistent overrides and provides no reset operation.
        if (ctx.model is not None and model is None) or (ctx.effort is not None and effort is None):
            return "Start a new session to use the provider default for Codex model or effort."
        return None

    def apply_settings(self, ctx, changed):
        """Model and effort ride on every turn/start. A mode change needs new sandbox and approval
        settings, which Codex only takes when a thread starts: the idle process is replaced by one
        that resumes the same thread (or starts one when no turn was sent yet). Not a model call."""
        if "mode" not in changed:
            return
        self.close(ctx)
        self.failed, self.process = False, None
        if self.used:  # otherwise keep a constructor-given resume/fork id: nothing new exists to resume
            self.resume, self.fork = self.thread, False
        yield from self.start(ctx)

    def approval(self, ctx, request, method, params):
        require(type(request) in (str, int) and request not in self.seen)
        self.seen.add(request)
        if method not in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            self.write({"id": request, "error": {"code": -32601, "message": "Unsupported request"}})
            return event("provider.other", method=method, denied=True)
        item = identifier(params["itemId"])
        details = {"call_id": item}
        if reasons := refusals(ctx, method, params):
            # No card: its Allow could not be honoured, or would grant more than it can show.
            self.files.pop(item, None)
            command = params.get("command")
            if isinstance(command, str) and is_push(command):
                # Declined whatever the answer; asking keeps the attempt on record, without a card.
                ctx.decide("command", dict(details, **push_details(ctx, command, "it could not be approved as shown")))
            self.write({"id": request, "result": {"decision": "decline"}})
            return event("session.warning", code="approval_declined",
                         text="Declined a Codex approval request: " + "; ".join(reasons) + ".")
        if method == "item/fileChange/requestApproval":
            kind = "file_change"
            paths = [c["path"] for c in self.files.pop(item, [])]
            if len(paths) > 100:
                paths = []
            details["paths"] = paths
            try:
                eligible = bool(paths) and all(not find_secret(p) and normalize(p) == p for p in paths)
            except ValueError:
                eligible = False
        else:
            kind = "command"
            command = params.get("command")
            eligible = isinstance(command, str) and 0 < len(command) <= 4000 and not find_secret(command)
            details["command"] = command if eligible else "[unavailable]"
            if params.get("environmentId") is not None:  # readable and local: refusals() checked it
                details["environment"] = params["environmentId"]
            if isinstance(command, str) and is_push(command):  # C25
                details.update(push_details(ctx, command))
                eligible = ctx.push_card and "push_refused" not in details
        eligible = eligible and ctx.mode != "plan" and not ctx.cancel.is_set()
        decision = ctx.decide(kind, details if eligible or kind != "file_change" else {"paths": []})
        allow = eligible and decision == "allow" and not ctx.cancel.is_set()
        self.write({"id": request, "result": {"decision": "accept" if allow else "decline"}})

    def attach(self, attachment_id: str, media_type: str, content: bytes):
        """Internal input only, after the caller's image validation and re-encoding. Same limits as Claude."""
        require(media_type in IMAGES and isinstance(content, bytes) and 0 < len(content) <= 512 * 1024)
        require(len(self.images) < 4 and sum(len(i[2]) for i in self.images) + len(content) <= 512 * 1024)
        self.images.append((identifier(attachment_id), media_type, content))

    def clear_images(self):
        self.images.clear()

    def item(self, ctx, item, started):
        key, kind = identifier(item["id"]), string(item["type"])
        if kind in TOOLS:
            if kind == "dynamicToolCall" and not started:
                call = self.board_calls.get(key)
                self.board_calls[key] = None
                if call and ctx.local and not ctx.cancel.is_set() and item.get("status") == "completed" and item.get("success") is True:
                    namespace, tool, args, fields = call
                    if (item.get("namespace"), item.get("tool"), item.get("arguments")) == (namespace, tool, args):
                        yield event("board.posted", **fields)
            if kind == "fileChange":
                updates = changes(ctx, item["changes"])
                if started:
                    self.files[key] = updates
                else:
                    self.files.pop(key, None)
                    if item["status"] == "completed":
                        for update in updates:
                            yield event("file.changed", **update)
            if started:
                yield event("tool.started", call_id=key, tool=TOOLS[kind],
                            summary=item.get("command") or item.get("tool") or kind)
            else:
                yield event("tool.completed", call_id=key, status=item.get("status", "completed"),
                            exit_code=item.get("exitCode"), duration_ms=item.get("durationMs"),
                            output=item.get("aggregatedOutput"))
        elif kind == "agentMessage" and not started:
            yield event("message.completed", text=string(item["text"]))
        elif kind == "plan" and not started:
            yield event("plan.updated", text=string(item["text"]))
        elif kind == "contextCompaction":
            yield event("context.usage", compacted=not started)
        elif kind not in ("agentMessage", "plan", "reasoning", "userMessage"):
            yield event("provider.other", item=kind)

    def dynamic_call(self, ctx, request, params, turn):
        require(type(request) in (str, int) and request not in self.seen)
        self.seen.add(request)
        call, tool, args = params.get("callId"), params.get("tool"), params.get("arguments")
        fields = None
        if (ctx.local and self.dynamic_board and turn is not None and not ctx.cancel.is_set()
                and params.get("threadId") == self.thread and params.get("turnId") == turn
                and params.get("namespace") == BOARD_NAMESPACE and tool in board_mcp.TOOLS):
            try:
                call = identifier(call)
                if (call not in self.board_calls and not holds_secret(args)
                        and not find_secret(json.dumps(args, ensure_ascii=False))):
                    fields = board_mcp.validate_call(tool, args)
            except ValueError:
                pass
        if fields is not None:
            self.board_calls[call] = (BOARD_NAMESPACE, tool, args, fields)
        result = dict(success=fields is not None, contentItems=[dict(
            type="inputText", text="Queued for the session board." if fields else "Board tool call refused.")])
        self.write(dict(id=request, result=result))
        if fields is None:
            return event("provider.other", method=DYNAMIC_CALL, denied=True)

    def turn(self, ctx, text):
        try:
            yield from super().turn(ctx, text)
        finally:
            self.clear_images()
            self.board_calls.clear()

    def validate_turn_input(self, ctx, text):
        data = dict(id=self.sequence + 1, method="turn/start", params=self.turn_params(ctx, text))
        if len(json.dumps(data, separators=(",", ":"))) > MAX_LINE:
            raise InputTooLarge("protocol")
        encode_frame(data)

    def turn_params(self, ctx, text):
        params = {"threadId": self.thread, "input": [{"type": "text", "text": text}]}
        for _, mime, data in self.images:
            # The schema's `image` input item with a data URL: nothing is written to disk, so no file can
            # leak into the worktree or linger after the turn, and no path is ever passed to Codex.
            url = "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")
            params["input"].append({"type": "image", "url": url})
        if ctx.model:
            params["model"] = model_name(ctx.model)
        if ctx.effort:
            require(ctx.effort in EFFORTS)
            params["effort"] = ctx.effort
        return params

    def exchange(self, ctx, text):
        pending = []
        awaiting_resumed_turn = self.awaiting_resumed_turn
        self.awaiting_resumed_turn = False
        images = tuple(self.images)
        try:
            params = self.turn_params(ctx, text)
        finally:
            self.clear_images()
        for key, mime, data in images:
            yield event("attachment.added", attachment_id=key, media_type=mime, sha256=sha256(data).hexdigest())
        result = yield from self.rpc(ctx, "turn/start", params, pending)
        turn = identifier(result["turn"]["id"])
        require(turn not in self.turn_ids and result["turn"]["status"] == "inProgress")
        self.turn_ids.add(turn)
        self.used = True
        self.files = {}
        self.board_calls = {}
        usage, interrupt_id, updates = None, None, 0

        def interrupt():
            nonlocal interrupt_id
            interrupt_id = self.request("turn/interrupt", dict(threadId=self.thread, turnId=turn))

        yield event("turn.started", turn_id=turn)
        for index, msg in enumerate(chain(pending, self.receive(ctx, interrupt=interrupt))):
            if "method" not in msg:
                require(interrupt_id is not None and msg.get("id") == interrupt_id
                        and "result" in msg and "error" not in msg)
                interrupt_id = None
                continue
            method, p = string(msg["method"]), msg.get("params", {})
            require(isinstance(p, dict) and "result" not in msg and "error" not in msg)
            if "id" not in msg and (notes := self.side(msg)) is not None:
                yield from notes
                continue
            if method in SCOPED or method in ("turn/started", "turn/completed"):
                require(p.get("threadId") == self.thread)
                if method not in ("turn/started", "turn/completed") and p.get("turnId") != turn:
                    # Resume can replay previous-turn usage before the first turn/start reply.
                    require(awaiting_resumed_turn and index < len(pending)
                            and method == "thread/tokenUsage/updated")
                    identifier(p.get("turnId"))
                    continue
            if "id" in msg:
                other = (self.dynamic_call(ctx, msg["id"], p, turn) if method == DYNAMIC_CALL
                         else self.approval(ctx, msg["id"], method, p))
                if other:
                    yield other
            elif method == "turn/started":
                require(p["turn"]["id"] == turn)
            elif method == "turn/completed":
                data = p["turn"]
                require(data["id"] == turn and data["status"] in ("completed", "failed", "interrupted"))
                require(not data.get("error") or data["status"] == "failed")
                if usage:
                    # thread/tokenUsage "total" is cumulative for the thread, "last" covers only the
                    # latest request: the turn's usage is the growth of the total.
                    turn_usage = {k: v - self.totals.get(k, 0) for k, v in usage.items()}
                    self.totals = usage
                    yield event("usage", **turn_usage, usage_updates=updates)
                failed = data["status"] == "failed"
                yield event("turn." + data["status"], turn_id=turn, error="provider" if failed else None,
                            **(failure(data.get("error")) if failed else {}))
                return
            elif method == "error" and p.get("willRetry") is not True:
                yield event("turn.failed", turn_id=turn, error="provider", **failure(p.get("error")))
                return
            elif method in ("item/started", "item/completed"):
                yield from self.item(ctx, p["item"], method == "item/started")
            elif method == "item/fileChange/patchUpdated":
                key = identifier(p["itemId"])
                require(key in self.files)
                self.files[key] = changes(ctx, p["changes"])
            elif method == "item/agentMessage/delta":
                yield event("message.delta", text=string(p["delta"]))
            elif method == "item/reasoning/summaryTextDelta":
                yield event("reasoning.delta", text=string(p["delta"]))
            elif method in ("item/commandExecution/outputDelta", "item/fileChange/outputDelta"):
                yield event("tool.output", call_id=identifier(p["itemId"]), text=string(p["delta"]))
            elif method == "turn/plan/updated":
                yield event("plan.updated", items=[dict(step=i["step"], status=i["status"]) for i in p["plan"]])
            elif method == "thread/tokenUsage/updated":
                data = p["tokenUsage"]
                usage, updates = counts(data["total"], TOKENS), updates + 1
                last = counts(data["last"], TOKENS)
                if updates == 1 and self.resume and not self.totals:
                    # A resumed thread's total includes earlier processes: start from before this request.
                    self.totals = {k: v - last.get(k, 0) for k, v in usage.items()}
                yield event("context.usage", tokens=usage.get("total_tokens"), window=data.get("modelContextWindow"),
                            **{k: last[k] for k in ("input_tokens", "cached_input_tokens", "output_tokens") if k in last})
            elif method == "thread/compacted":
                yield event("context.usage", compacted=True)
            else:
                yield event("provider.other", method=method)
