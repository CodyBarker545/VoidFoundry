"""Isolated agent worker (docs/AGENT_RUNTIME.md §3, Milestone C4).

The default worker is a dedicated WSL2 distribution, `vf-worker`, set up by
scripts/worker/setup.ps1. Windows drives are not mounted and interop is off. Each project
runs as its own unprivileged Linux user (`vf_<12 hex>`), so one project's agent cannot read
another project's workspace or CLI session store. Egress is denied except through the
platform proxy.

The platform launches only fixed programs, always through `wsl.exe --exec` (no shell),
with argv built here from validated identifiers. Model output never contributes an
executable or a flag. Workspaces move in as a Git bundle and changes come out as Git
machine output computed against a root-owned "gate" Git directory, so an agent that edits
the workspace's own .git cannot influence the diff the exit gate judges.

The session manager refuses to start a session unless `status().ready` is true, which
requires every isolation check of `vf-check` to pass. Nothing here runs an agent on the host.
"""
import base64
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from hashlib import sha256
from pathlib import Path
from typing import Iterator, Protocol

from pydantic import BaseModel, ConfigDict

from .gitsafe import git, git_bytes
from .policy import WORKSPACES

DISTRO = "vf-worker"
BIN = "/opt/vf/bin"
WORK = "/work"
# Programs an adapter may start as the project user. Fixed by the platform, never by a model.
AGENT_PROGRAMS = frozenset({"claude", "codex"})
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
REV = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
MAX_BUNDLE = 512 * 1024 * 1024
MAX_CHANGES = 64 * 1024 * 1024
MAX_LINE = 1024 * 1024
# Isolation checks reported by vf-check. All must pass before any session starts.
REQUIRED_CHECKS = ("no_windows_mounts", "automount_disabled", "interop_disabled", "egress_denied",
                   "hardlinks_protected", "platform_files_root_owned", "git_present")
ENV_KEEP = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "PATHEXT", "COMSPEC"}


class WorkerUnavailable(RuntimeError):
    pass


class WorkerStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    installed: bool
    ready: bool
    checks: dict[str, bool] = {}
    versions: dict[str, str] = {}
    proxy: bool = False  # real providers additionally need the egress proxy
    problems: tuple[str, ...] = ()


class WorkspaceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    project_id: str
    session_id: str
    user: str
    path: str
    base_revision: str
    branch: str | None = None  # local mode: the session branch vf/<session id>


def project_user(project_id: str) -> str:
    if not UUID.fullmatch(project_id):
        raise ValueError("invalid project id")
    return "vf_" + sha256(project_id.encode()).hexdigest()[:12]


def workspace_path(project_id: str, session_id: str) -> str:
    if not UUID.fullmatch(session_id):
        raise ValueError("invalid session id")
    return f"{WORK}/{project_user(project_id)}/{session_id}"


def check_args(argv) -> list[str]:
    argv = list(argv)
    if not argv or len(argv) > 64:
        raise ValueError("invalid argv")
    for arg in argv:
        if not isinstance(arg, str) or "\x00" in arg or len(arg) > 4096:
            raise ValueError("invalid argument")
    return argv


def command(user: str, argv, cwd: str = "/") -> list[str]:
    """wsl.exe invocation without a shell. Root only for the fixed platform scripts."""
    argv = check_args(argv)
    program = argv[0]
    if user == "root":
        if not program.startswith(BIN + "/vf-") or "/" in program[len(BIN) + 1:]:
            raise PermissionError("root may only run platform scripts")
    elif not re.fullmatch(r"vf_[0-9a-f]{12}", user):
        raise PermissionError("unknown worker user")
    elif program not in AGENT_PROGRAMS and program != f"{BIN}/vf-run":
        raise PermissionError("program not allowed")
    if not cwd.startswith("/") or ".." in cwd.split("/"):
        raise ValueError("invalid cwd")
    return ["wsl.exe", "-d", DISTRO, "-u", user, "--cd", cwd, "--exec", *argv]


def remove_tree(path: Path) -> None:
    """rmtree that also removes read-only files (Git object files are read-only on Windows)."""
    def unlock(func, target, _):
        os.chmod(target, 0o700)
        func(target)
    if path.exists():
        shutil.rmtree(path, onexc=unlock)


