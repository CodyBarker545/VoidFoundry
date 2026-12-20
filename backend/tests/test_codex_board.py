"""T-CODEX-BOARD: the Foundry board tools for local Codex sessions (replay fixtures, no Codex process).

The server rides in `thread/start` config (never the operator's config.toml). Codex asks for approval of an
MCP call as `mcpServer/elicitation/request`, which names the server but not the tool, so the adapter reads
the tool from the in-flight `mcpToolCall` items. Posts are recorded as `board.posted` exactly as for Claude.
"""
import json

import pytest

from backend.app import board_mcp
from backend.app.adapters.claude import BOARD_SERVER, board_config
from backend.app.adapters.codex import CodexAdapter, board_name_taken
from backend.tests.test_adapters import setup
from backend.tests.test_board_auto import post_turn, rig  # noqa: F401  (rig is the fixture)
from backend.tests.test_local import Sent, local_ctx

THREAD = "synthetic-thread"
ON = "show_on_board"


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    """Never the real Codex home: the adapter reads the operator's config to see if the board name is taken."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    (tmp_path / "codex-home").mkdir()
    return tmp_path / "codex-home"


def call_item(key, tool, arguments, status="inProgress", server=BOARD_SERVER):
    return dict(type="mcpToolCall", id=key, server=server, tool=tool, arguments=arguments, status=status)


def item_frame(method, item, turn="t1"):
    return dict(method=method, params=dict(threadId=THREAD, turnId=turn, item=item))


def elicitation(request_id, server=BOARD_SERVER, turn="t1", thread=THREAD):
    return dict(id=request_id, method="mcpServer/elicitation/request", params=dict(
        serverName=server, threadId=thread, turnId=turn, mode="form", message="Allow the tool call?",
        requestedSchema=dict(type="object", properties={})))


def turn_replay(frames, cls=CodexAdapter, mode="ask"):
    """A local session whose single turn plays `frames` between turn/started and turn/completed."""
    decisions = []
    worker, ctx = local_ctx(cls, decisions, mode=mode, path="/work/fixture")
    head = worker.incoming[:4]  # initialize, thread/start, turn/start replies, turn/started
    worker.incoming = head + frames + [dict(method="turn/completed", params=dict(
        threadId=THREAD, turn=dict(id="t1", status="completed", items=[])))]
    adapter = cls()
    result = list(adapter.start(ctx)) + list(adapter.turn(ctx, "synthetic"))
    return adapter, ctx, worker, decisions, result


def started(config_toml=None, worktree=None, home_dir=None):
    decisions = []
    worker, ctx = local_ctx(CodexAdapter, decisions, path="/work/fixture")
    if worktree is not None:
        ctx.ref = ctx.ref.model_copy(update=dict(path=str(worktree)))
        worker.incoming[1]["result"]["cwd"] = str(worktree)
    adapter = CodexAdapter()
    events = list(adapter.start(ctx))
    return adapter, ctx, worker, events


def start_params(worker):
    return next(m for m in worker.sent if m.get("method") == "thread/start")["params"]


def test_thread_config_carries_the_foundry_server_in_local_mode_only():
    adapter, ctx, worker, events = started()
    params = start_params(worker)
    expected = json.loads(board_config())["mcpServers"]  # the same command and args Claude gets
    assert params["config"]["mcp_servers"] == expected and list(expected) == [BOARD_SERVER]
    assert params["config"]["web_search"] == "disabled"  # the existing config is kept, ours is added
    assert worker.argv == ["codex", "app-server", "--listen", "stdio://"]  # nothing on argv, no file written
    assert adapter.board and not [e for e in events if e.kind == "session.warning"]
    # isolated mode has no Foundry tool
    isolated, iso_ctx, iso_worker, _ = setup(CodexAdapter)
    list(isolated.start(iso_ctx))
    assert "mcp_servers" not in start_params(iso_worker)["config"] and not isolated.board


def test_the_users_codex_config_is_never_written(home):
    started()
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("content", [
    '[mcp_servers.void_foundry_board]\ncommand = "x"\n',
    '[mcp_servers."void_foundry_board"]\ncommand = "x"\n',
    "[mcp_servers\n",                      # invalid TOML: fail closed
    "\xff\xfe not utf8",                   # undecodable: fail closed
])
def test_a_name_clash_or_unreadable_config_turns_the_board_off_with_a_warning(home, content):
    (home / "config.toml").write_bytes(content.encode("latin-1") if content.startswith("\xff") else content.encode())
    adapter, ctx, worker, events = started()
    assert not adapter.board and "mcp_servers" not in start_params(worker)["config"]
    warn = [e.data for e in events if e.kind == "session.warning"]
    assert len(warn) == 1 and warn[0]["code"] == "board_tool_off"
    # not auto-allowed: the request gets the unchanged unsupported-request answer, nothing is recorded
    adapter.process = Sent()
    adapter.mcp = {"c1": (BOARD_SERVER, ON)}
    adapter.current_turn = "t1"
    adapter.approval(ctx, 9, "mcpServer/elicitation/request", elicitation(9)["params"])
    assert "error" in adapter.process.sent[-1]


def test_unrelated_servers_and_a_worktree_config_clash(home, tmp_path):
    (home / "config.toml").write_text('model = "x"\n[mcp_servers.blender]\ncommand = "b"\n')
    assert not board_name_taken("/work/fixture")
    assert not board_name_taken(None)
    work = tmp_path / "wt"
    (work / ".codex").mkdir(parents=True)
    (work / ".codex" / "config.toml").write_text('[mcp_servers.void_foundry_board]\ncommand = "x"\n')
    assert board_name_taken(str(work))
    adapter, _, worker, events = started(worktree=work)
    assert not adapter.board and [e.data["code"] for e in events if e.kind == "session.warning"] == ["board_tool_off"]


def approve(adapter, ctx, request, params, mode=None):
    adapter.process = Sent()
    adapter.approval(ctx, request, "mcpServer/elicitation/request", params)
    return adapter.process.sent[-1]


def prepared(mode="ask", calls=((BOARD_SERVER, ON),)):
    adapter, ctx, worker, _ = started()
    ctx.mode = mode
    adapter.current_turn = "t1"
    adapter.mcp = {f"c{n}": call for n, call in enumerate(calls)}
    return adapter, ctx


@pytest.mark.parametrize("mode", ["plan", "ask", "auto"])
def test_board_tool_approval_is_allowed_without_asking_in_every_mode(mode):
    for tool in board_mcp.TOOLS:
        adapter, ctx = prepared(mode, [(BOARD_SERVER, tool)])
        decisions = []
        ctx.decide = lambda kind, details: decisions.append(kind) or "deny"
        assert approve(adapter, ctx, 5, elicitation(5)["params"]) == {"id": 5, "result": {"action": "accept"}}
        assert decisions == []


def test_other_mcp_calls_and_lookalikes_are_not_auto_allowed():
    ours = elicitation(5)["params"]
    cases = {
        "other server": (prepared(calls=[("blender", "render")]), dict(ours, serverName="blender")),
        "other server, ours in flight": (prepared(calls=[("blender", ON)]), dict(ours, serverName="blender")),
        "our server, unknown tool": (prepared(calls=[(BOARD_SERVER, "other_tool")]), ours),
        "our name, other server in flight": (prepared(calls=[("blender", ON)]), ours),
        "ours and another in flight": (prepared(calls=[(BOARD_SERVER, ON), ("blender", "render")]), ours),
        "nothing in flight": (prepared(calls=[]), ours),
        "other thread": (prepared(), dict(ours, threadId="other")),
        "other turn": (prepared(), dict(ours, turnId="t9")),
        "prefix lookalike": (prepared(calls=[(BOARD_SERVER + "_2", ON)]), dict(ours, serverName=BOARD_SERVER + "_2")),
    }
    for name, ((adapter, ctx), params) in cases.items():
        reply = approve(adapter, ctx, 5, params)
        assert "error" in reply and "result" not in reply, name  # the unchanged unsupported-request answer


def test_board_approval_is_denied_while_cancelling():
    adapter, ctx = prepared()
    ctx.cancel.set()
    assert approve(adapter, ctx, 5, elicitation(5)["params"]) == {"id": 5, "result": {"action": "decline"}}


def test_isolated_mode_never_auto_allows():
    adapter, ctx = prepared()
    ctx.local = False
    assert "error" in approve(adapter, ctx, 5, elicitation(5)["params"])


def test_other_approvals_are_unchanged():
    adapter, ctx = prepared()
    decisions = []
    ctx.decide = lambda kind, details: decisions.append((kind, details)) or "allow"
    adapter.process, adapter.files = Sent(), {}
    adapter.approval(ctx, 7, "item/commandExecution/requestApproval", dict(itemId="i1", command="pytest"))
    assert adapter.process.sent[-1] == {"id": 7, "result": {"decision": "accept"}}
    assert decisions == [("command", {"call_id": "i1", "command": "pytest"})]


def test_a_board_post_from_a_codex_replay_is_recorded_as_board_posted():
    args = dict(title="Render", path="out/a.png", kind="image")
    frames = [item_frame("item/started", call_item("c1", ON, args)), elicitation(50),
              item_frame("item/completed", call_item("c1", ON, args, status="completed"))]
    adapter, ctx, worker, _, result = turn_replay(frames)
    assert [e.data for e in result if e.kind == "board.posted"] == [dict(tool=ON, **args)]
    assert worker.sent[-1] == {"id": 50, "result": {"action": "accept"}}
    assert [e.kind for e in result if e.kind.startswith("tool.")] == ["tool.started", "tool.completed"]
    assert result[-1].kind == "turn.completed"
    assert adapter.mcp == {}


def test_board_posted_has_only_validated_fields_and_nothing_for_invalid_failed_or_foreign_calls():
    cmp = "show_comparison"
    good = [(ON, dict(title="Note", text="hi"), "completed", BOARD_SERVER),
            (cmp, dict(title="Sword", before="a.png", after="b.png"), "completed", BOARD_SERVER)]
    ignored = [(ON, dict(title="Bad", path="../x"), "completed", BOARD_SERVER),         # refused by the server
               (ON, dict(title="Both", path="a.png", text="t"), "completed", BOARD_SERVER),
               (ON, dict(title="Extra", path="a.png", other="x"), "completed", BOARD_SERVER),
               (ON, dict(title="Failed", path="a.png"), "failed", BOARD_SERVER),         # the tool itself failed
               (ON, dict(title="Other", path="a.png"), "completed", "blender"),          # not our server
               ("other_tool", dict(title="x", text="t"), "completed", BOARD_SERVER),
               (ON, None, "completed", BOARD_SERVER)]
    frames = []
    for n, (tool, args, status, server) in enumerate(good + ignored):
        frames.append(item_frame("item/started", call_item(f"c{n}", tool, args, server=server)))
        frames.append(item_frame("item/completed", call_item(f"c{n}", tool, args, status=status, server=server)))
    _, _, _, _, result = turn_replay(frames)
    assert [e.data for e in result if e.kind == "board.posted"] == [
        dict(tool=ON, title="Note", text="hi"),
        dict(tool=cmp, title="Sword", before="a.png", after="b.png", before_from="now")]
    # isolated mode records nothing even if the stream carried such a call
    adapter, ctx, worker, _ = setup(CodexAdapter)
    worker.incoming[3:3] = frames[:2]
    assert not [e for e in list(adapter.start(ctx)) + list(adapter.turn(ctx, "s")) if e.kind == "board.posted"]


def test_board_post_lands_on_the_board_with_turn_history(rig):
    """The event a Codex replay produces goes through the same backend path as Claude's: card and Turn N history."""
    args = dict(title="Words", text="hello")
    frames = [item_frame("item/started", call_item("c1", ON, args)),
              item_frame("item/completed", call_item("c1", ON, args, status="completed"))]
    posts = [e.data for e in turn_replay(frames)[-1] if e.kind == "board.posted"]
    assert posts == [dict(tool=ON, **args)]
    sid = rig.session(rig.start)
    post_turn(rig, sid, 1, "say hello", {"other.txt": "x\n"}, posts)
    card = next(i for i in rig.board(sid)["items"] if i["title"] == "Words")
    assert card["origin"] == "agent" and card["source"]["turn"] == 1 and card["source"]["prompt"] == "say hello"


