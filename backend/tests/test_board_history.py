"""T-DIR-6a: where an item came from and its versions across turns and sessions.

Reuses the T-DIR-4 rig (one app, one database, one synthetic Git repository; checkpoints are made with
the real `snapshot` and recorded as events). No model, no worker. History shows ids, turns and prompts
only: the `/files` route stays the one way to read file contents."""
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import boards
from backend.app import database as db
from backend.tests.test_board_auto import PNG, post_turn, put, rig, record  # noqa: F401  (rig is the fixture)


def history(rig, sid, item_id, **kw):
    return rig.client.get(f"/api/projects/{rig.pid}/sessions/{sid}/board/items/{item_id}/history", **kw)


def item(rig, sid, *, path=None, title=None):
    for i in rig.board(sid)["items"]:
        if (path and i["source"].get("path") == path and i["origin"] == "auto") or (title and i["title"] == title):
            return i
    raise AssertionError(f"no item {path or title}")


def short(v):
    return [(x["status"], x["turn"], x["prompt"], x["current"]) for x in v["versions"]]


def test_added_changed_deleted_readded_and_current(rig):
    sid = rig.session(rig.start)
    t1 = rig.turn(sid, 1, "make it", {"h/f.md": "one\n"})
    t2 = rig.turn(sid, 2, "change it", {"h/f.md": "two\n"})
    t3 = rig.turn(sid, 3, "remove it", {"h/f.md": None})
    t4 = rig.turn(sid, 4, "bring it back", {"h/f.md": "one again\n"})
    rig.turn(sid, 5, "unrelated", {"other.txt": "x\n"})  # does not change h/f.md: no version
    card = item(rig, sid, path="h/f.md")
    body = history(rig, sid, card["id"]).json()
    assert body["item_id"] == card["id"] and body["path"] == "h/f.md" and body["truncated"] is False
    assert short(body) == [("added", 4, "bring it back", True), ("deleted", 3, "remove it", False),
                           ("changed", 2, "change it", False), ("added", 1, "make it", False)]
    v = body["versions"]
    assert [(x["revision"], x["previous"]) for x in v] == [(t4, None), (t3, t2), (t2, t1), (t1, None)]
    assert all(x["at"] for x in v) and body["other_sessions"] == []
    assert body["origin"]["by"] == "auto" and body["origin"]["turn"] == 4 and body["origin"]["at"]


def test_session_start_version_and_current(rig):
    sid = rig.session(rig.start)
    rig.turn(sid, 1, "touch other", {"other.txt": "y\n"})
    t2 = rig.turn(sid, 2, "edit keep", {"keep.py": "print('keep2')\n"})
    body = history(rig, sid, item(rig, sid, path="keep.py")["id"]).json()
    assert [(x["status"], x["turn"], x["previous"], x["current"]) for x in body["versions"]] == [
        ("changed", 2, rig.start, True), ("start", None, None, False)]
    assert body["versions"][1]["revision"] == rig.start and body["versions"][0]["revision"] == t2
    assert body["versions"][1]["prompt"] is None and body["versions"][1]["at"] is None


def test_compare_item_uses_after(rig):
    sid = rig.session(rig.start)
    rig.turn(sid, 1, "first", {"c/a.md": "a\n"})
    t2 = post_turn(rig, sid, 2, "second", {"c/a.md": "b\n"}, [
        dict(tool="show_comparison", title="Cmp", before="c/a.md", after="c/a.md"),
        dict(tool="show_on_board", title="Words", text="hello"),
        dict(tool="show_on_board", title="Secret", path="c/a.md")])
    cmp = item(rig, sid, title="Cmp")
    body = history(rig, sid, cmp["id"]).json()
    assert body["path"] == "c/a.md" and body["origin"] == dict(by="agent", turn=2, prompt="second", at=body["origin"]["at"])
    assert short(body) == [("changed", 2, "second", True), ("added", 1, "first", False)]
    assert body["versions"][0]["revision"] == t2


