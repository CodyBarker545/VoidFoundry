"""Operator-only registrations and versioned approved sources."""
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections import Counter
from pathlib import Path, PureWindowsPath
from typing import Literal

from pydantic import Field, StrictBool, model_validator
from sqlalchemy import select

from . import database as db, projects
from .gitsafe import GitError, git, git_bytes
from .knowledge import Index, SENSITIVE, read_document
from .planning import Strict, Label
from .plans import digest
from .policy import checked
from .secretscan import find_secret


TEMPLATE_MAX = 65536
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
# Non-authority spec fields a template may set. Everything else is refused, and the fields that
# would grant permissions or execution are named so the error is unambiguous.
TEMPLATE_FIELDS = {"marker", "description", "technologies", "sections", "specialties", "execution"}
TEMPLATE_EXECUTION = {"max_files", "max_file_bytes", "max_prompt_chars", "timeout", "max_attempts"}
AUTHORITY = {"permissions", "providers", "agent_execution", "best_of_two", "roles", "role_write",
             "path_classes", "agent_bindings", "allow_full_access", "mode_ceiling", "task_mode",
             "validation", "assets", "preferences", "profiles", "execution_enabled", "apply_changes"}


class Template(Strict):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    description: str = Field(min_length=1, max_length=300)
    sets: dict


def refuse_authority(sets):
    unknown = set(sets) - TEMPLATE_FIELDS
    nested = set(sets.get("execution") or {}) - TEMPLATE_EXECUTION
    if unknown or nested:
        bad = sorted(unknown | nested)
        kind = "authority" if set(bad) & AUTHORITY else "unsupported"
        raise ValueError(f"template sets {kind} field(s): {', '.join(bad)}")


def relative_path(value):
    """Same rules as projects.verify_root sections and policy.checked: relative, inside the repo."""
    if not isinstance(value, str):
        raise ValueError("template path must be a string")
    name = PureWindowsPath(value)
    if (not value.strip("./\\") or name.anchor or name.drive
            or ".." in name.parts or "\0" in value or find_secret(value)):
        raise ValueError(f"template path is not a plain relative path: {value!r}")


def read_template(path):
    with Path(path).open("rb") as f:
        raw = f.read(TEMPLATE_MAX + 1)
    if len(raw) > TEMPLATE_MAX:
        raise ValueError("template file too large")
    template = Template.model_validate_json(raw)
    if template.name != Path(path).stem:
        raise ValueError("template name must match its file name")
    refuse_authority(template.sets)
    for value in (*template.sets.get("sections", ()), *([template.sets["marker"]] if "marker" in template.sets else [])):
        relative_path(value)
    # The real models decide validity; a probe spec must build from the defaults.
    projects.ProjectSpec(root=Path("."), name="probe", **{**dict(marker=None), **template.sets})
    return template, hashlib.sha256(raw).hexdigest()


def templates():
    return {t.name: (t, h) for t, h in (read_template(p) for p in sorted(TEMPLATES.glob("*.json")))}


def describe_templates():
    return [dict(name=t.name, description=t.description, sets=t.sets, hash=h) for t, h in templates().values()]


class Registration(Strict):
    name: Label
    folder: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9 _.-]{0,79}$")
    mode: Literal["create", "register", "link", "new"]
    marker: Label | None = None
    template: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,39}$")
    confirmed: StrictBool = False
    # link: an existing folder anywhere. new: parent + folder, created here. Both modes only.
    path: str | None = Field(default=None, min_length=1, max_length=260)
    parent: str | None = Field(default=None, min_length=1, max_length=260)
    init_git: StrictBool = False
    execution: StrictBool = True
    providers: list[Literal["claude", "codex"]] = Field(default=["claude", "codex"], min_length=1, max_length=2)

    @model_validator(mode="after")
    def shape(self):
        extra = {"path", "parent", "init_git", "execution", "providers"} & self.model_fields_set
        if self.mode in ("create", "register"):
            if self.folder is None or extra:
                raise ValueError("folder is required and link/new fields are not allowed in this mode")
        elif self.marker is not None:
            raise ValueError("marker is chosen by the platform in link/new mode")
        elif self.mode == "link":
            if self.path is None or self.folder is not None or self.parent is not None:
                raise ValueError("link takes a path only")
        elif self.parent is None or self.folder is None or self.path is not None:
            raise ValueError("new takes a parent and a folder")
        if len(set(self.providers)) != len(self.providers):
            raise ValueError("duplicate provider")
        return self


