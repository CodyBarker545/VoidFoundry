"""File-backed SQLite fixtures for disposable test data only."""
from collections.abc import Iterator
from pathlib import Path
from sqlite3 import Connection

import pytest
from sqlalchemy import Engine, event

from backend.app import database as db


@pytest.fixture
def empty_engine(tmp_path: Path) -> Iterator[Engine]:
    engine = db.database(tmp_path / "test.db")

    @event.listens_for(engine, "connect")
    def skip_disk_flush(connection: Connection, _record: object) -> None:
        # Tests exercise transactions and application restarts, not power loss.
        connection.execute("PRAGMA synchronous=OFF")

    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def schema_engine(empty_engine: Engine) -> Engine:
    db.Base.metadata.create_all(empty_engine)
    return empty_engine