def test_notes_uploads_and_posts_are_origin_only(rig):
    sid = rig.session(rig.start)
    base = f"/api/projects/{rig.pid}/sessions/{sid}/board"
    made = rig.client.post(f"{base}/items", json=dict(kind="note", title="Mine", content=dict(text="hi"), x=0, y=0,
                                                      width=300, height=200, source=dict(turn=None, prompt=None, path=None, revision=None)))
    assert made.status_code == 201, made.text
    up = rig.client.post(f"{base}/uploads", files={"file": ("n.txt", b"plain text")})
    assert up.status_code == 201, up.text
    post_turn(rig, sid, 1, "say it", {"a.txt": "a\n"}, [dict(tool="show_on_board", title="Said", text="words")])
    for found, by in ((made.json(), "human"), (up.json(), "human"), (item(rig, sid, title="Said"), "agent")):
        body = history(rig, sid, found["id"]).json()
        assert body["path"] is None and body["versions"] == [] and body["other_sessions"] == []
        assert body["origin"]["by"] == by and body["origin"]["at"]
    said = history(rig, sid, item(rig, sid, title="Said")["id"]).json()["origin"]
    assert (said["turn"], said["prompt"]) == (1, "say it")


def test_protected_and_unsafe_paths_reveal_nothing(rig):
    sid = rig.session(rig.start)
    rig.turn(sid, 1, "secrets", {".env": "S=1\n", "ok.md": "ok\n"})
    other = rig.session(rig.start)
    rig.turn(other, 1, "also", {".env": "S=2\n"})
    with Session(rig.engine) as s, s.begin():
        ids = []
        for n, path in enumerate((".env", "../escape.md", "a/./b.md", "dir\\x.md", "x\ny.md", "src/.git/config")):
            row = db.BoardItem(session_id=sid, kind="document", title=f"bad{n}", origin="human",
                               source=dict(turn=1, prompt="p", path=path, revision=None),
                               content=dict(path=path, revision=rig.start, previous=None), x=0, y=0, width=1, height=1,
                               z=n, hidden=False)
            s.add(row)
            s.flush()
            ids.append(row.id)
    for rid in ids:
        r = history(rig, sid, rid)
        assert r.status_code == 200
        body = r.json()
        assert body["path"] is None and body["versions"] == [] and body["other_sessions"] == []
        assert ".env" not in r.text and "escape" not in r.text


def test_404_and_guard(rig):
    a, b = rig.session(rig.start), rig.session(rig.start)
    rig.turn(a, 1, "x", {"g.md": "g\n"})
    mine = item(rig, a, path="g.md")["id"]
    assert history(rig, a, mine).status_code == 200
    assert history(rig, a, "nope").status_code == 404
    assert history(rig, b, mine).status_code == 404  # another session's item
    assert history(rig, "nope", mine).status_code == 404
    assert rig.client.get(f"/api/projects/nope/sessions/{a}/board/items/{mine}/history").status_code == 404
    assert history(rig, a, mine, headers={"x-void-foundry": ""}).status_code == 403
    assert history(rig, a, mine, headers={"origin": "http://evil.test"}).status_code == 403


def test_other_sessions_list_only_their_changing_turns(rig):
    older = rig.session(rig.start)
    rig.turn(older, 1, "older adds", {"shared/s.md": "o\n"})
    rig.turn(older, 2, "older unrelated", {"zz.txt": "z\n"})
    rig.turn(older, 3, "older edits", {"shared/s.md": "o2\n"})
    never = rig.session(rig.start)
    rig.turn(never, 1, "never touched it", {"zz2.txt": "z\n"})
    newer = rig.session(rig.start)
    rig.turn(newer, 1, "newer adds", {"shared/s.md": "n\n"})
    rig.turn(newer, 2, "newer deletes", {"shared/s.md": None})
    empty = rig.session(rig.start)  # no checkpoint at all
    mine = rig.session(rig.start)
    rig.turn(mine, 1, "mine", {"shared/s.md": "m\n"})
    body = history(rig, mine, item(rig, mine, path="shared/s.md")["id"]).json()
    got = [(o["session_id"], o["provider"], [(c["turn"], c["prompt"], c["status"]) for c in o["changes"]])
           for o in body["other_sessions"]]
    assert got == [(newer, "mock", [(2, "newer deletes", "deleted"), (1, "newer adds", "added")]),
                   (older, "mock", [(3, "older edits", "changed"), (1, "older adds", "added")])]
    assert all("model" in o and o["started_at"] for o in body["other_sessions"])
    assert never not in str(body) and empty not in str(body) and mine not in str(body["other_sessions"])
    assert "revision" not in body["other_sessions"][0]["changes"][0]  # no way to read their contents from here


