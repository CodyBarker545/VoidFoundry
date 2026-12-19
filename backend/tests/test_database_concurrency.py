"""T-BE-37 regression: parallel sessions on the app's REAL database settings.

The gate once hung because every new pooled connection switched the journal mode, which fails at
once with "database is locked" while another connection is open. The other tests run on engines
whose journal mode is whatever conftest.fast() leaves, so none of them noticed. This one opens the
engine exactly as the app does (app.database.database: WAL plus busy_timeout, no test override).
"""
import threading
import time
import uuid

import pytest

from sqlalchemy import event as sa_event
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app.database import database as app_database  # the real function, before conftest wraps it
from backend.app.events import event
from backend.app.sessions import SessionManager

THREADS = 12  # more than the pool keeps (5), so several threads open NEW connections together
DEADLINE = 20.0  # seconds; every wait below is bounded by it, so a failure never hangs


@pytest.mark.parametrize("opener", ["app", "suite"])
def test_parallel_sessions_on_the_real_database_settings_never_hit_a_locked_journal(tmp_path, opener):
    """Protects: many threads opening new pooled connections at once, while others stay open, can
    all create sessions, append events and read session views without OperationalError."""
    # "app": the function as the app calls it. "suite": db.database as every other test gets it, so a
    # journal override added to conftest.fast() (the original T-BE-37 cause) is caught here too.
    engine = (app_database if opener == "app" else db.database)(tmp_path / "real.db")
    if opener == "app":  # db.database (the "suite" opener) already skips disk flushes; WAL stays as the app set it
        sa_event.listen(engine, "connect", lambda connection, _: connection.execute("PRAGMA synchronous=OFF"))
    db.Base.metadata.create_all(engine)
    pid = str(uuid.uuid4())
    with Session(engine) as s, s.begin():
        s.add(db.Project(id=pid, name="Synthetic", path=str(tmp_path), is_default=True))
    manager = SessionManager(engine, None, {})
    opened = threading.Barrier(THREADS, timeout=DEADLINE)
    errors: list[BaseException] = []
    views: dict[int, int] = {}

    def work(n: int) -> None:
        try:
            with engine.connect() as held:  # a NEW connection per thread, all open at the same moment
                held.execute(text("SELECT 1"))
                opened.wait()
                with Session(engine) as s, s.begin():
                    row = db.AgentSession(project_id=pid, driver="human", provider="mock", mode="ask",
                                          state="active", base_revision="a" * 40, policy_hash="p")
                    s.add(row)
                    s.flush()
                    sid = row.id
                for i in range(5):
                    manager._record(sid, event("message.delta", text=f"thread {n} event {i}"))
                with Session(engine) as s:  # the session view: the row and its events
                    assert s.get(db.AgentSession, sid) is not None
                    views[n] = len(s.scalars(select(db.SessionEvent).filter_by(session_id=sid)).all())
        except BaseException as exc:  # noqa: BLE001 - reported by the main thread
            errors.append(exc)
            opened.abort()  # let the other threads fail now instead of waiting out the deadline

    threads = [threading.Thread(target=work, args=(n,), daemon=True) for n in range(THREADS)]
    try:
        for t in threads:
            t.start()
        end = time.monotonic() + DEADLINE
        for t in threads:
            t.join(max(0.0, end - time.monotonic()))
    finally:
        opened.abort()  # frees any thread still waiting at the barrier
        for t in threads:
            t.join(2)
        engine.dispose()
    assert not any(t.is_alive() for t in threads), "a session thread did not finish within the deadline"
    assert not errors, repr(errors[:3])
    assert views == {n: 5 for n in range(THREADS)}