# ---- the notifications the live 0.178.0 run sent once the board server was configured

def startup(name, status, **extra):
    return dict(method="mcpServer/startupStatus/updated", params=dict(
        name=name, status=status, threadId=THREAD, error=None, failureReason=None, **extra))


def test_many_startup_notices_before_the_turn_reply_do_not_fail_the_turn():
    """The live failure: more than 16 mcpServer/startupStatus/updated notices ahead of the turn/start reply."""
    decisions = []
    worker, ctx = local_ctx(CodexAdapter, decisions, path="/work/fixture")
    notes = [startup(f"server{n}", status) for n in range(12) for status in ("starting", "ready")]
    notes.append(startup(BOARD_SERVER, "ready"))
    worker.incoming[2:2] = [dict(method="configWarning", params=dict(summary="Ignored unknown key", path="C:/x/config.toml"))]
    worker.incoming[3:3] = notes  # between the thread/start reply and the turn/start reply
    adapter = CodexAdapter()
    result = list(adapter.start(ctx)) + list(adapter.turn(ctx, "synthetic"))
    assert result[-1].kind == "turn.completed" and adapter.board
    other = [e.data for e in result if e.kind == "provider.other"]
    assert len(other) == len(notes) and {d["method"] for d in other} == {"mcpServer/startupStatus/updated"}
    warn = [e.data for e in result if e.kind == "session.warning"]
    assert warn == [dict(code="config_warning", text="Codex configuration: Ignored unknown key")]