def test_caps_missing_objects_and_truncation(rig):
    t1 = rig.turn(rig.session(rig.start), 1, "seed", {"cap/c.md": "1\n"})
    t2 = rig.turn(rig.session(rig.start), 1, "seed", {"cap/c.md": "2\n"})
    # 205 checkpoints alternating between two real trees: the last 200 are read, each one a change
    long = rig.session(rig.start)
    for n in range(1, 206):
        rig.event(long, "message.sent", text=f"p{n}", attachments=[])
        rig.event(long, "turn.checkpoint", checkpoint=n, turn=n, tree=(t1, t2)[n % 2], files=1, reason="turn_end")
    mine = rig.session(rig.start)
    rig.turn(mine, 1, "mine", {"cap/c.md": "3\n"})
    card = item(rig, mine, path="cap/c.md")["id"]
    body = history(rig, mine, card).json()
    assert body["truncated"] is True
    changes = next(o for o in body["other_sessions"] if o["session_id"] == long)["changes"]
    assert len(changes) == 20 and changes[0]["turn"] == 205  # newest first, cut at 20 changes
    # the 200-checkpoint cap on the session itself
    with Session(rig.engine) as s:
        assert len(boards.checkpoints(s, long)) == 205
    own = history(rig, long, history_item(rig, long)).json()
    assert own["truncated"] is True and len(own["versions"]) == 200 and own["versions"][0]["turn"] == 205
    # a checkpoint whose tree object does not exist: that session is skipped, the route still answers
    ghost = rig.session(rig.start)
    rig.event(ghost, "turn.checkpoint", checkpoint=1, turn=1, tree="2" * 40, files=1, reason="turn_end")
    ids = [o["session_id"] for o in history(rig, mine, card).json()["other_sessions"]]
    assert long in ids and ghost not in ids
    # more than 20 other sessions: only the newest 20 are looked at
    for _ in range(22):
        s2 = rig.session(rig.start)
        rig.event(s2, "turn.checkpoint", checkpoint=1, turn=1, tree=t2, files=1, reason="turn_end")
    big = history(rig, mine, card).json()
    assert len(big["other_sessions"]) <= 20 and big["truncated"] is True


def history_item(rig, sid):
    """A card on `sid`'s board for cap/c.md, made by hand (the session's trees are not its own files)."""
    with Session(rig.engine) as s, s.begin():
        row = db.BoardItem(session_id=sid, kind="document", title="cap", origin="auto", auto_key="cap/c.md",
                           source=dict(turn=1, prompt="p", path="cap/c.md", revision=None),
                           content=dict(path="cap/c.md", revision="1" * 40, previous=None), x=0, y=0, width=1,
                           height=1, z=0, hidden=False)
        s.add(row)
        s.flush()
        return row.id


def test_fifty_turns_answer_quickly(rig):
    sid = rig.session(rig.start)
    for n in range(1, 51):
        rig.turn(sid, n, f"turn {n}", {"big/f.md": f"v{n}\n", f"big/other{n}.txt": "x\n"})
    other = rig.session(rig.start)
    for n in range(1, 51):
        rig.turn(other, n, f"o{n}", {"big/f.md": f"o{n}\n"})
    card = item(rig, sid, path="big/f.md")["id"]
    started = time.perf_counter()
    r = history(rig, sid, card)
    took = time.perf_counter() - started
    print(f"history for 50 turns plus one other 50-turn session: {took:.3f}s")
    body = r.json()
    assert len(body["versions"]) == 50 and len(body["other_sessions"]) == 1
    assert len(body["other_sessions"][0]["changes"]) == 20 and body["truncated"] is True
    assert took < 3.0


def test_window_cut_seeds_from_the_checkpoint_before_it(rig):
    t1 = rig.turn(rig.session(rig.start), 1, "seed", {"win/w.md": "1\n"})
    t2 = rig.turn(rig.session(rig.start), 1, "seed", {"win/w.md": "2\n"})
    # 205 checkpoints; the file changes only at checkpoint 3 (t1 -> t2 before that, then constant), so the
    # window (checkpoints 6..205) holds no change and must not invent one at its first checkpoint
    long = rig.session(rig.start)
    for n in range(1, 206):
        rig.event(long, "message.sent", text=f"p{n}", attachments=[])
        rig.event(long, "turn.checkpoint", checkpoint=n, turn=n, tree=t1 if n < 3 else t2, files=1, reason="turn_end")
    with Session(rig.engine) as s, s.begin():
        row = db.BoardItem(session_id=long, kind="document", title="w", origin="auto", auto_key="win/w.md",
                           source=dict(turn=3, prompt="p3", path="win/w.md", revision=t2),
                           content=dict(path="win/w.md", revision=t2, previous=None), x=0, y=0, width=1, height=1,
                           z=0, hidden=False)
        s.add(row)
        s.flush()
        rid = row.id
    body = history(rig, long, rid).json()
    assert body["truncated"] is True and body["versions"] == []  # no start entry, no spurious change
    # the same holds for another session of the project
    mine = rig.session(rig.start)
    rig.turn(mine, 1, "mine", {"win/w.md": "3\n"})
    others = history(rig, mine, item(rig, mine, path="win/w.md")["id"]).json()["other_sessions"]
    assert long not in [o["session_id"] for o in others]


