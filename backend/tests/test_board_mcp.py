"""T-DIR-5a: the Foundry board tools as a stdio MCP server, and the Claude adapter's wiring for them.

The server is started once as `sys.executable -I -S board_mcp.py` over pipes and driven line by line. The
adapter tests use fake stream input: no CLI, no model."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from backend.app import board_mcp
from backend.app.adapters.claude import BOARD_TOOLS, ClaudeAdapter, board_config
from backend.tests.test_adapters import setup
from backend.tests.test_local import Sent, local_ctx

SERVER = Path(board_mcp.__file__).resolve()


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    """Never the real home: the adapter reads the operator's Claude config to see if the board name is taken."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


class Server:
    def __init__(self):
        self.process = subprocess.Popen([sys.executable, "-I", "-S", str(SERVER)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        self.count = 0

    def call(self, method, params=None, notify=False):
        message = dict(jsonrpc="2.0", method=method)
        if params is not None:
            message["params"] = params
        if not notify:
            self.count += 1
            message["id"] = self.count
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        return None if notify else json.loads(self.process.stdout.readline())

    def tool(self, name, **arguments):
        return self.call("tools/call", dict(name=name, arguments=arguments))

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=20)
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait(timeout=20)


@pytest.fixture(scope="module")
def server():
    made = Server()
    try:
        yield made
    finally:
        made.close()


def test_handshake_and_tool_list(server):
    reply = server.call("initialize", dict(protocolVersion="2025-03-26", capabilities={}, clientInfo={}))
    assert reply["result"] == dict(protocolVersion="2025-03-26", capabilities={"tools": {}},
                                   serverInfo=dict(name="foundry", version="1"))
    assert server.call("notifications/initialized", notify=True) is None
    assert server.call("ping")["result"] == {}
    tools = {t["name"]: t for t in server.call("tools/list")["result"]["tools"]}
    assert set(tools) == {"show_on_board", "show_comparison"}
    board, compare = tools["show_on_board"], tools["show_comparison"]
    assert board["inputSchema"]["required"] == ["title"]
    assert set(board["inputSchema"]["properties"]) == {"title", "path", "text", "kind"}
    assert board["inputSchema"]["properties"]["kind"]["enum"] == ["note", "code", "document", "image", "model"]
    assert board["inputSchema"]["properties"]["title"]["maxLength"] == 200
    assert board["inputSchema"]["properties"]["text"]["maxLength"] == 8000
    assert compare["inputSchema"]["required"] == ["title", "before", "after"]
    assert compare["inputSchema"]["properties"]["before_from"]["enum"] == ["now", "session_start"]
    for tool in tools.values():  # the agent is told where the card appears, what paths mean, and the ignore rule
        text = tool["description"]
        assert "after the current turn" in text and "relative to the working folder" in text and "git-ignored" in text
    assert server.call("resources/list")["error"]["code"] == -32601
    assert server.call("tools/call", dict(name="Bash", arguments={}))["error"]["code"] == -32602
    server.process.stdin.write("not json\n")
    server.process.stdin.flush()
    assert json.loads(server.process.stdout.readline())["error"]["code"] == -32700


def test_valid_and_invalid_calls(server):
    ok = server.tool("show_on_board", title="Render", path="out/render.png")["result"]
    assert ok == dict(content=[dict(type="text", text="Queued for the board: Render")])
    assert "isError" not in server.tool("show_on_board", title="Note", text="hello")["result"]
    cmp_ok = server.tool("show_comparison", title="Sword", before="a.png", after="b.png", before_from="session_start")
    assert cmp_ok["result"]["content"][0]["text"] == "Queued for the board: Sword"
    bad = [
        dict(title="x", path="../secret.txt"), dict(title="x", path="/etc/passwd"), dict(title="x", path="\\a\\b"),
        dict(title="x", path="C:/a.png"), dict(title="x", path="a\x00b"), dict(title="x", path="a/../b"),
        dict(title="x", path="a//b"), dict(title="x", path="a" * 1001), dict(title="x", path="./README.md"),
        dict(title="x", path="a.png", text="both"), dict(title="x"), dict(title="x", text=""),
        dict(title="y" * 201, text="t"), dict(title="", text="t"), dict(text="no title"),
        dict(title="x", text="t" * 8001), dict(title="x", path="a.png", kind="video"),
        dict(title="x", text="t", kind="image"), dict(title="x", text="t", extra=1),
        dict(title=7, text="t"), dict(title="x", path=["a"]),
    ]
    assert "isError" not in server.tool("show_on_board", title="max", text="t" * 8000)["result"]
    for arguments in bad:
        reply = server.tool("show_on_board", **arguments)["result"]
        assert reply["isError"] is True and reply["content"][0]["text"], arguments
    for arguments in (dict(title="x", before="../a", after="b"), dict(title="x", before="a"),
                      dict(title="x", before="a", after="b", before_from="yesterday"),
                      dict(title="x", before="./a", after="b"), dict(title="x", before="a", after="./b"),
                      dict(before="a", after="b")):
        assert server.tool("show_comparison", **arguments)["result"]["isError"] is True, arguments


@pytest.mark.parametrize("payload, code, id_", [
    ('{"jsonrpc":"2.0","id":[],"method":"ping"}', -32600, None),
    ('{"jsonrpc":"2.0","id":1,"method":"ping","params":false}', -32602, 1),
    ('9' * 5000, -32700, None),
    ('"' + 'x' * 70000 + '"', -32700, None),
])
def test_malformed_rpc_recovers(payload, code, id_):
    server = Server()
    try:
        server.process.stdin.write(payload + "\n")
        server.process.stdin.flush()
        reply = json.loads(server.process.stdout.readline())
        assert reply["jsonrpc"] == "2.0" and reply["id"] == id_ and reply["error"]["code"] == code
        assert server.call("ping")["result"] == {}
    finally:
        server.close()


@pytest.mark.parametrize("material", ["[" * 2000 + "]" * 2000, " " * (20 * 1024 * 1024 + 1)])
def test_board_tool_is_off_for_unbounded_config(home, tmp_path, material):
    (home / ".claude.json").write_text(material, encoding="utf-8")
    assert not started(tmp_path)[0].board


def test_server_has_no_file_or_network_imports():
    source = SERVER.read_text(encoding="utf-8")
    imported = {line.split()[1].split(".")[0] for line in source.splitlines() if line.startswith(("import ", "from "))}
    assert imported == {"json", "sys"}
    assert "open(" not in source and "socket" not in source


# ---- the Claude adapter

def start_argv(local):
    if local:
        worker, ctx = local_ctx(ClaudeAdapter, [])
    else:
        adapter, ctx, worker, _ = setup(ClaudeAdapter)
    adapter = ClaudeAdapter()
    list(adapter.start(ctx))
    return worker.argv


def test_argv_has_the_foundry_server_in_local_mode_only():
    argv = start_argv(local=True)
    config = json.loads(argv[argv.index("--mcp-config") + 1])
    assert config == dict(mcpServers={"void_foundry_board": dict(command=sys.executable, args=["-I", "-S", str(SERVER)])})
    assert config == json.loads(board_config()) and "--strict-mcp-config" not in argv  # operator servers still load
    assert "--mcp-config" not in start_argv(local=False)


def permission(tool, data, mode="ask", local=True, answer="deny"):
    _, ctx = local_ctx(ClaudeAdapter, [], mode=mode)
    ctx.local = local
    seen = []
    ctx.decide = lambda kind, details: seen.append((kind, details)) or answer
    adapter = ClaudeAdapter()
    adapter.process = Sent()
    adapter.permission(ctx, dict(request_id="r1", request=dict(subtype="can_use_tool", tool_name=tool, input=data,
                                                               tool_use_id="t1")))
    return seen, adapter.process.sent[-1]["response"]["response"]["behavior"]


def test_board_tools_are_allowed_without_asking_in_every_mode():
    assert BOARD_TOOLS == {"mcp__void_foundry_board__show_on_board", "mcp__void_foundry_board__show_comparison"}
    for mode in ("plan", "ask", "auto"):
        for tool in BOARD_TOOLS:
            seen, behavior = permission(tool, dict(title="x", text="t"), mode=mode)
            assert (seen, behavior) == ([], "allow"), (mode, tool)
    seen, behavior = permission("mcp__blender__render", dict(scene="x"), answer="deny")  # other tools still ask
    assert [k for k, _ in seen] == ["mcp"] and behavior == "deny"
    seen, behavior = permission("mcp__void_foundry_board__other_tool", {}, answer="deny")
    assert [k for k, _ in seen] == ["mcp"] and behavior == "deny"
    seen, behavior = permission("mcp__void_foundry_board__show_on_board", dict(title="x", text="t"), local=False)
    assert behavior == "deny"  # isolated mode has no Foundry tool and no special allowance


def stream(calls):
    """A turn whose assistant calls `calls` [(tool, input, is_error)] and gets each result back."""
    sid = "00000000-0000-4000-8000-000000000001"
    frames = [dict(type="control_response", response=dict(request_id="vf-1", subtype="success", response={})),
              dict(type="system", subtype="init", session_id=sid, claude_code_version="2.1.347",
                   permissionMode="default")]
    for n, (tool, data, failed) in enumerate(calls):
        frames.append(dict(type="assistant", session_id=sid, message=dict(role="assistant", content=[
            dict(type="tool_use", id=f"c{n}", name=tool, input=data)])))
        frames.append(dict(type="user", session_id=sid, message=dict(role="user", content=[
            dict(type="tool_result", tool_use_id=f"c{n}", content="ok", is_error=failed)])))
    frames.append(dict(type="result", subtype="success", is_error=False, session_id=sid))
    return frames


def posted(calls):
    worker, ctx = local_ctx(ClaudeAdapter, [])
    worker.incoming = stream(calls)
    adapter = ClaudeAdapter()
    result = list(adapter.start(ctx)) + list(adapter.turn(ctx, "synthetic"))
    return [e.data for e in result if e.kind == "board.posted"], result


def test_board_posted_has_only_validated_fields_and_nothing_for_invalid_input():
    on, cmp = "mcp__void_foundry_board__show_on_board", "mcp__void_foundry_board__show_comparison"
    got, result = posted([
        (on, dict(title="Render", path="out/a.png", kind="image"), False),
        (on, dict(title="Note", text="hi"), False),
        (cmp, dict(title="Sword", before="a.png", after="b.png"), False),
        (on, dict(title="Bad", path="../x"), False),                            # refused by the server: nothing
        (on, dict(title="Both", path="a.png", text="t"), False),
        (on, dict(title="Extra", path="a.png", other="x"), False),
        (on, dict(title="Failed", path="a.png"), True),                         # the tool itself failed: nothing
        ("mcp__other__show_on_board", dict(title="Other", path="a.png"), False),  # not ours
    ])
    assert got == [
        dict(tool="show_on_board", title="Render", path="out/a.png", kind="image"),
        dict(tool="show_on_board", title="Note", text="hi"),
        dict(tool="show_comparison", title="Sword", before="a.png", after="b.png", before_from="now"),
    ]
    assert [e.kind for e in result][-1] == "turn.completed"
    # isolated mode records nothing even if the stream carried such a call
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    worker.incoming = stream([(on, dict(title="x", text="t"), False)])
    assert not [e for e in list(adapter.start(ctx)) + list(adapter.turn(ctx, "s")) if e.kind == "board.posted"]


def started(path, home=None):
    worker, ctx = local_ctx(ClaudeAdapter, [], path=str(path))
    adapter = ClaudeAdapter()
    events = list(adapter.start(ctx))
    return adapter, ctx, worker.argv, events


def test_the_board_tool_is_off_when_the_operator_already_has_that_name(home, tmp_path):
    work = tmp_path / "wt"
    work.mkdir()
    adapter, ctx, argv, events = started(work)  # nothing defined anywhere: on
    assert adapter.board and "--mcp-config" in argv and not [e for e in events if e.kind == "session.warning"]
    taken = {"mcpServers": {"void_foundry_board": {"command": "x"}}}
    other = {"mcpServers": {"blender": {"command": "x"}}}
    places = {
        "project file": lambda: (work / ".mcp.json").write_text(json.dumps(taken)),
        "user top level": lambda: (home / ".claude.json").write_text(json.dumps(taken)),
        "user project entry": lambda: (home / ".claude.json").write_text(json.dumps(
            {"projects": {str(work).replace("\\", "/").upper(): taken, "elsewhere": other}})),
    }
    for name, make in places.items():
        for stale in (work / ".mcp.json", home / ".claude.json"):
            stale.unlink(missing_ok=True)
        make()
        adapter, ctx, argv, events = started(work)
        assert not adapter.board and "--mcp-config" not in argv, name
        warn = [e.data for e in events if e.kind == "session.warning"]
        assert len(warn) == 1 and warn[0]["code"] == "board_tool_off", name
        # not auto-allowed: the call goes to the approver, and nothing is recorded as a post
        asked = []
        ctx.decide = lambda kind, details: asked.append(kind) or "deny"
        adapter.process = Sent()
        adapter.permission(ctx, dict(request_id="r1", request=dict(
            subtype="can_use_tool", tool_name="mcp__void_foundry_board__show_on_board",
            input=dict(title="x", text="t"), tool_use_id="t1")))
        assert asked == ["mcp"] and adapter.process.sent[-1]["response"]["response"]["behavior"] == "deny", name
    # unrelated, missing, broken or oddly shaped config never matters and never raises
    for stale in (work / ".mcp.json", home / ".claude.json"):
        stale.unlink(missing_ok=True)
    (work / ".mcp.json").write_text(json.dumps(other))
    (home / ".claude.json").write_text("{not json")
    assert started(work)[0].board
    (home / ".claude.json").write_text(json.dumps({"mcpServers": [1], "projects": {"x": 5, str(work): None}}))
    assert started(work)[0].board


def _reference_too_deep(raw):
    """The per-byte scan the adapter used before T-FIX-3 (the oracle for the fast check)."""
    depth, quoted, escaped = 0, False, False
    for byte in raw:
        if quoted:
            quoted, escaped = (byte != 0x22 or escaped) and True, (byte == 0x5C and not escaped)
        elif byte == 0x22:
            quoted = True
        elif byte in (0x5B, 0x7B):
            depth += 1
            if depth > 64:
                return True
        elif byte in (0x5D, 0x7D):
            depth -= 1
    return False


DEEP_CASES = {
    "64 arrays": b"[" * 64 + b"]" * 64,
    "65 arrays": b"[" * 65 + b"]" * 65,
    "65 mixed": b'{"a":[' * 33 + b"]}" * 33,
    "64 mixed": b'{"a":[' * 32 + b"]}" * 32,
    "siblings": b"[]" * 500,
    "siblings then deep": b"[]" * 500 + b"[" * 65 + b"]" * 65,
    "brackets in strings": b'{"a":"' + b"[" * 200 + b'"}',
    "escaped quote": b'{"a":"\\"' + b"[" * 200 + b'"}',
    "escaped backslash then quote": b'["\\\\"' + b"[" * 70 + b"]" * 70 + b"]",
    "unterminated string": b'{"a":"' + b"[" * 200,
    "unclosed": b"[" * 65,
    "unclosed 64": b"[" * 64 + b"{}" * 10,
    "closers first": b"]" * 100 + b"[" * 64,
}


@pytest.mark.parametrize("name", sorted(DEEP_CASES))
def test_too_deep_agrees_with_the_byte_scan_and_keeps_the_limit(name):
    from backend.app.adapters import claude as claude_adapter
    raw = DEEP_CASES[name]
    assert claude_adapter._too_deep(raw) is _reference_too_deep(raw)
    assert claude_adapter._too_deep(DEEP_CASES["64 arrays"]) is False
    assert claude_adapter._too_deep(DEEP_CASES["65 arrays"]) is True


@pytest.mark.parametrize("shape", ["flat", "small nested", "all openers", "deep object"])
def test_a_large_config_is_checked_in_well_under_two_seconds(shape):
    import time
    from backend.app.adapters import claude as claude_adapter
    size = 15 * 1024 * 1024
    raw = {"flat": b'["x",' * 1 + b'"x",' * (size // 4) + b"0]",
           "small nested": b"[" + b"[1]," * (size // 4) + b"0]",
           "all openers": b"[" * size,
           "deep object": b'{"a":' * (size // 5) + b"0" + b"}" * (size // 5)}[shape]
    started_at = time.perf_counter()
    result = claude_adapter._too_deep(raw)
    assert time.perf_counter() - started_at < 2
    assert result is (shape in ("all openers", "deep object"))


def test_an_old_word_file_is_refused_with_a_plain_reason(server):
    for call in (("show_on_board", dict(title="x", path="docs/old.DOC")), ("show_comparison", dict(title="x", before="a.doc", after="b.docx"))):
        reply = server.tool(call[0], **call[1])["result"]
        assert reply["isError"] is True and "Old .doc files can't be shown; save it as .docx" in reply["content"][0]["text"]
    for path in ("docs/new.docx", "docs/spec.pdf", "game/main.lua", "notes.docx.txt"):
        assert "isError" not in server.tool("show_on_board", title="x", path=path)["result"], path
