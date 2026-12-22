"""Replay Codex's experimental client tools with a disposable session."""
import os
if os.name == "nt":
    import _winapi

import pytest

from backend.app.adapters import codex
from backend.app.adapters.codex import BOARD_NAMESPACE, DYNAMIC_CALL, CodexAdapter, holds_secret, inside
from backend.app.adapters.wire import ProtocolError
from backend.app.sessions import _grant_keys, _granted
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


def command_approval(method="item/commandExecution/requestApproval", **extra):
    params = dict(threadId=THREAD, turnId=TURN, itemId="i1", command="ls", **extra)
    return dict(id=60, method=method, params=params)


def answered(worker, request_id):
    return next(m["result"] for m in worker.sent if m.get("id") == request_id and "result" in m)


def approve(frame, *, root=None, local=True, ref_path=None, before_turn=None):
    """Run one approval request in a turn whose operator would allow anything."""
    adapter, ctx, worker, _ = start(local=local)
    if path := (str(root) if root else ref_path):  # the handshake fixture stays; only the folder judged changes
        ctx.ref = ctx.ref.model_copy(update={"path": path})
    asked = []
    ctx.decide = lambda kind, details: asked.append((kind, details)) or "allow"
    worker.incoming = worker.incoming[:2] + [frame, dict(method="turn/completed", params=dict(
        threadId=THREAD, turn=dict(id=TURN, status="completed", items=[])))]
    if before_turn:
        before_turn()
    events = list(adapter.turn(ctx, "synthetic"))
    assert events[-1].kind == "turn.completed"
    return answered(worker, 60)["decision"], asked, [e.data for e in events if e.kind == "session.warning"]


@pytest.mark.parametrize("field, value, words", [
    ("additionalPermissions", {"network": {"enabled": True}}, "network access"),
    ("additionalPermissions", {"fileSystem": {"write": ["/private/synthetic-marker"]}}, "file access"),
    ("additionalPermissions", {}, "additional permissions"),
    ("networkApprovalContext", {"host": "synthetic-marker.test", "protocol": "https"}, "network access"),
    ("grantRoot", "/private/synthetic-marker", "write access"),
])
def test_wider_than_shown_approvals_are_declined_with_a_reason(field, value, words):
    method = ("item/fileChange" if field == "grantRoot" else "item/commandExecution") + "/requestApproval"
    decision, asked, warnings = approve(command_approval(method, **{field: value}))
    assert decision == "decline" and not asked  # no card: its Allow could not be honoured
    [warning] = warnings
    assert warning["code"] == "approval_declined" and words in warning["text"]
    assert "synthetic-marker" not in warning["text"]


def test_null_permission_fields_behave_as_before():
    decision, asked, warnings = approve(command_approval(additionalPermissions=None, networkApprovalContext=None))
    assert decision == "accept" and not warnings
    assert asked == [("command", {"call_id": "i1", "command": "ls"})]


def test_push_with_wider_permissions_is_still_recorded():
    frame = command_approval(additionalPermissions={"network": {"enabled": True}})
    frame["params"]["command"] = "git push origin main"
    decision, asked, warnings = approve(frame)
    assert decision == "decline" and asked[0][1]["push"] is True and warnings


@pytest.mark.parametrize("resume", [False, True])
def test_unsupported_cli_says_the_board_tool_is_off_once(resume):
    _, _, _, events = start(version="0.130.0", resume=resume)
    [warning] = [e.data for e in events if e.kind == "session.warning"]
    assert warning["code"] == "board_tool_off"
    assert "0.130.0" in warning["text"] and "0.178.0" in warning["text"]


def test_no_board_warning_for_the_supported_or_an_isolated_cli():
    for kwargs in (dict(), dict(resume=True), dict(local=False)):
        _, _, _, events = start(**kwargs)
        assert not [e for e in events if e.kind == "session.warning"]


def test_quoted_credential_is_refused():
    args = dict(title="Note", text='password = "hunter2abcdef"')
    worker, events = replay([request(arguments=args), completion(arguments=args)])
    assert answered(worker, 50)["success"] is False and not posts(events)


