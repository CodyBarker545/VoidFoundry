"""Codex app-server v2. IDs are correlated per process, thread, turn and item."""
from itertools import chain

from ..events import event
from ..scope import normalize
from ..secretscan import find_secret
from .wire import Wire, counts, identifier, model_name, relative, require, string

MODES = {"plan": ("read-only", "readOnly", "on-request"),
         "ask": ("workspace-write", "workspaceWrite", "untrusted"),
         "auto": ("workspace-write", "workspaceWrite", "on-request")}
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


class CodexAdapter(Wire):
    name = "codex"
    version = "0.130.0"

    def __init__(self, *, resume=None, fork=False):
        self.resume = identifier(resume) if resume else None
        require(not fork or self.resume)
        self.fork = fork
        self.sequence = 0
        self.seen = set()
        self.turn_ids = set()

    def request(self, method, params):
        self.sequence += 1
        self.write(dict(id=self.sequence, method=method, params=params))
        return self.sequence

    def rpc(self, ctx, method, params, pending=None):
        expected = self.request(method, params)
        for msg in self.receive(ctx):
            if "method" in msg and "id" not in msg:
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
        self.launch(ctx, ["codex", "app-server", "--listen", "stdio://",
                          "--disable", "hooks", "--disable", "plugins", "--disable", "apps"])
        try:
            init = yield from self.rpc(ctx, "initialize", {"clientInfo": {"name": "void_foundry", "version": "1"}})
            string(init["userAgent"])
            self.write({"method": "initialized"})
            reply = yield from self.rpc(ctx, method, params)
            box = reply["sandbox"]
            require(reply["cwd"] == ctx.ref.path and reply["approvalPolicy"] == approval
                    and reply["thread"]["cliVersion"] == self.version
                    and reply["approvalsReviewer"] == "user" and box["type"] == policy
                    and box.get("networkAccess", False) is False
                    and not set(box.get("writableRoots", [])) - {ctx.ref.path})
            self.thread = identifier(reply["thread"]["id"])
            if self.resume:
                require((self.thread != self.resume) == self.fork)
            yield event("session.resumed" if method == "thread/resume" else "session.started",
                        provider=self.name, provider_session=self.thread, model=string(reply["model"]), mode=ctx.mode)
        except Exception:
            self.abort()
            raise

    def approval(self, ctx, request, method, params):
        require(type(request) in (str, int) and request not in self.seen)
        self.seen.add(request)
        if method not in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            self.write({"id": request, "error": {"code": -32601, "message": "Unsupported request"}})
            return event("provider.other", method=method, denied=True)
        item = identifier(params["itemId"])
        details = {"call_id": item}
        if method == "item/fileChange/requestApproval":
            kind = "file_change"
            paths = [c["path"] for c in self.files.pop(item, [])]
            # grantRoot is broader than an item. Neither it nor prose establishes scope.
            if params.get("grantRoot") is not None or len(paths) > 100:
                paths = []
            details["paths"] = paths
            try:
                eligible = bool(paths) and all(not find_secret(p) and normalize(p) == p for p in paths)
            except ValueError:
                eligible = False
        elif params.get("networkApprovalContext") is not None:
            kind, eligible = "network", False
        else:
            kind = "command"
            command = params.get("command")
            eligible = isinstance(command, str) and 0 < len(command) <= 4000 and not find_secret(command)
            details["command"] = command if eligible else "[unavailable]"
        eligible = eligible and ctx.mode != "plan" and not ctx.cancel.is_set()
        decision = ctx.decide(kind, details if eligible or kind != "file_change" else {"paths": []})
        allow = eligible and decision == "allow" and not ctx.cancel.is_set()
        self.write({"id": request, "result": {"decision": "accept" if allow else "decline"}})

    def item(self, ctx, item, started):
        key, kind = identifier(item["id"]), string(item["type"])
        if kind in TOOLS:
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

    def exchange(self, ctx, text):
        pending = []
        result = yield from self.rpc(ctx, "turn/start", {"threadId": self.thread,
                                                        "input": [{"type": "text", "text": text}]}, pending)
        turn = identifier(result["turn"]["id"])
        require(turn not in self.turn_ids and result["turn"]["status"] == "inProgress")
        self.turn_ids.add(turn)
        self.files = {}
        usage, interrupt_id = None, None

        def interrupt():
            nonlocal interrupt_id
            interrupt_id = self.request("turn/interrupt", dict(threadId=self.thread, turnId=turn))

        yield event("turn.started", turn_id=turn)
        for msg in chain(pending, self.receive(ctx, interrupt=interrupt)):
            if "method" not in msg:
                require(interrupt_id is not None and msg.get("id") == interrupt_id
                        and "result" in msg and "error" not in msg)
                interrupt_id = None
                continue
            method, p = string(msg["method"]), msg.get("params", {})
            require(isinstance(p, dict) and "result" not in msg and "error" not in msg)
            if method in SCOPED or method in ("turn/started", "turn/completed"):
                require(p.get("threadId") == self.thread)
                if method not in ("turn/started", "turn/completed"):
                    require(p.get("turnId") == turn)
            if "id" in msg:
                other = self.approval(ctx, msg["id"], method, p)
                if other:
                    yield other
            elif method == "turn/started":
                require(p["turn"]["id"] == turn)
            elif method == "turn/completed":
                data = p["turn"]
                require(data["id"] == turn and data["status"] in ("completed", "failed", "interrupted"))
                require(not data.get("error") or data["status"] == "failed")
                if usage:
                    yield event("usage", **usage)
                yield event("turn." + data["status"], turn_id=turn,
                            error="provider" if data["status"] == "failed" else None)
                return
            elif method == "error" and p.get("willRetry") is not True:
                yield event("turn.failed", turn_id=turn, error="provider")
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
                usage = counts(data["last"], TOKENS)
                yield event("context.usage", tokens=counts(data["total"], TOKENS).get("total_tokens"),
                            window=data.get("modelContextWindow"))
            elif method == "thread/compacted":
                yield event("context.usage", compacted=True)
            else:
                yield event("provider.other", method=method)
