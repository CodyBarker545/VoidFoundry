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
import time
from collections import Counter
from pathlib import Path, PureWindowsPath
from typing import Literal, NamedTuple

from pydantic import Field, StrictBool, model_validator
from sqlalchemy import select

from . import database as db, projects, readiness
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
    # link/new: the token the preview of this same request returned.
    preview_token: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    execution: StrictBool = True
    providers: list[Literal["claude", "codex"]] = Field(default=["claude", "codex"], min_length=1, max_length=2)

    @model_validator(mode="after")
    def shape(self):
        extra = {"path", "parent", "init_git", "execution", "providers", "preview_token"} & self.model_fields_set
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
FILE_CAP = 100000
BIG_FILE = 50 * 1024 * 1024
HASH_TOTAL = 512 * 1024 * 1024  # bytes the preview/register hashing pass may read in all
HASH_SECONDS = 60  # time the hashing pass may take
LISTED = 50
GITIGNORE = "__pycache__/\nnode_modules/\n.venv/\n*.log\n.env\n"
# State conflicts answer 409; everything else a refusal returns is 422.
CONFLICTS = {"overlap", "foundry_checkout", "name_conflict", "exists", "no_git", "no_marker", "refused_files", "catalog_changed",
             "preview_changed", "git_appeared"}
CREDENTIAL_NAME = "(a file with a credential-shaped name)"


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


def shown(names):
    """Names for a refusal: a credential-shaped file name is described, never echoed."""
    return [CREDENTIAL_NAME if find_secret(n) else n for n in names]


class FirstCommitFile(NamedTuple):
    path: str
    size: int | None
    mtime_ns: int | None
    blobs: tuple[str, ...]


def blob_ids(raw: bytes) -> tuple[str, ...]:
    """Git SHA-1 blob IDs for exact bytes and its possible CRLF-to-LF conversion."""
    def oid(content):
        obj = hashlib.sha1(f"blob {len(content)}\0".encode("ascii"))
        obj.update(content)
        return obj.hexdigest()

    exact = oid(raw)
    return (exact, oid(raw.replace(b"\r\n", b"\n"))) if b"\r\n" in raw else (exact,)


class HashBudget:
    """Total bytes and time for one hashing pass over a folder."""

    def __init__(self):
        self.left, self.deadline = HASH_TOTAL, time.monotonic() + HASH_SECONDS

    def spend(self, size: int) -> None:
        self.left -= size
        if self.left < 0 or time.monotonic() > self.deadline:
            raise Refusal("too_large", "The folder is too large to check for a first commit.")


def first_commit_file(root: Path, rel: str, bind: bool, budget: HashBudget | None = None) -> FirstCommitFile:
    path = root / rel
    try:
        info = path.lstat()
        blobs = ()
        if bind and not refusable(rel) and info.st_size <= BIG_FILE:
            checked(path)
            if stat.S_ISREG(info.st_mode):
                if budget is not None:
                    budget.spend(0)
                limit = BIG_FILE + 1 if budget is None else min(BIG_FILE + 1, budget.left)
                with path.open("rb", buffering=0) as source:
                    raw = bytearray()
                    while len(raw) < limit:
                        chunk = source.read(limit - len(raw))
                        if budget is not None:
                            budget.spend(len(chunk))
                        if not chunk:
                            break
                        raw.extend(chunk)
                    # At the byte ceiling, check for more data without reading a sentinel byte.
                    if budget is not None and len(raw) == limit <= BIG_FILE:
                        if os.fstat(source.fileno()).st_size > len(raw):
                            raise Refusal("too_large", "The folder is too large to check for a first commit.")
                if len(raw) <= BIG_FILE:
                    blobs = blob_ids(bytes(raw))
                    if budget is not None:
                        budget.spend(0)
        return FirstCommitFile(rel, info.st_size, info.st_mtime_ns, blobs)
    except (OSError, ValueError):
        return FirstCommitFile(rel, None, None, ())


def generated_blob_ids(text: str) -> tuple[str, ...]:
    return blob_ids(text.replace("\n", os.linesep).encode("utf-8", errors="replace"))


