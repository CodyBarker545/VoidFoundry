"""Read-only resource monitoring (Milestone F): disk use of the platform's worktree and workspace
folders, and the processes the platform itself tracks. Nothing here deletes, kills or changes
anything. Paths are reported as labels relative to their root; symlinks and junctions are never
followed; arbitrary OS processes and command lines are never enumerated."""
from __future__ import annotations

import os
import shutil
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import database as db
from . import execution, local, sessions
from .worker import UUID

MAX_ITEMS = 200
ITEM_FILES = 50_000   # files counted per item before the size is reported as partial
ITEM_SECONDS = 2.0    # wall time per item
TOTAL_SECONDS = 10.0  # wall time for the whole walk
ACTIVE_SESSION = ("starting", "active")
State = Literal["active", "kept", "orphaned", "unknown"]
ProcessKind = Literal["task_session", "review", "manual_review", "validation", "integration", "scheduler", "other"]


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Item(Out):
    kind: Literal["worktree", "workspace", "other"]
    project_id: str | None
    session_id: str | None
    path_label: str
    bytes: int
    files: int
    modified_at: str | None
    state: State


class Workspaces(Out):
    root: str
    total_bytes: int
    items: list[Item]
    truncated: bool


class Disk(Out):
    free_bytes: int | None
    total_bytes: int | None


class Process(Out):
    kind: ProcessKind
    session_id: str | None
    pid: int | None
    started_at: str | None
    alive: bool


class Resources(Out):
    workspaces: Workspaces
    disk: Disk
    processes: list[Process]
    measured_at: str
    seconds: float


def _iso(ts: float | datetime | None) -> str | None:
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts.replace(tzinfo=timezone.utc).isoformat() if ts.tzinfo is None else ts.isoformat()
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def _link(entry: os.DirEntry) -> bool:
    """A symlink or (Windows) junction: counted as one file, never entered."""
    if entry.is_symlink():
        return True
    is_junction = getattr(entry, "is_junction", None)  # Python 3.12+
    if is_junction is not None:
        return bool(is_junction())
    # Older Pythons: a Windows junction is a reparse point.
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & reparse)


def measure(path: Path, deadline: float) -> tuple[int, int, bool]:
    """(bytes, files, complete) of a directory tree, bounded by file count and time. Entries that
    cannot be read (denied, vanished, too long) make the result incomplete; no error text is kept."""
    started = time.monotonic()
    limit = min(deadline, started + ITEM_SECONDS)
    size = files = 0
    complete = True
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    if files >= ITEM_FILES or time.monotonic() > limit:
                        return size, files, False
                    try:
                        if _link(entry):
                            files += 1
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            files += 1
                            size += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        complete = False
        except OSError:
            complete = False
    return size, files, complete


def _children(path: Path, unreadable: list[bool]) -> list[Path]:
    """Real subdirectories (links excluded). A failure is recorded in `unreadable`."""
    try:
        with os.scandir(path) as it:
            return sorted((Path(e.path) for e in it if not _link(e) and e.is_dir(follow_symlinks=False)),
                          key=lambda p: p.name)
    except OSError:
        unreadable.append(True)
        return []


def _candidates(worktrees: Path, workspaces: Path, own: Path | None, unreadable: list[bool]):
    """(root, directory, kind, project_id, owned) for each top-level item. Empty hash folders under
    the workspace root are ignored."""
    for top in _children(worktrees, unreadable):
        if top.name.startswith("_") or not UUID.fullmatch(top.name):
            yield worktrees, top, "other", None, False
            continue
        for child in _children(top, unreadable):
            yield worktrees, child, "worktree", top.name, True
    for top in _children(workspaces, unreadable):
        for child in _children(top, unreadable):
            yield workspaces, child, "workspace", None, own is not None and top == own


