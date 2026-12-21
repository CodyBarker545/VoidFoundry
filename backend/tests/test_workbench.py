"""Human workbench routes with disposable Git worktrees and deterministic mock turns."""
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import local as lm
from backend.app import main
from backend.app.adapters.codex import CodexAdapter
from backend.app.adapters.mock import MockAdapter
from backend.app.execution import OPERATOR
from backend.app.gitsafe import GitError, git
from backend.app.events import event
from backend.app.sessions import SessionError
from backend.tests.test_local import edit, lo  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS


@pytest.fixture
def workbench(lo, monkeypatch):
    spec = lo.make(mode_ceiling="ask")

    class Scripted(MockAdapter):
        script = ()

        def __init__(self):
            super().__init__(self.script)

    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setattr(main, "catalog", lambda: [spec])
    app = main.create(lo.engine, {}, adapters={"mock": Scripted}, local_worker=lo.local)
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as client:
        yield client, f"/api/projects/{lo.pid}/sessions", Scripted


def create(client, base, **fields):
    response = client.post(base, json={"provider": "mock", "mode": "ask", **fields})
    assert response.status_code == 201, response.text
    return f"{base}/{response.json()['id']}", response.json()



@contextmanager
def hanging_sends(client, urls):
    """Pool for scripted {"hang": True} turns whose cleanup is bounded: interrupt every session
    until its send returns or 20 s pass, then abandon the pool, so a timing failure fails fast
    and never hangs in ThreadPoolExecutor.__exit__ (T-BE-37)."""
    pool = ThreadPoolExecutor(max_workers=len(urls))
    sends = []
    try:
        yield pool, sends
    finally:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not all(f.done() for f in sends):
            for url in urls:
                try:
                    client.post(url + "/interrupt")
                except Exception:  # noqa: BLE001 - cleanup only
                    pass
            time.sleep(0.1)
        pool.shutdown(wait=False, cancel_futures=True)


