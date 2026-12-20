"""T-DIR-3a: the session board API (scene with revisions, item cards) over one app and one database.

Loaded once and run in order (docs/TESTING.md rule 4): one app, one project, a few sessions at module
scope. No model, no Git, no worker."""
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app.main import create
from backend.app.providers import Mock
from backend.tests.conftest import schema_copy
from backend.tests.test_orchestration import HEADERS


@pytest.fixture(scope="module")
def rig(schema_template, tmp_path_factory):
    engine = schema_copy(schema_template, tmp_path_factory.mktemp("boards") / "boards.db")
    with TestClient(create(engine, {"mock": Mock()}), base_url="http://localhost", headers=HEADERS) as client:
        with Session(engine) as s, s.begin():
            pid = s.scalar(select(db.Project.id))
            other = db.Project(name="Other", path="/not/active")
            s.add(other)
            s.flush()
            make = lambda project, state: db.AgentSession(  # noqa: E731
                project_id=project, driver="human", provider="mock", mode="edit", state=state,
                base_revision="b", policy_hash="p")
            rows = dict(main=make(pid, "active"), ended=make(pid, "ended"), more=make(pid, "active"),
                        scene=make(pid, "active"), foreign=make(other.id, "active"))
            s.add_all(rows.values())
            s.flush()
            sids = {name: row.id for name, row in rows.items()}
            foreign_project = other.id
        yield dict(client=client, engine=engine, pid=pid, sids=sids, foreign_project=foreign_project)
    engine.dispose()


def url(rig, name="main", tail=""):
    return f"/api/projects/{rig['pid']}/sessions/{rig['sids'][name]}/board{tail}"


def note(**over):
    body = dict(kind="note", title="Idea", content={"text": "hello"}, x=10, y=20, width=240, height=160)
    return {**body, **over}


