"""Operator-managed project metadata. Registration never grants execution."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import select

from . import database as db
from .profiles import profiles
from .policy import ROOT, WORKSPACES, checked

GLOBAL_PROFILES = (
    "orchestrator",
    "engineering_lead",
    "code_reviewer",
    "qa_engineer",
    "security_reviewer",
    "performance_engineer",
    "ui_engineer",
)


class ProjectSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    root: Path
    name: str = Field(min_length=1)
    marker: str
    default: bool = False
    description: str = ""
    technologies: tuple[str, ...] = ()
    sections: tuple[str, ...] = ()
    specialties: tuple[str, ...] = ()
    profiles: tuple[str, ...] = ()
    knowledge: dict[str, Literal["T1", "T3", "T4", "untrusted"]] = Field(default_factory=dict, max_length=32)
    execution_enabled: Literal[False] = False


def overlaps(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def verify_root(spec):
    root = checked(spec.root).resolve(strict=True)
    if root != spec.root or any(overlaps(root, p) for p in (ROOT, WORKSPACES)):
        raise PermissionError("project overlaps a reserved location")
    git = root / ".git"
    if (
        not git.is_dir()
        or git.is_symlink()
        or git.is_junction()
        or not checked(root, spec.marker).is_file()
    ):
        raise PermissionError("expected repository and project marker")
    for section in spec.sections:
        if (
            ".." in Path(section).parts
            or Path(section).anchor
            or not section.strip("./\\")
        ):
            raise PermissionError("invalid index section")
    return root


def catalog():
    specs = TypeAdapter(list[ProjectSpec]).validate_json(
        (ROOT / "backend/projects.json").read_bytes()
    )
    if sum(p.default for p in specs) != 1:
        raise ValueError("exactly one default project is required")
    known = profiles().keys()
    if not set(GLOBAL_PROFILES) <= known:
        raise ValueError("missing global design profile")
    roots = []
    for spec in specs:
        if not set(spec.profiles) <= known:
            raise ValueError("unknown project profile")
        root = verify_root(spec)
        if any(overlaps(root, other) for other in roots):
            raise PermissionError("project roots must be disjoint")
        roots.append(root)
    return specs


def register(session, specs):
    rows = {Path(p.path): p for p in session.scalars(select(db.Project))}
    for spec in specs:
        root = verify_root(spec)
        if any(other != root and overlaps(root, other) for other in rows):
            raise PermissionError("overlapping project")
        if root not in rows:
            rows[root] = db.Project(path=str(root))
            session.add(rows[root])
        rows[root].name = spec.name
        rows[root].is_default = spec.default
    for path, row in rows.items():
        if path not in {p.root for p in specs}:
            row.is_default = False


def index(root):
    """Index names only in explicitly registered source sections."""
    for spec in catalog():
        if spec.root == root:
            yield from section_names(spec)


def section_names(spec):
    root = verify_root(spec)
    for name in spec.sections:
        try:
            entry = checked(root, name)
        except OSError:
            continue
        if entry.is_file():
            yield name
            continue
        for directory, dirs, files in entry.walk(on_error=lambda _: None):

            def permitted(child, directory=directory):
                if child.lower() in {
                    "node_modules",
                    "obj",
                    "bin",
                    "artifacts",
                    "__pycache__",
                } or child.startswith("."):
                    return False
                try:
                    path = checked(root, str((directory / child).relative_to(root)))
                    return (
                        not any(path.is_relative_to(p) for p in (ROOT, WORKSPACES))
                        and not (path / ".git").exists()
                    )
                except OSError:
                    return False

            dirs[:] = [d for d in dirs if permitted(d)]
            for f in files:
                if permitted(f):
                    yield str((directory / f).relative_to(root))