# ---------------------------------------------------------------- link / new (T-DIR-10a)
GAME = ("d:", "softwareeng", "game")
HIDDEN_NAMES = {"championsinsight"}
MARKERS = ("README.md", "package.json", "pyproject.toml", "project.godot")
SKIP_DIRS = {".git", "node_modules", ".venv"}
FILE_CAP = 100000
BIG_FILE = 50 * 1024 * 1024
LISTED = 50
GITIGNORE = "__pycache__/\nnode_modules/\n.venv/\n*.log\n.env\n"
# State conflicts answer 409; everything else a refusal returns is 422.
CONFLICTS = {"overlap", "foundry_checkout", "name_conflict", "exists", "no_git", "no_marker", "refused_files", "catalog_changed"}


class Refusal(Exception):
    """A coded refusal for the link/new flow: the route answers with {code, detail, files?}."""

    def __init__(self, code, detail="", files=None):
        super().__init__(code)
        self.code, self.detail, self.files = code, detail or code.replace("_", " "), files
        self.status = 409 if code in CONFLICTS else 422


def protected(text, ancestors=True):
    """String-level and case-insensitive, so it never touches the disk. The human's own projects
    can only be linked by editing the catalog by hand."""
    parts = tuple(p.rstrip("\\ .").casefold() for p in PureWindowsPath(text).parts)
    if HIDDEN_NAMES & set(parts):
        return True
    if parts[:3] == GAME:
        return True
    return ancestors and bool(parts) and parts == GAME[:len(parts)]


def absolute(text):
    """Local drive paths only: no UNC, device or extended prefixes, no dot segments."""
    name = PureWindowsPath(text)
    return bool(name.drive and name.root and not text.startswith("\\\\") and not text.startswith("//")
                and not (name.drive.startswith("\\\\") or ":" in text[2:] or "\0" in text)
                and not {".", ".."} & set(name.parts))


def reparse(path):
    try:
        checked(path)
        return False
    except PermissionError:
        return True


def sound(path, problems):
    """Existing, canonical, link-free directory. Appends a problem code and returns None if not."""
    try:
        real = Path(path).resolve(strict=True)
    except OSError:
        problems.append("not_found")
        return None
    if os.path.normcase(str(real)) != os.path.normcase(str(Path(path))) or reparse(real):
        problems.append("link")
        return None
    if not real.is_dir():
        problems.append("not_directory")
        return None
    if real.parent == real:
        problems.append("drive_root")
        return None
    return real


def refusable(rel):
    name = rel.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return bool(find_secret(rel) or name.startswith((".env", "id_rsa")) or name.endswith((".pem", ".key")))


def walk_files(root):
    """Capped file listing without Git: skips .git, node_modules and .venv."""
    found = []
    for directory, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.casefold() not in SKIP_DIRS]
        for f in files:
            found.append(os.path.relpath(os.path.join(directory, f), root))
            if len(found) >= FILE_CAP:
                return found
    return found


def default_ignored(rel):
    """What the .gitignore written here would hide, so a preview matches the real commit."""
    parts = rel.replace("\\", "/").split("/")
    return "__pycache__" in parts[:-1] or parts[-1] == ".env" or parts[-1].endswith(".log")


def oversize(root, rel):
    try:
        return (Path(root) / rel).lstat().st_size > BIG_FILE
    except OSError:
        return False


def flagged(root, names):
    return sorted(n for n in names if refusable(n) or oversize(root, n))


def git_facts(root):
    """Read-only. Files respect .gitignore."""
    git_dir = root / ".git"
    if git_dir.is_symlink() or git_dir.is_junction() or not git_dir.is_dir():
        return None, []
    try:
        branch = git(["symbolic-ref", "--short", "-q", "HEAD"], cwd=root, check=False).strip() or None
    except (GitError, OSError, subprocess.SubprocessError):
        branch = None
    try:
        clean = not git(["status", "--porcelain"], cwd=root).strip()
    except (GitError, OSError, subprocess.SubprocessError):
        clean = None
    try:
        raw = git_bytes(["ls-files", "-co", "--exclude-standard", "-z"], cwd=root, timeout=60, limit=64 << 20)
        files = [f for f in raw.decode("utf-8", errors="replace").split("\0") if f][:FILE_CAP]
    except (GitError, OSError, subprocess.SubprocessError):
        files = []
    return dict(present=True, branch=branch, clean=clean), files


def pick_marker(root, template_marker):
    if (root / "README.md").is_file():
        return "README.md"
    if template_marker and not find_secret(template_marker) and (root / template_marker).is_file():
        return template_marker
    return next((m for m in MARKERS if (root / m).is_file()), None)


