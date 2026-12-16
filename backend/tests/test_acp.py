"""ACP v1 fixture replay. The worker and process are in-memory doubles."""
import base64
import time
from types import SimpleNamespace

import pytest

from backend.app.adapters.acp import AcpAdapter
from backend.app.adapters.base import SessionContext
from backend.app.adapters.wire import ProtocolError
from backend.app.worker import MAX_LINE, WorkspaceRef
from backend.tests.test_adapters import SID, Replay, events


class AcpReplay(Replay):
    def __init__(self):
        super().__init__(SimpleNamespace(name="acp", version="1"))  # Fixture directory uses protocol version.
        self.versions["acp"] = "1.0"


def setup(**options):
    worker, decisions = AcpReplay(), []

    def decide(kind, details):
        decisions.append((kind, details))
        return "allow" if kind == "file_change" and details["paths"] == ["src/test.py"] else "deny"

    adapter = AcpAdapter(argv=("acp", "--stdio"), version="1.0", mode_ids={
        "plan": "plan", "ask": "review", "auto": "auto",
    }, **options)
    ref = WorkspaceRef(project_id=SID, session_id=SID, user="vf_aaaaaaaaaaaa",
                       path="/work/fixture", base_revision="a" * 40)
    ctx = SessionContext(worker, ref, "ask", time.monotonic() + 60, decide, mode_ceiling="ask")
    return adapter, ctx, worker, decisions


def reply(frame_id, **data):
    return {"jsonrpc": "2.0", "id": frame_id, "result": data}


def update(kind, **data):
    return {"jsonrpc": "2.0", "method": "session/update", "params": {
        "sessionId": "fixture-session", "update": {"sessionUpdate": kind, **data},
    }}


def test_turn_and_approval_round_trip():
    adapter, ctx, worker, decisions = setup()
    result = events(adapter, ctx)
    assert worker.argv == ["acp", "--stdio"]
    assert [e.kind for e in result] == [
        "session.started", "session.cli", "turn.started", "reasoning.delta", "message.delta", "plan.updated",
        "tool.started", "file.changed", "tool.completed", "tool.started", "tool.output", "tool.completed",
        "message.delta", "context.usage", "provider.other", "usage", "message.completed", "turn.completed",
    ]
    by_kind = {e.kind: e.data for e in result}
    assert by_kind["message.completed"]["text"] == "I updated the fixture."
    assert by_kind["file.changed"]["path"] == "src/test.py"
    assert "-old\n+new" in by_kind["file.changed"]["diff"]
    assert by_kind["context.usage"] == {"tokens": 36, "window": 100}
    assert by_kind["usage"] == {"input_tokens": 8, "output_tokens": 5}
    assert decisions == [("file_change", {"call_id": "edit-1", "paths": ["src/test.py"]}),
                         ("command", {"call_id": "command-1", "command": "pytest", "push": False})]
    assert [m.get("method") for m in worker.sent[:3]] == ["initialize", "session/new", "session/prompt"]
    assert all(m["jsonrpc"] == "2.0" for m in worker.sent)
    assert worker.sent[-2:] == [reply("edit-request", outcome={"outcome": "selected", "optionId": "allow"}),
                                reply(17, outcome={"outcome": "selected", "optionId": "deny"})]
    assert "SYNTHETIC PRIVATE PAYLOAD" not in str(result)
    assert "fixture-private-update" not in str(result)
    adapter.close(ctx)
    assert worker.killed


def test_load_replays_history_and_accepts_multiple_turns():
    adapter, ctx, worker, _ = setup(resume="fixture-session")
    del worker.incoming[1]["result"]["sessionId"]  # ACP load responses need no session ID.
    worker.incoming.insert(1, update("agent_message_chunk", content={"type": "text", "text": "Old turn"}))
    result = events(adapter, ctx)
    assert result[0].kind == "session.resumed"
    assert "Old turn" not in str(result)
    assert worker.sent[1]["method"] == "session/load"
    assert worker.sent[1]["params"]["sessionId"] == "fixture-session"
    worker.incoming.append(reply(4, stopReason="end_turn"))
    repeat = list(adapter.turn(ctx, "again"))
    assert [e.kind for e in repeat] == ["turn.started", "turn.completed"]


