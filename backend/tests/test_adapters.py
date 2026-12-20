"""Pure protocol replay. No CLI, credential store, network or model."""
import io
import json
import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest

from backend.app.adapters.base import SessionContext
from backend.app.adapters.claude import ClaudeAdapter
from backend.app.adapters.codex import CodexAdapter
from backend.app.adapters.wire import ProtocolError
from backend.app.events import Kind
from backend.app.sessions import SessionError
from backend.app.worker import _WslProcess, WorkerStatus, WorkerUnavailable, WorkspaceRef, MAX_LINE
from backend.tests.test_runtime import approvals, kinds, rt

FIXTURES = Path(__file__).parent / "fixtures"
SID = "00000000-0000-4000-8000-000000000001"
BOTH = [CodexAdapter, ClaudeAdapter]


def frames(cls):
    path = FIXTURES / f"{cls.name}-{cls.version}" / "session.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


class Replay:
    def __init__(self, cls):
        self.incoming = frames(cls)
        self.sent = []
        self.argv = None
        self.killed = False
        self.exit = None
        self.checks = dict(native_sandbox=True, platform_settings=True, escape_tests=True)
        self.versions = {cls.name: cls.version}
        self.proxy = True

    def status(self):
        return WorkerStatus(installed=True, ready=True, proxy=self.proxy, versions=self.versions, checks=self.checks)

    def spawn(self, ref, argv):
        assert self.argv is None and argv[0] in self.versions
        self.argv = argv
        return self

    def send(self, line):
        self.sent.append(json.loads(line))

    def lines(self, cancel, deadline):
        while self.incoming:
            if cancel.is_set():
                raise InterruptedError
            data = self.incoming.pop(0)
            yield data if isinstance(data, str) else json.dumps(data)

    def poll(self):
        return self.exit

    def finish(self):
        return self.exit or 0

    def kill(self):
        self.killed = True


def setup(cls, **options):
    worker, decisions = Replay(cls), []

    def decide(kind, details):
        decisions.append((kind, details))
        return "allow" if details.get("paths") == ["src/test.py"] else "deny"

    ref = WorkspaceRef(project_id=SID, session_id=SID, user="vf_aaaaaaaaaaaa",
                       path="/work/fixture", base_revision="a"*40)
    ctx = SessionContext(worker, ref, "ask", time.monotonic()+60, decide,
                         mode_ceiling="ask", allowed_models=("fixture",))
    return cls(**options), ctx, worker, decisions


def events(adapter, ctx):
    return list(adapter.start(ctx)) + list(adapter.turn(ctx, "synthetic"))


@pytest.mark.parametrize("cls", BOTH)
def test_all_protocol_events_and_round_trip(cls):
    adapter, ctx, worker, decisions = setup(cls)
    result = events(adapter, ctx)
    assert result[0].kind == "session.started" and result[-1].kind == "turn.completed"
    platform = {"approval.requested", "approval.resolved", "session.ended", "checkpoint.created", "message.sent",
                "turn.checkpoint", "workspace.rewound", "attachment.uploaded", "settings.changed"}
    separate = {"session.resumed", "turn.failed", "turn.interrupted", "provider.other", "attachment.added",
                "session.warning", "session.cli", "board.posted"}  # local mode only (test_local.py, test_board_mcp.py)
    assert set(get_args(Kind)) - platform - separate <= {e.kind for e in result}
    assert [d[0] for d in decisions] == ["command", "file_change"]
    assert decisions[1][1]["paths"] == ["src/test.py"]
    assert next(e for e in result if e.kind == "usage").data["input_tokens"] == 8
    assert next(e for e in result if e.kind == "file.changed").data["path"] == "src/test.py"
    if cls is CodexAdapter:
        assert worker.argv[:4] == ["codex", "app-server", "--listen", "stdio://"]
        assert [m["method"] for m in worker.sent[:4]] == ["initialize", "initialized", "thread/start", "turn/start"]
        assert worker.sent[2]["params"]["approvalPolicy"] == "untrusted"
        assert worker.sent[-2:] == [{"id": 43, "result": {"decision": "decline"}},
                                    {"id": 44, "result": {"decision": "accept"}}]
    else:
        assert worker.argv[:2] == ["claude", "-p"]
        settings = json.loads(worker.argv[worker.argv.index("--settings")+1])
        assert settings["sandbox"]["failIfUnavailable"] and not settings["sandbox"]["allowUnsandboxedCommands"]
        deny, allow = [m["response"] for m in worker.sent[-2:]]
        assert deny["request_id"] == "req-cmd" and deny["response"]["behavior"] == "deny"
        assert allow["request_id"] == "req-file" and allow["response"]["behavior"] == "allow"
        assert set(allow["response"]) == {"behavior", "updatedInput"}
    adapter.close(ctx)
    assert worker.killed