def test_current_falls_back_to_newest_and_missing_start_tree_baseline(rig):
    sid = rig.session(rig.start)
    rig.turn(sid, 1, "one", {"fb/f.md": "1\n"})
    rig.turn(sid, 2, "two", {"fb/f.md": "2\n"})
    card = item(rig, sid, path="fb/f.md")["id"]
    with Session(rig.engine) as s, s.begin():  # a card whose revision is not one of the versions
        s.get(db.BoardItem, card).content = dict(path="fb/f.md", revision=rig.start, previous=None)
    body = history(rig, sid, card).json()
    assert [(v["status"], v["current"]) for v in body["versions"]] == [("changed", True), ("added", False)]
    # no start tree: the file already there at the first checkpoint is that checkpoint's "start", not an "added"
    nostart = rig.session(None)
    rig.turn(nostart, 1, "first", {"ns/n.md": "a\n"})
    rig.turn(nostart, 2, "second", {"ns/n.md": "b\n"})
    rig.turn(nostart, 3, "third", {"ns/n.md": None})
    body = history(rig, nostart, item(rig, nostart, path="ns/n.md")["id"]).json()
    assert [(v["status"], v["turn"], v["prompt"]) for v in body["versions"]] == [
        ("deleted", 3, "third"), ("changed", 2, "second"), ("start", 1, "first")]
    assert body["versions"][2]["previous"] is None and body["versions"][1]["previous"] == body["versions"][2]["revision"]


def test_note_text_edit(rig):
    """A person edits a note's text: notes only, 20000 characters at most, the derived title follows, and history shows it."""
    sid = rig.session(rig.start)
    base = f"/api/projects/{rig.pid}/sessions/{sid}/board"
    new = lambda title, text: rig.client.post(f"{base}/items", json=dict(  # noqa: E731
        kind="note", title=title, content=dict(text=text), x=0, y=0, width=300, height=200))
    plain = new("first line", "first line\nmore").json()
    named = new("My own title", "body").json()
    code = rig.client.post(f"{base}/items", json=dict(kind="code", title="c", content=dict(text="x=1"), x=0, y=0, width=300, height=200)).json()
    patch = lambda i, body: rig.client.patch(f"{base}/items/{i}", json=body)  # noqa: E731
    assert history(rig, sid, plain["id"]).json().get("edited") is None
    done = patch(plain["id"], dict(text="changed line\nmore"))
    assert done.status_code == 200, done.text
    assert done.json()["content"]["text"] == "changed line\nmore" and done.json()["title"] == "changed line"
    assert patch(named["id"], dict(text="other")).json()["title"] == "My own title"  # a title the person chose stays
    assert patch(plain["id"], dict(text="x" * 20_000)).status_code == 200
    assert patch(plain["id"], dict(text="x" * 20_001)).status_code == 422
    assert patch(code["id"], dict(text="y=2")).status_code == 422
    assert patch(plain["id"], dict(text=None)).status_code == 422
    assert rig.client.get(f"{base}").json()["items"][0]["content"]["text"] == "x" * 20_000
    edited = history(rig, sid, plain["id"]).json()["edited"]
    assert edited["by"] == "human" and edited["count"] == 2 and edited["at"]
    assert history(rig, sid, code["id"]).json().get("edited") is None
    for invalid in ("", " \t\n"):
        assert patch(plain["id"], dict(text=invalid)).status_code == 422
    assert history(rig, sid, plain["id"]).json()["edited"] == edited

    for content in (dict(path="keep.py", revision=rig.start), dict(upload="f" * 64)):
        file_note = new("File note", "body").json()
        with Session(rig.engine) as s, s.begin():
            s.get(db.BoardItem, file_note["id"]).content = content
        assert patch(file_note["id"], dict(text="replacement", title="Replacement")).status_code == 422
        renamed = patch(file_note["id"], dict(title="New title"))
        assert renamed.status_code == 200
        assert renamed.json()["title"] == "New title" and renamed.json()["content"] == content
        assert history(rig, sid, file_note["id"]).json().get("edited") is None
