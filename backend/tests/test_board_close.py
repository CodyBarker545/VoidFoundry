"""T-DIR-11a: closing board cards. A closed card leaves the board, stays closed when its file changes,
and is listed (without content) so it can be reopened. Rows are never deleted."""
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from backend.app import boards
from backend.app import database as db
from backend.tests.test_board_auto import rig  # noqa: F401  (module fixture: app, database, synthetic repository)


def url(rig, sid, tail=""):
    return f"/api/projects/{rig.pid}/sessions/{sid}/board{tail}"


def shut_state(rig, item_id):
    with Session(rig.engine) as s:
        return s.get(db.BoardItem, item_id).closed


def patch(rig, sid, item_id, **body):
    return rig.client.patch(url(rig, sid, f"/items/{item_id}"), json=body)


def make(rig, sid, title="n"):
    r = rig.client.post(url(rig, sid, "/items"), json=dict(kind="note", title=title, content=dict(text="t"),
                                                           x=1, y=2, width=100, height=80))
    assert r.status_code == 201, r.text
    return r.json()


def test_close_and_reopen_keep_place_and_reopen_unhides(rig):
    sid = rig.session(rig.start)
    item = make(rig, sid)
    assert shut_state(rig, item["id"]) is False
    assert patch(rig, sid, item["id"], hidden=True).json()["hidden"] is True
    shut = patch(rig, sid, item["id"], closed=True).json()
    assert shut_state(rig, item["id"]) is True and shut["hidden"] is True
    assert (shut["x"], shut["y"], shut["width"], shut["height"], shut["z"]) == (1, 2, 100, 80, item["z"])
    board = rig.board(sid)
    assert board["items"] == [] and board["closed_count"] == 1
    back = patch(rig, sid, item["id"], closed=False).json()
    assert shut_state(rig, item["id"]) is False and back["hidden"] is False  # reopening also unhides
    assert (back["x"], back["y"], back["z"]) == (1, 2, item["z"])
    board = rig.board(sid)
    assert [i["id"] for i in board["items"]] == [item["id"]] and board["closed_count"] == 0
    # an explicit hidden in the same request is honoured
    assert patch(rig, sid, item["id"], closed=True).status_code == 200
    again = patch(rig, sid, item["id"], closed=False, hidden=True).json()
    assert shut_state(rig, item["id"]) is False and again["hidden"] is True
    assert patch(rig, sid, item["id"], closed=None).status_code == 422
    assert patch(rig, sid, item["id"], closed="yes").status_code == 422
    with Session(rig.engine) as s:  # rows are never deleted
        assert s.scalar(select(db.BoardItem.id).filter_by(id=item["id"])) == item["id"]


def test_closed_list_newest_first_without_content_and_capped(rig, monkeypatch):
    sid = rig.session(rig.start)
    ids = [make(rig, sid, f"n{i}")["id"] for i in range(3)]
    for i in (ids[1], ids[0], ids[2]):  # closed in this order: the last one closed is the newest
        assert patch(rig, sid, i, closed=True).status_code == 200
    r = rig.client.get(url(rig, sid, "/closed"))
    assert r.status_code == 200
    items = r.json()["items"]
    assert [i["id"] for i in items] == [ids[2], ids[0], ids[1]]
    assert all(set(i) == {"id", "kind", "title", "origin", "source", "closed_at"} for i in items)
    assert all(i["closed_at"] is None for i in items)
    monkeypatch.setattr(boards, "MAX_CLOSED_LIST", 2)
    assert [i["id"] for i in rig.client.get(url(rig, sid, "/closed")).json()["items"]] == [ids[2], ids[0]]
    assert rig.client.get(url(rig, sid, "/closed")).json()["items"][0]["title"] == "n2"