def listing(root, apply_default, bind):
    """The files `git add -A` would stage in a folder without Git, by Git's own ignore rules and
    without touching the folder: an empty scratch repository supplies the rules (plus the default
    .gitignore Foundry would write when the folder has none). Returns (entries, truncated)."""
    with tempfile.TemporaryDirectory(prefix="vf-ls-") as scratch:
        scratch = Path(scratch)
        if readiness.run(scratch, ["init", "-q", "--template=", "scratch"])[0] != 0:
            raise Refusal("git_failed", "Git could not list the folder's files.")
        git_dir = scratch / "scratch" / ".git"
        if apply_default:
            (git_dir / "info").mkdir(exist_ok=True)
            (git_dir / "info" / "exclude").write_bytes(GITIGNORE.encode("utf-8", "replace"))
        code, out = readiness.run(root, [f"--git-dir={git_dir}", f"--work-tree={root}", "ls-files", "-o",
                                         "--exclude-standard", "-z"])
    if code != 0:
        raise Refusal("git_failed", "Git could not list the folder's files.")
    names = sorted({f.rstrip("/") for f in out.split("\0") if f})
    budget = HashBudget()
    return [first_commit_file(root, rel, bind, budget) for rel in names[:FILE_CAP]], len(names) > FILE_CAP


def flagged(entries):
    """Refusable names and oversize files among (name, size) pairs, sorted by name."""
    return sorted(n for n, size in entries if refusable(n) or (size or 0) > BIG_FILE)


def git_facts(root):
    """Read-only, through the restricted probes of the readiness check: no repository filter, hook,
    fsmonitor, lazy fetch or network. Returns (facts, files, head); facts is None for a `.git` that
    is not a working repository of this very folder."""
    git_dir = root / ".git"
    if git_dir.is_symlink() or git_dir.is_junction() or not git_dir.is_dir():
        return None, [], None
    top = readiness.probe(root, ["rev-parse", "--show-toplevel"])
    if top is None or Path(top.rstrip("\r\n")).resolve() != Path(root).resolve():
        return None, [], None
    uncommitted = readiness.uncommitted(root)
    code, out = readiness.run(root, ["ls-files", "-co", "--exclude-standard", "-z"])
    files = [f for f in out.split("\0") if f][:FILE_CAP] if code == 0 else []
    head = (readiness.probe(root, ["rev-parse", "--verify", "-q", "HEAD"]) or "").strip() or None
    return (dict(present=True, branch=readiness.branch_of(root), clean=None if uncommitted is None else not uncommitted),
            files, head)


def pick_marker(root, template_marker):
    if (root / "README.md").is_file():
        return "README.md"
    if template_marker and not find_secret(template_marker) and (root / template_marker).is_file():
        return template_marker
    return next((m for m in MARKERS if (root / m).is_file()), None)


def common_dir(root):
    """Resolved `git rev-parse --git-common-dir` of a folder, read-only; None if it is no repository
    (or Git could not answer: see `is_foundry`, which tells the two apart)."""
    out = readiness.probe(root, ["rev-parse", "--git-common-dir"])
    if not out or not out.strip():
        return None
    try:
        return os.path.normcase(str((Path(root) / out.strip()).resolve(strict=True)))
    except OSError:
        return None


def root_commits(root):
    """The first commits of a repository; None when Git could not answer (so callers fail closed)."""
    out = readiness.probe(root, ["rev-list", "--max-parents=0", "--all"])
    return None if out is None else set(out.split())


def is_foundry(root):
    """A worktree of this checkout, or an independent clone of it (they share their first commits).
    Fails closed when either repository's identity is unavailable, or history is shallow and
    its boundary commits cannot establish whether both repositories share a root."""
    ours = common_dir(projects.ROOT)
    if ours is None or common_dir(root) == ours:
        return True
    code, _ = readiness.run(root, ["rev-parse", "--git-common-dir"])
    if code == -1:
        return True  # timeout or unreadable: identity unknown
    if code != 0:
        return False  # not a repository at all; git_invalid reports it
    for checkout in (projects.ROOT, root):
        shallow = readiness.probe(checkout, ["rev-parse", "--is-shallow-repository"])
        if shallow is None or shallow.strip() != "false":
            return True
    ours_roots, theirs = root_commits(projects.ROOT), root_commits(root)
    if not ours_roots or theirs is None:
        return True
    return bool(ours_roots & theirs)


