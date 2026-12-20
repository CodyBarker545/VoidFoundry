import threading

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app.main import create
from backend.app.orchestrator import TaskSpec, diagnostic, transition
from backend.app.providers import Mock


@pytest.fixture
def engine(empty_engine):
    engine = empty_engine
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = engine
    command.upgrade(config, "head")
    assert set(db.Base.metadata.tables) <= set(inspect(engine).get_table_names())
    yield engine
    command.downgrade(config, "base")
    assert not set(db.Base.metadata.tables) & set(inspect(engine).get_table_names())


def test_api(engine):
    for _ in range(2):
        with TestClient(
            create(engine, {"mock": Mock()}), base_url="http://localhost"
        ) as c:
            assert c.get("/api/health").json()["status"] == "online"
            assert (
                c.get("/api/health", headers={"host": "evil.test"}).status_code == 400
            )
            data = c.get("/api/workspace").json()
            assert len(data["agents"]) == 3 and data["projects"][0]["default"]
            assert data["projects"][0]["name"] == "Pawns of Divinity"
            assert c.get("/api/providers").json()[0]["available"]
            with c.websocket_connect(
                "ws://localhost/api/health/live",
                headers={"origin": "http://localhost:5173"},
            ) as ws:
                assert ws.receive_json()["database"] == "connected"
    with Session(engine) as s:
        assert len(s.scalars(select(db.Config)).all()) == 3


def test_audit(engine):
    from backend.app.main import seed

    seed(engine)
    with Session(engine) as s:
        key = s.scalar(
            select(db.Config.id).join(db.Agent).where(db.Agent.role == "orchestrator")
        )
    with pytest.raises(PermissionError):
        diagnostic(
            engine, key, TaskSpec(action="diagnostic"), Mock(), threading.Event()
        )
    run = diagnostic(
        engine,
        key,
        TaskSpec(action="diagnostic", approved=True),
        Mock(),
        threading.Event(),
    )
    with Session(engine) as s:
        assert s.get(db.Execution, run).status == "completed"
        events = s.scalars(select(db.Record).order_by(db.Record.sequence)).all()
        assert [e.payload for e in events] == [
            {"kind": k} for k in ("started", "message", "completed")
        ]
    with pytest.raises(ValueError):
        transition({"status": "completed", "kind": "started"})


@pytest.mark.parametrize("terminal", ["completed", "failed", "timed_out", "cancelled"])
def test_smoke_audit(engine, terminal):
    from uuid import uuid4

    from backend.app.main import seed
    from backend.app.providers import Event
    from backend.smoke import verify

    seed(engine)
    session = uuid4()
    events = [
        Event(kind="started"),
        Event(kind="session", session=session),
        Event(kind="message", text="redaction fixture"),
        Event(
            kind=terminal,
            text="OK" if terminal == "completed" else None,
            error="provider" if terminal == "failed" else None,
        ),
    ]
    assert verify(engine, "codex", events) == (terminal == "completed")
    with Session(engine) as s:
        assert s.scalar(select(db.Execution.status)) == terminal
        assert s.scalar(select(db.Execution.session)) == str(session)
        assert all(
            "redaction fixture" not in str(row)
            for row in s.scalars(select(db.Record.payload))
        )


def test_catalog_limits(engine, tmp_path, monkeypatch):
    from backend.app.policy import ROOT, WORKSPACES
    from backend.app.projects import (
        GLOBAL_PROFILES,
        ProjectSpec,
        catalog,
        register,
        verify_root,
    )

    specs = catalog()
    assert [p.name for p in specs if p.default] == ["Pawns of Divinity"]
    assert all(p.execution_enabled is False for p in specs)
    assert len(set(GLOBAL_PROFILES).union(*(p.profiles for p in specs))) == 13
    for root in (ROOT, WORKSPACES, ROOT.parent):
        with pytest.raises(PermissionError):
            verify_root(ProjectSpec(name="invalid", root=root, marker="README.md"))
    with pytest.raises(ValueError):
        ProjectSpec(
            name="unsafe", root=tmp_path, marker="README.md", execution_enabled=True
        )
    for path in [tmp_path, tmp_path / "nested"]:
        (path / ".git").mkdir(parents=True)
        (path / "README.md").touch()
    monkeypatch.setattr("backend.app.projects.WORKSPACES", tmp_path.parent / "reserved")
    a = ProjectSpec(name="one", root=tmp_path, marker="README.md", default=True)
    b = ProjectSpec(name="two", root=tmp_path / "nested", marker="README.md")
    with Session(engine) as s, pytest.raises(PermissionError):
        register(s, [a, b])