def wait_for(get, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = get()
        if value:
            return value
        time.sleep(0.02)
    pytest.fail("workbench state did not arrive in time")


def test_create_send_events_keep_and_discard(workbench, lo):
    client, base, adapter = workbench
    adapter.script = [[{"reasoning": "Synthetic thought"}, {"say": "Synthetic answer"},
                       {"edit": "src/workbench.py", "content": "example = True\n"},
                       {"todo": [{"content": "Write sample", "status": "completed"}]},
                       {"usage": {"input_tokens": 8, "output_tokens": 3}}]]
    url, row = create(client, base, effort="high")
    assert row["branch"].startswith("vf/") and row["effort"] == "high"
    listed = client.get(base).json()
    assert listed["providers"][0]["models"][0]["modes"] == ["plan", "ask"]
    assert listed["sessions"][0]["id"] == row["id"]
    assert client.get(url).json()["telemetry"]["output"] is None

    def requested():
        events = client.get(url + "/events").json()["events"]
        return next((e["data"]["request_id"] for e in events if e["kind"] == "approval.requested"), None)

    with hanging_sends(client, [url]) as (pool, sends):
        sending = pool.submit(client.post, url + "/messages", json={"text": "Write one synthetic file"})
        sends.append(sending)
        approval = wait_for(requested)
        wait_for(lambda: client.post(url + "/approvals/" + approval, json={"decision": "allow"}).status_code == 200)
        assert sending.result(timeout=10).json()["outcome"] == "completed"

    events = client.get(url + "/events").json()["events"]
    assert {"message.delta", "reasoning.delta", "file.changed", "plan.updated", "usage"} <= {e["kind"] for e in events}
    # The operator's message is recorded once, in this session's log, before the turn starts.
    sent = [e for e in events if e["kind"] == "message.sent"]
    assert [e["data"]["text"] for e in sent] == ["Write one synthetic file"]
    assert sent[0]["sequence"] < next(e["sequence"] for e in events if e["kind"] == "turn.started")
    # A refused send (a secret) records nothing, and a re-fetch shows the same single event.
    refused = client.post(url + "/messages", json={"text": "token sk-" + "a1B2c3D4" * 5})
    assert refused.status_code >= 400
    again = client.get(url + "/events").json()["events"]
    assert [e["data"]["text"] for e in again if e["kind"] == "message.sent"] == ["Write one synthetic file"]
    assert not any("a1B2c3D4" in str(e["data"]) for e in again)
    started = next(e["sequence"] for e in events if e["kind"] == "turn.started")
    assert all(e["sequence"] > started for e in client.get(url + f"/events?after={started}").json()["events"])
    detail = client.get(url).json()
    assert detail["turn_telemetry"][str(started)]["output"] == detail["telemetry"]["output"] == 3
    assert detail["telemetry"]["cache_read"] is None
    kept = client.post(url + "/end", json={"outcome": "keep"})
    assert kept.status_code == 200 and kept.json()["outcome"] == "proposed"
    assert git(["show", row["branch"] + ":src/workbench.py"], cwd=lo.repo).strip() == "example = True"
    assert not (lo.repo / "src/workbench.py").exists()
    assert "+example = True" in client.get(url + "/diff").json()["diff"]
    entries = client.get(url + "/tree").json()["entries"]
    assert {"path": "src", "folder": True} in entries
    assert {"path": "src/workbench.py", "folder": False} in entries
    assert all(entry["path"] != "AGENTS.md" for entry in entries)
    assert client.get(url + "/tree?q=workbench").json()["entries"] == [
        {"path": "src/workbench.py", "folder": False},
    ]
    assert client.post(url + "/end", json={"outcome": "discard"}).json()["branch"] is None
    assert git(["branch", "--list", row["branch"]], cwd=lo.repo).strip() == ""


def test_session_approval_scope_and_deny(workbench):
    client, base, adapter = workbench
    adapter.script = [
        [{"shell": command} for command in ("pytest", "pytest", "npm test", "npm run build")],
        [{"shell": "pytest"}],
    ]
    url, _ = create(client, base)
    seen = set()

    def pending():
        events = client.get(url + "/events").json()["events"]
        return next((e["data"]["request_id"] for e in events if e["kind"] == "approval.requested"
                     and e["data"]["request_id"] not in seen), None)

    with hanging_sends(client, [url]) as (pool, sends):
        sending = pool.submit(client.post, url + "/messages", json={"text": "Run scripted commands"})
        sends.append(sending)
        for decision in ("allow_session", "deny", "allow"):
            rid = wait_for(pending)
            wait_for(lambda: client.post(url + "/approvals/" + rid, json={"decision": decision}).status_code == 200)
            seen.add(rid)
            if decision == "allow_session":
                def repeated():
                    return any(e["data"].get("decided_by") == "operator-session-grant"
                               for e in client.get(url + "/events").json()["events"])
                wait_for(repeated)
                resolved = client.get(url + "/events").json()["events"]
                seen.update(e["data"]["request_id"] for e in resolved if e["kind"] == "approval.resolved")
        assert sending.result(timeout=10).json()["outcome"] == "completed"
    events = client.get(url + "/events").json()["events"]
    assert [e["data"]["decision"] for e in events if e["kind"] == "approval.resolved"] == [
        "allow", "allow", "deny", "allow",
    ]
    seen.update(e["data"]["request_id"] for e in events if e["kind"] == "approval.requested")
    assert client.patch(url + "/settings", json={"mode": "plan"}).status_code == 200
    assert client.patch(url + "/settings", json={"mode": "ask"}).status_code == 200
    with hanging_sends(client, [url]) as (pool, sends):
        next_turn = pool.submit(client.post, url + "/messages", json={"text": "Repeat pytest"})
        sends.append(next_turn)
        rid = wait_for(pending)
        assert client.post(url + "/approvals/" + rid, json={"decision": "deny"}).status_code == 200
        assert next_turn.result(timeout=10).json()["outcome"] == "completed"
    events = client.get(url + "/events").json()["events"]
    [resolved] = [e["data"] for e in events if e["kind"] == "approval.resolved" and e["data"]["request_id"] == rid]
    assert (resolved["decision"], resolved["decided_by"]) == ("deny", OPERATOR)
    assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 200


def test_interrupt_and_reject_parallel_send_or_end(workbench, lo):
    client, base, adapter = workbench
    adapter.script = [[{"hang": True}]]
    url, _ = create(client, base, mode="plan")
    with hanging_sends(client, [url]) as (pool, sends):
        first = pool.submit(client.post, url + "/messages", json={"text": "Wait"})
        sends.append(first)
        wait_for(lambda: client.get(url).json()["interruptible"])
        assert client.post(url + "/messages", json={"text": "Second"}).json()["detail"]["code"] == "busy"
        assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 409
        busy = client.post(url + "/rewind", json={"checkpoint": 1})  # no rewind while a turn runs
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "busy"
        assert client.post(url + "/interrupt").json()["interrupted"]
        assert first.result(timeout=10).json()["outcome"] == "interrupted"
    assert client.get(url).json()["turns"] == 1
    assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 200
    assert not lo.local.workspaces(lo.pid) and not list(lo.worktrees.glob("*/*"))


def test_guards(workbench, lo):
    client, base, _ = workbench
    assert client.post(base, json={"provider": "mock"}, headers={"origin": "http://example.invalid"}).status_code == 403
    for values, code in [({"mode": "auto"}, "mode"), ({"provider": "claude"}, "provider"),
                         ({"model": "not-configured"}, "provider")]:
        response = client.post(base, json={"provider": "mock", **values})
        assert response.status_code == 409 and response.json()["detail"]["code"] == code
    client.app.state.active[lo.pid] = lo.make().model_copy(update={
        "permissions": lo.make().permissions.model_copy(update={"agent_execution": False}),
    })
    assert client.post(base, json={"provider": "mock"}).json()["detail"]["code"] == "disabled"
    assert client.get(base).json()["sessions"] == []


def test_keep_after_failed_turn_leaves_the_branch_for_explicit_discard(workbench, lo):
    client, base, adapter = workbench
    adapter.script = [[{"fail": "synthetic"}]]
    url, row = create(client, base)
    assert client.post(url + "/messages", json={"text": "Fail this turn"}).json()["outcome"] == "failed"
    rejected = client.post(url + "/end", json={"outcome": "keep"})
    assert rejected.status_code == 409 and rejected.json()["detail"]["code"] == "failed_turn"
    assert client.get(url).json()["state"] == "active"
    assert row["branch"] in git(["branch", "--list", row["branch"]], cwd=lo.repo)
    assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 200


def test_parallel_human_sessions_interrupt_independently(workbench):
    client, base, adapter = workbench
    adapter.script = [[{"hang": True}]]
    first, a = create(client, base)
    second, b = create(client, base)
    assert a["branch"] != b["branch"]
    with hanging_sends(client, [first, second]) as (pool, sends):
        sends.extend(pool.submit(client.post, url + "/messages", json={"text": "Wait"}) for url in (first, second))
        for url in (first, second):
            wait_for(lambda: client.get(url).json()["interruptible"])
        assert client.post(first + "/interrupt").status_code == 200
        assert sends[0].result(timeout=10).json()["outcome"] == "interrupted"
        assert client.get(second).json()["running"]
        client.post(second + "/interrupt")
        assert sends[1].result(timeout=10).json()["outcome"] == "interrupted"
    for url in (first, second):
        assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 200


def test_checkpoints_and_files_only_rewind(workbench, lo):
    """T-WB-1: a checkpoint per turn; a rewind restores files only, saves the current state first,
    can itself be undone, and its refs end with the session."""
    client, base, adapter = workbench
    client.app.state.active[lo.pid] = lo.make(mode_ceiling="auto")
    adapter.script = [[edit("src/a.py", "one\n")], [edit("src/a.py", "two\n"), edit("src/b.py", "b\n")]]
    url, row = create(client, base, mode="auto")
    for text in ("first", "second"):
        assert client.post(url + "/messages", json={"text": text}).json()["outcome"] == "completed"

    def checkpoints():
        return [e["data"] for e in client.get(url + "/events").json()["events"] if e["kind"] == "turn.checkpoint"]

    first, second = checkpoints()
    assert (first["checkpoint"], first["turn"], first["files"], first["reason"]) == (1, 1, 1, "turn_end")
    assert (second["checkpoint"], second["turn"], second["files"]) == (2, 2, 2)  # a.py changed, b.py added
    wt = lo.worktrees / lo.pid / row["id"]

    def files():
        return {p.name: p.read_text() for p in (wt / "src").glob("[ab].py")}

    assert files() == {"a.py": "two\n", "b.py": "b\n"}
    # Refusals: wrong origin, an unknown checkpoint, a malformed body.
    assert client.post(url + "/rewind", json={"checkpoint": 1}, headers={"origin": "http://example.invalid"}).status_code == 403
    assert client.post(url + "/rewind", json={"checkpoint": 9}).status_code == 404
    assert client.post(url + "/rewind", json={"turn": 1}).status_code == 422
    assert files() == {"a.py": "two\n", "b.py": "b\n"}

    done = client.post(url + "/rewind", json={"checkpoint": 1})
    assert done.status_code == 200 and (done.json()["restored"], done.json()["removed"]) == (1, 1)
    assert files() == {"a.py": "one\n"}
    after_rewind = checkpoints()
    assert [(c["checkpoint"], c["reason"]) for c in after_rewind[2:]] == [(3, "before_rewind")]
    rewound = next(e["data"] for e in client.get(url + "/events").json()["events"] if e["kind"] == "workspace.rewound")
    assert (rewound["checkpoint"], rewound["turn"], rewound["before"]) == (1, 1, 3)
    # The rewind is itself undone by rewinding to the checkpoint taken just before it.
    assert client.post(url + "/rewind", json={"checkpoint": 3}).status_code == 200
    assert files() == {"a.py": "two\n", "b.py": "b\n"}
    assert client.post(url + "/rewind", json={"checkpoint": 1}).status_code == 200
    refs = git(["for-each-ref", "--format=%(refname)", "refs/vf/"], cwd=lo.repo).split()
    assert len(refs) == 5 and all(r.startswith(f"refs/vf/checkpoints/{row['id']}/") for r in refs)

    # A restore that fails midway is a 409 that names the checkpoint saved just before it.
    worker = client.app.state.sessions.live[row["id"]].ctx.worker
    real = worker.restore
    worker.restore = lambda *a: (_ for _ in ()).throw(lm.RestoreFailed("x"))
    failed = client.post(url + "/rewind", json={"checkpoint": 1})
    worker.restore = real
    assert failed.status_code == 409 and failed.json()["detail"]["code"] == "rewind_failed"
    assert "partly changed" in failed.json()["detail"]["detail"] and "checkpoint 6" in failed.json()["detail"]["detail"]
    worker.restore = lambda *a: (_ for _ in ()).throw(lm.RestoreRefused("x"))
    refused = client.post(url + "/rewind", json={"checkpoint": 1})
    worker.restore = real
    assert refused.status_code == 409 and "nothing was changed" in refused.json()["detail"]["detail"]
    assert [c["reason"] for c in checkpoints()][-2:] == ["before_rewind"] * 2

    # HEAD did not move: Keep commits the rewound files.
    assert client.post(url + "/end", json={"outcome": "keep"}).json()["outcome"] == "proposed"
    assert git(["show", row["branch"] + ":src/a.py"], cwd=lo.repo) == "one\n"
    assert "src/b.py" not in git(["ls-tree", "-r", "--name-only", row["branch"]], cwd=lo.repo)
    assert git(["for-each-ref", "refs/vf/"], cwd=lo.repo).strip() == ""
    assert client.post(url + "/rewind", json={"checkpoint": 1}).json()["detail"]["code"] == "state"
    assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 200


def png(color, size=(24, 16)):
    import base64
    import io

    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


def test_image_upload_link_send_and_refusals(workbench, lo, tmp_path):
    client, base, _ = workbench
    url, row = create(client, base)
    manager = client.app.state.sessions
    assert client.get(url).json()["images"] is True

    # Upload: 201 body, stored by SHA-256 beside the database and never inside the project.
    sent = client.post(url + "/attachments", json={"media_type": "image/png", "data": png((200, 0, 0)), "name": "shot.png"})
    assert sent.status_code == 201, sent.text
    one = sent.json()
    assert set(one) == {"attachment_id", "sha256", "media_type", "width", "height", "bytes"}
    assert (one["media_type"], one["width"], one["height"]) == ("image/jpeg", 24, 16)
    stored = tmp_path / "attachments" / (one["sha256"] + ".jpg")
    assert stored.is_file() and stored.stat().st_size == one["bytes"]
    assert not list(lo.repo.rglob("*.jpg")) and not list(lo.local.roots[lo.pid].rglob(one["sha256"] + "*"))
    uploaded = next(e for e in client.get(url + "/events").json()["events"] if e["kind"] == "attachment.uploaded")
    assert uploaded["data"] == dict(one, name="shot.png")

    # GET returns the stored bytes only inside the session that uploaded them.
    got = client.get(f"{url}/attachments/{one['attachment_id']}")
    assert got.content == stored.read_bytes() and got.headers["content-type"] == "image/jpeg"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["cache-control"] == "private, max-age=3600"
    other, _ = create(client, base)
    assert client.get(f"{other}/attachments/{one['attachment_id']}").status_code == 404
    assert client.get(f"{url}/attachments/unknown").status_code == 404

    # Refusals of the upload itself.
    bad = {"media_type": "image/jpeg", "data": png((0, 0, 0))}
    assert client.post(url + "/attachments", json=bad).json()["detail"]["code"] == "media_type_mismatch"
    notimage = {"media_type": "image/png", "data": "bm90IGFuIGltYWdl"}
    assert client.post(url + "/attachments", json=notimage).status_code == 422
    assert client.post(url + "/attachments", json={**bad, "extra": 1}).status_code == 422
    echoed = client.post(url + "/attachments", json={**bad, "name": "n" * 121, "extra": "PRIVATE-INPUT"})
    assert echoed.status_code == 422 and "PRIVATE-INPUT" not in echoed.text and "nnnnnnnnnn" not in echoed.text
    garbled = client.post(url + "/attachments", content=json.dumps(bad), headers={
        "content-type": "application/json", "content-length": "not-a-number"})
    assert garbled.status_code == 422 and garbled.json()["detail"]["code"] == "media_type_mismatch"  # no 500
    assert client.post(url + "/attachments", json={"media_type": "image/bmp", "data": "AA=="}).status_code == 422
    assert client.post(url + "/attachments", json={**bad, "media_type": "image/png", "name": "n" * 121}).status_code == 422
    assert client.post(url + "/attachments", json=bad, headers={"origin": "http://example.invalid"}).status_code == 403
    assert client.post(f"{base}/missing/attachments", json=bad).status_code == 404

    # Send: the adapter received exactly the stored bytes, and the events record it.
    assert client.post(url + "/messages", json={"text": "Look", "attachments": ["nope"]}).json()["detail"]["code"] \
        == "attachment_unknown"
    assert client.post(url + "/messages", json={"text": "Look", "attachments": [one["attachment_id"]] * 2}
                       ).json()["detail"]["code"] == "attachment_unknown"
    assert client.post(url + "/messages", json={"text": "Look", "attachments": ["a"] * 5}).status_code == 422
    assert not [e for e in client.get(url + "/events").json()["events"] if e["kind"] == "message.sent"]
    assert client.post(url + "/messages", json={"text": "Look", "attachments": [one["attachment_id"]]}
                       ).json()["outcome"] == "completed"
    assert manager.live[row["id"]].adapter.received == [(one["attachment_id"], "image/jpeg", stored.read_bytes())]
    events = client.get(url + "/events").json()["events"]
    assert next(e for e in events if e["kind"] == "message.sent")["data"] == dict(text="Look",
                                                                              attachments=[one["attachment_id"]])
    added = next(e for e in events if e["kind"] == "attachment.added")
    assert added["data"] == dict(attachment_id=one["attachment_id"], media_type="image/jpeg", sha256=one["sha256"])
    assert next(e["sequence"] for e in events if e["kind"] == "message.sent") < added["sequence"]
    # An attachment is sent once.
    again = client.post(url + "/messages", json={"text": "Again", "attachments": [one["attachment_id"]]})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "attachment_unknown"
    # A plain send still works and records no attachments.
    client.post(url + "/messages", json={"text": "Plain"})
    plain = [e for e in client.get(url + "/events").json()["events"] if e["kind"] == "message.sent"][-1]
    assert plain["data"] == dict(text="Plain", attachments=[])

    # The combined size limit refuses the whole send, and records and consumes nothing.
    import io
    import random

    from PIL import Image
    big = []
    for seed in (1, 2):
        rng = random.Random(seed)
        image = Image.new("RGB", (700, 700))
        image.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(490_000)])
        out = io.BytesIO()
        image.save(out, "PNG")
        import base64
        made = client.post(url + "/attachments", json={"media_type": "image/png",
                                                       "data": base64.b64encode(out.getvalue()).decode()}).json()
        assert 262_144 < made["bytes"] <= 512 * 1024
        big.append(made["attachment_id"])
    count = len(client.get(url + "/events").json()["events"])
    refused = client.post(url + "/messages", json={"text": "Too much", "attachments": big})
    assert refused.status_code == 413 and refused.json()["detail"]["code"] == "too_large"
    assert len(client.get(url + "/events").json()["events"]) == count

    # Ended sessions take no uploads.
    assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 200
    ended = client.post(url + "/attachments", json=bad | {"media_type": "image/png"})
    assert ended.status_code == 409 and ended.json()["detail"]["code"] == "state"
    assert client.get(url).json()["images"] is False


