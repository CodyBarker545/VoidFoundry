"""Operator-managed project metadata. Registration never grants execution."""

import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StrictBool, StringConstraints, TypeAdapter, model_validator
from sqlalchemy import select

from . import database as db
from .profiles import profiles
from .planning import Key, Label, Strict
from .policy import ROOT, WORKSPACES, checked
from .scope import valid_glob
from .worker_agents import AgentBinding
from .correction import CorrectionPolicy
from .validation import ValidationProfile

GLOBAL_PROFILES = (
    "orchestrator",
    "engineering_lead",
    "code_reviewer",
    "qa_engineer",
    "security_reviewer",
    "performance_engineer",
    "ui_engineer",
)


ProviderName = Literal["codex", "claude", "mock"]


class Preference(Strict):
    provider: ProviderName
    instructions: str = Field(default="", max_length=2000)
    model: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


class Permissions(Strict):
    """Independent operator switches. Agent execution only ever writes disposable
    workspaces; applying changes to the project has no enabled state (Milestone D)."""
    conversation: bool = False
    planning: bool = False
    agent_execution: bool = False
    apply_changes: Literal[False] = False
    providers: tuple[ProviderName, ...] = Field(default=(), max_length=3)
    local_models_only: StrictBool = Field(default=False, exclude_if=lambda enabled: not enabled)

    @model_validator(mode="after")
    def ordered(self):
        if self.planning and not self.conversation:
            raise ValueError("planning requires conversation")
        if self.agent_execution and not self.planning:
            raise ValueError("agent execution requires planning")
        if len(set(self.providers)) != len(self.providers):
            raise ValueError("duplicate provider")
        if self.local_models_only and set(self.providers) - {"mock"}:
            raise ValueError("local-only projects may only use the mock chat provider")
        return self


class PathClass(Strict):
    globs: tuple[str, ...] = Field(min_length=1, max_length=32)
    protection: Literal["writable", "read_only", "denied"] = "read_only"

    @model_validator(mode="after")
    def patterns(self):
        for glob in self.globs:
            valid_glob(glob)
        return self


class ExecutionPolicy(Strict):
    """Operator-owned limits for disposable-workspace execution. Model output never
    reaches this object; plans can only narrow it."""
    roles: tuple[Key, ...] = Field(default=(), max_length=4)
    path_classes: dict[Key, PathClass] = Field(default_factory=dict, max_length=32)
    role_write: dict[Key, tuple[Key, ...]] = Field(default_factory=dict)
    agent_bindings: dict[Key, AgentBinding] = Field(default_factory=dict, max_length=4)
    max_files: int = Field(default=20, ge=1, le=50)
    max_file_bytes: int = Field(default=131072, ge=1024, le=2_097_152)
    max_prompt_chars: int = Field(default=60000, ge=8000, le=90000)
    timeout: int = Field(default=180, ge=30, le=600)
    concurrency: int = Field(default=1, ge=1, le=3)
    max_attempts: int = Field(default=3, ge=1, le=3)
    # Agent runtime (Milestone C). The human picks a session mode at or below the ceiling.
    # bypassPermissions / danger-full-access have no representation here at all.
    mode_ceiling: Literal["plan", "ask", "auto"] = "plan"
    max_turns: int = Field(default=20, ge=1, le=100)
    max_tool_calls: int = Field(default=400, ge=1, le=400)
    session_timeout: int = Field(default=1800, ge=60, le=14400)
    # Where agents run (docs/AGENT_RUNTIME.md §2): "local" uses Git worktrees on Windows with the
    # operator's own CLI setup; "isolated" uses the vf-worker WSL2 distribution.
    mode: Literal["local", "isolated"] = "local"
    # Full-access session modes (Claude bypassPermissions, Codex danger-full-access) exist only
    # in local mode, only for human-driven sessions, and only when the operator sets this.
    allow_full_access: bool = False
    # Permission mode of task sessions (C2, C7). The contract answers every approval request
    # in either mode; Auto lets in-worktree edits run without one. Never above the ceiling.
    task_mode: Literal["ask", "auto"] = "ask"
    # Opt-in best of two (Milestone D): every dispatched task runs once on Claude and once on
    # Codex under one contract, and the operator picks (candidate-decision). Off by default.
    best_of_two: bool = False

    @model_validator(mode="after")
    def consistent(self):
        if self.best_of_two:
            if self.mode != "local":
                raise ValueError("best of two is only available in local mode")
            if self.concurrency < 2:
                raise ValueError("best of two runs two attempts at once and needs concurrency of at least 2")
            if self.agent_bindings:
                raise ValueError("best of two cannot be combined with runtime agent bindings")
        if self.allow_full_access and self.mode != "local":
            raise ValueError("full access is only available in local mode")
        if self.task_mode == "auto" and self.mode_ceiling != "auto":
            raise ValueError("task_mode auto needs an auto ceiling")
        if "orchestrator" in self.roles or len(set(self.roles)) != len(self.roles):
            raise ValueError("invalid execution roles")
        if set(self.role_write) - set(self.roles):
            raise ValueError("write classes for a role that cannot execute")
        if set(self.agent_bindings) - set(self.roles):
            raise ValueError("runtime agent binding for a role that cannot execute")
        for classes in self.role_write.values():
            for name in classes:
                if name not in self.path_classes or self.path_classes[name].protection != "writable":
                    raise ValueError("role may only write writable path classes")
        return self

    def globs(self, role):
        allow = [g for c in self.role_write.get(role, ()) for g in self.path_classes[c].globs]
        deny = [g for c in self.path_classes.values() if c.protection != "writable" for g in c.globs]
        return allow, deny

    def classes_for(self, role):
        return tuple(self.role_write.get(role, ()))


