"""Trusted local mode (docs/AGENT_RUNTIME.md §2, §4, §10; Milestone C20, C21, C24).

Agents run on Windows with the operator's own Claude Code and Codex setup, each in its own Git
worktree on its own branch `vf/<session id>`, created from a committed base under
VoidFoundryWorkspaces/worktrees/<project id>/<session id>. The protection is Git: nothing
touches the main checkout until the operator asks Void Foundry to merge a branch.

`LocalWorker` implements the same Worker protocol as the isolated WSL worker, so the session
manager and the adapters are shared. Differences:

* processes start on Windows under a kill-on-close job object (the whole tree dies with it),
  with the worktree as working directory and the operator's environment minus model API keys
  (agents use the CLI's own sign-in, never API billing);
* Propose commits remaining changes to the session branch and keeps the worktree for review;
* merge (`git merge --no-ff`) and integration branches run only on an explicit request.

All platform Git goes through gitsafe (hooks, fsmonitor, filters' external programs disabled).
"""
import hashlib
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from hashlib import file_digest
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from .board_mcp import safe_relative as board_relative
from .gitsafe import GitError, git, git_bytes, git_env, head, safe_args
from .local_models import LocalModelRoute
from .policy import WORKSPACES, checked
from .repo_state import DIFF_ARGS, drop_eol_only, parse_status_z, same_content_after_eol
from .scope import matches as scope_matches, protected as scope_protected
from .worker import (ENV_KEEP, MAX_LINE, REV, UUID, WorkerStatus, WorkspaceRef, _WslProcess, check_args)

WORKTREES = WORKSPACES / "worktrees"
LOCAL_USER = "local"
AGENT_PROGRAMS = ("claude", "codex")
IDENTITY = ["-c", "user.name=Void Foundry", "-c", "user.email=void-foundry@localhost",
            "-c", "commit.gpgsign=false", "-c", "core.longpaths=true"]
# Removed from agent environments so a CLI uses its own sign-in and never API billing.
BILLING_KEYS = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY"}
# Third-party agents can recognize credential variables beyond the native adapters' list.
REGISTERED_ENV_KEEP = ENV_KEEP | {"SYSTEMDRIVE", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE",
                                 "HOMEPATH", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432"}
# Streams stdin and stdout straight through once the helper belongs to the job object.
_GATE = ("import os,subprocess,sys\n"
         "if os.read(0,1)!=b'!':sys.exit(126)\n"
         "sys.exit(subprocess.run(sys.argv[1:]).returncode)\n")
PUSH = re.compile(r"\bgit(?:\.exe)?\b[^;&|\n]*?\bpush\b", re.IGNORECASE)


def is_push(command: str) -> bool:
    """Recognises a push (C25): refused, or shown on a card in a human local session. Matches `git push`, `git -C x push`, `git.exe push` and so on."""
    return bool(PUSH.search(command or ""))


def branch_name(session_id: str) -> str:
    if not UUID.fullmatch(session_id):
        raise ValueError("invalid session id")
    return f"vf/{session_id}"


def worktree_path(project_id: str, session_id: str) -> Path:
    if not UUID.fullmatch(project_id) or not UUID.fullmatch(session_id):
        raise ValueError("invalid id")
    return WORKTREES / project_id / session_id


def _plain(path: Path) -> Path:
    """`path` without the Windows long-path prefix (`\\\\?\\D:\\x` -> `D:\\x`, `\\\\?\\UNC\\h\\s` -> `\\\\h\\s`)."""
    text = str(path)
    if text.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + text[8:])
    return Path(text[4:]) if text.startswith("\\\\?\\") else path


def _contained(path: Path, root: Path) -> bool:
    return _plain(path).is_relative_to(_plain(root))


def same_path(a: str, b: str) -> bool:
    norm = lambda p: str(p).replace("\\", "/").rstrip("/").lower()  # noqa: E731
    return norm(a) == norm(b)


def lgit(args, *, cwd, timeout=60, check=True, input=None) -> str:
    return git([*IDENTITY, *args], cwd=cwd, timeout=timeout, check=check, input=input)


def dirty(root: Path) -> bool:
    """Uncommitted tracked changes in a checkout. Agents never see them (they start from a commit)."""
    entries = parse_status_z(git(["status", "--porcelain=v1", "-z", "--untracked-files=no"], cwd=root, timeout=30))

    def diff_names() -> str | None:  # a failed comparison keeps the checkout reported dirty
        try:
            return git(DIFF_ARGS, cwd=root, timeout=30)
        except (GitError, OSError, subprocess.SubprocessError):
            return None

    remaining = drop_eol_only(entries, diff_names, same_content_after_eol(root))
    return remaining is None or bool(remaining)


def local_env(*, registered: bool = False, model_route: LocalModelRoute | None = None) -> dict:
    if registered:
        env = {k: v for k, v in os.environ.items() if k.upper() in REGISTERED_ENV_KEEP}
        if model_route is not None:
            env[model_route.endpoint_env] = model_route.base_url
        return env
    if model_route is not None:
        raise PermissionError("model routes require a registered process")
    return {k: v for k, v in os.environ.items()
            if k.upper() not in BILLING_KEYS and not k.upper().startswith("VF_")}


def resolve_cli(name: str) -> list[str]:
    """Native executables only (never .cmd/.ps1 shims, which need a shell)."""
    if name not in AGENT_PROGRAMS:
        raise PermissionError("program not allowed")
    override = os.environ.get(f"VF_{name.upper()}_EXE")
    if override:
        exe = Path(override)
    else:
        from .providers import CLI
        exe = CLI(name).exe
    if not exe.is_absolute() or exe.suffix.lower() != ".exe" or not exe.is_file():
        raise FileNotFoundError(f"{name} executable not found")
    return [str(exe)]


class LocalProcess(_WslProcess):
    """A long-lived CLI on Windows, owned by a kill-on-close job object."""

    def __init__(self, argv, cwd, *, registered: bool = False, model_route: LocalModelRoute | None = None):
        import win32api
        import win32job
        env = local_env(registered=registered, model_route=model_route)
        self.job = win32job.CreateJobObject(None, "")
        kind = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(self.job, kind)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, kind, limits)
        self.proc = subprocess.Popen([sys.executable, "-I", "-S", "-c", _GATE, *argv], cwd=cwd,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            handle = win32api.OpenProcess(0x0101, False, self.proc.pid)
            try:
                win32job.AssignProcessToJobObject(self.job, handle)
            finally:
                handle.Close()
        except Exception:
            self.proc.kill()
            self.job.Close()
            raise
        self.queue = queue.Queue(maxsize=32)
        self.stopped = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()
        self.proc.stdin.write(b"!")
        self.proc.stdin.flush()

    def kill(self):
        self.stopped.set()
        try:
            self.job.Close()  # kills the helper, the CLI and everything they started
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=10)


