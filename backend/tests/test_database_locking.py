"""T-BE-37: the engine must tolerate a writer holding the database briefly."""
import threading
import time

from sqlalchemy import text

from backend.app.database import BUSY_SECONDS, database


def test_engine_uses_wal_and_a_busy_timeout(tmp_path):
    engine = database(tmp_path / "t.db")
    with engine.connect() as c:
        assert c.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert c.execute(text("PRAGMA busy_timeout")).scalar() == BUSY_SECONDS * 1000
        assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_reader_and_second_writer_succeed_while_a_writer_holds_the_lock(tmp_path):
    engine = database(tmp_path / "t.db")
    with engine.begin() as c:
        c.execute(text("CREATE TABLE t (x INTEGER)"))
    holding, release = threading.Event(), threading.Event()

    def hold():
        with engine.begin() as c:
            c.execute(text("INSERT INTO t VALUES (1)"))
            holding.set()
            release.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    assert holding.wait(5)
    with engine.connect() as c:  # a polling read is not blocked by the open write
        assert c.execute(text("SELECT count(*) FROM t")).scalar() == 0
    threading.Timer(0.3, release.set).start()
    started = time.monotonic()
    with engine.begin() as c:  # a second writer waits for the first instead of failing
        c.execute(text("INSERT INTO t VALUES (2)"))
    assert time.monotonic() - started < 3
    thread.join(5)
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM t")).scalar() == 2