def test_integrations_migrations_round_trip_with_rows(engine):
    """j560/k570: downgrade deletes post-integration validation runs, restores the non-null
    task columns of validation_runs, drops integrations; upgrading again is clean."""
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = engine
    with Session(engine) as s, s.begin():
        project = db.Project(name="p", path="p", is_default=False)
        s.add(project)
        s.flush()
        integ = db.Integration(project_id=project.id, kind="integrate", target="vf/run-1", target_before="a" * 40,
                               merge_commit="b" * 40, members=[], state="validation_failed",
                               reason="checks_failed", revert_reason="moved")
        s.add(integ)
        s.flush()
        s.add(db.ValidationRun(execution_id=None, session_id=None, integration_id=integ.id, attempt=1,
                               revision="b" * 40, base_revision="a" * 40, profile="p", passed=False, checks=[],
                               failures=[], integrity=[], gate=[], patch_lines=1, seconds=1))
    command.downgrade(config, "i550")
    names = set(inspect(engine).get_table_names())
    assert "integrations" not in names
    columns = {c["name"]: c for c in inspect(engine).get_columns("validation_runs")}
    assert "integration_id" not in columns
    assert columns["execution_id"]["nullable"] is False and columns["session_id"]["nullable"] is False
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM validation_runs").scalar() == 0
    assert {c["name"] for c in inspect(engine).get_columns("escalations")}.isdisjoint(
        {"note", "resolved_by", "resolved_at"})
    command.upgrade(config, "head")
    assert "integrations" in set(inspect(engine).get_table_names())
    assert "revert_reason" in {c["name"] for c in inspect(engine).get_columns("integrations")}
    assert {c["name"]: c for c in inspect(engine).get_columns("validation_runs")}["execution_id"]["nullable"] is True


def test_validation_overrides_migration_round_trip(engine):
    """t660: the overrides table exists at head, downgrade removes it, upgrade restores it."""
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = engine
    columns = {c["name"] for c in inspect(engine).get_columns("validation_overrides")}
    assert columns == {"id", "created_at", "updated_at", "session_id", "project_id", "revision", "decided_by", "reason"}
    command.downgrade(config, "s650")
    assert "validation_overrides" not in set(inspect(engine).get_table_names())
    command.upgrade(config, "head")
    assert "validation_overrides" in set(inspect(engine).get_table_names())


def test_board_migration_round_trip_populated(engine):
    """u670: the board tables exist at head; downgrade drops only them (other data stays), upgrade restores them."""
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = engine
    assert {c["name"] for c in inspect(engine).get_columns("session_boards")} == {
        "id", "created_at", "updated_at", "session_id", "scene", "viewport", "revision", "auto_checkpoint"}
    assert {c["name"] for c in inspect(engine).get_columns("board_items")} == {
        "id", "created_at", "updated_at", "session_id", "kind", "title", "origin", "source", "content",
        "x", "y", "width", "height", "z", "hidden", "closed", "auto_key"}
    with Session(engine) as s, s.begin():
        project = db.Project(name="P", path="/p")
        s.add(project)
        s.flush()
        row = db.AgentSession(project_id=project.id, driver="human", provider="mock", mode="edit", state="ended",
                              base_revision="b", policy_hash="p")
        s.add(row)
        s.flush()
        s.add(db.SessionBoard(session_id=row.id, scene=[{"id": "a"}], viewport=None, revision=3))
        s.add(db.BoardItem(session_id=row.id, kind="note", title="n", origin="human", source={}, content={"text": "t"},
                           x=0, y=0, width=40, height=40))
        sid = row.id
    command.downgrade(config, "t660")
    names = set(inspect(engine).get_table_names())
    assert not {"session_boards", "board_items"} & names and {"agent_sessions", "validation_overrides"} <= names
    with Session(engine) as s:
        assert s.get(db.AgentSession, sid) is not None
    command.upgrade(config, "head")
    assert {"session_boards", "board_items"} <= set(inspect(engine).get_table_names())
    with Session(engine) as s:  # tables come back empty, defaults hold
        assert s.scalar(select(db.SessionBoard)) is None
        s.add(db.BoardItem(session_id=sid, kind="note", title="n", origin="human", source={}, content={}, x=0, y=0,
                           width=40, height=40))
        s.commit()
        assert s.scalar(select(db.BoardItem)).hidden is False