def test_bundled_codex_contract():
    """Verify method names and required fields using the generated pinned schema."""
    defs = json.loads((FIXTURES / "codex-0.130.0/codex_app_server_protocol.schemas.json")
                      .read_text(encoding="utf8"))["definitions"]

    def validate(name, data):
        if name.startswith("v2/"):
            schema = defs["v2"][name[3:]]
        else:
            schema = defs[name]
        assert set(schema.get("required", [])) <= data.keys()
        assert data.keys() <= schema["properties"].keys()

    adapter, ctx, worker, _ = setup(CodexAdapter)
    events(adapter, ctx)
    for messages, inbound in ((frames(CodexAdapter), True), (worker.sent, False)):
        for msg in messages:
            if "method" in msg:
                envelope = ("Server" if inbound else "Client") + ("Request" if "id" in msg else "Notification")
                variant = next(i for i in defs[envelope]["oneOf"]
                               if msg["method"] in i["properties"]["method"]["enum"])
                assert set(variant["required"]) <= msg.keys()
                if "params" in msg:
                    name = variant["properties"]["params"]["$ref"].split("definitions/")[1]
                    validate(name, msg["params"])
            else:
                name = {1:"InitializeResponse", 2:"v2/ThreadStartResponse", 3:"v2/TurnStartResponse",
                        43:"CommandExecutionRequestApprovalResponse", 44:"FileChangeRequestApprovalResponse"}[msg["id"]]
                validate(name, msg["result"])


@pytest.mark.parametrize("cls", BOTH)
@pytest.mark.parametrize("fault", ["invalid", "truncated", "missing", "exit", "duplicate", "bad_shape", "wrong_id"])
def test_stream_fails_closed(cls, fault):
    adapter, ctx, worker, _ = setup(cls)
    end = worker.incoming.pop()
    if fault == "exit":
        worker.exit = 9
        worker.incoming.append(end)
    elif fault == "wrong_id":
        if cls is CodexAdapter:
            end["params"]["turn"]["id"] = "unrelated"
        else:
            end["session_id"] = "unrelated"
        worker.incoming.append(end)
    elif fault != "missing":
        worker.incoming.extend([{"invalid":"!", "truncated":'{"type":', "duplicate":'{"id":1,"id":2}',
                                 "bad_shape":[]}[fault], end])
    result = events(adapter, ctx)
    assert result[-1].kind == "turn.failed" and worker.killed
    assert not any(e.kind == "turn.completed" for e in result)


@pytest.mark.parametrize("cls", BOTH)
def test_unknown_notifications_and_requests_are_inert(cls):
    adapter, ctx, worker, decisions = setup(cls)
    for request in (False, True):
        if cls is CodexAdapter:
            data = dict(method="item/future", params={"private":"do not store"})
            if request:
                data["id"] = 333
        else:
            data = (dict(type="control_request", request_id="future", request={"subtype":"future"})
                    if request else dict(type="future", private="do not store"))
        worker.incoming.insert(-1, data)
    result = events(adapter, ctx)
    assert result[-1].kind == "turn.completed" and len(decisions) == 2
    assert any(e.kind == "provider.other" and e.data.get("denied") for e in result)
    assert "do not store" not in str(result)
    assert "error" in str(worker.sent[-1])


