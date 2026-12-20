"""T-DIR-4a: automatic board items from checkpoints, and serving the files and diffs behind them.

Loaded once and run in order (docs/TESTING.md rule 4): one app, one database and one synthetic Git
repository at module scope. Checkpoints are made with the real `snapshot` helper on the repository's
own folder (the same tree-building a worktree uses) and recorded as `turn.checkpoint` events. No
model, no worker, no session manager."""
import subprocess
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app import boards, local
from backend.app import database as db
from backend.app.gitsafe import git
from backend.app.local import IDENTITY, snapshot
from backend.app.main import create
from backend.app.providers import Mock
from backend.tests.conftest import schema_copy
from backend.tests.test_orchestration import HEADERS

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
GLB = b"glTF\x02\x00\x00\x00" + bytes(40)


def put(repo, files):
    for name, data in files.items():
        path = repo / name
        if data is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())


class Rig:
    def __init__(self, client, engine, pid, repo):
        self.client, self.engine, self.pid, self.repo = client, engine, pid, repo

    def session(self, start_tree):
        git(["reset", "-q", "--hard"], cwd=self.repo)  # every session starts from the base files
        git(["clean", "-qfdx"], cwd=self.repo)
        with Session(self.engine) as s, s.begin():
            row = db.AgentSession(project_id=self.pid, driver="human", provider="mock", mode="edit", state="active",
                                  base_revision=self.base, policy_hash="p", start_tree=start_tree)
            s.add(row)
            s.flush()
            return row.id

    def event(self, sid, kind, **data):
        with Session(self.engine) as s, s.begin():
            last = s.scalar(select(func.max(db.SessionEvent.sequence)).filter_by(session_id=sid)) or 0
            s.add(db.SessionEvent(session_id=sid, sequence=last + 1, kind=kind, data=data))

    def turn(self, sid, number, prompt, files):
        """The agent's turn: its prompt, its edits to the folder, then the checkpoint after it."""
        self.event(sid, "message.sent", text=prompt, attachments=[])
        put(self.repo, files)
        tree = snapshot(self.repo, sid, number)
        self.event(sid, "turn.checkpoint", checkpoint=number, turn=number, tree=tree, files=len(files),
                   reason="turn_end")
        return tree

    def board(self, sid):
        r = self.client.get(f"/api/projects/{self.pid}/sessions/{sid}/board")
        assert r.status_code == 200, r.text
        return r.json()

    def get(self, sid, tail, **params):
        return self.client.get(f"/api/projects/{self.pid}/sessions/{sid}/files{tail}", params=params)


@pytest.fixture(scope="module")
def rig(schema_template, tmp_path_factory):
    base = tmp_path_factory.mktemp("board-auto")
    repo = base / "repo"
    repo.mkdir()
    git(["init", "-q", "--template=", "-b", "main"], cwd=repo)
    put(repo, {"keep.py": "print('keep')\n", "old.txt": "old text\n"})
    git([*IDENTITY, "add", "-A"], cwd=repo)
    git([*IDENTITY, "commit", "-q", "--no-verify", "-m", "base"], cwd=repo)
    engine = schema_copy(schema_template, base / "board.db")
    with TestClient(create(engine, {"mock": Mock()}), base_url="http://localhost", headers=HEADERS) as client:
        with Session(engine) as s:
            pid = s.scalar(select(db.Project.id))
        spec = client.app.state.active[pid]
        client.app.state.active[pid] = spec.model_copy(update=dict(root=repo))  # the project's repository
        made = Rig(client, engine, pid, repo)
        made.base = git(["rev-parse", "HEAD"], cwd=repo).strip()
        made.start = git(["rev-parse", "HEAD^{tree}"], cwd=repo).strip()
        yield made
    engine.dispose()


TURN1 = {"art/sword.png": PNG, "models/sword.glb": GLB, "src/main.py": "print(1)\n", "my notes.md": "# Notes\n",
         "icon.svg": "<svg onload='alert(1)'/>", "data.bin": b"\x00\x01", ".env": "SECRET=1\n", "deploy.ps1": "x\n"}
