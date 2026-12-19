"""File-backed SQLite fixtures for disposable test data only."""
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from sqlite3 import Connection

import pytest
from sqlalchemy import Engine, event

from backend.app import policy

# Test workspaces. Tests build synthetic repositories under pytest's temp folder, and the app
# code and several test modules assert that this folder is inside policy.WORKSPACES, so a test
# can never write a real project. The default root is D:\SoftwareEng\VoidFoundryWorkspaces. An
# operator may move it to a faster (SSD) folder with VF_TEST_WORKSPACES. The override replaces
# policy.WORKSPACES before any app module imports it, and a root that could reach the platform
# repository or a managed project is refused.
MANAGED = ("Game", "ChampionsInsight")


def configured_root(value: str | None) -> Path | None:
    """Validate VF_TEST_WORKSPACES; None means the default root."""
    if not value:
        return None
    root = Path(value)
    if not root.is_absolute() or str(root).startswith("\\\\") or not root.is_dir():
        raise pytest.UsageError("VF_TEST_WORKSPACES must be an existing absolute local folder")
    root = root.resolve(strict=True)
    if str(root).startswith("\\\\"):
        raise pytest.UsageError("VF_TEST_WORKSPACES resolves to a network path")
    parent = policy.ROOT.resolve().parent
    # Everything beside the platform (main checkout, sibling worktrees, managed projects) is
    # off limits; only the default workspaces folder may live under that parent.
    allowed = parent / "VoidFoundryWorkspaces"
    if (root.is_relative_to(parent) and not root.is_relative_to(allowed)) or parent.is_relative_to(root):
        raise pytest.UsageError("VF_TEST_WORKSPACES is inside or above the platform folders")
    protected = [policy.ROOT.resolve()]
    for name in MANAGED:
        path = parent / name
        protected.append(path.resolve(strict=True) if path.exists() else path)
    for item in protected:
        if root == item or root.is_relative_to(item) or item.is_relative_to(root):
            raise pytest.UsageError("VF_TEST_WORKSPACES overlaps the platform or a managed project")
    if any(part.casefold() in {name.casefold() for name in MANAGED} for part in root.parts):
        raise pytest.UsageError("VF_TEST_WORKSPACES is inside a managed project folder")
    return root


_root = configured_root(os.environ.get("VF_TEST_WORKSPACES"))
if _root is not None:
    policy.WORKSPACES = _root

from backend.app import database as db  # noqa: E402  (after the workspace root is chosen)
from backend.app import local as localmode  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def temp_inside_workspaces(tmp_path_factory) -> None:
    """Refuse to run unless pytest's temp folder is inside the configured workspace root."""
    base = tmp_path_factory.getbasetemp().resolve()
    if not base.is_relative_to(policy.WORKSPACES.resolve()):
        pytest.exit(f"pytest temp folder is outside the test workspace root {policy.WORKSPACES}: "
                    "set TEMP and TMP to it (docs/TESTING.md)", returncode=2)


@pytest.fixture(scope="session", autouse=True)
def zero_model_calls() -> None:
    """Refuse to run unless VF_MODEL_CALL_BUDGET is 0, so no test can reach a real model.
    Read once at session start: tests that monkeypatch the variable inside a test are unaffected."""
    if os.environ.get("VF_MODEL_CALL_BUDGET") != "0":
        pytest.exit("VF_MODEL_CALL_BUDGET must be 0 to run the test suite (found "
                    f"{os.environ.get('VF_MODEL_CALL_BUDGET')!r}); see docs/TESTING.md", returncode=2)


@pytest.fixture(autouse=True)
def private_worktrees(tmp_path_factory, monkeypatch):
    """Local-mode worktrees of every test go to a temporary folder, never to the shared
    VoidFoundryWorkspaces/worktrees (main.create builds a LocalWorker by default)."""
    monkeypatch.setattr(localmode, "WORKTREES", tmp_path_factory.mktemp("worktrees"))


def fast(engine: Engine) -> Engine:
    """Tests exercise transactions and application restarts, not power loss: no disk flushes
    (on Windows each flush costs ~10-100 ms). The journal mode stays WAL, as in the app: switching it on
    every new connection fails with "database is locked" while another connection is open (T-BE-37)."""
    @event.listens_for(engine, "connect")
    def skip_disk_flush(connection: Connection, _record: object) -> None:
        connection.execute("PRAGMA synchronous=OFF")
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


@pytest.fixture
def real_checks():
    """Opt a test into real validation (a child pytest per check) in the review-flow rigs. Without it
    `review_rig` (backend/tests/test_review.py) returns a prepared passing result, so approval, asset, merge
    and audit tests skip the subprocess. Request it, or mark the test with
    `@pytest.mark.usefixtures("real_checks")`, wherever the test asserts about validation results,
    correction rounds, failed validation, post-merge validation or re-validation."""


# T-SUITE-3: a fast tier. `pytest -m "not slow"` skips the full-flow tests; a plain `pytest` (and
# scripts/check.ps1) still runs everything, because markers only select and never skip.
# These fixtures each build a git repository, worktrees and a full review/merge/workbench flow, which
# takes seconds per test (the audit's timed run: 5-20 s each). A test whose fixture closure includes
# one is marked `slow`. Other tests over about 3 s carry an explicit `@pytest.mark.slow`.
SLOW_FIXTURES = frozenset({"review_rig", "kept", "escalated", "pair_rig", "pair", "gate", "wb",
                           "workbench", "loop"})


def pytest_collection_modifyitems(items) -> None:
    for item in items:
        if SLOW_FIXTURES.intersection(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.slow)