def test_closed_auto_item_stays_closed_while_its_content_updates(rig):
    sid = rig.session(rig.start)
    rig.turn(sid, 1, "make", {"src/a.py": "print(1)\n", "src/b.py": "print(1)\n"})
    items = {i["title"]: i for i in rig.board(sid)["items"]}
    assert set(items) == {"a.py", "b.py"}
    assert patch(rig, sid, items["a.py"]["id"], closed=True).status_code == 200
    t2 = rig.turn(sid, 2, "change", {"src/a.py": "print(2)\n", "src/c.py": "print(3)\n"})
    board = rig.board(sid)
    assert sorted(i["title"] for i in board["items"]) == ["b.py", "c.py"]  # new auto items arrive open
    assert board["closed_count"] == 1
    with Session(rig.engine) as s:
        row = s.get(db.BoardItem, items["a.py"]["id"])
        assert row.closed is True and row.content["revision"] == t2  # content followed the file
        assert row.source["turn"] == 2
    patch(rig, sid, items["a.py"]["id"], closed=False)
    back = {i["title"]: i for i in rig.board(sid)["items"]}["a.py"]
    assert back["content"]["revision"] == t2 and (back["x"], back["y"]) == (items["a.py"]["x"], items["a.py"]["y"])


def test_agent_posts_arrive_open(rig):
    sid = rig.session(rig.start)
    with Session(rig.engine) as s, s.begin():
        s.add(db.SessionEvent(session_id=sid, sequence=1, kind="board.posted",
                              data=dict(tool="show_on_board", title="Plan", text="hi")))
    with Session(rig.engine) as s, s.begin():
        s.add(db.SessionEvent(session_id=sid, sequence=2, kind="message.sent", data=dict(text="go", attachments=[])))
    rig.turn(sid, 1, "go", {"x.py": "1\n"})
    board = rig.board(sid)
    assert {i["origin"] for i in board["items"]} == {"agent", "auto"}
    assert len(board["items"]) == 2 and board["closed_count"] == 0


def test_guard_and_ownership(rig):
    sid, other = rig.session(rig.start), rig.session(rig.start)
    item = make(rig, sid)
    assert patch(rig, other, item["id"], closed=True).status_code == 404  # another session's item
    assert rig.client.get(url(rig, other, "/closed")).json() == dict(items=[])
    with Session(rig.engine) as s:
        assert s.get(db.BoardItem, item["id"]).closed is False
    assert patch(rig, sid, item["id"], closed=True).status_code == 200
    owner_closed = rig.client.get(url(rig, sid, "/closed"))
    assert owner_closed.status_code == 200
    assert [entry["id"] for entry in owner_closed.json()["items"]] == [item["id"]]
    assert rig.client.get(url(rig, other, "/closed")).json() == dict(items=[])
    assert rig.client.get(url(rig, "nope", "/closed")).status_code == 404
    assert rig.client.patch(url(rig, sid, f"/items/{item['id']}"), json=dict(closed=True), headers={"Origin": "http://evil.example"}
                            ).status_code in (401, 403)
    bare = rig.client.get(url(rig, sid, "/closed"), headers={"Origin": "http://evil.example"})
    assert bare.status_code in (401, 403)

    request = rig.client.build_request("GET", url(rig, sid, "/closed"))
    del request.headers["X-Void-Foundry"]
    assert rig.client.send(request).status_code in (401, 403)


def test_create_cannot_set_closed(rig):
    sid = rig.session(rig.start)
    r = rig.client.post(url(rig, sid, "/items"), json=dict(kind="note", title="n", content=dict(text="t"), x=0, y=0,
                                                           width=100, height=80, closed=True))
    assert r.status_code == 422


def test_migration_w690_upgrade_and_downgrade(empty_engine):
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = empty_engine
    command.upgrade(config, "head")
    col = next(c for c in inspect(empty_engine).get_columns("board_items") if c["name"] == "closed")
    assert col["nullable"] is False
    with Session(empty_engine) as s, s.begin():
        project = db.Project(name="P", path="/p")
        s.add(project)
        s.flush()
        row = db.AgentSession(project_id=project.id, driver="human", provider="mock", mode="edit", state="ended",
                              base_revision="b", policy_hash="p")
        s.add(row)
        s.flush()
        s.add(db.BoardItem(session_id=row.id, kind="note", title="n", origin="human", source={}, content={},
                           x=0, y=0, width=40, height=40))
    command.downgrade(config, "v680")
    assert "closed" not in {c["name"] for c in inspect(empty_engine).get_columns("board_items")}
    with empty_engine.connect() as conn:
        assert conn.exec_driver_sql("select count(*) from board_items").scalar() == 1
    command.upgrade(config, "head")
    with empty_engine.connect() as conn:  # rows that existed come back open
        assert conn.exec_driver_sql("select closed from board_items").scalar() in (0, False)
