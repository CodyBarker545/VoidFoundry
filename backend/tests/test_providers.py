import json
import sys
import threading
from uuid import uuid4

import pytest

from backend.app import providers as p
from backend.app.agents import registry
from backend.app.policy import ROOT, checked
from backend.app.projects import index


@pytest.mark.parametrize(("account", "expected"), [
    ({"loggedIn": True, "authMethod": "claude.ai"}, "signed in"),
    ({"loggedIn": True, "authMethod": "claude.ai", "apiKeySource": "environment"}, "unknown"),
    ({"loggedIn": True}, "unknown"),
    ({"loggedIn": False}, "signed out"),
    ({"loggedIn": "true"}, "unknown"),
    (None, "unknown"),
])
def test_claude_status(monkeypatch, tmp_path, account, expected):
    cli = p.CLI("claude")
    cli.exe = tmp_path / "dummy.exe"
    cli.exe.touch()

    def probe(argv, cwd, prompt, timeout, cancel, *, probe):
        assert probe and not prompt
        if argv[1:] == ["--version"]:
            return ["2.1.347 (Claude Code)"]
        assert argv[1:] == ["auth", "status", "--json"] and timeout == 20
        if account is None:
            raise TimeoutError
        return [json.dumps(account)]

    monkeypatch.setattr(p, "lines", probe)
    assert cli.status().auth == expected


@pytest.mark.parametrize("name", p.PROVIDERS)
def test_contract(name, tmp_path):
    provider = p.PROVIDERS[name]
    events = list(
        provider.stream(p.Request(prompt="hello", cwd=tmp_path), threading.Event())
    )
    assert all(isinstance(e, p.Event) for e in events)
    assert events[-1].kind == ("completed" if name == "mock" else "failed")


@pytest.mark.parametrize("name", ["codex", "claude"])
def test_stream(name, tmp_path, monkeypatch):
    uid = str(uuid4())
    frames = (
        [
            {"type": "thread.started", "thread_id": uid},
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "hello"},
            },
            {"type": "turn.completed"},
        ]
        if name == "codex"
        else [
            {"type": "system", "subtype": "init", "session_id": uid},
            {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "hello"}]},
            },
            {"type": "result", "subtype": "success", "result": "hello"},
        ]
    )
    frames[-1]["usage"] = {"input_tokens": 4, "secret": "omit"}
    provider = p.CLI(name)
    provider.exe = tmp_path / "dummy.exe"
    provider.exe.touch()
    monkeypatch.setattr(p, "approve_scratch", lambda path: None)
    monkeypatch.setattr(p, "lines", lambda *args: (json.dumps(f) for f in frames))
    req = p.Request(prompt="test", cwd=tmp_path, session=uid)
    assert uid in provider.command(req.session)
    assert ("read-only" if name == "codex" else "--restricted") in provider.command(
        None
    )

    def run():
        return list(provider.stream(req, threading.Event(), approved=True))

    events = run()
    assert [e.kind for e in events] == ["started", "session", "message", "completed"]
    assert (
        str(events[1].session) == uid
        and events[-1].text == "hello"
        and events[-1].usage == {"input_tokens": 4}
    )
    frames.append({"type": "error"})
    assert run()[-1].kind == "failed"
    frames.clear()
    assert run()[-1].error == "protocol"


@pytest.mark.parametrize("mode", ["failure", "timeout", "cancel"])
def test_process(mode, tmp_path):
    token = threading.Event()
    command = "import time;time.sleep(12)"
    expected = TimeoutError
    if mode == "cancel":
        threading.Timer(0.3, token.set).start()
        expected = InterruptedError
    if mode == "failure":
        command = "raise SystemExit(7)"
        expected = p.subprocess.CalledProcessError
    with pytest.raises(expected):
        list(
            p.lines(
                [sys.executable, "-c", command],
                tmp_path,
                "",
                0.8 if mode == "timeout" else 4,
                token,
            )
        )


@pytest.mark.parametrize(
    "name",
    [
        "../file",
        "C:foo",
        r"\\host\share",
        ".env.local",
        ".git/config",
        "file:stream",
        "NUL",
        "a. ",
        "credentials",
    ],
)
def test_boundary(name, tmp_path):
    with pytest.raises(PermissionError):
        checked(tmp_path, name)