def examine(session, state, data):
    """Everything link/new checks, shared by preview and register. Writes nothing."""
    facts = dict(path=None, exists=False, is_dir=False, git=None, files=0, refused_files=[], marker=None,
                 overlaps=[], protected=False, problems=[], root=None, create=False, template=None, has_git=False,
                 entries=[], generated={}, head=None)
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
        facts["path"] = ""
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
    # Other projects are named, not shown as folders.
    reserved = [("Void Foundry", projects.ROOT), ("Void Foundry workspaces", projects.WORKSPACES),
                *((n, Path(p)) for n, p in session.execute(select(db.Project.name, db.Project.path)))]
    facts["overlaps"] = [label for label, p in reserved if projects.overlaps(root, p)]
    if facts["overlaps"]:
        problems.append("overlap")
    if not new and os.path.lexists(root / ".git") and is_foundry(root):
        problems.append("foundry_checkout")
    if any(p.name.casefold() == data.name.casefold() for p in state.projects):
        problems.append("name_conflict")
    if new:
        if os.path.lexists(root):
            problems.append("exists")
            return facts
        facts.update(create=True, files=1, marker="README.md",
                     generated={"README.md": generated_blob_ids(f"# {data.name}\n"),
                                ".gitignore": generated_blob_ids(GITIGNORE)})
        return facts
    facts.update(exists=True, is_dir=True)
    facts["has_git"] = os.path.lexists(root / ".git")
    files = []
    if facts["has_git"]:
        git_info, files, facts["head"] = git_facts(root)
        if git_info is None:
            problems.append("git_invalid")
            return facts
        facts["git"] = git_info
    else:
        # What the first commit would contain, by the folder's own ignore rules.
        write_ignore = not os.path.lexists(root / ".gitignore")
        try:
            entries, truncated = listing(root, apply_default=write_ignore, bind=data.init_git)
        except Refusal as exc:
            if exc.code != "too_large":
                raise
            problems.append("too_large")  # more to hash than the budget allows: refused, not guessed
            return facts
        facts["entries"], files = entries, [entry.path for entry in entries]
        if data.init_git and write_ignore:
            facts["generated"][".gitignore"] = generated_blob_ids(GITIGNORE)
        if not data.init_git:
            problems.append("no_git")
        else:
            if truncated:
                problems.append("too_many_files")
            bad = flagged((entry.path, entry.size) for entry in entries)
            facts["refused_files"] = shown(bad[:LISTED])
            if bad:
                problems.append("refused_files")
    facts["files"] = len(files)
    chosen = facts["template"]
    facts["marker"] = pick_marker(root, chosen[0].sets.get("marker") if chosen else None)
    if facts["marker"] is None:
        problems.append("no_marker")
    return facts


def fingerprint(data, facts):
    """A digest of what a preview showed: folder, chosen settings, and what the first commit would
    contain. Register refuses when the same request now digests differently."""
    chosen = facts["template"]
    body = dict(mode=data.mode, name=data.name, root=os.path.normcase(str(facts["root"] or facts["path"])),
                init_git=data.init_git, execution=data.execution, providers=list(data.providers),
                template=[chosen[0].name, chosen[1]] if chosen else None, git=facts["git"], head=facts["head"],
                has_git=facts["has_git"], files=facts["files"], entries=facts["entries"], generated=facts["generated"],
                problems=sorted(facts["problems"]), marker=facts["marker"], create=facts["create"])
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def preview(session, state, data):
    facts = examine(session, state, data)
    facts["token"] = fingerprint(data, facts)
    for key in ("root", "create", "has_git", "template", "entries", "generated", "head"):
        facts.pop(key)
    return facts


