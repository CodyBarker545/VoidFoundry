"""Replay Codex's experimental client tools with a disposable session."""
import pytest

from backend.app.adapters.codex import BOARD_NAMESPACE, DYNAMIC_CALL, CodexAdapter
from backend.app.adapters.wire import ProtocolError
from backend.tests.test_board_auto import post_turn, rig  # noqa: F401
from backend.tests.test_local import local_ctx

THREAD = "synthetic-thread"
TURN = "t1"
NOTE = {"title": "Probe", "text": "Synthetic note"}


def request(request_id=50, **overrides):
    params = dict(threadId=THREAD, turnId=TURN, namespace=BOARD_NAMESPACE,
                  tool="show_on_board", callId="c1", arguments=NOTE)
    return dict(id=request_id, method=DYNAMIC_CALL, params={**params, **overrides})


def completion(**overrides):
    item = dict(type="dynamicToolCall", id="c1", namespace=BOARD_NAMESPACE,
                tool="show_on_board", arguments=NOTE, success=True, status="completed")
    return dict(method="item/completed", params=dict(threadId=THREAD, turnId=TURN, item={**item, **overrides}))


def start(*, version="0.178.0", resume=False, local=True):
    worker, ctx = local_ctx(CodexAdapter, [], path="/work/fixture")
    worker.incoming[0]["result"]["userAgent"] = f"codex/{version}"
    worker.incoming[1]["result"]["thread"]["cliVersion"] = version if local else CodexAdapter.version
    if not local:
        ctx.local = False
        worker.incoming[1]["result"]["sandbox"].update(networkAccess=False, writableRoots=[])
    adapter = CodexAdapter(resume=THREAD if resume else None)
    events = list(adapter.start(ctx))
    return adapter, ctx, worker, events


def replay(frames, **kwargs):
    adapter, ctx, worker, _ = start(**kwargs)
    worker.incoming = worker.incoming[:2] + frames + [
        dict(method="turn/completed", params=dict(threadId=THREAD, turn=dict(id=TURN, status="completed", items=[])))]
    events = list(adapter.turn(ctx, "synthetic"))
    return worker, events


def posts(events):
    return [e.data for e in events if e.kind == "board.posted"]


def test_registration_is_own_namespace_with_only_two_board_tools():
    _, _, worker, _ = start()
    init = next(m for m in worker.sent if m.get("method") == "initialize")
    assert init["params"]["capabilities"] == {"experimentalApi": True}
    params = next(m for m in worker.sent if m.get("method") == "thread/start")["params"]
    [ns] = params["dynamicTools"]
    assert ns["type"] == "namespace" and ns["name"] == BOARD_NAMESPACE
    assert {t["name"] for t in ns["tools"]} == {"show_on_board", "show_comparison"}
    assert all(t["type"] == "function" for t in ns["tools"])
    assert params["config"] == {"web_search": "disabled"}


def test_unknown_cli_version_does_not_register_or_dispatch_tools():
    worker, events = replay([request(), completion()], version="0.130.0")
    params = next(m for m in worker.sent if m.get("method") == "thread/start")["params"]
    assert "dynamicTools" not in params
    assert worker.sent[-1]["result"]["success"] is False
    assert not posts(events)


def test_isolated_threads_do_not_register_or_dispatch_board_tools():
    worker, events = replay([request(), completion()], local=False)
    params = next(m for m in worker.sent if m.get("method") == "thread/start")["params"]
    assert "dynamicTools" not in params
    assert worker.sent[-1]["result"]["success"] is False
    assert not posts(events)


def test_note_posts_through_existing_board_pipeline(rig):
    worker, events = replay([request(), completion(), completion()])
    assert worker.sent[-1]["result"]["success"] is True
    assert posts(events) == [dict(tool="show_on_board", **NOTE)]
    sid = rig.session(rig.start)
    post_turn(rig, sid, 1, "post a note", {"other.txt": "x\n"}, posts(events))
    card = next(i for i in rig.board(sid)["items"] if i["title"] == NOTE["title"])
    assert card["origin"] == "agent" and card["source"]["turn"] == 1


def test_resume_restores_comparison_dispatch_without_resending_start_fields():
    args = dict(title="Pair", before="one.png", after="two.png")
    worker, events = replay([request(tool="show_comparison", arguments=args),
                             completion(tool="show_comparison", arguments=args)], resume=True)
    params = next(m for m in worker.sent if m.get("method") == "thread/resume")["params"]
    assert "dynamicTools" not in params
    assert worker.sent[-1]["result"]["success"] is True
    assert posts(events) == [dict(tool="show_comparison", before_from="now", **args)]


@pytest.mark.parametrize("bad", [
    dict(threadId="another"), dict(turnId="another"), dict(turnId=None), dict(namespace=None),
    dict(namespace="unknown"), dict(tool="shell"), dict(callId=""), dict(arguments={"title": "Bad", "path": "../x"}),
    dict(arguments={"title": "Secret", "text": "sk-" + "a1B2c3D4" * 5}),
])
def test_invalid_requests_are_refused_without_posting(bad):
    worker, events = replay([request(**bad), completion()])
    assert worker.sent[-1]["result"]["success"] is False
    assert not posts(events)


def test_failed_or_mismatched_completions_cannot_post():
    for failed in (completion(success=False), completion(status="failed"), completion(arguments={"title": "Changed"})):
        _, events = replay([request(), failed, completion()])
        assert not posts(events)
    _, events = replay([completion(), request(), completion()])
    assert not posts(events)


def test_repeated_call_id_cannot_post_a_second_card():
    worker, events = replay([request(), completion(), request(request_id=51), completion()])
    assert worker.sent[-1]["result"]["success"] is False
    assert len(posts(events)) == 1


def test_unbound_legacy_approval_is_refused():
    elicitation = dict(id=44, method="mcpServer/elicitation/request",
                       params=dict(threadId=THREAD, turnId=TURN, serverName=BOARD_NAMESPACE))
    worker, events = replay([elicitation])
    assert worker.sent[-1]["error"]["code"] == -32601
    assert not posts(events)


def test_request_before_active_turn_is_refused():
    adapter, ctx, worker, _ = start()
    worker.incoming.insert(0, request())
    events = list(adapter.turn(ctx, "synthetic"))
    assert next(m for m in worker.sent if m.get("id") == 50)["result"]["success"] is False
    assert not posts(events)


@pytest.mark.parametrize("prefix", ["key ", "x " * 96 + "key "])
def test_warning_is_screened_before_truncation(prefix):
    secret = "sk-" + "a1B2c3D4" * 5
    _, events = replay([dict(method="configWarning", params=dict(summary=prefix + secret))])
    assert not [e for e in events if e.kind == "session.warning"]


def test_multiple_mcp_startup_notices_do_not_block_the_turn():
    adapter, ctx, worker, _ = start()
    worker.incoming[0:0] = [dict(method="mcpServer/startupStatus/updated",
                                params=dict(name=BOARD_NAMESPACE, status="failed")) for _ in range(20)]
    events = list(adapter.turn(ctx, "synthetic"))
    assert events[-1].kind == "turn.completed"
    assert adapter.dynamic_board


def test_combined_image_input_is_checked_and_failed_turn_clears_attachments():
    adapter, ctx, _, _ = start()
    adapter.attach("image", "image/png", b"x" * (512 * 1024))
    adapter.validate_turn_input(ctx, "short")
    with pytest.raises(ProtocolError):
        adapter.validate_turn_input(ctx, '"' * 200_000)
    adapter.failed = True
    assert list(adapter.turn(ctx, "short"))[-1].kind == "turn.failed"
    assert adapter.images == []