def test_resume_prefers_no_history_replay_when_advertised():
    adapter, ctx, worker, _ = setup(resume="fixture-session")
    caps = worker.incoming[0]["result"]["agentCapabilities"]
    caps["sessionCapabilities"] = {"resume": {}}
    del worker.incoming[1]["result"]["sessionId"]
    assert list(adapter.start(ctx))[0].kind == "session.resumed"
    assert worker.sent[1]["method"] == "session/resume"
    assert worker.sent[1]["params"]["sessionId"] == "fixture-session"


def test_image_prompt_is_sent_once_without_logging_bytes():
    adapter, ctx, worker, _ = setup()
    list(adapter.start(ctx))
    # Synthetic 1x1 PNG.
    data = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jP1sAAAAASUVORK5CYII="
    adapter.attach("fixture-image", "image/png", base64.b64decode(data))
    result = list(adapter.turn(ctx, "Describe this image"))
    assert result[0].kind == "attachment.added" and set(result[0].data) == {"attachment_id", "media_type", "sha256"}
    assert worker.sent[2]["params"]["prompt"] == [
        {"type": "text", "text": "Describe this image"}, {"type": "image", "mimeType": "image/png", "data": data},
    ]
    assert data not in str(result)
    worker.incoming.append(reply(4, stopReason="end_turn"))
    list(adapter.turn(ctx, "again"))
    assert worker.sent[-1]["params"]["prompt"] == [{"type": "text", "text": "again"}]


def test_image_requires_agent_capability():
    adapter, ctx, worker, _ = setup()
    worker.incoming[0]["result"]["agentCapabilities"]["promptCapabilities"]["image"] = False
    list(adapter.start(ctx))
    with pytest.raises(ProtocolError):
        adapter.attach("fixture-image", "image/png", b"fixture")
    assert [msg["method"] for msg in worker.sent] == ["initialize", "session/new"]


def test_interrupt_mid_turn_cancels_permission_and_kills_process():
    adapter, ctx, worker, _ = setup()
    list(adapter.start(ctx))
    prompt = adapter.turn(ctx, "synthetic")
    assert next(prompt).kind == "turn.started"
    assert next(prompt).kind == "reasoning.delta"
    pending = next(msg for msg in worker.incoming if msg.get("method") == "session/request_permission")
    worker.incoming[:] = [pending, reply(3, stopReason="cancelled")]
    ctx.cancel.set()
    assert [e.kind for e in prompt] == ["turn.interrupted"]
    assert worker.sent[-2] == {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "fixture-session"}}
    assert worker.sent[-1] == reply("edit-request", outcome={"outcome": "cancelled"})
    assert worker.killed


@pytest.mark.parametrize("line", ['{"jsonrpc":', "x" * (MAX_LINE + 1), '{"id":1,"id":2}'],
                         ids=["malformed", "oversized", "duplicate"])
def test_invalid_line_fails_closed(line):
    adapter, ctx, worker, decisions = setup()
    worker.incoming.insert(2, line)
    assert events(adapter, ctx)[-1].kind == "turn.failed"
    assert worker.killed and not decisions


@pytest.mark.parametrize("fault", ["missing", "wrong_id", "nonzero_exit", "late_completion"])
def test_terminal_is_required_and_correlated(fault):
    adapter, ctx, worker, _ = setup()
    list(adapter.start(ctx))
    terminal = worker.incoming[-1]
    prompt = adapter.turn(ctx, "synthetic")
    assert next(prompt).kind == "turn.started"
    if fault == "missing":
        worker.incoming.pop()
    elif fault == "wrong_id":
        terminal["id"] = 4
    elif fault == "nonzero_exit":
        worker.exit = 9
    else:
        ctx.cancel.set()
        worker.incoming[:] = [terminal]
    result = list(prompt)
    assert result[-1].kind == "turn.failed" and worker.killed
    assert not any(ev.kind == "turn.completed" for ev in result)