def make_bundle(project_root: Path, base: str) -> bytes:
    """Git bundle of one commit. Git refuses to bundle a bare id, so the commit is fetched
    into a disposable bare repository under VoidFoundryWorkspaces and bundled from a
    temporary ref there. The project repository is only read."""
    if not REV.fullmatch(base):
        raise ValueError("invalid base revision")
    parent = WORKSPACES / "bundles"
    parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="b-", dir=parent))
    try:
        git(["init", "-q", "--bare", "--template=", str(tmp)], cwd=parent)
        git(["--git-dir", str(tmp), "fetch", "-q", "--no-tags", str(Path(project_root).resolve()),
             f"{base}:refs/vf/base"], cwd=parent, timeout=300)
        return git_bytes(["--git-dir", str(tmp), "bundle", "create", "--quiet", "-", "refs/vf/base"],
                         cwd=parent, timeout=300, limit=MAX_BUNDLE)
    finally:
        remove_tree(tmp)


class WorkerProcess(Protocol):
    def poll(self) -> int | None: ...
    def finish(self) -> int: ...
    def send(self, line: str) -> None: ...
    def lines(self, cancel: threading.Event, deadline: float) -> Iterator[str]: ...
    def kill(self) -> None: ...


class Worker(Protocol):
    def status(self) -> WorkerStatus: ...
    def create_workspace(self, project_root: Path, project_id: str, session_id: str, base: str) -> WorkspaceRef: ...
    def apply_patch(self, ref: WorkspaceRef, diff: str) -> None: ...
    def start_tree(self, ref: WorkspaceRef) -> str: ...
    def changes(self, ref: WorkspaceRef, start_tree: str) -> tuple[str, str, str]: ...
    def agent_write(self, ref: WorkspaceRef, rel: str, text: str | None) -> None: ...
    def spawn(self, ref: WorkspaceRef, argv) -> WorkerProcess: ...
    def discard(self, ref: WorkspaceRef) -> None: ...
    def workspaces(self, project_id: str) -> list[str]: ...


def require_ready(worker: Worker) -> WorkerStatus:
    status = worker.status()
    if not status.ready:
        raise WorkerUnavailable("; ".join(status.problems) or "worker not ready")
    return status


def _env():
    return {k: v for k, v in os.environ.items() if k.upper() in ENV_KEEP}


class _WslProcess:
    """A long-lived CLI in the worker, started through vf-run so the platform can kill its
    whole process group (vf-kill) on cancel or shutdown."""

    def __init__(self, cmd, kill_cmd):
        self.kill_cmd = kill_cmd
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=_env(),
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        self.queue: queue.Queue = queue.Queue(maxsize=32)
        self.stopped = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _put(self, item):
        while not self.stopped.is_set():
            try:
                self.queue.put(item, timeout=0.1)
                return
            except queue.Full:
                continue

    def _read(self):
        try:
            while data := self.proc.stdout.readline(MAX_LINE + 1):
                if len(data) > MAX_LINE or not data.endswith(b"\n"):
                    self._put(False)
                    return
                self._put(data.decode("utf-8").rstrip("\r\n"))
        except (UnicodeError, OSError):
            self._put(False)
        finally:
            self._put(None)

    def poll(self):
        return self.proc.poll()

    def finish(self):
        self.proc.stdin.close()
        return self.proc.wait(timeout=5)

    def send(self, line: str):
        self.proc.stdin.write(line.encode("utf-8") + b"\n")
        self.proc.stdin.flush()

    def lines(self, cancel, deadline):
        while True:
            if cancel.is_set():
                raise InterruptedError
            if time.monotonic() > deadline:
                raise TimeoutError
            try:
                item = self.queue.get(timeout=0.05)
            except queue.Empty:
                continue
            if item is None:
                return
            if item is False:
                raise ValueError("invalid worker frame")
            yield item

    def kill(self):
        self.stopped.set()
        try:
            subprocess.run(self.kill_cmd, env=_env(), capture_output=True, timeout=30, check=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=10)