def remove_tree(path):
    def writable(func, target, _):
        os.chmod(target, stat.S_IWRITE)
        func(target)
    shutil.rmtree(path, onerror=writable)


def staged_files(root: Path, tree: str) -> dict[str, tuple[str, str, int]]:
    """Read modes, IDs and sizes from the same immutable tree the commit will use."""
    raw = git_bytes(["ls-tree", "-r", "-l", "-z", tree], cwd=root, limit=64 << 20, timeout=120)
    files = {}
    for item in raw.decode("utf-8", errors="replace").split("\0"):
        if item:
            meta, _, rel = item.partition("\t")
            mode, _, sha, size = meta.split()
            files[rel] = (mode, sha, int(size) if size.isdigit() else 0)
    return files


def create_file(path, text, made):
    """Exclusive create: the file is Foundry's (and removable) only if this call made it."""
    handle = path.open("x", encoding="utf-8")
    made.append(path)
    with handle:
        handle.write(text)


def initialize(root: Path, name: str, new: bool, expected: dict[str, tuple[str, ...]]):
    """Commit the previewed paths and contents. Remove this request's creations on failure."""
    made = []

    def undo():
        for item in reversed(made):
            if item.name == ".git" and item.parent == root:
                remove_tree(item)
            elif item == root:
                try:
                    root.rmdir()
                except OSError:
                    pass
            else:
                item.unlink(missing_ok=True)

    try:
        if new:
            try:
                root.mkdir()
            except FileExistsError:
                raise Refusal("exists") from None
            made.append(root)
            create_file(root / "README.md", f"# {name}\n", made)
        # Claiming .git with a plain mkdir is the ownership test: if anything is already there it is
        # not ours, so it stays untouched and nothing is staged into it.
        try:
            (root / ".git").mkdir()
        except FileExistsError:
            raise Refusal("git_appeared", "a Git repository appeared in the folder; nothing was changed") from None
        made.append(root / ".git")
        git(["init", "-q", "--template=", "--object-format=sha1", "-b", "main"], cwd=root)
        try:
            create_file(root / ".gitignore", GITIGNORE, made)
        except FileExistsError:
            pass
        git(["add", "-A"], cwd=root, timeout=120)
        tree = git(["write-tree"], cwd=root, timeout=120).strip()
        staged = staged_files(root, tree)
        if staged.keys() != expected.keys():
            raise Refusal("preview_changed", "the folder changed after the preview; preview it again")
        bad = flagged((path, size) for path, (_, _, size) in staged.items())
        if bad:
            raise Refusal("refused_files", "files that must not be committed", shown(bad[:LISTED]))
        if any(mode not in ("100644", "100755") or sha not in expected[path]
               for path, (mode, sha, _) in staged.items()):
            raise Refusal("preview_changed", "the folder changed after the preview; preview it again")
        commit = git(["-c", "user.name=Void Foundry", "-c", "user.email=foundry@localhost",
                      "commit-tree", tree, "-m", "Initial commit (Void Foundry)"], cwd=root, timeout=120).strip()
        git(["update-ref", "--no-deref", "refs/heads/main", commit, "0" * 40], cwd=root)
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
    if data.preview_token is None:
        raise Refusal("preview_required", "preview this folder first")
    if data.preview_token != fingerprint(data, facts):
        raise Refusal("preview_changed", "the folder or the settings changed after the preview; preview it again")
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
        expected = {entry.path: entry.blobs for entry in facts["entries"]}
        expected.update(facts["generated"])
        undo = initialize(root, data.name, new, expected)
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
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            tmp = handle.name
            handle.write(json.dumps(catalog, indent=2).encode() + b"\n")
        if path.read_bytes() != raw:
            raise Refusal("catalog_changed", "the project catalog changed on disk; reload and retry")
        os.replace(tmp, path)
        if registered is not None:
            registered.append(True)
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)
    pid = row.id
    session.commit()
    # Build everything that can fail before the live state changes, so it is never half updated: if
    # this raises, the catalog and database already list the project and the next start loads it.
    index = index_for(session, pid, spec)
    state.indexes[pid] = index
    state.active[pid] = spec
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