@pytest.mark.parametrize("cls", BOTH)
def test_interrupt(cls):
    adapter, ctx, worker, _ = setup(cls)
    list(adapter.start(ctx))
    stream = adapter.turn(ctx, "synthetic")
    assert next(stream).kind == "turn.started"
    ctx.cancel.set()
    end = worker.incoming[-1]
    if cls is CodexAdapter:
        end["params"]["turn"]["status"] = "interrupted"
        worker.incoming[:] = [{"id":4, "result":{}}, end]
    else:
        worker.incoming[:] = [ack(2), end]
    assert list(stream)[-1].kind == "turn.interrupted"
    if cls is CodexAdapter:
        assert worker.sent[-1]["method"] == "turn/interrupt"
    else:
        assert worker.sent[-1]["request"] == {"subtype":"interrupt"}
    adapter.close(ctx)


@pytest.mark.parametrize("cls", BOTH)
@pytest.mark.parametrize("missing", ["native_sandbox", "platform_settings", "escape_tests", "proxy", "version"])
def test_launch_evidence_required(cls, missing):
    adapter, ctx, worker, _ = setup(cls)
    if missing == "proxy":
        worker.proxy = False
    elif missing == "version":
        worker.versions[cls.name] = "unverified"
    else:
        worker.checks[missing] = False
    with pytest.raises(WorkerUnavailable):
        list(adapter.start(ctx))
    assert not worker.argv


@pytest.mark.parametrize("cls", BOTH)
def test_resume_and_multiple_turns(cls):
    adapter, ctx, worker, _ = setup(cls, resume="synthetic-thread" if cls is CodexAdapter else SID)
    first = events(adapter, ctx)
    assert first[0].kind == "session.resumed"
    repeat = frames(cls)
    if cls is CodexAdapter:
        repeat[2]["id"] = 4
        repeat[2]["result"]["turn"]["id"] = repeat[-1]["params"]["turn"]["id"] = "second"
        worker.incoming.extend([repeat[2], repeat[-1]])
    else:
        worker.incoming.append(repeat[-1])
    assert list(adapter.turn(ctx, "again"))[-1].kind == "turn.completed"


def ack(n, **response):
    return dict(type="control_response", response=dict(subtype="success", request_id=f"vf-{n}", response=response))


def test_claude_mode_model_and_prevalidated_image():
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    list(adapter.start(ctx))
    with pytest.raises(ProtocolError):
        adapter.set_mode(ctx, "auto")
    with pytest.raises(ProtocolError):
        adapter.set_model(ctx, "outside")
    worker.incoming[:0] = [ack(2, mode="plan"), ack(3)]
    worker.incoming[2]["permissionMode"] = "plan"
    adapter.set_mode(ctx, "plan")
    adapter.set_model(ctx, "fixture")
    adapter.attach("example", "image/png", b"synthetic")
    result = list(adapter.turn(ctx, "Describe"))
    assert [m["request"]["subtype"] for m in worker.sent[:3]] == ["initialize", "set_permission_mode", "set_model"]
    assert result[0].kind == "attachment.added" and "synthetic" not in str(result[0])
    assert worker.sent[3]["message"]["content"][1]["source"]["media_type"] == "image/png"
    assert all(m["response"]["response"]["behavior"] == "deny" for m in worker.sent[-2:])
    assert adapter.images == []  # consumed by the turn
    # Images attached for a turn that never completes (the turn is closed early) do not ride to the next.
    adapter.attach("late", "image/png", b"synthetic")
    turn = adapter.exchange(ctx, "Stop")
    next(turn)
    turn.close()
    assert adapter.images == []
    adapter.attach("later", "image/png", b"synthetic")
    adapter.clear_images()
    assert adapter.images == []


@pytest.mark.parametrize("fault", ["root", "missing", "move", "escape"])
def test_codex_uncovered_file_request(fault):
    adapter, ctx, worker, _ = setup(CodexAdapter)
    for msg in worker.incoming:
        if msg.get("method") == "item/fileChange/requestApproval":
            if fault == "root":
                msg["params"]["grantRoot"] = "/work"
            if fault == "missing":
                msg["params"]["itemId"] = "other"
        if fault == "move" and msg.get("method") == "item/fileChange/patchUpdated":
            msg["params"]["changes"][0]["kind"] = dict(type="update", move_path="/work/fixture/AGENTS.md")
        if fault == "escape" and msg.get("method") == "item/fileChange/patchUpdated":
            msg["params"]["changes"][0]["path"] = "../src/test.py"
    events(adapter, ctx)
    assert worker.sent[-1]["result"]["decision"] == "decline"