def test_board_api(rig):
    c, engine = rig["client"], rig["engine"]

    # empty board: nothing is created by reading
    assert c.get(url(rig)).json() == dict(scene=[], viewport=None, revision=0, items=[], closed_count=0)
    with Session(engine) as s:
        assert s.scalar(select(db.SessionBoard.id)) is None

    # scene save and reload, revision counting
    elements = [{"id": "a", "type": "rectangle", "x": 1, "y": 2}, {"id": "b", "type": "text", "text": "héllo"}]
    viewport = dict(x=-5.5, y=3, zoom=1.25)
    r = c.put(url(rig, tail="/scene"), json=dict(scene=elements, viewport=viewport, revision=0))
    assert r.status_code == 200 and r.json() == dict(revision=1)
    got = c.get(url(rig)).json()
    assert got["scene"] == elements and got["viewport"] == viewport and got["revision"] == 1
    assert c.put(url(rig, tail="/scene"), json=dict(scene=[], viewport=None, revision=1)).json() == dict(revision=2)
    assert c.get(url(rig)).json()["viewport"] is None

    # stale revisions: too old, too new, and a second first save
    for stale in (1, 5, 0):
        r = c.put(url(rig, tail="/scene"), json=dict(scene=elements, revision=stale))
        assert r.status_code == 409 and r.json()["detail"] == dict(code="stale", revision=2)
    assert c.get(url(rig)).json()["scene"] == []

    # size and shape
    huge = [{"id": "x", "data": "y" * (1024 * 1024)}]
    r = c.put(url(rig, tail="/scene"), json=dict(scene=huge, revision=2))
    assert r.status_code == 413 and r.json()["detail"]["code"] == "too_large"
    for bad in ({"scene": {"a": 1}, "revision": 2}, {"scene": [1, "x"], "revision": 2}, {"scene": [[]], "revision": 2},
                {"scene": [], "revision": -1}, {"scene": [], "revision": "2"}, {"scene": [], "revision": 2, "extra": 1},
                {"scene": [], "revision": 2, "viewport": {"x": 1, "y": 1}},
                {"scene": [], "revision": 2, "viewport": {"x": 1, "y": 1, "zoom": 0}}, {"revision": 2}):
        assert c.put(url(rig, tail="/scene"), json=bad).status_code == 422, bad
    assert c.get(url(rig)).json()["revision"] == 2
    json_type = {"content-type": "application/json"}
    for raw in (b'{"scene":[{"a":NaN}],"revision":2}', b'{"scene":[{"a":[1,Infinity]}],"revision":2}',
                b'{"scene":[],"revision":2,"viewport":{"x":NaN,"y":1,"zoom":1}}',
                b'{"scene":[{"a":-Infinity}],"revision":2}', b'{"scene":[],"revision":2,"viewport":{"x":1,"y":Infinity,"zoom":1}}'):
        assert c.put(url(rig, tail="/scene"), content=raw, headers=json_type).status_code == 422, raw
    after = c.get(url(rig))
    assert after.status_code == 200 and after.json()["scene"] == [] and after.json()["revision"] == 2

    # items: every inline kind
    made = {}
    for kind in ("note", "code", "diff", "document"):
        content = dict(text=f"{kind} body", **(dict(language="python") if kind == "code" else {}))
        r = c.post(url(rig, tail="/items"), json=note(kind=kind, title=kind.title(), content=content))
        assert r.status_code == 201, r.text
        item = r.json()
        assert set(item) == {"id", "kind", "title", "origin", "source", "content", "x", "y", "width", "height",
                             "z", "hidden", "created_at", "updated_at"}
        assert item["origin"] == "human" and item["hidden"] is False and item["kind"] == kind
        assert item["source"] == dict(turn=None, prompt=None, path=None, revision=None)
        assert item["content"] == content
        made[kind] = item
    assert [made[k]["z"] for k in made] == [0, 1, 2, 3]
    r = c.post(url(rig, tail="/items"), json=note(source=dict(turn=3, prompt="why", path="a.py", revision="abc")))
    assert r.json()["source"] == dict(turn=3, prompt="why", path="a.py", revision="abc")
    listed = c.get(url(rig)).json()["items"]
    assert [i["kind"] for i in listed] == ["note", "code", "diff", "document", "note"]

    # refused: file-backed content and kinds, origin, unknown fields, sizes
    refused = [note(kind="model"), note(kind="image"), note(kind="video"),
               note(content={"path": "a.glb", "revision": "x" * 40}), note(content={"text": "x", "path": "a"}),
               note(content={}), note(content={"text": "x" * 200_001}), note(content={"text": "x", "language": "py"}),
               note(title=""), note(title="t" * 201), note(width=39), note(height=4001), note(origin="agent"),
               note(source=dict(prompt="p" * 2001)), note(source=dict(extra=1)), note(x="far"),
               {k: v for k, v in note().items() if k != "title"}]
    for body in refused:
        assert c.post(url(rig, tail="/items"), json=body).status_code == 422, body
    assert len(c.get(url(rig)).json()["items"]) == 5
    assert c.post(url(rig, tail="/items"), json=note(content={"text": "x" * 200_000})).status_code == 201

    # patch: move, resize, hide, show, z, title; unknown fields and bad values refused
    item = made["note"]
    patch = lambda body, i=item["id"], name="main": c.patch(url(rig, name, f"/items/{i}"), json=body)  # noqa: E731
    r = patch(dict(x=-30.5, y=44, width=300, height=100, z=9, title="Moved"))
    assert r.status_code == 200
    assert (r.json()["x"], r.json()["y"], r.json()["width"], r.json()["height"], r.json()["z"], r.json()["title"]) \
        == (-30.5, 44, 300, 100, 9, "Moved")
    assert patch(dict(hidden=True)).json()["hidden"] is True
    hidden = next(i for i in c.get(url(rig)).json()["items"] if i["id"] == item["id"])
    assert hidden["hidden"] is True and hidden["title"] == "Moved"  # hidden items are still returned
    assert patch(dict(hidden=False)).json()["hidden"] is False
    for bad in (dict(content={"text": "new"}), dict(kind="code"), dict(origin="agent"), dict(width=10), dict(height=5000),
                dict(hidden="yes"), dict(z=1.5), dict(title=""), dict(x=None), dict(id="z")):
        assert patch(bad).status_code == 422, bad
    assert c.delete(url(rig, tail=f"/items/{item['id']}")).status_code == 405  # hiding is the delete

    # ownership: another session, another project, unknown ids
    assert patch(dict(x=1), name="more").status_code == 404
    assert patch(dict(x=1), i="nope").status_code == 404
    assert c.get(url(rig, "more")).json()["items"] == []
    pid, foreign = rig["pid"], rig["sids"]["foreign"]
    for path in (f"/api/projects/{pid}/sessions/{foreign}/board", f"/api/projects/{pid}/sessions/nope/board",
                 f"/api/projects/nope/sessions/{rig['sids']['main']}/board",
                 f"/api/projects/{rig['foreign_project']}/sessions/{foreign}/board"):
        assert c.get(path).status_code == 404, path
        assert c.post(path + "/items", json=note()).status_code == 404, path
        assert c.put(path + "/scene", json=dict(scene=[], revision=0)).status_code == 404, path

    # guard: no header or wrong origin is refused before anything is read
    for method, tail, body in (("get", "", None), ("put", "/scene", dict(scene=[], revision=2)),
                               ("post", "/items", note())):
        bare = c.request(method, url(rig, tail=tail), json=body, headers={"x-void-foundry": "", "origin": ""})
        assert bare.status_code == 403, method
        assert c.request(method, url(rig, tail=tail), json=body, headers={"origin": "http://evil.test"}).status_code == 403
        assert c.request(method, url(rig, tail=tail), json=body, headers={"x-void-foundry": ""}).status_code == 403
    assert c.get(url(rig)).json()["revision"] == 2

    # an ended session is still writable
    ended = rig["sids"]["ended"]
    assert c.put(url(rig, "ended", "/scene"), json=dict(scene=elements, revision=0)).json() == dict(revision=1)
    made_ended = c.post(url(rig, "ended", "/items"), json=note()).json()
    assert c.patch(url(rig, "ended", f"/items/{made_ended['id']}"), json=dict(x=5, hidden=True)).json()["x"] == 5
    with Session(engine) as s:
        assert s.get(db.AgentSession, ended).state == "ended"