def common_dir(root):
    """Resolved `git rev-parse --git-common-dir` of a folder, read-only; None if it is no repository."""
    try:
        out = git(["rev-parse", "--git-common-dir"], cwd=root, timeout=10).strip()
        return os.path.normcase(str((Path(root) / out).resolve(strict=True)))
    except (GitError, OSError, subprocess.SubprocessError):
        return None


def examine(session, state, data):
    """Everything link/new checks, shared by preview and register. Writes nothing."""
    facts = dict(path=None, exists=False, is_dir=False, git=None, files=0, refused_files=[], marker=None,
                 overlaps=[], protected=False, problems=[], root=None, create=False, template=None, has_git=False)
    problems = facts["problems"]
    new = data.mode == "new"
    base = data.parent if new else data.path
    folder = data.folder if new else None
    facts["path"] = str(PureWindowsPath(base) / folder) if new and folder else base
    if not absolute(base) or (new and (os.path.isreserved(folder) or folder.endswith("."))):
        problems.append("invalid_path")
        return facts
    # Protected locations first, on strings, before any disk access.
    facts["protected"] = protected(facts["path"]) or protected(base, ancestors=False)
    if facts["protected"]:
        problems.append("protected_location")
        return facts
    if find_secret(data.name) or find_secret(PureWindowsPath(facts["path"]).name):
        problems.append("secret_name")
        return facts
    if data.template is not None:
        facts["template"] = templates().get(data.template)
        if facts["template"] is None:
            problems.append("unknown_template")
            return facts
    base_real = sound(base, problems)
    if base_real is None:
        return facts
    if protected(str(base_real), ancestors=not new):
        facts["protected"] = True
        problems.append("protected_location")
        return facts
    root = base_real / folder if new else base_real
    facts["root"] = root
    reserved = [projects.ROOT, projects.WORKSPACES, *(Path(p) for p in session.scalars(select(db.Project.path)))]
    facts["overlaps"] = [str(p) for p in reserved if projects.overlaps(root, p)]
    if facts["overlaps"]:
        problems.append("overlap")
    if not new and os.path.lexists(root / ".git"):
        ours = common_dir(projects.ROOT)
        if ours is not None and common_dir(root) == ours:
            problems.append("foundry_checkout")
    if any(p.name.casefold() == data.name.casefold() for p in state.projects):
        problems.append("name_conflict")
    if new:
        if os.path.lexists(root):
            problems.append("exists")
            return facts
        facts.update(create=True, files=1, marker="README.md")
        return facts
    facts.update(exists=True, is_dir=True)
    git_info, files = git_facts(root)
    facts["has_git"] = os.path.lexists(root / ".git")
    if facts["has_git"] and git_info is None:
        problems.append("git_invalid")
        return facts
    facts["git"] = git_info
    if not facts["has_git"]:
        files = walk_files(root)
        if not os.path.lexists(root / ".gitignore"):
            files = [f for f in files if not default_ignored(f)]
        if not data.init_git:
            problems.append("no_git")
        else:
            facts["refused_files"] = flagged(root, files)[:LISTED]
            if facts["refused_files"]:
                problems.append("refused_files")
    facts["files"] = len(files)
    chosen = facts["template"]
    facts["marker"] = pick_marker(root, chosen[0].sets.get("marker") if chosen else None)
    if facts["marker"] is None:
        problems.append("no_marker")
    return facts


def preview(session, state, data):
    facts = examine(session, state, data)
    facts.pop("root"), facts.pop("create"), facts.pop("has_git")
    facts.pop("template")
    return facts


def remove_tree(path):
    def writable(func, target, _):
        os.chmod(target, stat.S_IWRITE)
        func(target)
    shutil.rmtree(path, onerror=writable)