TURN2 = {"src/main.py": "print(2)\n", "my notes.md": "# Notes 2\n", "old.txt": None, "docs/more.md": "more\n",
         "art/sword.png": PNG + b"!"}


@pytest.fixture(scope="module")
def story(rig):
    """A session with two checkpoints, never read as a board: the files and diffs are served from it."""
    sid = rig.session(rig.start)
    t1 = rig.turn(sid, 1, "make a sword", TURN1)
    return sid, t1, rig.turn(sid, 2, "tweak it", TURN2)


def test_items_appear_update_and_keep_their_place(rig):
    c, engine = rig.client, rig.engine
    sid = rig.session(rig.start)
    assert rig.board(sid)["items"] == []  # nothing to derive yet

    t1 = rig.turn(sid, 1, "make a sword " + "x" * 3000, TURN1)
    first = rig.board(sid)
    by_path = {i["source"]["path"]: i for i in first["items"]}
    # supported kinds only; protected paths and unknown extensions never become cards
    assert {p: i["kind"] for p, i in by_path.items()} == {
        "art/sword.png": "image", "models/sword.glb": "model", "src/main.py": "code", "my notes.md": "document",
        "icon.svg": "code"}
    sword = by_path["models/sword.glb"]
    assert sword["origin"] == "auto" and sword["title"] == "sword.glb" and sword["hidden"] is False
    assert sword["content"] == dict(path="models/sword.glb", revision=t1, previous=None, deleted=False)
    assert sword["source"]["turn"] == 1 and sword["source"]["revision"] == t1
    assert sword["source"]["prompt"] == ("make a sword " + "x" * 3000)[:2000]
    # one column for the turn, stacked in path order; images and models 360 wide, the rest 400, all 300 high
    order = sorted(by_path)
    assert [by_path[p]["y"] for p in order] == [i * 324.0 for i in range(len(order))]
    assert {by_path[p]["x"] for p in order} == {0.0}
    assert by_path["art/sword.png"]["width"] == 360 and by_path["models/sword.glb"]["width"] == 360
    assert by_path["src/main.py"]["width"] == 400 and by_path["my notes.md"]["height"] == 300
    with Session(engine) as s:
        assert s.scalar(select(db.SessionBoard.auto_checkpoint).filter_by(session_id=sid)) == 1
    assert rig.board(sid)["items"] == first["items"]  # reading again changes nothing

    # the first scene save still works on a board row made by automatic items (revision 0)
    r = c.put(f"/api/projects/{rig.pid}/sessions/{sid}/board/scene", json=dict(scene=[{"id": "a"}], revision=0))
    assert r.status_code == 200 and r.json() == dict(revision=1)
    assert c.put(f"/api/projects/{rig.pid}/sessions/{sid}/board/scene",
                 json=dict(scene=[], revision=0)).status_code == 409

    # the human moves a card and hides another; clients still cannot make file-backed items
    item_url = lambda i: f"/api/projects/{rig.pid}/sessions/{sid}/board/items/{i['id']}"  # noqa: E731
    main = by_path["src/main.py"]
    assert c.patch(item_url(main), json=dict(x=900, y=-50, width=500, height=250)).status_code == 200
    assert c.patch(item_url(by_path["my notes.md"]), json=dict(hidden=True)).status_code == 200
    r = c.post(f"/api/projects/{rig.pid}/sessions/{sid}/board/items", json=dict(
        kind="image", title="x", content=dict(path="a.png", revision=t1), x=0, y=0, width=100, height=100))
    assert r.status_code == 422

    t2 = rig.turn(sid, 2, "tweak it", TURN2)
    second = rig.board(sid)
    by_path2 = {i["source"]["path"]: i for i in second["items"]}
    assert len(second["items"]) == len(first["items"]) + 1  # docs/more.md
    moved = by_path2["src/main.py"]
    assert moved["id"] == main["id"] and (moved["x"], moved["y"], moved["width"], moved["height"]) == (900, -50, 500, 250)
    assert moved["content"] == dict(path="src/main.py", revision=t2, previous=t1, deleted=False)
    assert moved["source"]["turn"] == 2 and moved["source"]["prompt"] == "tweak it"
    assert by_path2["my notes.md"]["hidden"] is True  # a card the human hid stays hidden...
    assert by_path2["my notes.md"]["content"]["revision"] == t2  # ...but is kept current
    assert by_path2["art/sword.png"]["id"] == by_path["art/sword.png"]["id"]
    assert "old.txt" not in by_path2  # deleted, and never had a card: none is made
    more = by_path2["docs/more.md"]
    # the new column starts to the right of every existing card (the moved one reaches x = 1400)
    assert (more["x"], more["y"]) == (1424, 0)
    with Session(engine) as s:
        assert s.scalar(select(db.SessionBoard.auto_checkpoint).filter_by(session_id=sid)) == 2
        keys = s.scalars(select(db.BoardItem.auto_key).filter_by(session_id=sid)).all()
        assert len(keys) == len(set(keys)) == 6


    # a deleted file that has a card keeps it, marked deleted
    t3 = rig.turn(sid, 3, "remove it", {"docs/more.md": None})
    gone = {i["source"]["path"]: i for i in rig.board(sid)["items"]}["docs/more.md"]
    assert gone["id"] == more["id"] and (gone["x"], gone["y"]) == (1424, 0)
    assert gone["content"] == dict(path="docs/more.md", revision=t3, previous=t2, deleted=True)