@pytest.mark.parametrize("field, value, reason", [("error", "spawn ENOENT\nat x", "spawn ENOENT at x"),
                                                  ("failureReason", "reauthenticationRequired", "reauthenticationRequired"),
                                                  (None, None, "")])
def test_our_server_failing_to_start_turns_the_board_off_with_a_warning(field, value, reason):
    note = startup(BOARD_SERVER, "failed")
    if field:
        note["params"][field] = value
    args = dict(title="Late", text="x")
    frames = [note, item_frame("item/started", call_item("c1", ON, args)), elicitation(50),
              item_frame("item/completed", call_item("c1", ON, args, status="completed"))]
    adapter, ctx, worker, _, result = turn_replay(frames)
    warn = [e.data for e in result if e.kind == "session.warning"]
    assert warn == [dict(code="board_tool_off", text="The board tool could not start" + (": " + reason if reason else "."))]
    assert result[-1].kind == "turn.completed"  # the turn goes on
    assert not [e for e in result if e.kind == "board.posted"]  # and nothing is recorded or auto-allowed
    assert "error" in worker.sent[-1] and not adapter.board


def test_another_servers_failure_and_the_other_mcp_family_methods_are_only_bookkeeping():
    frames = [startup("blender", "failed", durationMs=3),
              dict(method="mcpServer/oauthLogin/completed", params=dict(name="x", success=True)),
              dict(method="mcpServer/event/stream/notification", params=dict(subscriptionId="s", notification=dict(method="m", params={})))]
    adapter, _, _, _, result = turn_replay(frames)
    assert adapter.board and not [e for e in result if e.kind == "session.warning"]
    assert [e.data["method"] for e in result if e.kind == "provider.other"] == [
        "mcpServer/startupStatus/updated", "mcpServer/oauthLogin/completed", "mcpServer/event/stream/notification"]


@pytest.mark.parametrize("params", [dict(name=7, status="ready"), dict(name="x", status="exploded"), dict(status="ready")])
def test_a_malformed_startup_notice_and_unknown_methods_stay_strict(params):
    _, _, _, _, result = turn_replay([dict(method="mcpServer/startupStatus/updated", params=params)])
    assert result[-1].kind == "turn.failed" and result[-1].data["error"] == "protocol"
    _, _, _, _, result = turn_replay([dict(method="somethingElse/changed", params={})])
    assert result[-1].kind == "turn.completed"  # unknown notifications outside the family: the existing inert handling


def test_a_credential_in_a_warning_is_never_shown():
    secret = "sk-" + "a1B2c3D4" * 5
    _, _, _, _, result = turn_replay([dict(method="configWarning", params=dict(summary="key " + secret))])
    assert [e.kind for e in result if e.kind == "session.warning"] == [] and secret not in str([e.data for e in result])