def test_images_unsupported_and_busy(workbench, monkeypatch):
    client, base, adapter = workbench
    adapter.script = [[{"hang": True}]]
    url, _ = create(client, base)
    body = {"media_type": "image/png", "data": png((1, 2, 3))}
    with hanging_sends(client, [url]) as (pool, sends):
        sends.append(pool.submit(client.post, url + "/messages", json={"text": "Wait"}))
        wait_for(lambda: client.get(url).json()["running"])
        busy = client.post(url + "/attachments", json=body)
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "busy"
    # An adapter without attach refuses upload and send, and the flag is false.
    adapter.script = [[{"say": "ok"}]]
    monkeypatch.setattr(adapter, "attach", None)
    other, _ = create(client, base)
    assert client.get(other).json()["images"] is False
    refused = client.post(other + "/attachments", json=body)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "images_unsupported"
    refused = client.post(other + "/messages", json={"text": "Look", "attachments": ["x"]})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "images_unsupported"
    assert client.post(other + "/messages", json={"text": "Plain"}).json()["outcome"] == "completed"


def test_an_image_counts_as_sent_only_when_the_adapter_received_it(workbench, monkeypatch):
    client, base, _ = workbench
    url, row = create(client, base)
    adapter = client.app.state.sessions.live[row["id"]].adapter
    one = client.post(url + "/attachments", json={"media_type": "image/png", "data": png((9, 9, 9))}).json()
    body = {"text": "Look", "attachments": [one["attachment_id"]]}

    def kinds():
        return [e["kind"] for e in client.get(url + "/events").json()["events"]]

    def sent():
        return [e["data"]["attachments"] for e in client.get(url + "/events").json()["events"] if e["kind"] == "message.sent"]

    with monkeypatch.context() as patched:
        patched.setattr(adapter, "attach", lambda *args: (_ for _ in ()).throw(RuntimeError("attach failed")))
        first = client.post(url + "/messages", json=body)
    assert first.status_code == 409 and first.json()["detail"]["code"] == "input"
    # Refused before the turn: nothing is recorded and the image was never handed over.
    assert sent() == [] and "turn.failed" not in kinds()
    assert "attachment.added" not in kinds() and adapter.received == [] and adapter.pending == []
    second = client.post(url + "/messages", json=body)  # the same id still sends
    assert second.status_code == 200 and second.json()["outcome"] == "completed"
    assert sent() == [[one["attachment_id"]]] and "attachment.added" in kinds()
    assert [i for i, _, _ in adapter.received] == [one["attachment_id"]]
    assert client.post(url + "/messages", json=body).json()["detail"]["code"] == "attachment_unknown"  # now sent once