def test_two_readers_make_no_duplicates(rig):
    sid = rig.session(rig.start)
    rig.turn(sid, 1, "one", {f"gen/f{i}.py": f"{i}\n" for i in range(6)})
    rig.turn(sid, 2, "two", {f"gen/g{i}.py": f"{i}\n" for i in range(6)})
    gate, results = threading.Barrier(4), []

    def read():
        gate.wait()
        results.append(rig.client.get(f"/api/projects/{rig.pid}/sessions/{sid}/board").status_code)

    threads = [threading.Thread(target=read) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert results == [200] * 4
    with Session(rig.engine) as s:
        keys = s.scalars(select(db.BoardItem.auto_key).filter_by(session_id=sid)).all()
        assert len(keys) == len(set(keys)) == 12
        assert s.scalar(select(db.SessionBoard.auto_checkpoint).filter_by(session_id=sid)) == 2
    assert len(rig.board(sid)["items"]) == 12


def test_cap_ghost_and_missing_start(rig, monkeypatch):
    monkeypatch.setattr(boards, "MAX_AUTO_ITEMS", 3)
    sid = rig.session(rig.start)
    rig.turn(sid, 1, "many", {f"cap/c{i}.py": "x\n" for i in range(5)})
    assert len(rig.board(sid)["items"]) == 3
    rig.turn(sid, 2, "more", {"cap/c0.py": "changed\n", "cap/zzz.py": "new\n"})
    items = rig.board(sid)["items"]
    assert len(items) == 3 and {i["source"]["turn"] for i in items} == {1, 2}  # existing still update, none added
    # a checkpoint whose tree is gone (or never existed) is skipped, never a 500
    ghost = rig.session(rig.start)
    rig.event(ghost, "turn.checkpoint", checkpoint=1, turn=1, tree="1" * 40, files=1, reason="turn_end")
    assert rig.board(ghost)["items"] == []
    with Session(rig.engine) as s:
        assert s.scalar(select(db.SessionBoard.auto_checkpoint).filter_by(session_id=ghost)) == 1
    # no start tree to compare the first checkpoint with: nothing is made
    bare = rig.session(None)
    rig.event(bare, "turn.checkpoint", checkpoint=1, turn=1, tree=rig.start, files=1, reason="turn_end")
    assert rig.board(bare)["items"] == []


def test_file_route(rig, story, monkeypatch):
    sid, t1, t2 = story
    r = rig.get(sid, "", path="art/sword.png", revision=t1)
    assert r.status_code == 200 and r.content == PNG
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert r.headers["content-disposition"] == "inline"
    assert r.headers["cache-control"] == "private, max-age=3600"
    assert rig.get(sid, "", path="art/sword.png", revision=t2).content == PNG + b"!"  # by tree: the old one is kept
    assert rig.get(sid, "", path="models/sword.glb", revision=t1).headers["content-type"] == "model/gltf-binary"
    for name, kind in (("icon.svg", "text/plain; charset=utf-8"), ("my notes.md", "text/plain; charset=utf-8"),
                       ("src/main.py", "text/plain; charset=utf-8")):
        r = rig.get(sid, "", path=name, revision=t1)
        assert r.status_code == 200 and r.headers["content-type"] == kind, name
    assert rig.get(sid, "", path="icon.svg", revision=t1).text == "<svg onload='alert(1)'/>"
    assert rig.get(sid, "", path="keep.py", revision=rig.start).status_code == 200  # the start tree
    assert rig.get(sid, "", path="keep.py", revision=rig.base).status_code == 200  # the base commit
    # a revision the session did not record: another session's tree, a branch name, a commit, junk
    other = rig.session(rig.start)
    own = rig.turn(other, 1, "x", {"only-other.py": "1\n"})
    assert rig.get(sid, "", path="only-other.py", revision=own).status_code == 404
    assert rig.get(other, "", path="only-other.py", revision=own).status_code == 200
    for revision in ("main", "HEAD", "refs/vf/checkpoints/x", "f" * 40, "", "-h", t1[:12], t1.upper()):
        assert rig.get(sid, "", path="keep.py", revision=revision).status_code == 404, revision
    # paths: traversal, anchors, devices, globs, directories, missing, absent in that tree
    for bad in ("../keep.py", "art/../keep.py", "/keep.py", "\\keep.py", "art\\sword.png", "C:/x", "keep.py:stream",
                "keep.py\x00", ".", "", "art", "art/", "./keep.py", "art//sword.png", "ke*.py", "?eep.py",
                ":(glob)**/*.py", ".git/config", "nope.py", "old.txt", "x" * 1001):
        assert rig.get(sid, "", path=bad, revision=t1 if bad != "old.txt" else t2).status_code == 404, repr(bad)
    # protected and secret-looking paths are never served, although the tree holds them
    assert rig.get(sid, "", path=".env", revision=t1).status_code == 404
    assert rig.get(sid, "", path="deploy.ps1", revision=t1).status_code == 404
    # too large; a tree object that is gone
    monkeypatch.setattr(boards, "MAX_FILE_BYTES", 10)
    r = rig.get(sid, "", path="art/sword.png", revision=t1)
    assert r.status_code == 413 and r.json()["detail"]["code"] == "too_large"
    assert rig.get(sid, "", path="keep.py", revision=rig.start).status_code == 413  # 14 bytes
    monkeypatch.undo()
    ghost = rig.session(rig.start)
    rig.event(ghost, "turn.checkpoint", checkpoint=1, turn=1, tree="2" * 40, files=1, reason="turn_end")
    assert rig.get(ghost, "", path="keep.py", revision="2" * 40).status_code == 404
    # ownership and guard
    assert rig.client.get(f"/api/projects/{rig.pid}/sessions/nope/files", params=dict(
        path="keep.py", revision=t1)).status_code == 404
    assert rig.client.get(f"/api/projects/nope/sessions/{sid}/files", params=dict(
        path="keep.py", revision=t1)).status_code == 404
    for tail in ("", "/diff"):
        url = f"/api/projects/{rig.pid}/sessions/{sid}/files{tail}"
        assert rig.client.get(url, params=dict(path="keep.py", revision=t1, to=t1),
                              headers={"x-void-foundry": ""}).status_code == 403
        assert rig.client.get(url, params=dict(path="keep.py", revision=t1, to=t1),
                              headers={"origin": "http://evil.test"}).status_code == 403


def test_diff_route(rig, story, monkeypatch):
    sid, t1, t2 = story
    r = rig.get(sid, "/diff", path="src/main.py", to=t2, **{"from": t1})
    assert r.status_code == 200 and r.headers["content-type"] == "text/plain; charset=utf-8"
    assert "-print(1)" in r.text and "+print(2)" in r.text and r.headers["x-content-type-options"] == "nosniff"
    for source in ({}, {"from": ""}, {"from": "empty"}):  # added: against nothing
        r = rig.get(sid, "/diff", path="src/main.py", to=t1, **source)
        assert r.status_code == 200 and "+print(1)" in r.text and "new file mode" in r.text, source
    r = rig.get(sid, "/diff", path="old.txt", to=t2, **{"from": rig.start})  # deleted
    assert r.status_code == 200 and "-old text" in r.text and "deleted file mode" in r.text
    r = rig.get(sid, "/diff", path="art/sword.png", to=t2, **{"from": t1})  # binary: no bytes in the diff
    assert r.status_code == 200 and "Binary files" in r.text
    # the same revision, path and secrecy rules
    for params in (dict(path="src/main.py", to="f" * 40), dict(path="src/main.py", to=t2, **{"from": "main"}),
                   dict(path="src/main.py", to="HEAD"), dict(path="../keep.py", to=t1), dict(path=".env", to=t1),
                   dict(path="deploy.ps1", to=t1), dict(path="nope.py", to=t2, **{"from": t1}),
                   dict(path="ke*.py", to=t1, **{"from": rig.start})):
        assert rig.get(sid, "/diff", **params).status_code == 404, params
    assert rig.client.get(f"/api/projects/{rig.pid}/sessions/{sid}/files/diff", params=dict(path="keep.py")
                          ).status_code == 422  # `to` is required
    # long diffs are cut, with a last line that says so
    monkeypatch.setattr(boards, "MAX_DIFF_BYTES", 1000)
    other = rig.session(rig.start)
    tree = rig.turn(other, 1, "again", {"long.txt": b"\xff" * 1800 + b"\n"})
    r = rig.get(other, "/diff", path="long.txt", to=tree)
    assert r.status_code == 200 and r.text.rstrip("\n").endswith("[diff truncated]") and len(r.content) <= 1000
    monkeypatch.setattr(boards, "MAX_FILE_BYTES", 10)
    assert rig.get(sid, "/diff", path="art/sword.png", to=t2, **{"from": t1}).status_code == 413


def test_high_output_diff_is_cut_while_collecting(rig, monkeypatch):
    monkeypatch.setattr(boards, "MAX_DIFF_BYTES", 1000)
    sid = rig.session(rig.start)
    tree = rig.turn(sid, 1, "big", {"big.txt": "".join(f"line {i}\n" for i in range(6000))})
    r = rig.get(sid, "/diff", path="big.txt", to=tree)
    assert r.status_code == 200 and r.text.rstrip("\n").endswith("[diff truncated]") and len(r.content) <= 1000


def test_diff_reads_only_validated_blobs(rig):
    sid = rig.session(rig.start)
    child = git(["hash-object", "-w", "--stdin"], input=b"synthetic-marker\n", cwd=rig.repo).strip()
    directory = git(["mktree"], input=f"100644 blob {child}\t.env\n".encode(), cwd=rig.repo).strip()
    for entry in (f"040000 tree {directory}", f"120000 blob {child}"):
        tree = git(["mktree"], cwd=rig.repo, input=f"{entry}\told.txt\n".encode()).strip()
        rig.event(sid, "turn.checkpoint", checkpoint=1, turn=1, tree=tree)
        response = rig.get(sid, "/diff", path="old.txt", to=tree, **{"from": rig.start})
        assert response.status_code == 200
        assert "-old text" in response.text and "synthetic-marker" not in response.text


def test_file_routes_do_not_follow_replacements(rig, story):
    sid, t1, t2 = story
    git(["replace", t1, t2], cwd=rig.repo)
    try:
        assert rig.get(sid, "", path="src/main.py", revision=t1).content == b"print(1)\n"
        response = rig.get(sid, "/diff", path="src/main.py", to=t2, **{"from": t1})
        assert "-print(1)" in response.text
    finally:
        git(["replace", "-d", t1], cwd=rig.repo)


def test_file_routes_refuse_line_breaks(rig):
    sid = rig.session(rig.start)
    oid = git(["hash-object", "-w", "--stdin"], input=b"fixture", cwd=rig.repo).strip()
    path = "line\nbreak.txt"
    entry = f"100644 blob {oid}\t{path}\0".encode()
    tree = git(["mktree", "-z"], input=entry, cwd=rig.repo).strip()
    rig.event(sid, "turn.checkpoint", checkpoint=1, turn=1, tree=tree)
    assert rig.get(sid, "", path=path, revision=tree).status_code == 404
    assert rig.get(sid, "/diff", path=path, to=tree).status_code == 404


def test_file_timeout_is_handled(rig, story, monkeypatch):
    sid, t1, _ = story

    def timed_out(*args):
        raise subprocess.TimeoutExpired("git", 30)

    monkeypatch.setattr(boards, "read_blob", timed_out)
    assert rig.get(sid, "", path="src/main.py", revision=t1).status_code == 404


def test_transient_failure_is_retried_not_skipped(rig, monkeypatch):
    """A git fault that is not 'the tree is gone' must not advance the pointer: the next read retries."""
    sid = rig.session(rig.start)
    rig.turn(sid, 1, "one", {"t/a.py": "1\n"})
    rig.turn(sid, 2, "two", {"t/b.py": "2\n"})
    real, calls = boards.changed_paths, []

    def flaky(root, old, new):
        calls.append(new)
        if len(calls) == 2:  # the second checkpoint fails once
            raise boards.GitError("git diff-tree failed (128)")
        return real(root, old, new)

    real_git_bytes = local.git_bytes

    def probe_fault(args, **opts):
        if "cat-file" in args and len(calls) == 2:
            raise boards.GitError("synthetic transient fault")
        return real_git_bytes(args, **opts)

    monkeypatch.setattr(local, "git_bytes", probe_fault)
    monkeypatch.setattr(boards, "changed_paths", flaky)
    first = rig.board(sid)["items"]
    assert [i["source"]["path"] for i in first] == ["t/a.py"]  # checkpoint 1 done, 2 not skipped
    with Session(rig.engine) as s:
        assert s.scalar(select(db.SessionBoard.auto_checkpoint).filter_by(session_id=sid)) == 1
    again = rig.board(sid)["items"]
    assert sorted(i["source"]["path"] for i in again) == ["t/a.py", "t/b.py"]
    with Session(rig.engine) as s:
        assert s.scalar(select(db.SessionBoard.auto_checkpoint).filter_by(session_id=sid)) == 2


# ---- T-DIR-5a: the agent's own posts (`board.posted` events) become cards in the turn's column

def record(rig, sid, data):  # a post may carry a `kind` field, which Rig.event takes for itself
    with Session(rig.engine) as s, s.begin():
        last = s.scalar(select(func.max(db.SessionEvent.sequence)).filter_by(session_id=sid)) or 0
        s.add(db.SessionEvent(session_id=sid, sequence=last + 1, kind="board.posted", data=data))


def post_turn(rig, sid, number, prompt, files, posts):
    """A turn like `rig.turn`, with the agent's posts recorded during it (before its checkpoint)."""
    rig.event(sid, "message.sent", text=prompt, attachments=[])
    put(rig.repo, files)
    for data in posts:
        record(rig, sid, data)
    tree = snapshot(rig.repo, sid, number)
    rig.event(sid, "turn.checkpoint", checkpoint=number, turn=number, tree=tree, files=len(files), reason="turn_end")
    return tree


def test_derived_and_posted_items_share_total_cap(rig, monkeypatch):
    sid = rig.session(rig.start)
    monkeypatch.setattr(boards, "MAX_ITEMS", 1)
    prefix = f"/api/projects/{rig.pid}/sessions/{sid}/board"
    assert rig.client.post(prefix + "/uploads", files={"file": ("manual.txt", b"manual")}).status_code == 201
    post_turn(rig, sid, 1, "edit", {"new.py": "new\n"},
              [dict(tool="show_on_board", title="Post", text="fixture")])
    assert [i["title"] for i in rig.board(sid)["items"]] == ["manual.txt"]


def test_agent_posts_become_cards_in_their_turn(rig):
    sid = rig.session(rig.start)
    on, cmp = "show_on_board", "show_comparison"
    t1 = post_turn(rig, sid, 1, "make art", {"art/a.png": PNG, "src/m.py": "print(1)\n"}, [
        dict(tool=on, title="Render", path="art/a.png"),
        dict(tool=on, title="Thoughts", text="line one\nline two"),
        dict(tool=cmp, title="Now vs then", before="src/m.py", after="src/m.py"),
        dict(tool=cmp, title="Since start", before="old.txt", after="src/m.py", before_from="session_start"),
        dict(tool=on, title="Forced", path="src/m.py", kind="document"),
        dict(tool=on, title="Odd", path="data.bin"),
        dict(tool=on, title="Secret", path=".env"),            # protected: never a card
        dict(tool="show_something_else", title="Junk"),         # not a recorded post that holds up
    ])
    board = rig.board(sid)
    by_title = {i["title"]: i for i in board["items"]}
    assert set(by_title) == {"a.png", "m.py", "Render", "Thoughts", "Now vs then", "Since start", "Forced", "Odd"}
    with Session(rig.engine) as s:
        ids = {e.data["title"]: e.id for e in s.scalars(select(db.SessionEvent).filter_by(session_id=sid, kind="board.posted"))}
        keys = {i.title: i.auto_key for i in s.scalars(select(db.BoardItem).filter_by(session_id=sid))}
    for title in ("Render", "Thoughts", "Now vs then", "Since start", "Forced", "Odd"):
        assert keys[title] == f"post:{ids[title]}" and by_title[title]["origin"] == "agent"
        assert by_title[title]["source"]["turn"] == 1 and by_title[title]["source"]["prompt"] == "make art"
    assert by_title["a.png"]["origin"] == "auto"
    render = by_title["Render"]
    assert render["kind"] == "image" and render["content"] == dict(path="art/a.png", revision=t1, previous=None)
    assert render["source"] == dict(turn=1, prompt="make art", path="art/a.png", revision=t1)
    assert by_title["Thoughts"]["kind"] == "note" and by_title["Thoughts"]["content"] == dict(text="line one\nline two")
    assert by_title["Forced"]["kind"] == "document" and by_title["Odd"]["kind"] == "document"
    assert by_title["Now vs then"]["kind"] == "compare"
    assert by_title["Now vs then"]["content"] == dict(before=dict(path="src/m.py", revision=t1), before_from="now",
                                                      after=dict(path="src/m.py", revision=t1))
    assert by_title["Since start"]["content"] == dict(before=dict(path="old.txt", revision=rig.start), before_from="session_start",
                                                      after=dict(path="src/m.py", revision=t1))
    # one column, the turn's automatic cards first and the posts below them in the order made
    column = sorted(board["items"], key=lambda i: i["y"])
    assert [i["title"] for i in column] == ["a.png", "m.py", "Render", "Thoughts", "Now vs then", "Since start",
                                            "Forced", "Odd"]
    assert {i["x"] for i in column} == {0.0} and [i["y"] for i in column] == [n * 324.0 for n in range(8)]
    assert rig.board(sid)["items"] == board["items"]  # reading again adds nothing

    # a post made during turn 2 belongs to turn 2, and one made after the last checkpoint waits for the next
    record(rig, sid, dict(tool=on, title="Late", text="after the turn"))
    t2 = post_turn(rig, sid, 2, "more", {"src/m.py": "print(2)\n"}, [dict(tool=on, title="Second", text="two")])
    second = {i["title"]: i for i in rig.board(sid)["items"]}
    assert second["Late"]["source"]["turn"] == 2 and second["Second"]["source"]["turn"] == 2
    assert second["Late"]["source"]["revision"] == t2
    assert len(second) == 8 + 2  # Late and Second; src/m.py keeps its one automatic card, updated in place


def test_posts_count_towards_the_cap_and_two_readers_make_no_duplicates(rig):
    sid = rig.session(rig.start)
    posts = [dict(tool="show_on_board", title=f"p{i}", text=str(i)) for i in range(305)]
    post_turn(rig, sid, 1, "many", {f"gen/f{i}.py": f"{i}\n" for i in range(5)}, posts)
    gate, results = threading.Barrier(4), []

    def read():
        gate.wait()
        results.append(rig.client.get(f"/api/projects/{rig.pid}/sessions/{sid}/board").status_code)

    threads = [threading.Thread(target=read) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert results == [200] * 4
    with Session(rig.engine) as s:
        keys = s.scalars(select(db.BoardItem.auto_key).filter_by(session_id=sid)).all()
        assert len(keys) == len(set(keys)) == 300  # 5 automatic cards and 295 of the 305 posts
        assert sum(k.startswith("post:") for k in keys) == 295


def test_pdf_docx_and_more_source_files_are_cards_and_are_checked_by_content(rig):
    """T-BOARD-FILES: the agent path. Changed .pdf, .docx and source files become cards; the file route refuses bytes that are
    not what the name says (the viewer would otherwise be handed a fake PDF or a binary 'source' file)."""
    import io
    import zipfile
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<w:document/>")
    docx = out.getvalue()
    pdf = b"%PDF-1.4\n%%EOF\n"
    sid = rig.session(rig.start)
    t1 = rig.turn(sid, 1, "docs", {"docs/spec.pdf": pdf, "docs/brief.docx": docx, "fake/a.pdf": b"nope", "fake/b.docx": b"nope",
                                    "fake/bin.py": b"a\x00b", "game/main.lua": b"print(1)", "game/Hero.cs": b"class Hero {}",
                                    "game/fx.hlsl": b"float4 main() { return 0; }", "old/legacy.doc": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"})
    kinds = {i["source"]["path"]: i["kind"] for i in rig.board(sid)["items"]}
    assert kinds["docs/spec.pdf"] == "document" and kinds["docs/brief.docx"] == "document"
    assert kinds["game/main.lua"] == kinds["game/Hero.cs"] == kinds["game/fx.hlsl"] == "code"
    assert "old/legacy.doc" not in kinds  # an old .doc never becomes a card
    ok = rig.get(sid, "", path="docs/spec.pdf", revision=t1)
    assert ok.status_code == 200 and ok.content == pdf and ok.headers["content-type"] == "application/pdf"
    ok = rig.get(sid, "", path="docs/brief.docx", revision=t1)
    assert ok.status_code == 200 and ok.content == docx and "wordprocessingml" in ok.headers["content-type"]
    assert ok.headers["x-content-type-options"] == "nosniff"
    for path in ("fake/a.pdf", "fake/b.docx", "fake/bin.py"):
        r = rig.get(sid, "", path=path, revision=t1)
        assert r.status_code == 415 and r.json()["detail"]["code"] == "unsupported_type", path
    assert rig.get(sid, "", path="game/main.lua", revision=t1).headers["content-type"] == "text/plain; charset=utf-8"