class WslWorker:
    """The real worker. Unverified until the distribution exists and vf-check passes."""

    def __init__(self, distro: str = DISTRO):
        if distro != DISTRO:
            raise ValueError("fixed distribution name")

    def _run(self, user, argv, *, cwd="/", stdin=None, timeout=120, limit=MAX_CHANGES) -> bytes:
        proc = subprocess.run(command(user, argv, cwd), input=stdin, capture_output=True, timeout=timeout,
                              env=_env(), creationflags=subprocess.CREATE_NO_WINDOW)
        if len(proc.stdout) > limit:
            raise OSError("worker output limit")
        if proc.returncode != 0:
            raise OSError(f"worker command failed ({proc.returncode})")  # stderr never surfaced
        return proc.stdout

    def status(self) -> WorkerStatus:
        try:
            listed = subprocess.run(["wsl.exe", "--list", "--quiet"], capture_output=True, timeout=30,
                                    env=_env(), creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return WorkerStatus(installed=False, ready=False, problems=("WSL is not available",))
        names = listed.stdout.decode("utf-16-le", errors="ignore").replace("\x00", "").split()
        if DISTRO not in names:
            return WorkerStatus(installed=False, ready=False,
                                problems=(f"WSL distribution {DISTRO} is not installed (scripts/worker/setup.ps1)",))
        try:
            report = json.loads(self._run("root", [f"{BIN}/vf-check"], timeout=60, limit=65536))
            checks = {k: report.get(k) is True for k in REQUIRED_CHECKS}
        except (OSError, ValueError, subprocess.TimeoutExpired, AttributeError):
            return WorkerStatus(installed=True, ready=False, problems=("vf-check failed",))
        failed = tuple(f"isolation check failed: {k}" for k, ok in checks.items() if not ok)
        # Extra evidence must come from the root-owned worker verifier, never the agent.
        for key in ("escape_tests", "platform_settings", "native_sandbox"):
            checks[key] = report.get(key) is True
        return WorkerStatus(installed=True, ready=not failed, checks=checks,
                            versions=report.get("versions", {}),
                            proxy=report.get("proxy") is True, problems=failed)

    def create_workspace(self, project_root, project_id, session_id, base):
        if not REV.fullmatch(base):
            raise ValueError("invalid base revision")
        user, path = project_user(project_id), workspace_path(project_id, session_id)
        bundle = make_bundle(project_root, base)
        self._run("root", [f"{BIN}/vf-workspace-in", user, session_id, base], stdin=bundle, timeout=600)
        return WorkspaceRef(project_id=project_id, session_id=session_id, user=user, path=path, base_revision=base)

    def apply_patch(self, ref, diff):
        self._run("root", [f"{BIN}/vf-workspace-apply", ref.user, ref.session_id], stdin=diff.encode("utf-8"))

    def start_tree(self, ref):
        tree = self._run("root", [f"{BIN}/vf-workspace-tree", ref.user, ref.session_id], limit=200).decode().strip()
        if not REV.fullmatch(tree):
            raise OSError("unexpected tree id")
        return tree

    def changes(self, ref, start_tree):
        if not REV.fullmatch(start_tree):
            raise ValueError("invalid tree")
        out = json.loads(self._run("root", [f"{BIN}/vf-workspace-diff", ref.user, ref.session_id, start_tree]))
        return tuple(base64.b64decode(out[k]).decode("utf-8", errors="replace") for k in ("raw", "numstat", "diff"))

    def agent_write(self, ref, rel, text):
        # Mock adapter only: the equivalent of an agent's own edit tool, run as the project user.
        op = "delete" if text is None else "write"
        args = [f"{BIN}/vf-run", ref.session_id, "--", f"{BIN}/vf-mock-write", op, rel]
        self._run(ref.user, args, cwd=ref.path, stdin=None if text is None else text.encode("utf-8"))

    def spawn(self, ref, argv):
        argv = check_args(argv)
        if argv[0] not in AGENT_PROGRAMS:
            raise PermissionError("program not allowed")
        cmd = command(ref.user, [f"{BIN}/vf-run", ref.session_id, "--", *argv], ref.path)
        return _WslProcess(cmd, command("root", [f"{BIN}/vf-kill", ref.user, ref.session_id]))

    def discard(self, ref):
        self._run("root", [f"{BIN}/vf-workspace-discard", ref.user, ref.session_id])

    def workspaces(self, project_id):
        out = self._run("root", [f"{BIN}/vf-workspace-list", project_user(project_id)], limit=1 << 20)
        return [x for x in out.decode().split() if UUID.fullmatch(x)]