def test_nested_argument_strings_are_screened():
    assert holds_secret({"a": [{"b": 'password = "hunter2abcdef"'}]})
    assert holds_secret({'password = "hunter2abcdef"': 1})
    assert not holds_secret({"a": [{"b": "plain"}], "n": 3, "z": None})


def live_turn(frames, after_start=None, on_reply=None):
    """A turn whose cancel flag or reply pipe can be changed part way through."""
    adapter, ctx, worker, _ = start()
    completed = dict(method="turn/completed", params=dict(
        threadId=THREAD, turn=dict(id=TURN, status="interrupted" if after_start or on_reply else "completed", items=[])))
    worker.incoming = worker.incoming[:2] + frames + [completed]
    send = worker.send

    def sending(line):
        send(line)
        if on_reply and worker.sent[-1].get("id") == 50 and "result" in worker.sent[-1]:
            on_reply(ctx)

    worker.send = sending
    turn, events = adapter.turn(ctx, "synthetic"), []
    for ev in turn:
        events.append(ev)
        if ev.kind == "turn.started" and after_start:
            after_start(ctx)
    return adapter, worker, events


def test_cancel_before_a_board_request_refuses_it():
    _, worker, events = live_turn([request(), completion()], after_start=lambda ctx: ctx.cancel.set())
    assert answered(worker, 50)["success"] is False and not posts(events)
    assert events[-1].kind == "turn.interrupted"


def test_cancel_between_request_and_completion_posts_nothing():
    _, worker, events = live_turn([request(), completion()], on_reply=lambda ctx: ctx.cancel.set())
    assert answered(worker, 50)["success"] is True and not posts(events)
    assert events[-1].kind == "turn.interrupted"


def test_repeated_request_id_fails_the_turn():
    _, worker, events = live_turn([request(), request(callId="c2"), completion(), completion(id="c2")])
    assert events[-1].kind == "turn.failed" and not posts(events)
    assert len([m for m in worker.sent if m.get("id") == 50]) == 1


def test_reply_write_failure_records_nothing():
    def broken(ctx):
        raise OSError("synthetic pipe")

    adapter, _, events = live_turn([request(), completion()], on_reply=broken)
    assert events[-1].kind == "turn.failed" and not posts(events)
    assert adapter.board_calls == {}


def test_completion_for_a_different_namespace_or_tool_posts_nothing():
    for changed in (completion(namespace="other"), completion(tool="show_comparison")):
        _, events = replay([request(), changed, completion()])
        assert not posts(events)


@pytest.mark.parametrize("turn_sent", [False, True])
def test_mode_change_restart_still_offers_the_tools(turn_sent):
    adapter, ctx, worker, _ = start()
    completed = dict(method="turn/completed", params=dict(
        threadId=THREAD, turn=dict(id=TURN, status="completed", items=[])))
    if turn_sent:
        worker.incoming = worker.incoming[:2] + [completed]
        list(adapter.turn(ctx, "synthetic"))
    fresh, _ = local_ctx(CodexAdapter, [], path="/work/fixture")
    fresh.incoming[0]["result"]["userAgent"] = "codex/0.178.0"
    fresh.incoming[1]["result"]["thread"]["cliVersion"] = "0.178.0"
    fresh.incoming[1]["result"].update(approvalPolicy="on-request", sandbox={"type": "readOnly"})
    ctx.worker, ctx.mode, adapter.sequence = fresh, "plan", 0
    list(adapter.apply_settings(ctx, {"mode"}))
    opened = next(m for m in fresh.sent if m.get("method", "").startswith("thread/"))
    if turn_sent:  # Codex restores the thread's tools itself
        assert opened["method"] == "thread/resume" and "dynamicTools" not in opened["params"]
    else:
        assert opened["method"] == "thread/start" and opened["params"]["dynamicTools"][0]["name"] == BOARD_NAMESPACE
    turn_id = "t2"
    reply = dict(id=3, result=dict(turn=dict(id=turn_id, status="inProgress")))
    fresh.incoming = [reply, request(turnId=turn_id),
                      dict(method="turn/completed", params=dict(threadId=THREAD, turn=dict(
                          id=turn_id, status="completed", items=[])))]
    list(adapter.turn(ctx, "synthetic"))
    assert answered(fresh, 50)["success"] is True