def test_board_auto_migration_round_trip_populated(engine, monkeypatch, tmp_path):
    """Preserved automatic rows keep their identity when the checkpoint history is replayed."""
    from types import SimpleNamespace
    from backend.app import boards

    before, after = "1" * 40, "2" * 40
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = engine
    with Session(engine) as s, s.begin():
        project = db.Project(name="P", path="/p")
        s.add(project)
        s.flush()
        row = db.AgentSession(project_id=project.id, driver="human", provider="mock", mode="edit", state="ended",
                              base_revision=before, start_tree=before, policy_hash="p")
        s.add(row)
        s.flush()
        pid = project.id
        s.add(db.SessionEvent(session_id=row.id, sequence=1, kind="turn.checkpoint",
                              data=dict(checkpoint=4, turn=1, tree=after)))
        s.add(db.SessionBoard(session_id=row.id, scene=[], revision=2, auto_checkpoint=4))
        for key in ("a.py", None, None):
            source = dict(path=key, revision=after) if key else {}
            item = db.BoardItem(session_id=row.id, kind="code", title="n", origin="auto", source=source,
                                content=source, x=0, y=0, width=40, height=40, auto_key=key)
            s.add(item)
            if key:
                s.flush()
                kept_id = item.id
        sid = row.id
    assert any(i["unique"] and i["column_names"] == ["session_id", "auto_key"]
               for i in inspect(engine).get_indexes("board_items"))
    with Session(engine) as s:  # one card per file per session; many without a key
        s.add(db.BoardItem(session_id=sid, kind="code", title="n", origin="auto", source={}, content={},
                           x=0, y=0, width=40, height=40, auto_key="a.py"))
        with pytest.raises(Exception, match="UNIQUE"):
            s.commit()
    command.downgrade(config, "u670")
    assert "auto_checkpoint" not in {c["name"] for c in inspect(engine).get_columns("session_boards")}
    assert "auto_key" not in {c["name"] for c in inspect(engine).get_columns("board_items")}
    with engine.connect() as conn:  # the ORM models name the new columns, so plain SQL here
        assert conn.exec_driver_sql("select count(*) from board_items").scalar() == 3
        assert conn.exec_driver_sql("select revision from session_boards").scalar() == 2
    command.upgrade(config, "head")
    with Session(engine) as s:
        assert s.scalar(select(db.SessionBoard.auto_checkpoint)) == 0  # the default for rows that existed
        assert s.scalar(select(db.BoardItem.auto_key).where(db.BoardItem.title == "n").limit(1)) is None
    monkeypatch.setattr(boards, "changed_paths", lambda *_: [("A", "a.py")])
    with TestClient(create(engine, {"mock": Mock()}), base_url="http://localhost",
                    headers={"X-Void-Foundry": "local", "origin": "http://localhost:5173"}) as client:
        client.app.state.active[pid] = SimpleNamespace(root=tmp_path)
        response = client.get(f"/api/projects/{pid}/sessions/{sid}/board")
        assert response.status_code == 200
        items = response.json()["items"]
        assert len(items) == 3
        assert [item["id"] for item in items if item["source"].get("path") == "a.py"] == [kept_id]
    with Session(engine) as s, s.begin():
        s.delete(s.scalar(select(db.SessionEvent).filter_by(session_id=sid)))