class Assets(Strict):
    """Git-ignored assets in local mode (docs/AGENT_RUNTIME.md §13). `link` lets agents write
    your live asset folders, which Git cannot undo, so it needs a confirmed backup."""
    mode: Literal["copy", "link", "none"] = "copy"
    # Project-relative folders (no wildcards). Copy brings their git-ignored files into each
    # worktree as a read-only snapshot; link mounts the live folder with a directory junction.
    folders: tuple[str, ...] = Field(default=(), max_length=16)
    backup_confirmed: bool = False
    max_copy_mb: int = Field(default=2048, ge=1, le=65536)

    @model_validator(mode="after")
    def backed_up(self):
        if self.mode == "link" and not self.backup_confirmed:
            raise ValueError("assets.mode link requires a confirmed asset backup")
        for folder in self.folders:
            valid_glob(folder)
            if any(c in folder for c in "*?[") or folder.endswith("/") or folder.split("/")[0].casefold() == ".git":
                raise ValueError(f"asset folder {folder!r} must be a plain project-relative folder")
        return self


RuleId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")]
DEFAULT_CROSS_PROVIDER_LINES = 500
DEFAULT_CROSS_PROVIDER_PATHS = (
    "**/.github/**", ".github/**", "**/migrations/**", "**/auth/**", "**/permissions/**", "**/auth.*",
    "**/permission*.*", "**/AGENTS.md", "**/CLAUDE.md", "**/*.lock", "**/*-lock.json",
    "**/pnpm-lock.yaml", "**/packages.lock.json", "**/pyproject.toml", "**/package.json",
    "**/Dockerfile*", "**/Makefile", "**/*.csproj", "**/CMakeLists.txt", "**/.gitlab-ci.yml",
    "**/azure-pipelines.yml", "**/Jenkinsfile", "**/.circleci/**",
)


class ReviewPolicy(Strict):
    """Independent review of a validated task branch (Milestone D, review.py), operator-owned.
    `require_cross_provider` lists globs (protected paths): a patch touching one needs a reviewer
    from another provider, and so does a patch over `cross_provider_lines` changed lines.
    The defaults always apply while `mode` is "on" (operator globs are added, a lower line threshold
    is kept). Only `mode: "off"` with an `opt_out_reason` replaces them. "off" without a reason is
    not honoured: the policy stays on with the defaults and `warning` says so.
    Without another provider available, such a review fails closed (the branch is held)."""
    mode: Literal["on", "off"] = "on"
    require_cross_provider: tuple[str, ...] = Field(default=(), max_length=32)
    cross_provider_lines: int = Field(default=0, ge=0, le=100_000)
    opt_out_reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] | None = None
    timeout: int = Field(default=600, ge=30, le=3600)
    # Set only by effective(), for the operator (GET /tasks policy.review_policy.warning).
    warning: str | None = Field(default=None, exclude_if=lambda value: value is None)
    # Extra project rules the reviewer may cite, by id (operator text, never model output).
    rules: dict[RuleId, Annotated[str, StringConstraints(min_length=1, max_length=500)]] = Field(
        default_factory=dict, max_length=16)

    @model_validator(mode="after")
    def patterns(self):
        from .secretscan import find_secret

        if self.opt_out_reason and find_secret(self.opt_out_reason):
            raise ValueError("opt_out_reason contains a credential value")
        for glob in self.require_cross_provider:
            valid_glob(glob)
        return self

    def effective(self) -> "ReviewPolicy":
        if self.mode == "off" and self.opt_out_reason:
            return self.model_copy(update=dict(warning=None))
        warning = (None if self.mode == "on" else
                   "review mode 'off' ignored: opt_out_reason is missing, so review stays on with the platform defaults")
        globs = tuple(dict.fromkeys((*DEFAULT_CROSS_PROVIDER_PATHS, *self.require_cross_provider)))
        lines = min(DEFAULT_CROSS_PROVIDER_LINES, self.cross_provider_lines or DEFAULT_CROSS_PROVIDER_LINES)
        return self.model_copy(update=dict(mode="on", require_cross_provider=globs,
                                           cross_provider_lines=lines, warning=warning))