@pytest.mark.parametrize("kind", ["writeStdin", "humanCommand", "synthetic-marker", 7, {}, ""])
def test_a_non_command_kind_is_declined_without_a_command_card(kind):
    decision, asked, warnings = approve(command_approval(kind=kind, approvalId="callback-2"))
    assert decision == "decline" and not asked
    [warning] = warnings
    assert warning["code"] == "approval_declined" and "not a new command" in warning["text"]
    assert "synthetic-marker" not in warning["text"] and "writeStdin" not in warning["text"]


@pytest.mark.parametrize("extra", [dict(), dict(kind=None), dict(kind="command"),
                                   dict(availableDecisions=None, cwd=None),
                                   dict(availableDecisions=["accept", "decline"], cwd="."),
                                   dict(cwd="sub folder (2)/é")])
def test_an_ordinary_command_approval_is_still_asked(extra, tmp_path):
    (tmp_path / "sub folder (2)" / "é").mkdir(parents=True)
    if extra.get("cwd") is not None:
        extra = {**extra, "cwd": str(tmp_path / extra["cwd"])}
    decision, asked, warnings = approve(command_approval(**extra), root=tmp_path)
    assert decision == "accept" and not warnings
    assert asked == [("command", {"call_id": "i1", "command": "ls"})]


def worktree(tmp_path):
    root, outside = tmp_path / "Work Tree", tmp_path / "outside"
    (root / "Sub").mkdir(parents=True)
    outside.mkdir()
    (root / "file.txt").write_text("x", encoding="utf8")
    if os.name == "nt":
        _winapi.CreateJunction(str(outside), str(root / "link"))
    else:
        (root / "link").symlink_to(outside, target_is_directory=True)
    return root


@pytest.mark.parametrize("spelling", ["long-path", "case"])
def test_another_spelling_of_a_real_folder_is_accepted(spelling, tmp_path):
    if os.name != "nt":
        pytest.skip("Windows spellings")
    root = worktree(tmp_path)
    cwd = "\\\\?\\" + str(root / "Sub") if spelling == "long-path" else str(root / "Sub").swapcase()
    decision, asked, warnings = approve(command_approval(cwd=cwd), root=root)
    assert decision == "accept" and asked and not warnings


@pytest.mark.parametrize("cwd", ["missing", "file.txt", "link", "file.txt/below", "../outside"])
def test_a_local_folder_that_is_not_a_directory_in_the_worktree_is_declined(cwd, tmp_path):
    root = worktree(tmp_path)
    decision, asked, warnings = approve(command_approval(cwd=str(root / cwd)), root=root)
    assert decision == "decline" and not asked
    assert "session folder" in warnings[0]["text"]


def test_a_local_environment_is_shown_on_the_card(tmp_path):
    name = "e" * 200
    decision, asked, warnings = approve(command_approval(environmentId=name), root=tmp_path)
    assert decision == "accept" and not warnings
    assert asked == [("command", {"call_id": "i1", "command": "ls", "environment": name})]


@pytest.mark.parametrize("value", ["", "e" * 201, 7, {}, False, "sk-" + "a1B2c3D4" * 5],
                         ids=["empty", "long", "number", "object", "bool", "secret"])
def test_an_unreadable_local_environment_is_declined(value, tmp_path):
    decision, asked, warnings = approve(command_approval(environmentId=value), root=tmp_path)
    assert decision == "decline" and not asked
    assert "environment" in warnings[0]["text"] and "a1B2c3D4" not in warnings[0]["text"]


ISOLATED = "/srv/vf/synthetic-worktree"


