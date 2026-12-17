"""Milestone G level 1: deterministic readiness checks and activation records.

Every check reads the project's catalog entry and local Git state (status, refs, committed
files). Nothing here fetches from a remote, runs a project program or reads model output.
An activation record is a human decision (local header and origin guard): it stores the project,
the level, a hash of the settings it was taken against, who and when. It never changes a switch;
`agent_execution` and the other execution settings stay operator catalog values, so Pawns of
Divinity and ChampionsInsight stay execution-disabled whatever is recorded here.
"""
from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import database as db
from .gitsafe import MAX_OUTPUT, GitError, git_env, safe_args
from .policy import checked
from .projects import ProjectSpec
from .repo_state import DIFF_ARGS, drop_eol_only, parse_status_z, same_content_after_eol
from .secretscan import find_secret

Status = Literal["ok", "warning", "missing", "blocked"]
SEVERITY = {"ok": 0, "warning": 1, "missing": 2, "blocked": 3}
STOPS = ("missing", "blocked")
MAIN = ("main", "master")
MAX_FILES = 200
MAX_LEVEL = 4
# Generated or tool folders that are not agent-relevant assets.
GENERATED = {"node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target", ".pytest_cache",
             ".mypy_cache", ".ruff_cache", ".godot", ".import", ".vs", ".idea", ".gradle", "obj", "bin",
             ".cache", "coverage", ".next", ".tox"}


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Item(Out):
    id: Literal["repository", "remote", "instructions", "assets", "validation", "switches", "first_task"]
    label: str
    status: Status
    detail: str
    auto: bool
    files: list[str] = Field(default_factory=list)


class Activation(Out):
    id: str
    project_id: str
    level: int
    settings_hash: str
    approved_by: Literal["local-operator"]
    note: str | None
    created_at: datetime


class ActivationList(Out):
    activations: list[Activation]


class Readiness(Out):
    project_id: str
    name: str
    state: Literal["not_ready", "ready", "activated", "active"]
    level: int
    can_activate: bool
    next_level: int | None
    execution_enabled: bool
    settings_hash: str
    items: list[Item]
    activations: list[Activation]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: int = Field(ge=1, le=MAX_LEVEL)
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("note")
    @classmethod
    def safe_note(cls, value: str | None) -> str | None:
        if value and find_secret(value):
            raise ValueError("Activation note contains a credential value")
        return value