def collect(engine, own_root: Path | None, now: float | None = None) -> Workspaces:
    worktrees, workspaces = Path(local.WORKTREES), Path(execution.WORKSPACE_ROOT)
    started = time.monotonic()
    deadline = started + TOTAL_SECONDS
    with Session(engine) as s:
        rows = {r.id: r for r in s.scalars(select(db.AgentSession))}
        runs = {os.path.normcase(r.workspace): r.state for r in s.scalars(select(db.TaskExecution))
                if r.workspace}
    items: list[Item] = []
    unreadable: list[bool] = []
    truncated = False
    for root, directory, kind, project_id, owned in _candidates(worktrees, workspaces, own_root, unreadable):
        if len(items) >= MAX_ITEMS or time.monotonic() > deadline:
            truncated = True
            break
        size, files, complete = measure(directory, deadline)
        truncated = truncated or not complete
        session_id, state = None, "unknown"
        if kind == "worktree":
            row = rows.get(directory.name)
            if row is not None and row.project_id == project_id:
                session_id = row.id
                state = ("active" if row.state in ACTIVE_SESSION
                         else "kept" if (row.state == "ended" and row.outcome in sessions.KEPT)
                         or row.outcome == sessions.UNCHECKED else "orphaned")
            else:
                state = "orphaned"
        elif kind == "workspace" and owned:
            run = runs.get(os.path.normcase(str(directory)))
            state = "active" if run in execution.ACTIVE else "orphaned"
        try:
            modified = directory.stat().st_mtime
        except OSError:
            modified = None
        items.append(Item(kind=kind, project_id=project_id if kind == "worktree" else None, session_id=session_id,
                          path_label=f"{root.name}/{directory.relative_to(root).as_posix()}",
                          bytes=size, files=files, modified_at=_iso(modified), state=state))
    return Workspaces(root=f"{worktrees.name}, {workspaces.name}", total_bytes=sum(i.bytes for i in items),
                      items=items, truncated=truncated or bool(unreadable))


def disk_of(path: Path) -> Disk:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return Disk(free_bytes=None, total_bytes=None)
    return Disk(free_bytes=usage.free, total_bytes=usage.total)


def processes_of(app) -> list[Process]:
    """Only what the platform tracks: live agent sessions, manual review workers, post-integration
    validation threads and the scheduler. `pid` is reported only when a tracked handle exposes it."""
    out: list[Process] = []
    manager = getattr(app.state, "sessions", None)
    if manager is not None:
        with manager.lock:
            live = dict(manager.live)
        for sid, item in live.items():
            kind = {"task": "task_session", "review": "review"}.get(getattr(item, "driver", None), "other")
            pid = getattr(getattr(item, "adapter", None), "pid", None)
            out.append(Process(kind=kind, session_id=sid, pid=pid if isinstance(pid, int) else None,
                               started_at=None, alive=True))
        # sessions.py adds and pops entries without a lock. `tuple(dict.items())` is one C-level call that
        # holds the GIL, so under CPython it cannot see a half-applied change or raise "changed size".
        for _, thread in tuple(manager.manual_workers.items()):
            out.append(Process(kind="manual_review", session_id=None, pid=None, started_at=None,
                               alive=thread.is_alive()))
    integrations = getattr(app.state, "integrations", None)
    if integrations is not None:
        for thread in list(integrations.threads):
            kind = "validation" if "validation" in thread.name else "integration"
            out.append(Process(kind=kind, session_id=None, pid=None, started_at=None, alive=thread.is_alive()))
    executor = getattr(app.state, "executor", None)
    if executor is not None and executor.thread is not None:
        out.append(Process(kind="scheduler", session_id=None, pid=None, started_at=None,
                           alive=executor.thread.is_alive()))
    return out


def router(engine):
    from .chat import guard
    api = APIRouter(prefix="/api", dependencies=[Depends(guard)])

    @api.get("/resources")
    def resources(request: Request) -> Resources:
        started = time.monotonic()
        executor = getattr(request.app.state, "executor", None)
        found = collect(engine, getattr(executor, "root", None))
        with Session(engine) as s:
            starts = {r.id: r.created_at for r in s.scalars(select(db.AgentSession).where(
                db.AgentSession.state.in_(ACTIVE_SESSION)))}
        procs = [p.model_copy(update=dict(started_at=_iso(starts.get(p.session_id)))) if p.session_id else p
                 for p in processes_of(request.app)]
        return Resources(workspaces=found, disk=disk_of(Path(local.WORKTREES)), processes=procs,
                         measured_at=_iso(time.time()) or "", seconds=round(time.monotonic() - started, 3))

    return api