class LocalWorker:
    """Worker protocol over Git worktrees of the real repository."""
    local = True

    def __init__(self, roots: dict[str, Path] | None = None, resolver=resolve_cli, *,
                 registered_commands: dict[tuple[str, ...], str] | None = None,
                 model_routes: dict[tuple[str, ...], LocalModelRoute] | None = None):
        self.roots = roots if roots is not None else {}
        self.resolver = resolver
        self.registered_commands = MappingProxyType(dict(registered_commands or {}))
        self.model_routes = MappingProxyType(dict(model_routes or {}))
        if self.model_routes.keys() - self.registered_commands.keys():
            raise ValueError("model routes require registered commands")
        self.lock = threading.Lock()
        self._session_locks: dict[str, threading.Lock] = {}

    def session_lock(self, session_id: str) -> threading.Lock:
        """One lock per session: a session's checkpoint, rewind and discard never overlap, while another
        session's work (or workspace creation, under `self.lock`) is never blocked by a slow snapshot."""
        with self.lock:
            return self._session_locks.setdefault(session_id, threading.Lock())

    def status(self) -> WorkerStatus:
        ok = shutil.which("git") is not None
        return WorkerStatus(installed=ok, ready=ok, checks={"local": True, "git": ok},
                            problems=() if ok else ("git is not available",))

    def _root(self, ref: WorkspaceRef) -> Path:
        root = self.roots.get(ref.project_id)
        if root is None:
            raise OSError("unknown project")
        return Path(root)

    # ------------------------------------------------------------ workspaces
    def create_workspace(self, project_root, project_id, session_id, base, upstream=()):
        if not REV.fullmatch(base):
            raise ValueError("invalid base revision")
        root = Path(project_root).resolve()
        worktree_path(project_id, session_id)  # validates both ids as UUIDs: no separators or `..`
        branch = branch_name(session_id)
        # Resolve only what exists: resolving the not-yet-created worktree can come back with a
        # `\\?\` prefix on Windows and then fails the containment test at random.
        WORKTREES.mkdir(parents=True, exist_ok=True)
        path = WORKTREES.resolve() / project_id / session_id
        if _contained(path, root):
            raise PermissionError("worktree inside project")
        if not _contained(path, WORKTREES.resolve()):
            raise PermissionError("worktree outside the worktrees folder")
        with self.lock:
            self.roots[project_id] = root
            path.parent.mkdir(parents=True, exist_ok=True)
            start = base
            if upstream:
                start = git(["rev-parse", "--verify", f"refs/heads/{_upstream(upstream[0])}^{{commit}}"],
                            cwd=root).strip()
            lgit(["worktree", "add", "-q", "-b", branch, str(path), start], cwd=root, timeout=300)
        ref = WorkspaceRef(project_id=project_id, session_id=session_id, user=LOCAL_USER, path=str(path),
                           base_revision=base, branch=branch)
        try:
            for other in upstream[1:]:
                if not _merge_in(path, _upstream(other), f"Void Foundry: upstream {other}")["merged"]:
                    raise GitError("upstream branches conflict")
        except BaseException:
            self.discard(ref)
            raise
        return ref

    def apply_patch(self, ref, diff):
        path = Path(ref.path)
        git(["apply", "--index", "--whitespace=nowarn", "-"], cwd=path, input=diff.encode("utf-8"), timeout=120)
        lgit(["commit", "-q", "--no-verify", "-m", "Void Foundry: upstream patch"], cwd=path)

    def provide_assets(self, ref, assets) -> dict:
        """Git-ignored asset folders for a session worktree (C25, docs/AGENT_RUNTIME.md §13).

        copy: the folders' git-ignored files are copied in read-only; Git still ignores them, so
        they never enter the branch or the review diff. link: each folder becomes a directory
        junction to the live folder (backup confirmed in the catalog). Raises AssetError."""
        root, path = self._root(ref), Path(ref.path)
        report = dict(mode=assets.mode, folders=len(assets.folders), files=0, bytes=0)
        if assets.mode == "none" or not assets.folders:
            return report
        if assets.mode == "link":
            for folder in assets.folders:
                source = _asset_source(root, folder)
                if not source.is_dir():
                    raise AssetError(f"asset folder {folder} does not exist")
                if not _ignored(root, folder):
                    raise AssetError(f"asset folder {folder} must be ignored by Git to be linked")
                target = path.joinpath(*PurePosixPath(folder).parts)
                if target.exists() or target.is_symlink():
                    raise AssetError(f"asset folder {folder} has tracked files; it cannot be linked")
                target.parent.mkdir(parents=True, exist_ok=True)
                _junction(source, target)
            return report
        limit = assets.max_copy_mb * 1024 * 1024
        listed = git(["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--",
                      *assets.folders], cwd=root, timeout=300).split("\0")
        plan = []
        for rel in filter(None, listed):
            try:
                source = checked(root, rel)  # no links, junctions or protected names on the way
            except (PermissionError, OSError):
                continue  # never follow a link out of the project
            if not source.is_file():
                continue
            report["bytes"] += source.stat().st_size
            if report["bytes"] > limit or len(plan) >= MAX_ASSET_FILES:
                raise AssetError(f"asset folders exceed {assets.max_copy_mb} MB or {MAX_ASSET_FILES} files")
            plan.append((rel, source))
        for rel, source in plan:
            target = path.joinpath(*PurePosixPath(rel).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            os.chmod(target, stat.S_IREAD)  # a snapshot: edits would be lost on discard
        report["files"] = len(plan)
        return report

    def start_tree(self, ref):
        return git(["rev-parse", "HEAD^{tree}"], cwd=Path(ref.path)).strip()

    def commit_all(self, ref) -> str:
        """Propose: commit what the agent left uncommitted to its own branch."""
        path = Path(ref.path)
        current = git(["symbolic-ref", "-q", "HEAD"], cwd=path, check=False).strip()
        if current != f"refs/heads/{ref.branch}":
            raise GitError("session worktree is not on its own branch")
        git(["add", "-A"], cwd=path, timeout=300)
        if git(["diff", "--cached", "--name-only"], cwd=path).strip():
            lgit(["commit", "-q", "--no-verify", "-m", f"Void Foundry: session {ref.session_id}"], cwd=path)
        return head(path)

    def changes(self, ref, start_tree):
        """Branch diff against the session's start tree, for the review gate."""
        if not REV.fullmatch(start_tree):
            raise ValueError("invalid tree")
        tip = self.commit_all(ref)
        common = ["--no-renames", "--no-textconv", "--no-ext-diff", start_tree, tip]
        path = Path(ref.path)
        raw = git_bytes(["diff", "--raw", "--no-abbrev", "-z", *common], cwd=path).decode("utf-8", "replace")
        numstat = git_bytes(["diff", "--numstat", "-z", *common], cwd=path).decode("utf-8", "replace")
        # No --binary: a binary file shows only its full blob ids ("index <old>..<new>") and "Binary
        # files differ", so the diff stays small and still binds the exact bytes by blob id.
        diff = git_bytes(["diff", "--full-index", *common], cwd=path).decode("utf-8", "replace")
        return raw, numstat, diff

    # ------------------------------------------------------------ checkpoints (T-WB-1)
    def checkpoint(self, ref, label) -> str:
        path = Path(ref.path)
        with self.session_lock(ref.session_id):
            verify_worktree(path, ref.project_id, ref.session_id, ref.branch, self._root(ref))
            return snapshot(path, ref.session_id, label)

    def changed_files(self, ref, old_tree, new_tree) -> int:
        return changed_count(Path(ref.path), old_tree, new_tree)

    def restore(self, ref, tree, deny=()) -> tuple[int, int]:
        with self.session_lock(ref.session_id):
            return restore_tree(Path(ref.path), tree, project_id=ref.project_id, session_id=ref.session_id,
                                branch=ref.branch, project_root=self.roots.get(ref.project_id), deny=tuple(deny))

    def drop_checkpoints(self, ref) -> None:
        with self.session_lock(ref.session_id):
            drop_checkpoints(self._root(ref), ref.session_id)

    def agent_write(self, ref, rel, text):
        """Mock adapter only: the equivalent of an agent's own edit tool."""
        if not rel or rel.startswith(("/", "\\")) or ":" in rel or ".." in re.split(r"[\\/]", rel):
            raise PermissionError("path")
        target = Path(ref.path) / rel
        if text is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")

    def spawn(self, ref, argv):
        argv = check_args(argv)
        if argv[0] in AGENT_PROGRAMS:
            return LocalProcess([*self.resolver(argv[0]), *argv[1:]], cwd=ref.path)
        pin = self.registered_commands.get(tuple(argv))
        if pin is None:
            raise PermissionError("program not allowed")
        try:
            exe = Path(argv[0])
            if exe.suffix.lower() != ".exe" or not exe.is_absolute():
                raise PermissionError
            exe = checked(Path(exe.anchor), str(exe.relative_to(exe.anchor))).resolve(strict=True)
            if (not exe.is_file() or exe.is_relative_to(WORKSPACES.resolve())
                    or any(exe.is_relative_to(Path(root).resolve()) for root in self.roots.values())):
                raise PermissionError
            with exe.open("rb") as handle:
                if file_digest(handle, "sha256").hexdigest() != pin:
                    raise PermissionError
        except (OSError, ValueError):
            raise PermissionError("registered executable does not match its launch pin") from None
        return LocalProcess([str(exe), *argv[1:]], cwd=ref.path, registered=True,
                            model_route=self.model_routes.get(tuple(argv)))

    def delete_branch(self, ref, expected: str, verify: tuple[str, str] | None = None) -> bool:
        """Delete the session branch by compare-and-swap (best-of-two loser): only while its tip is
        still `expected`. `verify` = (branch, revision) adds a check that another branch is still at
        that revision, in the same atomic transaction. False, nothing changed, if either moved or is
        gone. By design the delete succeeds although the branch is checked out in its own worktree
        (`update-ref` does not look at checkouts); `discard` removes the worktree afterwards."""
        if not ref.branch or not REV.fullmatch(expected or ""):
            return False
        commands = []
        if verify is not None:
            if not REV.fullmatch(verify[1] or ""):
                return False
            commands.append(f"verify refs/heads/{valid_target(verify[0])} {verify[1]}")
        commands.append(f"delete refs/heads/{valid_target(ref.branch)} {expected}")
        root = self._root(ref)
        with self.lock:
            return _update_refs(root, commands)

    def discard(self, ref):
        """Delete the worktree and the session branch."""
        root, path = self._root(ref), Path(ref.path)
        if not _contained(path.resolve(), WORKTREES.resolve()):
            raise PermissionError("not a session worktree")
        with self.session_lock(ref.session_id), self.lock:
            try:
                drop_checkpoints(root, ref.session_id)
            except (OSError, GitError, subprocess.SubprocessError):
                pass  # a leftover ref only pins objects; the worktree and branch are still removed
            # Junctions (asset links, or any an agent made) are unlinked first, so nothing below
            # can follow them into live folders.
            if path.is_dir():
                _unlink_links(path)
            git(["worktree", "remove", "--force", "--force", str(path)], cwd=root, check=False, timeout=120)
            if path.exists():
                _remove(path)
            git(["worktree", "prune"], cwd=root, check=False)
            if ref.branch:
                git(["branch", "-D", ref.branch], cwd=root, check=False)
            try:
                path.parent.rmdir()  # the project folder, once its last session is gone
            except OSError:
                pass

    def workspaces(self, project_id):
        folder = WORKTREES / project_id
        if not UUID.fullmatch(project_id) or not folder.is_dir():
            return []
        return sorted(p.name for p in folder.iterdir() if UUID.fullmatch(p.name))

    def orphans(self, project_id, keep=()) -> list[str]:
        """After a restart: remove every session worktree and branch not kept for review."""
        root = self.roots.get(project_id)
        removed = []
        if root is None:
            return removed
        names = set(self.workspaces(project_id))
        for line in git(["for-each-ref", "--format=%(refname:short)", "refs/heads/vf/"], cwd=root).split():
            sid = line.removeprefix("vf/")
            if UUID.fullmatch(sid):
                names.add(sid)
        for sid in sorted(names - set(keep)):
            self.discard(WorkspaceRef(project_id=project_id, session_id=sid, user=LOCAL_USER,
                                      path=str(worktree_path(project_id, sid)), base_revision="0" * 40,
                                      branch=branch_name(sid)))
            removed.append(sid)
        return removed


MAX_ASSET_FILES = 20000


# ---------------------------------------------------------------- checkpoints (T-WB-1)
# A checkpoint is the worktree's whole content (tracked and untracked, .gitignore respected) as a
# Git tree. It is built in a temporary index, so the worktree's own index, HEAD and branch never
# change. The tree is pinned by a ref outside refs/heads and refs/tags: git gc keeps it and a
# normal `git push` (which sends only branches) does not.
CHECKPOINTS = "refs/vf/checkpoints/"


class RestoreFailed(GitError):
    pass


class RestoreRefused(RestoreFailed):
    """A guard refused the rewind before any file was touched: nothing changed."""


class RestoreUndone(RestoreFailed):
    """The restore failed part way and every file it had touched was put back: nothing changed."""


def _index_git(args, *, cwd, index, input=None, timeout=300) -> bytes:
    # --no-replace-objects: a replacement ref must not change what a checkpoint or rewind reads or writes.
    proc = subprocess.run(["git", *safe_args(), "--no-replace-objects", *args], cwd=cwd,
                          env={**git_env(), "GIT_INDEX_FILE": str(index)},
                          input=input, capture_output=True, timeout=timeout,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode != 0:
        raise GitError(f"git {args[0]} failed ({proc.returncode})")  # never echo stderr
    return proc.stdout


def snapshot_tree(path: Path) -> str:
    """Tree of the worktree's current files. Seeded with HEAD so tracked files are compared even
    when ignored, then `add -A` adds new files and records deletions."""
    with tempfile.TemporaryDirectory(prefix="vf-index-") as folder:
        index = Path(folder) / "index"
        _index_git(["read-tree", "HEAD"], cwd=path, index=index)
        _index_git(["add", "-A"], cwd=path, index=index)
        tree = _index_git(["write-tree"], cwd=path, index=index).decode().strip()
    if not REV.fullmatch(tree):
        raise GitError("unexpected tree")
    return tree


def snapshot(path: Path, session_id: str, label) -> str:
    """Snapshot the worktree and pin it as refs/vf/checkpoints/<session id>/<label>."""
    if not UUID.fullmatch(session_id):
        raise ValueError("invalid session id")
    if type(label) is not int or label < 1:
        raise ValueError("checkpoint label must be a positive integer")
    tree = snapshot_tree(path)
    # --no-deref: the update is made at exactly this ref, never at whatever it might point to.
    git(["update-ref", "--no-deref", f"{CHECKPOINTS}{session_id}/{label}", tree], cwd=path)
    return tree


def changed_count(path: Path, old_tree: str, new_tree: str) -> int:
    if not (REV.fullmatch(old_tree) and REV.fullmatch(new_tree)):
        raise ValueError("invalid tree")
    out = git_bytes(["--no-replace-objects", "diff-tree", "-r", "--name-only", "--no-renames", "-z", old_tree, new_tree],
                    cwd=path)
    return len([name for name in out.split(b"\0") if name])


def _safe_component(part: str) -> bool:
    """One path component Windows would not reinterpret: no trailing dot or space (stripped by the
    OS, so `.git.` is `.git`), no device name, no `.git`, no 8.3 alias of it."""
    lowered = part.lower()
    return not (part in ("", ".", "..") or lowered == ".git" or lowered.startswith("git~")
                or part != part.rstrip(" .") or os.path.isreserved(part))


def _safe_relative(rel: str) -> bool:
    return bool(rel) and not rel.startswith(("/", "\\")) and ":" not in rel and "\\" not in rel and all(
        _safe_component(part) for part in rel.split("/"))


def _literal(args) -> list[str]:
    return ["--no-replace-objects", "--literal-pathspecs", *args]


def changed_paths(root: Path, old_tree: str, new_tree: str) -> list[tuple[str, str]]:
    """(status, path) for every file that differs between two trees, in path order. Status is A, M, D
    or T (type change). Renames are reported as a delete and an add. Paths that are not safe
    relative paths are left out (T-DIR-4)."""
    if not (REV.fullmatch(old_tree) and REV.fullmatch(new_tree)):
        raise ValueError("invalid tree")
    raw = git_bytes(_literal(["diff-tree", "-r", "--name-status", "--no-renames", "-z", old_tree, new_tree]), cwd=root)
    fields = raw.split(b"\0")
    out = []
    for i in range(0, len(fields) - 1, 2):
        try:
            status, rel = fields[i].decode("ascii"), fields[i + 1].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if status[:1] in "AMDT" and len(rel) <= 1000 and board_relative(rel):
            out.append((status[:1], rel))
    return sorted(out, key=lambda pair: pair[1])


def blob_info(root: Path, revision: str, rel: str) -> tuple[str, int] | None:
    """(blob id, size) of a regular file at `rel` in a tree or commit, or None when the path is not a
    regular file there, is unsafe, or the object is missing. Never raises for a bad revision."""
    if (not REV.fullmatch(revision or "") or not isinstance(rel, str) or len(rel) > 1000
            or not board_relative(rel)):
        return None
    try:
        out = git_bytes(_literal(["ls-tree", "-l", "-z", revision, "--", rel]), cwd=root, timeout=15)
    except (GitError, OSError, subprocess.SubprocessError):
        return None
    head_part, _, name = out.rstrip(b"\0").partition(b"\t")
    fields = head_part.decode("ascii", errors="replace").split()
    if len(fields) != 4 or name.decode("utf-8", errors="replace") != rel:
        return None
    mode, kind, oid, size = fields
    if kind != "blob" or mode not in ("100644", "100755") or not REV.fullmatch(oid) or not size.isdigit():
        return None
    return oid, int(size)


def read_blob(root: Path, oid: str, limit: int) -> bytes:
    """The bytes of a blob by id, at most `limit` (GitError beyond it)."""
    if not REV.fullmatch(oid or ""):
        raise ValueError("invalid blob id")
    return git_bytes(_literal(["cat-file", "blob", oid]), cwd=root, timeout=30, limit=limit)


def _bounded_diff(cwd: Path, args: list[str], limit: int, allowed: tuple[int, ...]) -> tuple[bytes, bool]:
    with subprocess.Popen(["git", *safe_args(), *_literal(args)], cwd=cwd, env=git_env(),
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        result = queue.SimpleQueue()

        def collect():
            try:
                data = proc.stdout.read(limit + 1)
                result.put(data)
                if len(data) > limit:
                    proc.kill()
            except OSError as exc:
                result.put(exc)

        reader = threading.Thread(target=collect)
        reader.start()
        try:
            code = proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise GitError("git diff timed out") from None
        finally:
            reader.join()
        data = result.get()
        if isinstance(data, OSError):
            raise GitError("git diff read failed") from None
        cut = len(data) > limit
        if not cut and code not in allowed:
            raise GitError(f"git diff failed ({code})")
        return data[:limit], cut


def path_diff(root: Path, old: str | None, new: str, rel: str, limit: int,
              before: tuple[str, int] | None, after: tuple[str, int] | None) -> tuple[bytes, bool]:
    """Diff one path whose regular blobs and sizes have already been validated."""
    if (not REV.fullmatch(new or "") or (old is not None and not REV.fullmatch(old))
            or not board_relative(rel) or not (before or after)):
        raise ValueError("invalid revision or path")
    args = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
            "--src-prefix=a/", "--dst-prefix=b/", "-U3"]
    if before and after:
        return _bounded_diff(root, [*args, old, new, "--", rel], limit, (0,))
    # Give Git an empty side for each missing or nonregular entry. Neither a tree
    # pathspec nor a symlink target reaches the diff command.
    oid, size = before or after
    with tempfile.TemporaryDirectory(dir=WORKSPACES, prefix="board-diff-", ignore_cleanup_errors=True) as directory:
        temp = Path(directory)
        (temp / "blob").write_bytes(read_blob(root, oid, size))
        sides = ("blob", "/dev/null") if before else ("/dev/null", "blob")
        data, cut = _bounded_diff(temp, [*args, "--no-index", "--", *sides], limit, (0, 1))
    # Restore the display path in Git's header while leaving hunk data untouched.
    head, marker, hunks = data.partition(b"\n@@")
    path = rel.encode("utf-8")
    head = re.sub(rb"([ab])/blob(?=[ \t\n]|$)", lambda match: match[1] + b"/" + path, head)
    return head + marker + hunks, cut


def _reparse(info) -> bool:
    """A symlink or any other reparse point (junction, mount point, cloud placeholder)."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _info(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def verify_worktree(path: Path, project_id: str, session_id: str, branch: str | None, project_root: Path | None) -> None:
    """The folder a checkpoint or rewind will use is this session's own worktree: at the registered
    place, itself and its parent real folders (not links), a linked worktree of the project's
    repository, on the session's branch. Raises RestoreRefused; runs no Git before the file checks."""
    try:
        expected = worktree_path(project_id, session_id)
        expected = WORKTREES.resolve() / expected.relative_to(WORKTREES)
    except (ValueError, OSError):
        raise RestoreRefused("not a session worktree") from None
    if os.path.normcase(str(_plain(path))) != os.path.normcase(str(_plain(expected))):
        raise RestoreRefused("not a session worktree")
    for folder in (path, path.parent):
        info = _info(folder)
        if info is None or _reparse(info) or not stat.S_ISDIR(info.st_mode):
            raise RestoreRefused("the worktree is missing or is a link")
    link = _info(path / ".git")
    if link is None or _reparse(link) or not stat.S_ISREG(link.st_mode):
        raise RestoreRefused("the worktree has no Git link file")
    try:
        top = git(["rev-parse", "--show-toplevel"], cwd=path).strip()
        on = git(["symbolic-ref", "-q", "HEAD"], cwd=path, check=False).strip()
        common = git(["rev-parse", "--git-common-dir"], cwd=path).strip() if project_root is not None else None
        same = os.path.normcase(str(Path(top).resolve())) == os.path.normcase(str(path.resolve()))
        if common is not None:
            same = same and os.path.normcase(str((path / common).resolve())) == os.path.normcase(
                str((Path(project_root) / ".git").resolve()))
    except (OSError, GitError, subprocess.SubprocessError):
        raise RestoreRefused("the worktree is not a Git worktree of the project") from None
    if not same or on != f"refs/heads/{branch or branch_name(session_id)}":
        raise RestoreRefused("the worktree is not a Git worktree of the project on its session branch")


def restore_tree(path: Path, tree: str, *, project_id: str, session_id: str, branch: str | None = None,
                 project_root: Path | None = None, deny=()) -> tuple[int, int]:
    """Make the worktree's files equal `tree`. Only paths that differ are touched, and only
    tracked or untracked-and-not-ignored files appear in a snapshot, so ignored files are never
    deleted or overwritten (a path that exists but is not in the current snapshot is an ignored
    file: the rewind is refused). HEAD, the branch and the real index do not move. Returns
    (written, removed).

    Every check runs before the first change: the worktree is the session's own, no path is a
    protected path (scope.protected), matches an operator deny glob, or runs through any link or
    reparse point, including a leaf. Changed files are saved aside first; if a step then fails
    everything is put back and RestoreUndone is raised (RestoreFailed only if that also fails:
    the tree may then be partly restored and the caller says so)."""
    if not REV.fullmatch(tree):
        raise ValueError("invalid tree")
    try:
        verify_worktree(path, project_id, session_id, branch, project_root)
        root = path.resolve()
        current = snapshot_tree(path)
        raw = git_bytes(["--no-replace-objects", "diff-tree", "-r", "--raw", "--no-abbrev",
                         "--no-renames", "-z", current, tree], cwd=path)
        fields = raw.decode("utf-8", errors="surrogateescape").split("\0")
        removed, written, added = [], [], []
        destinations: list[tuple[str, str]] = []
        for meta, rel in zip(fields[0:-1:2], fields[1::2], strict=True):
            _, mode, _, oid, status = meta.split()
            if status == "D":
                removed.append(rel)
            else:
                written.append(rel)
                destinations.append((mode, oid))
                if status == "A":
                    added.append(rel)
        for rel in (*removed, *written):
            if not _safe_relative(rel):
                raise RestoreRefused("unsafe path in checkpoint")
            if scope_protected(rel):
                raise RestoreRefused("protected path: " + PurePosixPath(rel).name)
            if scope_matches(rel, deny):
                raise RestoreRefused("path denied by the project policy: " + PurePosixPath(rel).name)
        # A junction, symlink or other reparse point on the way (an agent can make one) would let
        # git write or delete outside the worktree, or change a link's target: refuse everything.
        for rel in (*removed, *written):
            walk = path
            for part in rel.split("/"):
                walk = walk / part
                info = _info(walk)
                if info is None:
                    break
                if _reparse(info):
                    raise RestoreRefused("link inside the worktree")
            if not _contained((path / rel).parent.resolve(), root):
                raise RestoreRefused("path leaves the worktree")
        for rel in added:
            if _info(path / rel) is not None:
                raise RestoreRefused("a file that Git ignores is in the way: " + PurePosixPath(rel).name)
        # The selected tree can contain a special entry even if the live path is absent.
        oids = set()
        for mode, oid in destinations:
            if mode not in ("100644", "100755") or not REV.fullmatch(oid):
                raise RestoreRefused("checkpoint entry is not a regular file")
            oids.add(oid)
        if oids:
            kinds = git_bytes(["--no-replace-objects", "cat-file", "--batch-check=%(objecttype)"], cwd=path,
                              input="".join(f"{oid}\n" for oid in oids).encode("ascii"))
            if kinds.splitlines() != [b"blob"] * len(oids):
                raise RestoreRefused("checkpoint entry is not a regular file")
    except RestoreRefused:
        raise
    except (OSError, GitError, ValueError, subprocess.SubprocessError):
        raise RestoreRefused("checkpoint validation failed") from None

    try:
        return _apply(path, tree, removed, written, added)
    except RestoreFailed:
        raise
    except (OSError, GitError, subprocess.SubprocessError) as exc:
        raise RestoreFailed(type(exc).__name__) from None


def _writable(target: Path) -> None:
    os.chmod(target, stat.S_IWRITE | stat.S_IREAD)


def _apply(path: Path, tree: str, removed: list[str], written: list[str], added: list[str]) -> tuple[int, int]:
    """Do the restore with an undo: files that will be removed or overwritten are saved first."""
    new_dirs: list[Path] = []
    pruned_dirs: list[Path] = []
    for rel in added:
        for parent in reversed((path / rel).parents):
            if parent != path and path in parent.parents and not parent.is_dir() and parent not in new_dirs:
                new_dirs.append(parent)
    with tempfile.TemporaryDirectory(prefix="vf-undo-") as keep:
        saved = []
        try:
            for number, rel in enumerate([*removed, *(r for r in written if r not in added)]):
                target = path / rel
                if target.is_file():
                    copy = Path(keep) / str(number)
                    shutil.copy2(target, copy)
                    saved.append((target, copy))
            for rel in removed:  # first, so a file can replace a folder of the same name
                target = path / rel
                if target.is_symlink() or target.is_file():
                    _writable(target)
                    target.unlink()
                for parent in target.parents:
                    if parent == path:
                        break
                    try:
                        parent.rmdir()  # only empty folders
                        pruned_dirs.append(parent)
                    except OSError:
                        break
            if written:
                with tempfile.TemporaryDirectory(prefix="vf-index-") as folder:
                    index = Path(folder) / "index"
                    _index_git(["read-tree", tree], cwd=path, index=index)
                    _index_git(["checkout-index", "-f", "-q", "-z", "--stdin"], cwd=path, index=index,
                               input="\0".join(written).encode("utf-8", errors="surrogateescape") + b"\0")
        except BaseException as failure:
            try:
                for rel in added:  # files this restore created
                    target = path / rel
                    if _info(target) is not None and not target.is_dir():
                        _writable(target)
                        target.unlink()
                for folder in reversed(new_dirs):
                    if folder.is_dir():
                        folder.rmdir()
                for folder in reversed(pruned_dirs):
                    folder.mkdir(exist_ok=True)
                for target, copy in saved:  # files it removed or overwrote
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if _info(target) is not None:
                        _writable(target)
                    shutil.copy2(copy, target)
            except OSError:
                raise RestoreFailed("could not put the files back") from None
            if isinstance(failure, (OSError, GitError, subprocess.SubprocessError)):
                raise RestoreUndone(type(failure).__name__) from None
            raise
    return len(written), len(removed)


def drop_checkpoints(root: Path, session_id: str) -> None:
    """Delete every checkpoint ref of one session (session end: kept or discarded)."""
    if not UUID.fullmatch(session_id):
        raise ValueError("invalid session id")
    names = git(["for-each-ref", "--format=%(refname)", f"{CHECKPOINTS}{session_id}/"], cwd=root).split()
    if names:
        git(["update-ref", "--no-deref", "--stdin"], cwd=root,
            input="".join(f"delete {n}\n" for n in names).encode())


class AssetError(Exception):
    pass


def _asset_source(root: Path, folder: str) -> Path:
    try:
        return checked(root, folder)
    except FileNotFoundError:
        raise AssetError(f"asset folder {folder} does not exist") from None
    except (PermissionError, OSError):
        raise AssetError(f"asset folder {folder} is a link or a protected path") from None


def _ignored(root: Path, folder: str) -> bool:
    """The folder itself is ignored by Git and holds no tracked files."""
    ignored = git(["check-ignore", "--", folder], cwd=root, check=False).strip() != ""
    tracked = git(["ls-files", "-z", "--", folder], cwd=root).strip("\0")
    return ignored and not tracked


def _junction(source: Path, target: Path):
    import _winapi  # Windows only, like local mode itself
    _winapi.CreateJunction(str(source), str(target))


def _is_link(entry: os.DirEntry) -> bool:
    return entry.is_symlink() or entry.is_junction()


def _unlink_links(folder: Path):
    """Remove every symbolic link and junction under folder without following any."""
    with os.scandir(folder) as entries:
        for entry in entries:
            if _is_link(entry):
                try:
                    os.rmdir(entry.path)  # directory link or junction: removes the link only
                except NotADirectoryError:
                    os.unlink(entry.path)
                except OSError:
                    os.unlink(entry.path)
            elif entry.is_dir(follow_symlinks=False):
                _unlink_links(Path(entry.path))


def _upstream(branch: str) -> str:
    if not re.fullmatch(r"vf/[0-9a-f-]{36}", branch or ""):
        raise ValueError("invalid upstream branch")
    return branch


def _remove(path: Path):
    def unlock(func, target, _):
        os.chmod(target, 0o700)
        func(target)
    shutil.rmtree(path, onexc=unlock)


# ---------------------------------------------------------------- merge and integration (C24)

def checked_out(root: Path) -> dict[str, Path]:
    """branch -> worktree path for every checkout of the repository."""
    result, path = {}, None
    for line in git(["worktree", "list", "--porcelain"], cwd=root).splitlines():
        if line.startswith("worktree "):
            path = Path(line[9:])
        elif line.startswith("branch refs/heads/") and path is not None:
            result[line[18:]] = path
    return result


def valid_target(name: str) -> str:
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", name or "") or ".." in name
            or name.endswith((".lock", "/")) or "//" in name):
        raise ValueError("invalid branch name")
    return name


class Moved(Exception):
    """A pinned revision no longer matches: the branch or the merge target moved (Milestone D)."""

    def __init__(self, what: str):
        super().__init__(what)
        self.what = what


def _pinned(root: Path, branch: str, revision: str | None) -> str:
    """The commit to merge: the approved `revision` when given (the branch tip must still be it),
    else the branch tip. Merging the SHA, not the branch name, means a later commit on the branch
    can never slip into the merge."""
    tip = git(["rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"], cwd=root).strip()
    if revision is None:
        return tip
    if not REV.fullmatch(revision):
        raise ValueError("invalid revision")
    if tip != revision:
        raise Moved("revision")
    return revision


def _is_ancestor(cwd: Path, rev: str) -> bool:
    tip = git(["rev-parse", f"{rev}^{{commit}}"], cwd=cwd).strip()
    return git(["merge-base", tip, "HEAD"], cwd=cwd).strip() == tip


def _merge_in(cwd: Path, branch: str, message: str, rev: str | None = None) -> dict:
    before = head(cwd)
    ref = rev or f"refs/heads/{branch}"
    if _is_ancestor(cwd, ref):
        return dict(merged=True, commit=before, conflicts=[], already=True)
    lgit(["merge", "--no-ff", "--no-edit", "-m", message, ref], cwd=cwd, check=False, timeout=300)
    after = head(cwd)
    if after != before:
        return dict(merged=True, commit=after, conflicts=[])
    conflicts = [p for p in git(["diff", "--name-only", "--diff-filter=U", "-z"], cwd=cwd, check=False).split("\0") if p]
    git(["merge", "--abort"], cwd=cwd, check=False)
    return dict(merged=False, commit=None, conflicts=conflicts or ["(merge refused before writing)"])


ZERO = "0" * 40


def _update_refs(root: Path, commands: list[str]) -> bool:
    """One atomic `git update-ref --stdin` transaction (compare-and-swap): every `verify`,
    `update` and `create` holds, or no ref changes at all. Also the test hook point."""
    try:
        git(["update-ref", "--stdin"], cwd=root, input="".join(f"{c}\n" for c in commands).encode("ascii"), timeout=60)
    except GitError:
        return False
    return True


def _detached(root: Path, start: str, action):
    """Run `action(cwd)` in a temporary worktree detached at `start`; never on a branch, so
    nothing it commits moves any ref. Always removed afterwards."""
    tmp = WORKTREES / "_merge" / str(uuid.uuid4())
    tmp.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Inside the try: a worktree add that fails half way is still removed and pruned.
        lgit(["worktree", "add", "-q", "--detach", str(tmp), start], cwd=root, timeout=300)
        return action(tmp)
    finally:
        git(["worktree", "remove", "--force", "--force", str(tmp)], cwd=root, check=False, timeout=120)
        if tmp.exists():
            _remove(tmp)
        git(["worktree", "prune"], cwd=root, check=False)


def merge(root: Path, branch: str, target: str, *, revision: str | None = None,
          target_revision: str | None = None) -> dict:
    """`git merge --no-ff` of a session branch into `target`, only on an explicit request.

    The merge commit is built in a temporary worktree detached at the pinned target tip
    (`target_revision` with an approval, else the tip when the request starts), from the
    pinned branch commit (`revision`, merged by SHA). The target ref then moves with one
    compare-and-swap that fails if anything, including an external Git process, moved the
    target meanwhile (Moved: nothing changed). If the target is checked out (normally the main
    checkout) that checkout must be clean, and is brought to the new commit with a two-tree
    `read-tree -u -m` after the swap; if that fails the swap is reverted, again by
    compare-and-swap. Conflicts are reported and change nothing."""
    root, target = Path(root), valid_target(target)
    ref = f"refs/heads/{target}"
    tip = git(["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=root).strip()
    if target_revision is not None:
        if not REV.fullmatch(target_revision):
            raise ValueError("invalid revision")
        if tip != target_revision:
            raise Moved("target_revision")
    rev = _pinned(root, branch, revision)
    where = _writable_target(root, target)
    message = f"Merge {branch} into {target} (Void Foundry)"
    result = _detached(root, tip, lambda cwd: _merge_in(cwd, branch, message, rev))
    if not result["merged"] or result.get("already"):
        return result
    result.update(target_before=tip, revision=rev)  # additive: what the integration record binds
    _advance(root, ref, where, tip, result["commit"], "merge")
    return result


class NotRestored(GitError):
    """The checked-out target could not be updated and could not be put back either, because
    the target moved again in between: the operation was not undone (Milestone D)."""


def _writable_target(root: Path, target: str) -> Path | None:
    """The checkout holding `target`, if any. A session worktree is refused, a dirty checkout too."""
    where = checked_out(root).get(target)
    if where is not None:
        if Path(where).resolve().is_relative_to(WORKTREES.resolve()):
            raise PermissionError("target is checked out in a session worktree")
        if dirty(Path(where)):
            raise GitError("target checkout has uncommitted changes")
    return where


def _advance(root: Path, ref: str, where: Path | None, old: str, new: str, what: str):
    """Move `ref` from `old` to `new` by compare-and-swap (Moved if it is no longer `old`:
    nothing changed), then bring a checkout of it to `new` with a two-tree `read-tree -u -m`.
    If that fails, the ref is put back by a second compare-and-swap; if the target moved again
    in between, that swap-back fails too and NotRestored says the `what` was not undone."""
    if not _update_refs(root, [f"update {ref} {new} {old}"]):
        raise Moved("target_revision")
    if where is None:
        return
    try:
        git(["read-tree", "-u", "-m", old, new], cwd=Path(where), timeout=300)
    except GitError:
        if _update_refs(root, [f"update {ref} {old} {new}"]):
            raise GitError(f"target checkout could not be updated; the {what} was reverted") from None
        raise NotRestored(f"target checkout could not be updated and the target moved again; "
                          f"the {what} was not reverted") from None


def _contains(root: Path, ancestor: str, tip: str) -> bool:
    return git(["merge-base", ancestor, tip], cwd=root, check=False).strip() == ancestor


def revert(root: Path, target: str, merge_commit: str) -> dict:
    """Roll back a Void Foundry merge on `target` with `git revert -m 1 <merge_commit>`.

    Allowed only while `merge_commit` is the target tip or an ancestor of it. The revert commit
    is built in a temporary worktree detached at the current tip, never in a live checkout, and
    the target moves by compare-and-swap exactly like a merge (Moved if it moved meanwhile).
    A revert that conflicts with later commits is aborted and changes nothing.
    Returns reverted, commit (the revert commit), conflicts, reason and target_before."""
    root, target = Path(root), valid_target(target)
    if not REV.fullmatch(merge_commit or ""):
        raise ValueError("invalid revision")
    ref = f"refs/heads/{target}"
    tip = git(["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=root).strip()
    refused = dict(reverted=False, commit=None, conflicts=[], target_before=tip)
    if not git(["rev-parse", "-q", "--verify", f"{merge_commit}^2"], cwd=root, check=False).strip():
        return dict(refused, reason="not_a_merge")
    if not _contains(root, merge_commit, tip):
        return dict(refused, reason="not_on_target")
    where = _writable_target(root, target)

    def build(cwd):
        lgit(["revert", "-m", "1", "--no-edit", merge_commit], cwd=cwd, check=False, timeout=300)
        after = head(cwd)
        if after != tip:
            return dict(reverted=True, commit=after, conflicts=[], reason=None)
        conflicts = [p for p in git(["diff", "--name-only", "--diff-filter=U", "-z"], cwd=cwd,
                                    check=False).split("\0") if p]
        git(["revert", "--abort"], cwd=cwd, check=False)
        return dict(reverted=False, commit=None, conflicts=conflicts, reason="conflict" if conflicts else "empty")

    result = _detached(root, tip, build)
    result["target_before"] = tip
    if result["reverted"]:
        _advance(root, ref, where, tip, result["commit"], "revert")
    return result


def drop_branch(root: Path, name: str, commit: str) -> bool:
    """Delete a Void Foundry integration branch by compare-and-swap: only while its tip is still
    `commit` and it is not checked out anywhere. False (nothing changed) otherwise."""
    root, name = Path(root), valid_target(name)
    if not REV.fullmatch(commit or "") or name in checked_out(root):
        return False
    return _update_refs(root, [f"delete refs/heads/{name} {commit}"])


def integrate(root: Path, name: str, base: str, branches: list[str],
              revisions: list[str | None] | None = None,
              targets: list[tuple[str, str]] = ()) -> dict:
    """Integration branch for a run: `name` from `base`, then each task branch merged with
    --no-ff in dependency order, built in a detached temporary worktree. Stops at the first
    conflict and creates nothing. `revisions` pins each branch to its approved commit (merged by
    SHA; Moved if a tip moved). The branch is created in one compare-and-swap transaction that
    also verifies every approved (target, target revision) pin and that `name` does not exist;
    any mismatch creates nothing (Moved, or GitError if the branch appeared)."""
    root, name = Path(root), valid_target(name)
    if not REV.fullmatch(base):
        raise ValueError("invalid base revision")
    pins = [_pinned(root, b, r) for b, r in zip(branches, revisions or [None] * len(branches), strict=True)]
    checks = []
    for target, target_revision in dict.fromkeys(targets):
        if not REV.fullmatch(target_revision or ""):
            raise ValueError("invalid revision")
        checks.append(f"verify refs/heads/{valid_target(target)} {target_revision}")
        if branch_tip(root, target) != target_revision:
            raise Moved("target_revision")
    if git(["rev-parse", "-q", "--verify", f"refs/heads/{name}"], cwd=root, check=False).strip():
        raise GitError("integration branch already exists")

    def run(cwd):
        merged = []
        for branch, rev in zip(branches, pins):
            result = _merge_in(cwd, branch, f"Merge {branch} into {name} (Void Foundry)", rev)
            if not result["merged"]:
                return dict(branch=name, merged=merged, failed=branch, conflicts=result["conflicts"])
            merged.append(branch)
        return dict(branch=name, merged=merged, failed=None, conflicts=[], commit=head(cwd), revisions=pins)

    result = _detached(root, base, run)
    if result["failed"]:
        return result
    if not _update_refs(root, [*checks, f"update refs/heads/{name} {result['commit']} {ZERO}"]):
        if git(["rev-parse", "-q", "--verify", f"refs/heads/{name}"], cwd=root, check=False).strip():
            raise GitError("integration branch already exists")
        raise Moved("target_revision")
    return result


# ---------------------------------------------------------------- change approval (Milestone D)

def branch_tip(root: Path, name: str) -> str | None:
    """Commit at the tip of a local branch, or None if there is no such branch."""
    found = git(["rev-parse", "-q", "--verify", f"refs/heads/{valid_target(name)}^{{commit}}"],
                cwd=Path(root), check=False).strip()
    return found if REV.fullmatch(found) else None


def branch_patch(root: Path, base: str, branch: str) -> tuple[str, str]:
    """(tip, sha256 of the branch diff against `base`): what a human change approval binds.
    Platform Git only (no text conversion, external diff or renames), so the hash is stable."""
    if not REV.fullmatch(base):
        raise ValueError("invalid base revision")
    tip = git(["rev-parse", "--verify", f"refs/heads/{valid_target(branch)}^{{commit}}"], cwd=Path(root)).strip()
    return tip, revision_patch(root, base, tip)


def revision_patch(root: Path, base: str, revision: str) -> str:
    """sha256 of the platform diff from `base` to `revision` (the same diff branch_patch hashes)."""
    if not REV.fullmatch(base) or not REV.fullmatch(revision):
        raise ValueError("invalid revision")
    # No --binary: binary content never enters the hashed text (a 5 MiB .glb would exceed the Git
    # output limit); the full blob ids on each "index" line bind the exact bytes instead.
    diff = git_bytes(["diff", "--full-index", "--no-renames", "--no-textconv", "--no-ext-diff",
                      base, revision], cwd=Path(root))
    return hashlib.sha256(diff).hexdigest()


def object_exists(root: Path, oid: str) -> bool:
    """False only when Git answers that the object is not there; a timeout or other fault raises."""
    if not REV.fullmatch(oid or ""):
        raise ValueError("invalid object id")
    reply = git_bytes(_literal(["cat-file", "--batch-check"]), cwd=root, timeout=15,
                      input=f"{oid}\n".encode())
    if reply == f"{oid} missing\n".encode():
        return False
    fields = reply.split()
    if len(fields) != 3 or fields[0] != oid.encode() or not fields[2].isdigit():
        raise GitError("unexpected object probe response")
    return True


def blob_ids(root: Path, trees: list[str], rel: str) -> list[str | None] | None:
    """T-DIR-6: the blob id of the regular-looking file `rel` in each tree, with one Git process for the
    whole list. An entry is None when the file is not there (or is not a blob). The result is None when
    the path is unsafe or any tree object is missing. Reveals ids only, never content."""
    if (not isinstance(rel, str) or len(rel) > 1000 or not board_relative(rel)
            or not all(REV.fullmatch(t or "") for t in trees)):
        return None
    if not trees:
        return []
    lines = "".join(f"{t}^{{tree}}\n{t}:{rel}\n" for t in trees).encode()
    try:
        out = git_bytes(_literal(["cat-file", "--batch-check"]), cwd=root, timeout=30, input=lines).decode("utf-8", "replace")
    except (GitError, OSError, subprocess.SubprocessError):
        return None
    rows = out.split("\n")
    if rows and rows[-1] == "":
        rows.pop()
    if len(rows) != 2 * len(trees) or any(r.endswith(" missing") or r.endswith(" ambiguous") for r in rows[0::2]):
        return None
    found = []
    for row in rows[1::2]:
        fields = row.split(" ")
        found.append(fields[0] if len(fields) == 3 and fields[1] == "blob" and REV.fullmatch(fields[0]) else None)
    return found