def test_item_limit(rig):
    c, engine = rig["client"], rig["engine"]
    sid = rig["sids"]["more"]
    with Session(engine) as s, s.begin():
        s.add_all(db.BoardItem(session_id=sid, kind="note", title="n", origin="human", source={}, content={"text": ""},
                               x=0, y=0, width=40, height=40, z=i, hidden=bool(i % 2)) for i in range(499))
    gate = threading.Barrier(2)
    codes = []

    def create_item():
        gate.wait(timeout=10)
        codes.append(c.post(url(rig, "more", "/items"), json=note()).status_code)

    threads = [threading.Thread(target=create_item) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert sorted(codes) == [201, 409]  # the 500th, including hidden ones
    r = c.post(url(rig, "more", "/items"), json=note())
    assert r.status_code == 409 and r.json()["detail"]["code"] == "too_many"
    assert len(c.get(url(rig, "more")).json()["items"]) == 500
    # another session is unaffected
    assert c.post(url(rig, "main", "/items"), json=note()).status_code == 201


def test_concurrent_saves_one_wins(rig):
    """Two saves from the same revision at once: exactly one gets through, the other is stale."""
    c = rig["client"]
    results, gate = [], threading.Barrier(2)

    def save(tag):
        gate.wait()
        results.append(c.put(url(rig, "scene", "/scene"), json=dict(scene=[{"id": tag}], revision=0)).status_code)

    threads = [threading.Thread(target=save, args=(t,)) for t in "ab"]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == [200, 409]
    first = c.get(url(rig, "scene")).json()
    assert first["revision"] == 1 and len(first["scene"]) == 1
    for _ in range(2):
        winners = []
        gate = threading.Barrier(2)
        base = c.get(url(rig, "scene")).json()["revision"]
        threads = [threading.Thread(target=lambda t=t: (gate.wait(), winners.append(
            c.put(url(rig, "scene", "/scene"), json=dict(scene=[{"id": t}], revision=base)).status_code))) for t in "cd"]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert sorted(winners) == [200, 409]
        assert c.get(url(rig, "scene")).json()["revision"] == base + 1


def test_non_finite_numbers_refused_everywhere(rig):
    """NaN and Infinity in an item or patch body are a 422, not a 500."""
    c = rig["client"]
    json_type = {"content-type": "application/json"}
    made = c.post(url(rig, "ended", "/items"), json=note()).json()
    for raw in (b'{"kind":"note","title":"t","content":{"text":"x"},"x":NaN,"y":0,"width":50,"height":50}',
                b'{"kind":"note","title":"t","content":{"text":"x"},"x":0,"y":0,"width":Infinity,"height":50}'):
        assert c.post(url(rig, "ended", "/items"), content=raw, headers=json_type).status_code == 422
    assert c.patch(url(rig, "ended", f"/items/{made['id']}"), content=b'{"x":NaN}', headers=json_type).status_code == 422
    assert c.patch(url(rig, "ended", f"/items/{made['id']}"), content=b'{"x":', headers=json_type).status_code == 422
    response = c.put(url(rig, "ended", "/scene"),
                     content=b'{"scene":[],"revision":0,"viewport":{"x":1e309,"y":0,"zoom":1}}',
                     headers=json_type)
    assert response.status_code == 422
    response = c.patch(url(rig, "ended", f"/items/{made['id']}"), json={"x": "fixture-input"})
    assert response.status_code == 422 and "fixture-input" not in response.text
    assert c.get(url(rig, "ended")).status_code == 200


@pytest.mark.parametrize("value", ["1", True])
def test_strict_coordinates(rig, value):
    assert rig["client"].post(url(rig, "ended", "/items"), json=note(x=value)).status_code == 422


def test_z_boundaries(rig):
    c = rig["client"]
    item = c.post(url(rig, "ended", "/items"), json=note()).json()
    path = url(rig, "ended", f"/items/{item['id']}")
    for invalid in (2**63, -2**63 - 1):
        assert c.patch(path, json={"z": invalid}).status_code == 422
    assert c.patch(path, json={"z": 2**63 - 1}).status_code == 200
    assert c.post(url(rig, "ended", "/items"), json=note()).status_code == 201