def test_codex_early_notifications_are_replayed_after_turn_binding():
    adapter, ctx, worker, _ = setup(CodexAdapter)
    worker.incoming.insert(4, worker.incoming.pop(2))
    result = events(adapter, ctx)
    assert [ev.kind for ev in result[:3]] == ["session.started", "turn.started", "message.delta"]


@pytest.mark.parametrize("cls", BOTH)
def test_invalid_startup_never_sends_prompt(cls):
    adapter, ctx, worker, _ = setup(cls)
    if cls is CodexAdapter:
        worker.incoming[1]["result"]["sandbox"]["networkAccess"] = True
    else:
        worker.incoming[0]["response"]["request_id"] = "wrong"
    with pytest.raises(ProtocolError):
        list(adapter.start(ctx))
    assert worker.killed


@pytest.mark.parametrize("cls", BOTH)
def test_late_bad_exit_rejects_close(cls):
    adapter, ctx, worker, _ = setup(cls)
    events(adapter, ctx)
    worker.exit = 9
    with pytest.raises(ProtocolError):
        adapter.close(ctx)
    assert worker.killed


@pytest.mark.parametrize("cls", BOTH)
def test_duplicate_permission_request_fails_closed(cls):
    adapter, ctx, worker, decisions = setup(cls)
    request = next(msg for msg in worker.incoming if msg.get("type") == "control_request"
                   or msg.get("method") == "item/commandExecution/requestApproval")
    worker.incoming.insert(worker.incoming.index(request)+1, request)
    assert events(adapter, ctx)[-1].kind == "turn.failed"
    assert worker.killed and len(decisions) == 1


@pytest.mark.parametrize("cls", BOTH)
@pytest.mark.parametrize("late_exit", [False, True])
def test_replay_through_contract_and_exit_gate(rt, cls, late_exit, monkeypatch):
    replay = Replay(cls)

    def spawn(ref, argv):
        fixture = json.dumps(replay.incoming).replace(SID, ref.session_id).replace("/work/fixture", ref.path)
        replay.incoming = json.loads(fixture)
        return replay.spawn(ref, argv)

    class FixtureAdapter(cls):
        real = False  # In-memory replay only, registered under the synthetic mock provider.

    monkeypatch.setattr(rt.worker, "status", replay.status)
    monkeypatch.setattr(rt.worker, "spawn", spawn)
    manager = rt.manager(adapters={"mock": FixtureAdapter})
    spec = rt.make()
    sid = manager.start(spec=spec, project_id=rt.pid, provider="mock", mode="ask",
                        driver="task", contract=rt.contract(spec))
    assert manager.send(sid, "fixture") == "completed"
    assert approvals(rt.engine, sid) == [("command", "deny", "task-contract"),
                                         ("file_change", "allow", "task-contract")]
    if late_exit:
        replay.exit = 9
        with pytest.raises(SessionError, match="adapter"):
            manager.end(sid, "propose")
        assert "checkpoint.created" not in kinds(rt.engine, sid)
        assert manager.row(sid).state == "failed"
    else:
        # A provider's file.changed event alone cannot create a patch.
        assert manager.end(sid, "propose")["manifest"]["files"] == []
        assert kinds(rt.engine, sid)[-2:] == ["checkpoint.created", "session.ended"]
    assert not rt.worker.workspaces(rt.pid) and replay.killed


@pytest.mark.parametrize("data", [b'{"complete":true}', b'"\xff"\n', b"x"*(MAX_LINE+1)], ids=["no_lf","invalid_utf8","oversize"])
def test_worker_rejects_invalid_physical_frames(data):
    proc = object.__new__(_WslProcess)
    proc.proc = SimpleNamespace(stdout=io.BytesIO(data))
    proc.queue, proc.stopped = queue.Queue(), threading.Event()
    proc._read()
    with pytest.raises(ValueError):
        list(proc.lines(threading.Event(), time.monotonic()+1))