def test_registry_and_project(tmp_path, monkeypatch):
    configs = json.loads((ROOT / "backend/agents.json").read_text())
    assert registry(configs)["reviewer"].access == "read-only"
    with pytest.raises(ValueError):
        registry(configs * 2)
    with pytest.raises(ValueError):
        registry([{**configs[0], "approval": False}])
    (tmp_path / "Docs/VoidFoundry").mkdir(parents=True)
    (tmp_path / "Docs/VoidFoundry/test").touch()
    (tmp_path / "Docs/VoidFoundry/.git").mkdir()
    (tmp_path / ".git").mkdir()
    from backend.app import projects

    # The test suite itself runs under the real reserved workspace.
    monkeypatch.setattr(projects, "WORKSPACES", tmp_path.parent / "reserved")

    spec = projects.ProjectSpec(
        root=tmp_path, name="fixture", marker="Docs/guide", sections=("Docs",)
    )
    monkeypatch.setattr(projects, "catalog", lambda: [spec])
    (tmp_path / "Docs/guide").touch()
    assert list(index(tmp_path)) == [r"Docs\guide"]
    with pytest.raises(PermissionError):
        p.approve_scratch(ROOT.parent)


def test_junction(tmp_path):
    import _winapi

    dest = tmp_path / "folder"
    dest.mkdir()
    try:
        _winapi.CreateJunction(str(dest), str(tmp_path / "link"))
    except PermissionError:
        from pathlib import Path

        tmp_path = Path.home()
        link = next(p for p in tmp_path.iterdir() if p.is_junction())
    else:
        link = tmp_path / "link"
    assert link.is_junction()
    with pytest.raises(PermissionError):
        checked(tmp_path, link.name)


def test_job_terminates_descendants(tmp_path):
    import win32api
    import win32event

    token = threading.Event()
    command = "import os,time;print(os.getpid(),flush=True);time.sleep(15)"
    script = f"import subprocess;subprocess.run({[sys.executable, '-c', command]!r})"
    stream = p.lines([sys.executable, "-c", script], tmp_path, "", 6, token)
    handle = win32api.OpenProcess(0x100000, False, int(next(stream)))
    try:
        token.set()
        with pytest.raises(InterruptedError):
            next(stream)
        assert win32event.WaitForSingleObject(handle, 2000) == win32event.WAIT_OBJECT_0
    finally:
        stream.close()
        handle.Close()


def test_bad_payload_and_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_API_KEY", "test-only")
    command = "import os;print('FAKE_API_KEY' in os.environ)"
    assert list(
        p.lines([sys.executable, "-c", command], tmp_path, "", 5, threading.Event())
    ) == ["False"]
    with pytest.raises(TypeError):
        p.parse("claude", [])
    assert not list(index(ROOT))


@pytest.mark.parametrize(
    "exception,kind",
    [(InterruptedError, "cancelled"), (TimeoutError, "timed_out"), (OSError, "failed")],
)
def test_terminal_events(tmp_path, monkeypatch, exception, kind):
    provider = p.CLI("codex")
    provider.exe = tmp_path / "fake.exe"
    provider.exe.touch()
    monkeypatch.setattr(p, "approve_scratch", lambda _: None)

    def fail(*args):
        raise exception

    monkeypatch.setattr(p, "lines", fail)
    events = list(
        provider.stream(
            p.Request(prompt="test", cwd=tmp_path), threading.Event(), approved=True
        )
    )
    assert [e.kind for e in events] == ["started", kind]


@pytest.mark.parametrize("name", ["codex", "claude"])
def test_game_never_dispatched(name, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unapproved provider dispatch")

    monkeypatch.setattr(p, "lines", unexpected)
    for cwd in (
        ROOT,
        ROOT.parent,
        ROOT.parent / "Game",
        ROOT.parent / "ChampionsInsight",
    ):
        request = p.Request(cwd=cwd, prompt="test")
        events = list(p.CLI(name).stream(request, threading.Event(), approved=True))
        assert events == [p.Event(kind="failed", error="denied")]


def test_codex_disposable_flag():
    provider = p.CLI("codex")
    assert "--ephemeral" in provider.command(None, ephemeral=True)
    assert "--ephemeral" not in provider.command(None)