def test_unknown_requests_never_reach_approver_or_log_payload():
    adapter, ctx, worker, decisions = setup()
    worker.incoming.insert(-1, {"jsonrpc": "2.0", "id": 18, "method": "fixture-private-method",
                                "params": {"private": "SYNTHETIC PRIVATE PAYLOAD"}})
    result = events(adapter, ctx)
    assert worker.sent[-1]["error"]["code"] == -32601
    assert len(decisions) == 2 and result[-1].kind == "turn.completed"
    assert any(e.kind == "provider.other" and e.data.get("denied") for e in result)
    assert "fixture-private-method" not in str(result) and "SYNTHETIC PRIVATE PAYLOAD" not in str(result)


@pytest.mark.parametrize("fault", ["push", "outside", "input_path", "always_only", "plan"])
def test_platform_denies_even_when_approver_allows(fault):
    adapter, ctx, worker, _ = setup()
    approvals = []

    def allow(kind, details):
        approvals.append((kind, details))
        return "allow"

    ctx.decide = allow
    if fault == "push":
        command = worker.incoming[9]["params"]["update"]["rawInput"]
        command["command"] = "git -C . push origin fixture"
    elif fault == "outside":
        worker.incoming[5]["params"]["update"]["locations"][0]["path"] = "/work/other/test.py"
    elif fault == "input_path":
        worker.incoming[6]["params"]["toolCall"]["rawInput"] = {"file_path": "../other/test.py"}
    elif fault == "always_only":
        worker.incoming[6]["params"]["options"] = worker.incoming[6]["params"]["options"][:1]
    else:
        ctx.mode = "plan"
        worker.incoming[1]["result"]["modes"]["currentModeId"] = "plan"
    assert events(adapter, ctx)[-1].kind == "turn.completed"
    assert len(approvals) == 2
    edit, command = worker.sent[-2:]
    deny = {"outcome": "selected", "optionId": "deny"}
    if fault == "push":
        assert approvals[1][1]["push"] and command == reply(17, outcome=deny)
    elif fault == "always_only":
        assert edit["error"]["code"] == -32000
    else:
        assert edit == reply("edit-request", outcome=deny)


@pytest.mark.parametrize("fault", ["duplicate", "foreign_session"])
def test_mismatched_permission_does_not_reach_approver(fault):
    adapter, ctx, worker, decisions = setup()
    request = worker.incoming[6]
    if fault == "duplicate":
        worker.incoming.insert(7, request)
    else:
        request["params"]["sessionId"] = "unrelated"
    assert events(adapter, ctx)[-1].kind == "turn.failed"
    assert len(decisions) == (1 if fault == "duplicate" else 0) and worker.killed


@pytest.mark.parametrize("fault", ["above_ceiling", "unknown_current", "unverified_version", "wrong_version", "full"])
def test_start_fails_closed(fault):
    adapter, ctx, worker, _ = setup()
    if fault == "above_ceiling":
        ctx.mode = "auto"
    elif fault == "full":
        ctx.mode = "full"
        ctx.local = True
        worker.local = True
    elif fault == "unknown_current":
        worker.incoming[1]["result"]["modes"]["currentModeId"] = "unrestricted"
    elif fault == "wrong_version":
        worker.incoming[0]["result"]["protocolVersion"] = 2
    else:
        worker.incoming[0]["result"]["agentInfo"]["version"] = "2.0"
    with pytest.raises(ProtocolError):
        list(adapter.start(ctx))
    assert not worker.argv or worker.killed
    assert not any(msg.get("method") == "session/prompt" for msg in worker.sent)


def test_config_mode_is_selected_and_unsolicited_escalation_fails_closed():
    adapter, ctx, worker, decisions = setup()
    ctx.mode = "plan"
    config = {"id": "permissions", "category": "mode", "type": "select", "currentValue": "review",
              "options": [{"value": "review"}, {"value": "plan"}, {"value": "unrestricted"}]}
    worker.incoming[1]["result"]["configOptions"] = [config]
    worker.incoming[2:2] = [reply(3, configOptions=[config | {"currentValue": "plan"}]),
                            update("config_option_update", configOptions=[config | {"currentValue": "unrestricted"}])]
    assert events(adapter, ctx)[-1].kind == "turn.failed"
    assert worker.sent[2]["method"] == "session/set_config_option"
    assert worker.sent[2]["params"]["value"] == "plan"
    assert worker.killed and not decisions