# ------------------------------------------------------------------ Git probes (read-only)
def run(root: Path, args: list[str], config: dict[str, str] | None = None) -> tuple[int, str]:
    """One read-only Git command through the hardened environment: (exit code, stdout).
    Failures, timeouts and oversized output are code -1 with no text; stderr is never surfaced."""
    try:
        env = dict(git_env(), GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1")
        if config:
            env["GIT_CONFIG_COUNT"] = str(len(config))
            for index, (key, value) in enumerate(config.items()):
                env[f"GIT_CONFIG_KEY_{index}"] = key
                env[f"GIT_CONFIG_VALUE_{index}"] = value
        proc = subprocess.run(["git", *safe_args(), *args], cwd=root, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError, GitError):
        return -1, ""
    if len(proc.stdout) > MAX_OUTPUT:
        return -1, ""
    return proc.returncode, proc.stdout.decode("utf-8", errors="replace")


def probe(root: Path, args: list[str]) -> str | None:
    code, out = run(root, args)
    return out if code == 0 else None


def probe_ok(root: Path, args: list[str]) -> bool:
    return run(root, args)[0] == 0


def branch_of(root: Path) -> str | None:
    return (probe(root, ["symbolic-ref", "--short", "-q", "HEAD"]) or "").strip() or None


def has_commit(root: Path) -> bool:
    return probe_ok(root, ["rev-parse", "--verify", "-q", "HEAD^{commit}"])


def uncommitted(root: Path) -> list[str] | None:
    """Paths with working tree changes (tracked edits and untracked files, not ignored ones)."""
    # Git status can invoke a registered clean/process filter while comparing tracked files.
    code, keys = run(root, ["config", "--null", "--name-only", "--get-regexp", r"^filter\..*\.(clean|process|required)$"])
    if code not in (0, 1):
        return None
    disabled = {key: "false" if key.endswith(".required") else "" for key in keys.split("\0") if key}
    code, out = run(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=dirty"],
                    disabled)
    if code != 0:
        return None
    entries = parse_status_z(out)

    def diff_names() -> str | None:
        diff_code, diff_out = run(root, [*DIFF_ARGS], disabled)
        return diff_out if diff_code == 0 else None

    return drop_eol_only(entries, diff_names, same_content_after_eol(root))


def committed_text(root: Path, name: str) -> str | None:
    return probe(root, ["show", f"HEAD:{name}"])


def worse(a: Status, b: Status) -> Status:
    return a if SEVERITY[a] >= SEVERITY[b] else b


# ------------------------------------------------------------------ checks
def item(id_, label, status, detail, auto=True, files=()):
    return Item(id=id_, label=label, status=status, detail=detail, auto=auto, files=list(files)[:MAX_FILES])


def check_repository(root: Path) -> Item:
    label = "Repository state"
    top = probe(root, ["rev-parse", "--show-toplevel"])
    if top is None or Path(top.rstrip("\r\n")).resolve() != root.resolve():
        return item("repository", label, "blocked", "Not a Git repository; agents work in worktrees of committed files.")
    if not has_commit(root):
        return item("repository", label, "blocked", "The repository has no commit yet; agents need a committed base.")
    files = uncommitted(root)
    if files is None:
        return item("repository", label, "blocked", "Git status could not be read.")
    branch = branch_of(root)
    notes, status = [], "ok"
    if files:
        status = "warning"
        notes.append(f"{len(files)} uncommitted file(s) that agents will not see; commit or stash them first")
    if branch is None:
        status = "warning"
        notes.append("HEAD is detached")
    elif branch not in MAIN:
        status = "warning"
        notes.append(f"HEAD is on {branch}, not main")
    detail = "; ".join(notes) + "." if notes else "Clean working tree on main."
    return item("repository", label, status, detail, files=files)


def check_remote(root: Path) -> Item:
    label = "Remote and push state"
    if not has_commit(root):
        return item("remote", label, "warning", "No commit to compare with a remote.")
    remotes = (probe(root, ["remote"]) or "").split()
    if not remotes:
        return item("remote", label, "warning", "No remote is configured, so nothing is backed up off this machine.")
    branch = branch_of(root)
    if branch is None:
        return item("remote", label, "warning", "HEAD is detached; the pushed state cannot be compared.")
    remote = "origin" if "origin" in remotes else remotes[0]
    ref = f"refs/remotes/{remote}/{branch}"
    if not probe_ok(root, ["rev-parse", "--verify", "-q", ref]):
        return item("remote", label, "warning", f"Remote {remote} is configured but {branch} has no remote-tracking ref (not pushed).")
    ahead = (probe(root, ["rev-list", "--count", f"{ref}..HEAD"]) or "").strip()
    behind = (probe(root, ["rev-list", "--count", f"HEAD..{ref}"]) or "").strip()
    if ahead == "0" and behind == "0":
        return item("remote", label, "ok", f"{branch} matches {remote}/{branch} (last known remote state; no fetch was made).")
    if ahead.isdigit() and int(ahead) > 0:
        return item("remote", label, "warning", f"{branch} is {ahead} commit(s) ahead of {remote}/{branch}; push to back them up.")
    if ahead.isdigit() and behind.isdigit():
        return item("remote", label, "warning", f"{branch} is behind {remote}/{branch} by {behind} commit(s).")
    return item("remote", label, "warning", "The local remote-tracking ref could not be compared.")


def check_instructions(root: Path) -> Item:
    label = "AGENTS.md and CLAUDE.md"
    committed = has_commit(root)
    status: Status = "ok"
    notes = []
    for name, required in (("AGENTS.md", True), ("CLAUDE.md", False)):
        blob = committed_text(root, name) if committed else None
        if blob is not None and blob.strip():
            continue
        try:
            path = checked(root, name)
            local = path.is_file() and path.stat().st_nlink == 1
            if local:
                with path.open("rb") as stream:
                    local = bool(stream.read(MAX_OUTPUT).strip())
        except OSError:
            local = False
        if local:
            status = worse(status, "warning")
            notes.append(f"{name} exists but is not committed, so agents will not see it")
        elif required:
            status = worse(status, "missing")
            notes.append(f"{name} is missing or empty (build, test and run instructions, files not to touch)")
        else:
            status = worse(status, "warning")
            notes.append(f"{name} is missing")
    return item("instructions", label, status, "; ".join(notes) + "." if notes else "Both files are committed.")


def ignored_entries(root: Path) -> list[str] | None:
    out = probe(root, ["ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"])
    if out is None:
        return None
    return [path.rstrip("/") for path in out.split("\0") if path]


def check_assets(root: Path, spec: ProjectSpec) -> Item:
    label = "Asset storage"
    assets = spec.assets
    if assets.mode == "link" and not assets.backup_confirmed:
        return item("assets", label, "blocked", "assets.mode is link but no asset backup is confirmed.", auto=False)
    notes, status = [], "ok"
    attrs = committed_text(root, ".gitattributes") if has_commit(root) else None
    if attrs and "filter=lfs" in attrs:
        status = worse(status, "warning")
        notes.append("Git LFS is in use; confirm LFS objects are available in worktrees")
    entries = ignored_entries(root)
    uncovered: list[str] = []
    for entry in entries or []:
        parts = entry.split("/")
        if any(part in GENERATED for part in parts):
            continue
        covered = any(entry == f or entry.startswith(f + "/") or f.startswith(entry + "/") for f in assets.folders)
        if not covered:
            uncovered.append(entry)
    if entries is None:
        status = worse(status, "warning")
        notes.append("git-ignored files could not be listed")
    if uncovered:
        status = worse(status, "warning")
        notes.append(f"{len(uncovered)} git-ignored path(s) are not in assets.folders (mode {assets.mode}); agents will not get them"
                     if assets.mode != "none" else
                     f"{len(uncovered)} git-ignored path(s) exist and assets.mode is none; agents will not see them")
    for folder in assets.folders:
        if not (root / folder).is_dir():
            status = worse(status, "warning")
            notes.append(f"configured asset folder {folder} does not exist")
    if assets.mode == "link":
        status = worse(status, "warning")
        notes.append("link mode lets agents write the live asset folders, which Git cannot undo (backup confirmed)")
    head = f"assets.mode {assets.mode}" + (f", folders {', '.join(assets.folders)}" if assets.folders else "")
    detail = head + ("; " + "; ".join(notes) if notes else "; no git-ignored asset folders found") + "."
    return item("assets", label, status, detail, auto=assets.mode != "link", files=uncovered)


def check_validation(spec: ProjectSpec) -> Item:
    label = "Validation commands"
    setup = spec.validation
    if setup is None:
        return item("validation", label, "warning",
                    "No validation profile is recorded; level 1 does not need one, level 2 does.")
    names = ", ".join(c.name for c in setup.profile.checks)
    return item("validation", label, "ok", f"{len(setup.profile.checks)} check(s) recorded: {names}.")


def check_switches(spec: ProjectSpec) -> Item:
    label = "Execution switches"
    perms, pol = spec.permissions, spec.execution
    if not perms.agent_execution:
        return item("switches", label, "missing",
                    "agent_execution is off in the catalog; the operator turns it on there. Activation never does.")
    if not pol.roles:
        return item("switches", label, "missing", "No execution roles are configured.")
    status: Status = "ok"
    detail = (f"agent_execution on; roles {', '.join(pol.roles)}; mode {pol.mode}; concurrency {pol.concurrency}; "
              f"task mode {pol.task_mode}")
    if pol.allow_full_access:
        status = "warning"
        detail += "; allow_full_access is on"
    return item("switches", label, status, detail + ".")


def settings_hash(spec: ProjectSpec) -> str:
    from .execution import policy_hash
    from .plans import digest
    return digest(dict(policy=policy_hash(spec), assets=spec.assets.model_dump(mode="json")))


def activations_of(s, project_id: str) -> list[db.Activation]:
    return list(s.scalars(select(db.Activation).filter_by(project_id=project_id)
                          .order_by(db.Activation.created_at.desc(), db.Activation.id).limit(200)))


def activation_view(row: db.Activation) -> Activation:
    return Activation(id=row.id, project_id=row.project_id, level=row.level, settings_hash=row.settings_hash,
                      approved_by=row.approved_by, note=row.note, created_at=row.created_at.replace(tzinfo=timezone.utc))


def check_first_task(s, project_id: str) -> Item:
    label = "First supervised task"
    since = s.scalar(select(db.Activation.created_at).filter_by(project_id=project_id, level=1)
                     .order_by(db.Activation.created_at).limit(1))
    if since is None:
        return item("first_task", label, "warning", "Record level 1 activation, then run, review and merge one small task.")
    done = s.scalar(select(db.Integration.id).where(
        db.Integration.project_id == project_id, db.Integration.state.in_(("merged", "validated")),
        db.Integration.created_at > since).limit(1))
    if done:
        return item("first_task", label, "ok", "A task branch was merged after the level 1 record; the project is active.")
    return item("first_task", label, "warning",
                "Run one small task, review it and merge it (a human click); the project then shows active.")


def assess(engine, project_id: str, spec: ProjectSpec) -> Readiness:
    root = Path(spec.root)
    with Session(engine) as s:
        records = activations_of(s, project_id)
        first = check_first_task(s, project_id)
        level = s.scalar(select(db.Activation.level).filter_by(project_id=project_id)
                         .order_by(db.Activation.level.desc()).limit(1)) or 0
    items = [check_repository(root), check_remote(root), check_instructions(root), check_assets(root, spec),
             check_validation(spec), check_switches(spec), first]
    can = not any(i.status in STOPS for i in items)
    if not can:
        state = "not_ready"
    elif level == 0:
        state = "ready"
    else:
        state = "active" if first.status == "ok" else "activated"
    return Readiness(project_id=project_id, name=spec.name, state=state, level=level, can_activate=can,
                     next_level=level + 1 if level < MAX_LEVEL else None,
                     execution_enabled=spec.permissions.agent_execution, settings_hash=settings_hash(spec),
                     items=items, activations=[activation_view(r) for r in records])


# ------------------------------------------------------------------ routes
def next_level(s: Session, project_id: str) -> int:
    """The only level that may be recorded next: the highest recorded plus one (1 when none)."""
    return (s.scalar(select(func.max(db.Activation.level)).filter_by(project_id=project_id)) or 0) + 1


def not_next(expected: int) -> HTTPException:
    return HTTPException(409, dict(code="not_next_level", detail=f"Only level {expected} can be recorded next",
                                   expected_level=expected))


def router(engine):
    from .chat import guard
    from .execution import OPERATOR
    api = APIRouter(prefix="/api/projects/{project_id}", dependencies=[Depends(guard)])

    def project(request: Request, project_id: str):
        spec = request.app.state.active.get(project_id)
        if not spec:
            raise HTTPException(404)
        return spec

    @api.get("/readiness")
    def readiness(project_id: str, spec: ProjectSpec = Depends(project)) -> Readiness:
        return assess(engine, project_id, spec)

    @api.get("/activation")
    def listing(project_id: str, spec: ProjectSpec = Depends(project)) -> ActivationList:
        with Session(engine) as s:
            return ActivationList(activations=[activation_view(r) for r in activations_of(s, project_id)])

    @api.post("/activation", status_code=201)
    def record(project_id: str, data: Record, spec: ProjectSpec = Depends(project)) -> Activation:
        """Human decision only. Refused while an item is missing or blocked, and for any level but
        the highest recorded plus one, each level once per project. Changes no switch."""
        report = assess(engine, project_id, spec)
        stopped = [i.id for i in report.items if i.status in STOPS]
        if stopped:
            raise HTTPException(409, dict(code="not_ready", detail="Items are missing or blocked: " + ", ".join(stopped),
                                          items=stopped))
        try:
            with Session(engine) as s, s.begin():
                expected = next_level(s, project_id)
                if data.level != expected:
                    raise not_next(expected)
                row = db.Activation(project_id=project_id, level=data.level, settings_hash=report.settings_hash,
                                    approved_by=OPERATOR, note=(data.note or "").strip() or None)
                s.add(row)
                s.flush()
                return activation_view(row)
        except IntegrityError:
            # A concurrent request recorded the same level between the check and the insert.
            with Session(engine) as s:
                raise not_next(next_level(s, project_id))

    return api