def stream(delta):
    return dict(type="stream_event", session_id=SID, event=dict(type="content_block_delta", index=0, delta=delta))


def test_claude_empty_stream_chunks_are_skipped_not_fatal():
    """Real run 2026-12-16: Claude sends empty thinking deltas when reasoning is redacted or
    summarized; one used to fail the whole turn as `protocol`."""
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    for delta in (dict(type="thinking_delta", thinking=""), dict(type="text_delta", text=""),
                  dict(type="signature_delta", signature="sig")):
        worker.incoming.insert(-1, stream(delta))
    result = events(adapter, ctx)
    assert result[-1].kind == "turn.completed"
    assert not any(e.kind in ("message.delta", "reasoning.delta") and not e.data.get("text") for e in result)


@pytest.mark.parametrize("delta", [dict(type="thinking_delta", thinking=None), dict(type="text_delta", text=7)])
def test_claude_non_string_chunks_still_fail_closed_with_a_diagnosis(delta):
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    worker.incoming.insert(-1, stream({**delta}))
    result = events(adapter, ctx)
    failed = result[-1]
    assert failed.kind == "turn.failed" and failed.data["error"] == "protocol" and worker.killed
    assert failed.data["where"].startswith("wire.py:") or failed.data["where"].startswith("claude.py:")
    assert failed.data["message"] == f"stream_event:content_block_delta:{delta['type']}"
    assert set(failed.data) == {"turn_id", "error", "exception", "where", "message"} - {"turn_id"} | (
        {"turn_id"} if "turn_id" in failed.data else set())


def test_failure_diagnosis_never_records_content():
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    worker.incoming.insert(-1, '{"type":"secret sk-ant-api03-AAAAAAAAAAAAAAAAAAAAAAAA", "x":1}x')
    result = events(adapter, ctx)
    assert result[-1].kind == "turn.failed" and "sk-ant" not in str(result[-1].data)


@pytest.mark.parametrize("cls", BOTH)
def test_effort_reaches_the_cli(cls):
    adapter, ctx, worker, _ = setup(cls)
    ctx.effort = "high"
    assert events(adapter, ctx)[-1].kind == "turn.completed"
    if cls is ClaudeAdapter:
        assert worker.argv[worker.argv.index("--effort") + 1] == "high"
    else:
        turn = next(m for m in worker.sent if m.get("method") == "turn/start")
        assert turn["params"]["effort"] == "high"
    adapter, ctx, worker, _ = setup(cls)
    events(adapter, ctx)
    assert "--effort" not in worker.argv and all("effort" not in m.get("params", {}) for m in worker.sent)


# ---- T-BE-37: Bash permission requests that carry blocked_path, and unsupported tools

def ask(tool, data, answer="allow", root=None, **extra):
    adapter, ctx, _, _ = setup(ClaudeAdapter)
    if root:  # local mode on Windows: a drive-letter workspace
        ctx.local, ctx.ref = True, SimpleNamespace(path=root)
    seen, sent = [], []
    ctx.decide = lambda kind, details: seen.append((kind, details)) or answer
    adapter.write = sent.append
    msg = dict(request_id="r1", request=dict(subtype="can_use_tool", tool_name=tool, input=data,
                                             tool_use_id="toolu_1", **extra))
    adapter.permission(ctx, msg)
    return seen[0], sent[0]["response"]["response"]


HEREDOC = "cat > Docs/FrogAssets.md <<'EOF'\n# Frog Assets\n\nsynthetic body\nEOF"


def test_heredoc_bash_with_blocked_path_is_a_command_and_allow_works():
    (kind, details), result = ask("Bash", {"command": HEREDOC}, blocked_path="/work/fixture/Docs/FrogAssets.md")
    assert kind == "command" and details["command"] == HEREDOC
    assert result == dict(behavior="allow", updatedInput={"command": HEREDOC})
    (_, details), result = ask("Bash", {"command": HEREDOC}, answer="deny", blocked_path="/x")
    assert result["behavior"] == "deny"