def test_upload_holds_the_session_and_refuses_an_oversized_body(workbench, monkeypatch):
    client, base, _ = workbench
    url, row = create(client, base)
    manager = client.app.state.sessions
    during = {}

    def slow(sid, media_type, data, name):
        # While an upload runs, the session is reserved: a send or end is refused as busy.
        during["send"] = client.post(url + "/messages", json={"text": "Meanwhile"})
        during["end"] = client.post(url + "/end", json={"outcome": "discard"})
        return dict(attachment_id="x")

    monkeypatch.setattr(manager, "upload_image", slow)
    assert client.post(url + "/attachments", json={"media_type": "image/png", "data": png((1, 1, 1))}).status_code == 201
    assert [during[k].status_code for k in ("send", "end")] == [409, 409]
    assert [during[k].json()["detail"]["code"] for k in ("send", "end")] == ["busy", "busy"]
    monkeypatch.undo()
    # The reservation is released: the session is usable, and an oversized body is refused unparsed.
    huge = '{"media_type": "image/png", "data": "' + "A" * 7_000_000 + '"}'
    refused = client.post(url + "/attachments", content=huge, headers={"content-type": "application/json"})
    assert refused.status_code == 413 and refused.json()["detail"]["code"] == "too_large"
    assert client.post(url + "/messages", json={"text": "After"}).status_code == 200