@pytest.mark.parametrize("cwd", [None, ISOLATED, ISOLATED + "/"])
def test_an_isolated_session_accepts_only_its_own_folder_as_written(cwd, monkeypatch):
    def no_host_paths():  # the host cannot vouch for a worker path: the adapter may not even ask it
        for name in ("os", "Path", "inside"):
            monkeypatch.setattr(codex, name, None)

    decision, asked, warnings = approve(command_approval(cwd=cwd), local=False, ref_path=ISOLATED,
                                        before_turn=no_host_paths)
    assert decision == "accept" and asked and not warnings


@pytest.mark.parametrize("extra", [
    dict(cwd=ISOLATED + "/sub"), dict(cwd=ISOLATED + "/missing/../../outside"), dict(cwd=ISOLATED + "-outside"),
    dict(cwd=ISOLATED + "/."), dict(cwd="\\" + ISOLATED.replace("/", "\\")[1:]), dict(cwd=ISOLATED.upper()),
    dict(cwd=""), dict(cwd=7), dict(cwd=ISOLATED, environmentId="synthetic-marker"), dict(environmentId="local"),
])
def test_an_isolated_folder_or_environment_that_cannot_be_verified_is_declined(extra):
    decision, asked, warnings = approve(command_approval(**extra), local=False, ref_path=ISOLATED)
    assert decision == "decline" and not asked
    assert warnings[0]["code"] == "approval_declined" and "synthetic-marker" not in warnings[0]["text"]


@pytest.mark.parametrize("field, value, words", [
    ("availableDecisions", ["decline", "cancel"], "plain approval"),
    ("availableDecisions", ["acceptForSession", "decline"], "plain approval"),
    ("availableDecisions", [], "plain approval"),
    ("availableDecisions", {"accept": True}, "plain approval"),
    ("availableDecisions", "accept", "plain approval"),
    ("availableDecisions", 1, "plain approval"),
    ("availableDecisions", False, "plain approval"),
    ("cwd", "/work", "session folder"),
    ("cwd", "/work/fixture-synthetic-marker", "session folder"),
    ("cwd", "/work/fixture/../synthetic-marker", "session folder"),
    ("cwd", "synthetic-marker", "session folder"),
    ("cwd", "", "session folder"),
    ("cwd", "/work/fixture/\0", "session folder"),
    ("cwd", 7, "session folder"),
])
def test_an_unoffered_accept_or_an_outside_folder_is_declined(field, value, words):
    decision, asked, warnings = approve(command_approval(**{field: value}))
    assert decision == "decline" and not asked
    [warning] = warnings
    assert warning["code"] == "approval_declined" and words in warning["text"]
    assert "synthetic-marker" not in warning["text"]


@pytest.mark.parametrize("extra", [dict(kind="writeStdin"), dict(availableDecisions=["decline"]), dict(cwd="/")])
def test_a_push_declined_for_another_reason_is_still_recorded(extra):
    frame = command_approval(**extra)
    frame["params"]["command"] = "git push origin main"
    decision, asked, warnings = approve(frame)
    assert decision == "decline" and asked[0][1]["push"] is True and warnings


def test_a_link_inside_the_worktree_that_leaves_it_is_outside(tmp_path):
    root, outside = tmp_path / "wt", tmp_path / "outside"
    (root / "sub").mkdir(parents=True)
    outside.mkdir()
    if os.name == "nt":
        _winapi.CreateJunction(str(outside), str(root / "link"))
    else:
        (root / "link").symlink_to(outside, target_is_directory=True)
    assert inside(str(root / "sub"), str(root)) and inside("\\\\?\\" + str(root), str(root)) == (os.name == "nt")
    assert not inside(str(root / "link"), str(root))


def test_allow_for_session_does_not_carry_to_another_environment():
    here, there = ({"command": "ls", "environment": name} for name in ("one", "two"))
    grants = {"command": set(_grant_keys("command", here))}
    assert _granted(grants, "command", here)
    assert not _granted(grants, "command", there) and not _granted(grants, "command", {"command": "ls"})
    assert not _granted({"command": set(_grant_keys("command", {"command": "ls"}))}, "command", here)