def test_push_is_still_refused_with_blocked_path():
    (kind, details), result = ask("Bash", {"command": "git push origin main"}, blocked_path="/x")
    assert kind == "command" and details["push"] is True and result["behavior"] == "deny"


def test_over_limit_command_is_refused_with_a_reason():
    (kind, details), result = ask("Bash", {"command": "echo " + "x" * 4000}, blocked_path="/x")
    assert kind == "command" and details["command"] == "[unavailable]"
    assert details["reason"] == "command too long to review"
    assert result["behavior"] == "deny" and "too long to review" in result["message"]
    (_, details), result = ask("Bash", {"command": "ls", "dangerouslyDisableSandbox": True})
    assert result["behavior"] == "deny" and "sandbox bypass" in result["message"]


def test_unknown_tool_denial_names_the_tool(caplog):
    with caplog.at_level("WARNING"):
        (kind, details), result = ask("SomethingNew", {"secret": "do-not-log"})
    assert kind == "other" and details["tool"] == "SomethingNew"
    assert result["behavior"] == "deny" and "SomethingNew is not supported for approval" in result["message"]
    assert "SomethingNew" in caplog.text and "do-not-log" not in caplog.text


@pytest.mark.parametrize("root,path", [
    (None, "/work/fixture/Docs/x.md"),
    (None, "Docs/x.md"),
    ("D:\\Work\\WT", "D:\\Work\\WT\\Docs\\x.md"),
    ("D:\\Work\\WT", "d:/work/wt/Docs/x.md"),
    ("D:\\Work\\WT", "Docs\\x.md"),
])
def test_blocked_path_inside_the_workspace_is_allowed_and_shown(root, path):
    (kind, details), result = ask("Bash", {"command": HEREDOC}, root=root, blocked_path=path)
    assert kind == "command" and details["paths"] == ["Docs/x.md"]
    assert result["behavior"] == "allow"


@pytest.mark.parametrize("path", ["../x", "Docs/../../x", "/elsewhere/x.md", "E:\\Other\\x",
                                  "D:/SoftwareEng/Game/x.gd", "D:\\Work\\WT2\\x"])
def test_blocked_path_outside_the_workspace_is_denied_even_after_allow(path):
    (kind, details), result = ask("Bash", {"command": HEREDOC}, root="D:\\Work\\WT", blocked_path=path)
    assert kind == "command" and details["reason"].startswith("path outside the session workspace")
    assert len(details["reason"]) <= 240 and "paths" not in details
    assert result == dict(behavior="deny", message="Denied: path outside the session workspace")


def test_push_with_an_in_workspace_blocked_path_is_still_refused():
    (kind, details), result = ask("Bash", {"command": "git push"}, blocked_path="Docs/x.md")
    assert details["push"] is True and result["behavior"] == "deny"


@pytest.mark.parametrize("path", [".git/hooks/x", "AGENTS.md", ".claude/settings.json", ".env", "tools/run.ps1"])
def test_protected_blocked_path_is_denied_even_after_allow(path):
    (kind, details), result = ask("Bash", {"command": HEREDOC}, blocked_path=path)
    assert details["reason"].startswith("protected path") and "paths" not in details
    assert result == dict(behavior="deny", message="Denied: protected path")


def test_secret_in_blocked_path_is_withheld():
    secret = "Docs/sk-" + "a1B2c3D4" * 5 + ".md"
    (kind, details), result = ask("Bash", {"command": HEREDOC}, blocked_path=secret)
    assert result["behavior"] == "deny" and "sk-" not in json.dumps(details)
    assert details.get("reason", "path withheld (looks like a secret)") == "path withheld (looks like a secret)"


@pytest.mark.parametrize("path", ["//srv/share/x", "\\\\?\\D:\\x", "Docs/x\x00.md", 42, ["Docs/x.md"], ""])
def test_odd_blocked_paths_are_denied(path):
    (kind, details), result = ask("Bash", {"command": HEREDOC}, root="D:\\Work\\WT", blocked_path=path)
    assert result["behavior"] == "deny" and "paths" not in details


def test_tool_name_in_details_is_capped():
    (kind, details), _ = ask("T" * 300, {})
    assert kind == "other" and len(details["tool"]) == 80