class Budget:
    def __init__(self, units):
        self.units = units

    def take(self):
        if self.units <= 0:
            return False
        self.units -= 1
        return True


def test_a_failed_attach_spends_no_budget_and_no_budget_leaves_no_images(workbench, monkeypatch):
    client, base, _ = workbench
    url, row = create(client, base)
    manager = client.app.state.sessions
    adapter = manager.live[row["id"]].adapter
    monkeypatch.setattr(adapter, "real", True)  # the budget gate applies to real adapters only
    monkeypatch.setattr(manager, "budget", Budget(2))
    one = client.post(url + "/attachments", json={"media_type": "image/png", "data": png((9, 9, 9))}).json()
    body = {"text": "Look", "attachments": [one["attachment_id"]]}
    with monkeypatch.context() as patched:
        patched.setattr(adapter, "attach", lambda *args: (_ for _ in ()).throw(RuntimeError("attach failed")))
        assert client.post(url + "/messages", json=body).json()["detail"]["code"] == "input"
    assert manager.budget.units == 2  # no model was called, so nothing was spent
    with monkeypatch.context() as patched:
        def refuse_frame(ctx, text):
            raise ValueError("input too large")
        patched.setattr(adapter, "validate_turn_input", refuse_frame, raising=False)
        assert client.post(url + "/messages", json=body).json()["detail"]["code"] == "input"
    assert adapter.pending == [] and manager.budget.units == 2
    assert client.post(url + "/messages", json=body).json()["outcome"] == "completed"
    assert manager.budget.units == 1  # a normal send spends exactly one unit
    two = client.post(url + "/attachments", json={"media_type": "image/png", "data": png((8, 8, 8))}).json()
    manager.budget.units = 0
    refused = client.post(url + "/messages", json={"text": "Look", "attachments": [two["attachment_id"]]})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "budget"
    assert adapter.pending == [] and manager.budget.units == 0


def test_a_turn_that_fails_before_the_exchange_leaves_no_images_for_the_next_turn(workbench, monkeypatch):
    client, base, _ = workbench
    url, row = create(client, base)
    adapter = client.app.state.sessions.live[row["id"]].adapter
    one = client.post(url + "/attachments", json={"media_type": "image/png", "data": png((7, 7, 7))}).json()
    with monkeypatch.context() as patched:
        patched.setattr(adapter, "turn", lambda ctx, text: (_ for _ in ()).throw(RuntimeError("before the exchange")))
        failed = client.post(url + "/messages", json={"text": "Look", "attachments": [one["attachment_id"]]})
    assert failed.json()["outcome"] == "failed"
    assert [i for i, _, _ in adapter.received] == [one["attachment_id"]] and adapter.pending == []
    assert client.post(url + "/messages", json={"text": "Next"}).json()["outcome"] == "completed"
    assert adapter.pending == []