def initialize(root, name, new):
    """Create the repository and its first commit. Returns an undo function; on a refusal or any
    failure everything this request created is removed first."""
    made = []
    if new:
        root.mkdir()

    def undo():
        if new:
            remove_tree(root)
            return
        for item in reversed(made):
            if item.name == ".git" and item.exists():
                remove_tree(item)
            elif item.name != ".git":
                item.unlink(missing_ok=True)

    try:
        if new:
            (root / "README.md").write_text(f"# {name}\n", encoding="utf-8")
        made.append(root / ".git")
        git(["init", "-q", "--template=", "-b", "main"], cwd=root)
        if not os.path.lexists(root / ".gitignore"):
            (root / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
            made.append(root / ".gitignore")
        git(["add", "-A"], cwd=root, timeout=120)
        staged = git_bytes(["ls-files", "-z"], cwd=root, limit=64 << 20).decode("utf-8", errors="replace")
        bad = flagged(root, [f for f in staged.split("\0") if f])
        if bad:
            raise Refusal("refused_files", "files that must not be committed", bad[:LISTED])
        git(["-c", "user.name=Void Foundry", "-c", "user.email=foundry@localhost",
             "commit", "-q", "-m", "Initial commit (Void Foundry)"], cwd=root, timeout=120)
    except Refusal:
        undo()
        raise
    except (GitError, subprocess.SubprocessError, OSError):
        undo()
        raise Refusal("git_failed", "Git could not save the first commit.") from None
    except BaseException:
        undo()
        raise
    return undo


def grant(data, chosen):
    """Spec fields for a link/new project. The work switch is the only way permissions appear."""
    fields = {k: v for k, v in (dict(chosen[0].sets) if chosen else {}).items() if k != "marker"}
    if data.execution:
        limits = dict(fields.get("execution") or {})
        fields.update(
            permissions=dict(conversation=True, planning=True, agent_execution=True, providers=list(data.providers)),
            profiles=["engineering_lead"],
            execution={**limits, "roles": ["engineering_lead"],
                       "path_classes": {"project": {"globs": ["**"], "protection": "writable"}},
                       "role_write": {"engineering_lead": ["project"]}, "mode_ceiling": "auto"})
    return fields


def recheck(root, new):
    """Soundness again right before the first write, to narrow a link or junction swap."""
    problems = []
    base = sound(root.parent if new else root, problems)
    if base is None:
        raise Refusal(problems[0])
    if protected(str(base), ancestors=not new) or (new and os.path.lexists(root)):
        raise Refusal("protected_location" if protected(str(base), ancestors=not new) else "exists")
    if base != (root.parent if new else root):
        raise Refusal("link")


def add(session, state, data):
    if not data.confirmed:
        raise Refusal("not_confirmed", "the registration was not confirmed")
    facts = examine(session, state, data)
    # Whether files are refused is decided on the real staged list after `git add`.
    problems = [p for p in facts["problems"] if p != "refused_files"]
    if problems:
        raise Refusal(problems[0])
    root, new = facts["root"], facts["create"]
    path = projects.catalog_path()
    raw = path.read_bytes()
    if projects.catalog() != state.projects:
        raise Refusal("catalog_changed", "the project catalog changed on disk; reload and retry")
    chosen = facts["template"]
    fields = grant(data, chosen)
    marker = facts["marker"]
    spec = projects.ProjectSpec(root=root, name=data.name, marker=marker, **fields)
    recheck(root, new)
    undo = None
    if not facts["has_git"]:
        undo = initialize(root, data.name, new)
    registered = []
    try:
        projects.verify_root(spec)
        result = finish(session, state, spec, set(fields), raw, path, chosen, registered)
    except BaseException as exc:
        session.rollback()
        if registered:
            # The catalog already lists the project: keep the folder and surface the error.
            logging.getLogger(__name__).exception("project %s registered but live state failed", data.name)
            raise
        if undo:
            undo()
        if isinstance(exc, PermissionError):
            raise Refusal("invalid_project", "the project folder failed its safety checks") from None
        raise
    return result


def register(session, state, data):
    if data.mode in ("link", "new"):
        return add(session, state, data)
    parent = checked(Path(os.environ.get("VF_PROJECTS_PARENT", "")))
    root = parent / data.folder
    if (not data.confirmed or os.path.isreserved(data.folder) or data.folder.endswith(".")
            or find_secret(data.name) or find_secret(data.folder) or find_secret(data.marker or "")
            or parent != parent.resolve(strict=True)):
        raise ValueError("invalid registration")
    path = projects.catalog_path()
    raw = path.read_bytes()
    if projects.catalog() != state.projects:
        raise Refusal("catalog_changed", "the project catalog changed on disk; reload and retry")
    reserved = [projects.ROOT, projects.WORKSPACES, *(Path(p) for p in session.scalars(select(db.Project.path)))]
    if any(projects.overlaps(root, p) for p in reserved) or any(
            p.name.casefold() == data.name.casefold() for p in state.projects):
        raise ValueError("project conflict")
    create = data.mode == "create"
    chosen = None
    if data.template is not None:
        chosen = templates().get(data.template)
        if chosen is None:
            raise ValueError("unknown template")
    defaults = dict(chosen[0].sets) if chosen else {}
    marker = data.marker or defaults.pop("marker", None) or "README.md"
    defaults.pop("marker", None)
    if find_secret(marker):
        raise ValueError("invalid registration")
    spec = projects.ProjectSpec(root=root, name=data.name, marker=None if create else marker, **defaults)
    if create:
        root.mkdir()
    projects.verify_root(spec)
    return finish(session, state, spec, set(defaults), raw, path, chosen)


def finish(session, state, spec, included, raw, path, chosen, registered=None):
    """Shared tail: the database row, the atomic catalog append and the live state."""
    root = spec.root
    row = db.Project(name=spec.name, path=str(root), is_default=False)
    session.add(row)
    session.flush()
    catalog = json.loads(raw)
    catalog.append(dict(name=spec.name, root=str(root), marker=spec.marker,
                        **spec.model_dump(mode="json", include=included)))
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(json.dumps(catalog, indent=2).encode() + b"\n")
    try:
        if path.read_bytes() != raw:
            raise Refusal("catalog_changed", "the project catalog changed on disk; reload and retry")
        os.replace(tmp.name, path)
        if registered is not None:
            registered.append(True)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    pid = row.id
    session.commit()
    state.active[pid] = spec
    state.indexes[pid] = index_for(session, pid, spec)
    state.projects = [*state.projects, spec]
    # The catalog model forbids extra fields and the project table has no column for it, so the
    # template origin is reported here but not stored (it would need a migration).
    return {"id": pid, **({"template": chosen[0].name, "template_hash": chosen[1]} if chosen else {})}


def index_for(session, pid, spec):
    cache = f"{session.get_bind().url.database}.{digest(pid)}.fts"
    index = Index(spec, cache)
    docs = session.scalars(select(db.ProjectDocument).filter_by(project_id=pid).order_by(db.ProjectDocument.version))
    for doc in docs:
        index.approve(doc.source, doc.body)
    return index


class Document(Strict):
    kind: Literal["upload", "repository", "concept"]
    name: str = Field(default="concept.txt", min_length=1, max_length=220)
    text: str | None = Field(default=None, min_length=1, max_length=65536)
    approved: StrictBool


def store_document(session, pid, index, data):
    if not data.approved or SENSITIVE.search(data.name) or find_secret(data.name) or "#" in data.name:
        raise ValueError("unapproved source")
    source = data.name
    if data.kind == "repository":
        if data.text is not None or not read_document(projects.verify_root(index.spec), source):
            raise ValueError("invalid repository source")
    else:
        if not data.text or "\0" in data.text or SENSITIVE.search(data.text) or find_secret(data.text):
            raise ValueError("invalid content")
        if not re.fullmatch(r"[\w -][\w .-]{0,119}\.(md|txt)", source, re.I):
            raise ValueError("invalid file name")
        source = "concept:brief.txt" if data.kind == "concept" else "upload:" + source
    if source not in index.authority and len(index.authority) >= 64:
        raise ValueError("source limit reached")
    last = session.scalar(select(db.ProjectDocument.version).filter_by(
        project_id=pid, source=source).order_by(db.ProjectDocument.version.desc()))
    session.add(db.ProjectDocument(project_id=pid, source=source, body=data.text, version=(last or 0) + 1))
    for record in session.scalars(select(db.KnowledgeSection).filter_by(project_id=pid)):
        if record.anchor.startswith(source + "#"):
            record.stale = True
    return source


def refresh(session, pid, index):
    """Stable heading anchors. Missing sections keep stale records for old citations."""
    records = {r.anchor: r for r in session.scalars(select(db.KnowledgeSection).filter_by(project_id=pid))}
    counts = Counter()
    sections = {}
    for row in index.snapshot():
        source = row["source"]
        heading = row["heading"] if row["body"].startswith("#") else "intro"
        anchor = source + "#" + re.sub(r"[^\w-]+", "-", heading).strip("-")[:90]
        counts[anchor] += 1
        anchor += "-" + str(counts[anchor])
        body = row["body"].strip()
        for offset in range(0, len(body), 3000):
            key = f"{anchor}.{offset // 3000}"
            part = body[offset:offset + 3000]
            record = records.pop(key, None)
            if record is None:
                record = db.KnowledgeSection(project_id=pid, anchor=key)
                session.add(record)
            record.digest = digest(part)
            record.stale = record.analyzed != record.digest
            sections[key + "@" + record.digest] = (record, part, index.authority[source])
    for record in records.values():
        record.stale = True
    session.flush()
    return sections
