"""File-backed SQLite fixtures for disposable test data only."""
import shutil
from collections.abc import Iterator
from pathlib import Path
from sqlite3 import Connection

import pytest
from sqlalchemy import Engine, event

from backend.app import database as db
from backend.app import local as localmode


@pytest.fixture(autouse=True)
def private_worktrees(tmp_path_factory, monkeypatch):
    """Local-mode worktrees of every test go to a temporary folder, never to the shared
    VoidFoundryWorkspaces/worktrees (main.create builds a LocalWorker by default)."""
    monkeypatch.setattr(localmode, "WORKTREES", tmp_path_factory.mktemp("worktrees"))


def fast(engine: Engine) -> Engine:
    """Tests exercise transactions and application restarts, not power loss: no disk flushes and
    an in-memory rollback journal (on Windows each flush and journal file costs ~10-100 ms)."""
    @event.listens_for(engine, "connect")
    def skip_disk_flush(connection: Connection, _record: object) -> None:
        connection.execute("PRAGMA synchronous=OFF")
        connection.execute("PRAGMA journal_mode=MEMORY")
    return engine


@pytest.fixture(scope="session")
def schema_template(tmp_path_factory) -> Path:
    """The full schema, built once per test process (each xdist worker has its own)."""
    path = tmp_path_factory.mktemp("schema") / "template.db"
    engine = fast(db.database(path))
    db.Base.metadata.create_all(engine)
    engine.dispose()
    return path


@pytest.fixture(autouse=True)
def fast_databases(monkeypatch):
    """Every engine a test opens with db.database gets the same fast settings."""
    opened = db.database
    monkeypatch.setattr(db, "database", lambda path=None: fast(opened(path)))


@pytest.fixture
def empty_engine(tmp_path: Path) -> Iterator[Engine]:
    engine = db.database(tmp_path / "test.db")
    try:
        yield engine
    finally:
        engine.dispose()


def schema_copy(template: Path, path: Path) -> Engine:
    """A private database with the full schema: a file copy of the template, not a rebuild."""
    shutil.copyfile(template, path)
    return db.database(path)


@pytest.fixture
def schema_engine(schema_template: Path, tmp_path: Path) -> Iterator[Engine]:
    engine = schema_copy(schema_template, tmp_path / "test.db")
    try:
        yield engine
    finally:
        engine.dispose()