def test_missing_agent_cli_is_named_not_generic(workbench, monkeypatch):
    """A missing agent executable is reported as cli_missing with the fix; any other start fault keeps the generic code."""
    client, base, scripted = workbench

    def start(self, ctx):
        raise FileNotFoundError("claude executable not found")

    monkeypatch.setattr(scripted, "start", start)
    r = client.post(base, json={"provider": "mock", "mode": "ask"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "cli_missing"
    detail = r.json()["detail"]["detail"]
    assert "Claude was not found" in detail and "VF_CLAUDE_EXE" in detail and "npm ci --prefix tools" in detail

    def other(self, ctx):
        raise FileNotFoundError("some other file")

    monkeypatch.setattr(scripted, "start", other)
    r = client.post(base, json={"provider": "mock", "mode": "ask"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "start"


# ================================================================ T-FIX-1: rewind review fixes

def audit_rows(client, action):
    return [row for row in reversed(client.get("/api/audit", params=dict(limit=500)).json()) if row["action"] == action]


def two_turns(workbench, lo):
    client, base, adapter = workbench
    client.app.state.active[lo.pid] = lo.make(mode_ceiling="auto")
    adapter.script = [[edit("src/a.py", "one\n")], [edit("src/a.py", "two\n")]]
    url, row = create(client, base, mode="auto")
    for text in ("first", "second"):
        assert client.post(url + "/messages", json={"text": text}).json()["outcome"] == "completed"
    return client, url, row, lo.worktrees / lo.pid / row["id"]


def test_rewind_body_takes_only_a_plain_positive_integer(workbench, lo):
    client, url, row, wt = two_turns(workbench, lo)
    for bad in (True, "1", 1.0, 0, -1, None, [1], {"x": 1}):
        r = client.post(url + "/rewind", json={"checkpoint": bad})
        assert r.status_code == 422, bad
    assert (wt / "src/a.py").read_text() == "two\n"
    assert audit_rows(client, "workbench.rewind") == []


def test_rewind_success_and_failure_each_write_an_operator_audit_entry(workbench, lo, monkeypatch):
    client, url, row, wt = two_turns(workbench, lo)
    done = client.post(url + "/rewind", json={"checkpoint": 1})
    assert done.status_code == 200 and "audit_record_failed" not in done.json()
    [entry] = audit_rows(client, "workbench.rewind")
    assert (entry["actor"], entry["project_id"], entry["subject_type"], entry["subject_id"]) == (
        "local-operator", lo.pid, "session", row["id"])
    assert entry["data"] == dict(checkpoint=1, restored=1, removed=0, before=3, outcome="done")
    # A rewind that is refused, undone or fails part way is recorded too, saying whether files may have changed.
    worker = client.app.state.sessions.live[row["id"]].ctx.worker
    real = worker.restore
    for failure, changed in ((lm.RestoreRefused("nope"), "no"), (lm.RestoreUndone("x"), "no"), (lm.RestoreFailed("x"), "possibly")):
        worker.restore = lambda *a, failure=failure: (_ for _ in ()).throw(failure)
        failed = client.post(url + "/rewind", json={"checkpoint": 1})
        worker.restore = real
        assert failed.status_code == 409 and failed.json()["detail"]["code"] == "rewind_failed"
        assert audit_rows(client, "workbench.rewind_failed")[-1]["data"] == dict(
            checkpoint=1, code="rewind_failed", outcome="failed", files_changed=changed), failure
    assert len(audit_rows(client, "workbench.rewind_failed")) == 3 and len(audit_rows(client, "workbench.rewind")) == 1
    # The failures are also in the session's own timeline.
    warnings = [e["data"]["code"] for e in client.get(url + "/events").json()["events"] if e["kind"] == "session.warning"]
    assert warnings.count("rewind_failed") == 3
    # An unknown checkpoint never reached the files: no audit row for it.
    assert client.post(url + "/rewind", json={"checkpoint": 99}).status_code == 404
    assert len(audit_rows(client, "workbench.rewind_failed")) == 3
    # An audit failure is flagged, not raised: the rewind has happened.
    from backend.app import audit as audit_module

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic storage failure")

    monkeypatch.setattr(audit_module, "record", broken)
    flagged = client.post(url + "/rewind", json={"checkpoint": 2})
    assert flagged.status_code == 200 and flagged.json()["audit_record_failed"] is True


def test_rewind_over_a_protected_path_changes_nothing_and_is_audited(workbench, lo):
    client, base, adapter = workbench
    client.app.state.active[lo.pid] = lo.make(mode_ceiling="auto")
    adapter.script = [[edit("src/a.py", "one\n")], [edit("src/a.py", "two\n")]]
    url, row = create(client, base, mode="auto")
    wt = lo.worktrees / lo.pid / row["id"]
    assert client.post(url + "/messages", json={"text": "first"}).json()["outcome"] == "completed"
    (wt / "AGENTS.md").write_bytes(b"# changed by hand after the first checkpoint\n")
    assert client.post(url + "/messages", json={"text": "second"}).json()["outcome"] == "completed"
    state = (git(["ls-files", "-s"], cwd=wt), git(["rev-parse", "HEAD"], cwd=wt))
    refused = client.post(url + "/rewind", json={"checkpoint": 1})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "rewind_failed"
    assert "nothing was changed" in refused.json()["detail"]["detail"] and "AGENTS.md" in refused.json()["detail"]["detail"]
    assert (wt / "AGENTS.md").read_bytes() == b"# changed by hand after the first checkpoint\n"
    assert (wt / "src/a.py").read_text() == "two\n"
    assert (git(["ls-files", "-s"], cwd=wt), git(["rev-parse", "HEAD"], cwd=wt)) == state
    assert audit_rows(client, "workbench.rewind_failed")[-1]["data"]["files_changed"] == "no"
    # A path the operator's policy denies (the read-only *.toml class) refuses the same way.
    (wt / "AGENTS.md").write_bytes((lo.repo / "AGENTS.md").read_bytes())
    original = (wt / "pyproject.toml").read_bytes()
    (wt / "pyproject.toml").write_bytes(b"[project]\nname='edited by hand'\n")
    adapter.script = [[edit("src/a.py", "three\n")]]
    assert client.post(url + "/messages", json={"text": "third"}).json()["outcome"] == "completed"
    (wt / "pyproject.toml").write_bytes(b"[project]\nname='edited again'\n")
    denied = client.post(url + "/rewind", json={"checkpoint": 1})
    assert denied.status_code == 409 and "denied by the project policy" in denied.json()["detail"]["detail"]
    assert (wt / "pyproject.toml").read_bytes() == b"[project]\nname='edited again'\n" and original


@pytest.mark.parametrize("wrong_identity", ["branch", pytest.param(
    "junction", marks=pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows only"))])
def test_rewind_refuses_wrong_identity_before_saving_a_checkpoint(workbench, lo, wrong_identity):
    client, url, row, wt = two_turns(workbench, lo)
    refs = f"refs/vf/checkpoints/{row['id']}/"
    before = git(["for-each-ref", refs], cwd=lo.repo)
    index = wt / git(["rev-parse", "--git-path", "index"], cwd=wt).strip()
    original = index.read_bytes()
    if wrong_identity == "branch":
        git(["checkout", "-q", "-b", "other"], cwd=wt)
        original = index.read_bytes()
        r = client.post(url + "/rewind", json={"checkpoint": 1})
    else:
        import _winapi

        moved = wt.with_name(wt.name + "-moved")
        wt.rename(moved)
        _winapi.CreateJunction(str(moved), str(wt))
        try:
            r = client.post(url + "/rewind", json={"checkpoint": 1})
        finally:
            wt.rmdir()
            moved.rename(wt)
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "rewind_failed")
    assert audit_rows(client, "workbench.rewind_failed")[-1]["data"]["files_changed"] == "no"
    assert any(e["kind"] == "session.warning" and e["data"]["code"] == "rewind_failed"
               for e in client.get(url + "/events").json()["events"])
    assert index.read_bytes() == original
    assert git(["for-each-ref", refs], cwd=lo.repo) == before


def outstanding_provider(mode, release_after=None):
    """A provider whose write is still in flight when the tool-call limit stops the turn. It stops
    only when the manager lets its adapter see the cancellation (`mode == "stops"`), when it is
    aborted (`"abortable"`), or never (`"stuck"`)."""
    class Provider(MockAdapter):
        def __init__(self):
            super().__init__(())
            self.alive, self.stop, self.finished_write = False, threading.Event(), False

        def _process(self):
            self.alive = True
            self.stop.wait(30)
            time.sleep(0.3)  # the write it had started finishes before the process is gone
            self.finished_write = True
            self.alive = False

        def abort(self):
            self.stop.set()
            while self.alive:
                time.sleep(0.01)

        def turn(self, ctx, text):
            threading.Thread(target=self._process, daemon=True).start()
            while not self.alive:
                time.sleep(0.005)
            yield event("turn.started", turn_id="t")
            for n in range(3):  # the third call is over the limit of 2
                yield event("tool.started", call_id=str(n), tool="shell", summary="work")
            if mode == "stuck":
                while not self.stop.is_set():  # keeps talking and never finishes
                    yield event("message.delta", text=".")
                    time.sleep(0.02)
            if mode == "exhausted":
                return
            ctx.cancel.wait(5)
            if mode == "stops":
                self.stop.set()
                while self.alive:
                    time.sleep(0.01)
                ctx.worker.agent_write(ctx.ref, "src/late.py", "late write\n")
                yield event("file.changed", path="src/late.py", change="written")
            yield event("turn.interrupted", turn_id="t")

    return Provider()


@pytest.fixture
def limited(lo, monkeypatch):
    from backend.app import sessions

    monkeypatch.setattr(sessions, "SETTLE_SECONDS", 0.5, raising=False)
    created = []

    def start(mode):
        provider = outstanding_provider(mode)
        created.append(provider)
        manager = lo.manager(adapters={"mock": lambda: provider})
        spec = lo.make(mode_ceiling="auto", max_tool_calls=2)
        sid = lo.human(manager, "auto", spec=spec)
        seen = []
        real = lo.local.checkpoint

        def spy(ref, label):
            seen.append(provider.alive)  # is the provider still running when the files are snapshotted?
            return real(ref, label)

        monkeypatch.setattr(lo.local, "checkpoint", spy)
        return manager, sid, provider, seen

    yield start
    for provider in created:
        provider.stop.set()


def test_checkpoint_waits_until_the_provider_has_stopped_at_the_tool_call_limit(limited, lo):
    manager, sid, provider, seen = limited("stops")
    assert manager.send(sid, "go") == "failed"
    assert seen == [False], "the snapshot ran while the provider was still running"
    assert provider.finished_write and not provider.alive
    from backend.tests.test_runtime import events_of
    assert events_of(lo.engine, sid, "turn.failed")[-1]["error"] == "tool_call_limit"
    [late] = [e for e in events_of(lo.engine, sid, "file.changed") if e["path"] == "src/late.py"]
    assert late["change"] == "written"
    [checkpoint] = events_of(lo.engine, sid, "turn.checkpoint")
    assert git(["show", f"{checkpoint['tree']}:src/late.py"], cwd=lo.repo) == "late write\n"
    assert manager.rewind(sid, 1)["before"] == 2  # rewind works once the provider has stopped
    manager.end(sid, "discard")


def test_a_provider_that_will_not_stop_is_aborted_before_any_checkpoint(limited, lo):
    manager, sid, provider, seen = limited("stuck")
    assert manager.send(sid, "go") == "failed"
    assert provider.alive is False and seen == [False]  # aborted, then checkpointed
    manager.end(sid, "discard")


@pytest.mark.parametrize("mode", ["stuck", "exhausted"])
def test_without_a_way_to_stop_it_checkpoints_and_rewind_stay_blocked(limited, lo, mode):
    manager, sid, provider, seen = limited(mode)
    provider.abort = None  # an adapter that cannot be stopped from outside
    assert manager.send(sid, "go") == "failed"
    assert seen == [] and provider.alive, "no snapshot while the provider may still be writing"
    from backend.tests.test_runtime import events_of
    assert events_of(lo.engine, sid, "turn.checkpoint") == []
    assert [e["code"] for e in events_of(lo.engine, sid, "session.warning")].count("checkpoint_failed") == 1
    with pytest.raises(SessionError) as info:
        manager.rewind(sid, 1)
    assert info.value.code == "provider_running"
    manager.end(sid, "discard")


def test_a_refused_worktree_check_gives_a_specific_checkpoint_warning(lo, monkeypatch):
    """T-FIX-3 N3: verify_worktree refusing is not the generic Git failure."""
    from backend.tests.test_runtime import events_of
    manager = lo.manager()
    sid = lo.human(manager, "auto")
    live = manager.live[sid]
    real = lo.local.checkpoint

    def refuse(ref, label):
        raise lm.RestoreRefused("the worktree is missing or is a link")

    monkeypatch.setattr(lo.local, "checkpoint", refuse)
    assert manager.snapshot(sid, live, "turn_end") is None
    [warning] = events_of(lo.engine, sid, "session.warning")
    assert warning["code"] == "checkpoint_refused"
    assert "missing or is a link" in warning["text"] and "could not be checkpointed" not in warning["text"]
    monkeypatch.setattr(lo.local, "checkpoint", lambda ref, label: (_ for _ in ()).throw(GitError("x")))
    assert manager.snapshot(sid, live, "turn_end") is None
    assert [e["code"] for e in events_of(lo.engine, sid, "session.warning")] == ["checkpoint_refused", "checkpoint_failed"]
    monkeypatch.setattr(lo.local, "checkpoint", real)
    manager.end(sid, "discard")


class FakeCodexProcess:
    """A scripted app-server: just enough replies for CodexAdapter to start a thread and run turns."""

    def __init__(self):
        self.sent, self.queue, self.turns, self.status = [], [], 0, "completed"

    def send(self, line):
        message = json.loads(line)
        self.sent.append(message)
        method, params = message.get("method"), message.get("params")
        if method == "initialize":
            result = dict(userAgent="codex/0.178.0")
        elif method == "thread/start":
            result = dict(cwd=params["cwd"], approvalPolicy=params["approvalPolicy"], approvalsReviewer="user",
                          sandbox=dict(type="workspaceWrite"), model="fixture",
                          thread=dict(id="synthetic-thread", cliVersion="0.178.0"))
        elif method == "turn/start":
            self.turns += 1
            result = dict(turn=dict(id=f"t{self.turns}", status="inProgress"))
        else:
            return
        self.queue.append(json.dumps(dict(id=message["id"], result=result)))
        if method == "turn/start":
            self.queue.append(json.dumps(dict(method="turn/completed", params=dict(
                threadId="synthetic-thread", turn=dict(id=f"t{self.turns}", status=self.status)))))

    def lines(self, cancel, deadline):
        while self.queue:
            yield self.queue.pop(0)

    def poll(self):
        return None

    def finish(self):
        return 0

    def kill(self):
        pass


class FakeCodex(CodexAdapter):
    """The real adapter, including its input preflight, over the scripted process."""

    def launch(self, ctx, argv):
        self.process = FakeCodexProcess()

    @classmethod
    def list_models(cls):
        return ()

    @classmethod
    def model_catalog_pending(cls):
        return False


def test_an_unsendable_message_is_refused_before_the_turn_and_loses_nothing(lo, monkeypatch):
    spec = lo.make(mode_ceiling="ask")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setattr(main, "catalog", lambda: [spec])
    app = main.create(lo.engine, {}, adapters={"mock": FakeCodex}, local_worker=lo.local)
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as client:
        url, row = create(client, f"/api/projects/{lo.pid}/sessions")
        manager, sid = client.app.state.sessions, row["id"]
        live = manager.live[sid]
        adapter, process = live.adapter, live.adapter.process
        monkeypatch.setattr(manager, "budget", Budget(3))
        one = client.post(url + "/attachments", json={"media_type": "image/png", "data": png((5, 5, 5))}).json()
        oversized = {"text": "\U0001F600" * 90_000, "attachments": [one["attachment_id"]]}

        def untouched():
            assert manager.row(sid).turns == 0 and manager.budget.units == 3 and not process.turns
            assert adapter.images == [] and live.failed_turn is False
            assert not {"message.sent", "turn.failed"} & set(kinds_of(lo.engine, sid))

        refused = client.post(url + "/messages", json=oversized)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "message_too_large"
        detail = refused.json()["detail"]["detail"]
        assert "too large" in detail and "Shorten" in detail and "fewer images" in detail
        untouched()

        # A database error before the turn starts must not leave the images queued either.
        for name in ("_update", "_scope"):
            with monkeypatch.context() as patched:
                patched.setattr(manager, name, lambda *a, **k: (_ for _ in ()).throw(OSError("synthetic")))
                with pytest.raises(OSError):
                    manager.send(sid, "Look", [one["attachment_id"]])
            assert adapter.images == [] and live.failed_turn is False
        monkeypatch.setattr(manager, "budget", Budget(3))
        with Session(lo.engine) as s, s.begin():
            s.get(db.AgentSession, sid).turns = 0

        # The same image can be sent again with a message that fits.
        sent = client.post(url + "/messages", json={"text": "Look", "attachments": [one["attachment_id"]]})
        assert sent.json()["outcome"] == "completed"
        turn = next(m for m in process.sent if m.get("method") == "turn/start")
        assert [i["type"] for i in turn["params"]["input"]] == ["text", "image"]

        # A real adapter failure still blocks Keep.
        process.status = "failed"
        assert client.post(url + "/messages", json={"text": "Again"}).json()["outcome"] == "failed"
        assert live.failed_turn is True


def kinds_of(engine, sid):
    with Session(engine) as s:
        return [e.kind for e in s.scalars(select(db.SessionEvent).filter_by(session_id=sid))]