class ValidationSetup(Strict):
    """Platform validation of task branches (Milestone D), operator-owned: which checks run on a
    fresh checkout after each task session, and how many correction rounds the agent gets.
    The catalog may omit `review`; the effective policy still protects the platform defaults."""
    profile: ValidationProfile
    correction: CorrectionPolicy = CorrectionPolicy()
    review: ReviewPolicy | None = Field(default=None, exclude_if=lambda value: value is None)
    # Revert a merge automatically when its post-integration validation fails (default off).
    # Left out of the dump (and the policy hash) while off, so existing approvals stay valid.
    revert_on_failure: bool = Field(default=False, exclude_if=lambda value: value is False)
    _approved_requirement_keys: tuple[str, ...] = PrivateAttr(default=())

    def review_policy(self) -> ReviewPolicy:
        return (self.review or ReviewPolicy()).effective()

    @property
    def approved_requirement_keys(self) -> tuple[str, ...]:
        return self._approved_requirement_keys

    def with_approved_requirement(self, key: str) -> "ValidationSetup":
        setup = self.model_copy()
        setup._approved_requirement_keys = tuple(sorted({*self._approved_requirement_keys, key}))
        return setup


class ProjectSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    root: Path
    name: Label
    marker: str | None
    context_chars: int = Field(default=46000, ge=8000, le=46000)
    default: bool = False
    description: str = ""
    technologies: tuple[str, ...] = ()
    sections: tuple[str, ...] = ()
    specialties: tuple[str, ...] = ()
    profiles: tuple[str, ...] = ()
    excluded_roles: tuple[Key, ...] = ()
    preferences: dict[Key, Preference] = Field(default_factory=dict)
    knowledge: dict[str, Literal["T1", "T3", "T4", "untrusted"]] = Field(default_factory=dict, max_length=32)
    permissions: Permissions = Field(default_factory=Permissions)
    execution: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    assets: Assets = Field(default_factory=Assets)
    # None: no platform validation, exactly the behaviour before Milestone D.
    validation: ValidationSetup | None = None
    execution_enabled: Literal[False] = False  # legacy flag: the real tree is never written

    @property
    def team(self):
        return tuple(dict.fromkeys(role for role in (*GLOBAL_PROFILES, *self.profiles)
                                   if role not in self.excluded_roles))

    @model_validator(mode="after")
    def assignments(self):
        if "orchestrator" not in self.team or not set(self.excluded_roles) <= set(GLOBAL_PROFILES):
            raise ValueError("invalid role exclusions")
        if set(self.preferences) - set(self.team):
            raise ValueError("preference for unassigned role")
        if set(self.execution.roles) - set(self.team):
            raise ValueError("execution role not assigned to project")
        if self.permissions.agent_execution and not (self.execution.roles and self.execution.role_write):
            raise ValueError("agent execution needs explicit roles and write classes")
        if (self.permissions.local_models_only and self.permissions.agent_execution
                and set(self.execution.roles) - self.execution.agent_bindings.keys()):
            raise ValueError("local-only execution needs a runtime agent binding for every enabled role")
        if self.execution.best_of_two and not {"claude", "codex"} <= set(self.permissions.providers):
            raise ValueError("best of two needs both claude and codex in the permitted providers")
        return self


def overlaps(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def verify_root(spec):
    root = checked(spec.root).resolve(strict=True)
    if root != spec.root or any(overlaps(root, p) for p in (ROOT, WORKSPACES)):
        raise PermissionError("project overlaps a reserved location")
    if spec.marker is None:
        if spec.permissions.agent_execution or not root.is_dir():
            raise PermissionError("concept roots cannot execute")
        return root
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


def catalog_path():
    """Operator override for disposable demonstrations; defaults to the shipped catalog."""
    override = os.environ.get("VF_PROJECTS_FILE")
    return Path(override) if override else ROOT / "backend/projects.json"


def catalog():
    specs = TypeAdapter(list[ProjectSpec]).validate_json(catalog_path().read_bytes())
    if sum(p.default for p in specs) != 1:
        raise ValueError("exactly one default project is required")
    if len({p.name.casefold() for p in specs}) != len(specs):
        raise ValueError("duplicate project name")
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
