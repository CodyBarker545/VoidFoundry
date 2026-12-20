"""T-CODEX-IMAGES: validated images reach Codex's `turn/start` as `image` input items (data URLs).

The installed schema (0.178.0 UserInput) offers `image` with a url and `localImage` with a path. The adapter
uses the data URL, so no file is ever written and no path is passed: there is nothing to clean up on success,
failure or cancel, and nothing user-controlled reaches Codex as a path.
"""
import base64
import tempfile
from hashlib import sha256

import pytest

from backend.app.adapters.codex import CodexAdapter
from backend.app.adapters.wire import ProtocolError
from backend.app.sessions import SessionManager
from backend.tests.test_adapters import events, setup

PNG = b"\x89PNG synthetic image bytes"


def turn_start(worker):
    return next(m for m in worker.sent if m.get("method") == "turn/start")["params"]


@pytest.fixture(autouse=True)
def no_files(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("an image must never be written to disk")
    for name in ("mkdtemp", "mkstemp", "NamedTemporaryFile", "TemporaryDirectory"):
        monkeypatch.setattr(tempfile, name, refuse)


def test_images_reach_turn_start_as_data_urls_and_are_consumed():
    adapter, ctx, worker, _ = setup(CodexAdapter)
    assert SessionManager.images_supported(adapter)
    adapter.attach("a1", "image/png", PNG)
    adapter.attach("a2", "image/jpeg", b"jpeg bytes")
    result = events(adapter, ctx)
    sent = turn_start(worker)["input"]
    assert sent[0] == {"type": "text", "text": "synthetic"}
    assert sent[1] == {"type": "image", "url": "data:image/png;base64," + base64.b64encode(PNG).decode()}
    assert sent[2]["type"] == "image" and sent[2]["url"].startswith("data:image/jpeg;base64,") and len(sent) == 3
    added = [e.data for e in result if e.kind == "attachment.added"]
    assert [(a["attachment_id"], a["media_type"], a["sha256"]) for a in added] == [
        ("a1", "image/png", sha256(PNG).hexdigest()), ("a2", "image/jpeg", sha256(b"jpeg bytes").hexdigest())]
    assert "synthetic image" not in str([e.data for e in result])  # events carry a hash, never the bytes
    assert adapter.images == [] and result[-1].kind == "turn.completed"


def test_a_turn_without_images_is_text_only():
    adapter, ctx, worker, _ = setup(CodexAdapter)
    events(adapter, ctx)
    assert turn_start(worker)["input"] == [{"type": "text", "text": "synthetic"}]


@pytest.mark.parametrize("media_type, content", [
    ("image/bmp", PNG), ("text/plain", PNG), ("image/png", b""), ("image/png", "text"),
    ("image/png", b"x" * (512 * 1024 + 1))])
def test_attach_refuses_bad_images(media_type, content):
    adapter = CodexAdapter()
    with pytest.raises(ProtocolError):
        adapter.attach("a1", media_type, content)
    assert adapter.images == []


def test_attach_limits_are_four_images_and_512_kib_in_total():
    adapter = CodexAdapter()
    for n in range(4):
        adapter.attach(f"a{n}", "image/png", b"x" * 1000)
    with pytest.raises(ProtocolError):
        adapter.attach("a5", "image/png", b"x")
    big = CodexAdapter()
    big.attach("a1", "image/webp", b"x" * (300 * 1024))
    with pytest.raises(ProtocolError):
        big.attach("a2", "image/gif", b"x" * (300 * 1024))
    with pytest.raises(ProtocolError):
        big.attach("bad id with spaces", "image/png", b"x")
    big.attach("a3", "image/gif", b"x" * (212 * 1024))  # exactly 512 KiB in total
    big.clear_images()
    assert big.images == []


def test_images_never_ride_to_the_next_turn_after_a_failed_or_closed_turn():
    adapter, ctx, worker, _ = setup(CodexAdapter)
    list(adapter.start(ctx))
    adapter.attach("late", "image/png", PNG)
    turn = adapter.exchange(ctx, "Stop")
    next(turn)  # the image event: the turn is under way
    turn.close()  # closed early (cancel / client gone)
    assert adapter.images == []
    adapter.attach("again", "image/png", PNG)
    ctx.cancel.set()  # cancelled before the stream: the turn fails, the image is gone all the same
    list(adapter.turn(ctx, "Cancelled"))
    assert adapter.images == []


def test_a_protocol_failure_clears_the_images():
    adapter, ctx, worker, _ = setup(CodexAdapter)
    list(adapter.start(ctx))
    worker.incoming.insert(0, {"id": 99, "result": {}})  # not the turn/start reply: protocol error
    adapter.attach("a1", "image/png", PNG)
    result = list(adapter.turn(ctx, "Broken"))
    assert result[-1].kind == "turn.failed" and adapter.images == []
