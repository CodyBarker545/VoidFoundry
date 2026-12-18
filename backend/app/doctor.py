"""Read-only preflight: `python -m backend.app.doctor [--json] [--production]`.

Every check reports ok, warn or fail with a one-line fix. The exit code is 1 if any check fails.
Nothing here upgrades the database, installs anything, starts the app or calls a model: the provider
CLIs only get `--version`. The single write is one temp file that doctor creates and removes inside
its own folder under the workspaces root. Output is passed through find_secret before printing.
"""
import argparse
import importlib
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from .policy import ROOT, WORKSPACES

OK, WARN, FAIL = "ok", "warn", "fail"
PORTS = {"backend": 8000, "frontend": 5173}
PACKAGES = ("fastapi", "sqlalchemy", "alembic", "uvicorn")
MIN_PYTHON = (3, 11)
WANTED_PYTHON = (3, 13)
WARN_FREE_BYTES = 5 * 1024 ** 3
FAIL_FREE_BYTES = 512 * 1024 ** 2
SCRATCH_FOLDER = "doctor-check"  # the only folder doctor creates under the workspaces root
VERSION = re.compile(r"\d+\.\d+\.\d+")


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


def check(name, status, detail, fix=""):
    return Check(name, status, detail, fix if status != OK else "")


def run_version(argv: list[str]) -> str | None:
    """`<program> --version` and nothing else; None when it cannot report a version."""
    try:
        proc = subprocess.run([*argv, "--version"], capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    match = VERSION.search(proc.stdout.decode("utf-8", errors="replace"))
    return match[0] if proc.returncode == 0 and match else None


# ------------------------------------------------------------------ python

def check_python() -> list[Check]:
    version = sys.version_info[:3]
    text = ".".join(map(str, version))
    if version < MIN_PYTHON:
        out = [check("python", FAIL, f"Python {text}", "install Python 3.13 and recreate .venv")]
    elif version[:2] != WANTED_PYTHON:
        out = [check("python", WARN, f"Python {text} (3.13 is the verified version)", "use Python 3.13 for .venv")]
    else:
        out = [check("python", OK, f"Python {text}")]
    if sys.prefix == sys.base_prefix:
        out.append(check("venv", WARN, "not running inside a virtual environment",
                         "run with .\\.venv\\Scripts\\python.exe"))
    missing = []
    for name in PACKAGES:
        try:
            importlib.import_module(name)
        except Exception:
            missing.append(name)
    if missing:
        out.append(check("packages", FAIL, "cannot import " + ", ".join(missing),
                         ".\\.venv\\Scripts\\python.exe -m pip install -r backend\\requirements.txt"))
    else:
        out.append(check("packages", OK, ", ".join(PACKAGES) + " import"))
    return out


# ------------------------------------------------------------------ database

def database_path() -> Path:
    return Path(os.environ.get("VF_DATABASE") or ROOT / "var/foundry.db")


def alembic_head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    return ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_current_head()


def alembic_current(path: Path) -> str | None:
    """The stored revision, read through a read-only SQLite connection (never creates or alters)."""
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        rows = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    return rows[0][0] if rows else None


def check_database() -> list[Check]:
    path = database_path()
    try:
        head = alembic_head()
    except Exception:
        return [check("database", FAIL, "cannot read the migration scripts", "restore backend/migrations from Git")]
    if not path.exists():
        return [check("database", OK, f"{path} does not exist yet; it is created and migrated to {head} at start")]
    try:
        current = alembic_current(path)
    except sqlite3.Error:
        return [check("database", FAIL, f"{path} cannot be opened as a SQLite database",
                      "restore it from a backup (docs/RECOVERY.md)")]
    if current is None:
        return [check("database", WARN, f"{path} has no schema version; start runs alembic upgrade head",
                      ".\\.venv\\Scripts\\python.exe -m alembic upgrade head")]
    if current != head:
        return [check("database", WARN, f"{path} is at {current}, head is {head}; start upgrades it",
                      ".\\.venv\\Scripts\\python.exe -m alembic upgrade head")]
    return [check("database", OK, f"{path} is at head {head}")]


# ------------------------------------------------------------------ frontend

def newest(folder: Path) -> float:
    times = [p.stat().st_mtime for p in folder.rglob("*") if p.is_file()]
    return max(times, default=0.0)


NPM_CPU = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64", "x86": "ia32", "i386": "ia32"}


def skipped_here(entry: dict) -> bool:
    """npm does not install optional packages, or ones whose os/cpu list excludes this machine."""
    if entry.get("optional"):
        return True
    cpu = NPM_CPU.get(platform.machine().lower(), platform.machine().lower())
    for key, mine in (("os", sys.platform), ("cpu", cpu)):
        allowed = entry.get(key)
        if isinstance(allowed, list) and allowed:
            yes = [x for x in allowed if not x.startswith("!")]
            if f"!{mine}" in allowed or (yes and mine not in yes):
                return True
    return False


def node_modules_state(frontend: Path) -> str:
    """"stale", "ok" or "unchecked". Compares npm's hidden lockfile with package-lock.json: a wanted
    (non-optional, installable here) package that is missing or at another version is stale. Cheap:
    two JSON reads and an mtime compare, no npm call."""
    lock = frontend / "package-lock.json"
    hidden = frontend / "node_modules" / ".package-lock.json"
    if not lock.is_file():
        return "unchecked"
    try:
        wanted = json.loads(lock.read_text(encoding="utf-8")).get("packages")
        if wanted is None:
            return "unchecked"  # lockfileVersion 1 has no `packages`
        if not hidden.is_file() or hidden.stat().st_mtime < lock.stat().st_mtime:
            return "stale"
        have = json.loads(hidden.read_text(encoding="utf-8"))["packages"]
        for key, entry in wanted.items():
            if key and not skipped_here(entry) and (key not in have or have[key].get("version") != entry.get("version")):
                return "stale"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "stale"
    return "ok"


def check_frontend(production: bool) -> list[Check]:
    out = []
    for tool in ("node", "npm"):
        found = shutil.which(tool)
        version = run_version([found]) if found else None
        if version:
            out.append(check(tool, OK, f"{tool} {version}"))
        else:
            out.append(check(tool, FAIL, f"{tool} not found on PATH" if not found else f"{tool} reports no version",
                             "install Node 20.17 or newer (includes npm)"))
    frontend = ROOT / "frontend"
    dist = frontend / "dist"
    state = node_modules_state(frontend) if (frontend / "node_modules").is_dir() else "ok"
    if state == "stale":
        out.append(check("node_modules", WARN, "node_modules does not match package-lock.json",
                         "npm ci --prefix frontend"))
    elif (frontend / "node_modules").is_dir():
        out.append(check("node_modules", OK, "frontend/node_modules present" + (
            "" if state == "ok" else " (not checked against package-lock.json: no lockfile packages list)")))
    else:
        status = WARN if production and dist.is_dir() else FAIL
        out.append(check("node_modules", status, "frontend/node_modules missing", "npm ci --prefix frontend"))
    if not dist.is_dir():
        out.append(check("frontend dist", WARN, "frontend/dist missing" + ("; start -Production builds it" if production else ""),
                         "npm run build --prefix frontend"))
    elif newest(frontend / "src") > newest(dist):
        out.append(check("frontend dist", WARN, "frontend/dist is older than frontend/src", "npm run build --prefix frontend"))
    else:
        out.append(check("frontend dist", OK, "frontend/dist is up to date"))
    return out


# ------------------------------------------------------------------ provider CLIs

def verified_versions() -> dict[str, str]:
    from .adapters.claude import ClaudeAdapter
    from .adapters.codex import CodexAdapter
    return {"claude": ClaudeAdapter.version, "codex": CodexAdapter.version}


def check_providers() -> list[Check]:
    from .local import resolve_cli
    out = []
    for name, verified in verified_versions().items():
        try:
            argv = resolve_cli(name)
        except Exception:
            out.append(check(f"{name} cli", WARN, f"{name} executable not found",
                             "npm ci --prefix tools (claude) or install the Codex npm package; see docs/PROVIDER_INTEGRATION.md"))
            continue
        version = run_version(argv)
        if version is None:
            out.append(check(f"{name} cli", WARN, f"{name} found but reports no version", "reinstall the CLI"))
        elif version != verified:
            out.append(check(f"{name} cli", WARN, f"{name} {version}, adapter verified {verified}",
                             "install the verified version or re-verify the adapter"))
        else:
            out.append(check(f"{name} cli", OK, f"{name} {version} (verified)"))
    return out


# ------------------------------------------------------------------ workspaces and disk

def check_workspaces(root: Path | None = None) -> list[Check]:
    root = WORKSPACES if root is None else root
    if not root.is_dir():
        return [check("workspaces", FAIL, f"{root} does not exist", f"New-Item -ItemType Directory -Force '{root}'")]
    folder = root / SCRATCH_FOLDER
    created = not folder.exists()
    out = []
    try:
        if folder.is_symlink() or (not created and not folder.is_dir()):
            raise OSError("scratch folder is not a plain directory")
        folder.mkdir(exist_ok=True)
        probe = folder / f"probe-{uuid.uuid4().hex}.tmp"
        probe.write_text("doctor")
        probe.unlink()
        if created:
            folder.rmdir()
        out.append(check("workspaces", OK, f"{root} exists and is writable"))
    except OSError:
        out.append(check("workspaces", FAIL, f"{root} is not writable", "check the folder permissions"))
    free = shutil.disk_usage(root).free
    gib = f"{free / 1024 ** 3:.1f} GiB free"
    if free < FAIL_FREE_BYTES:
        out.append(check("disk", FAIL, gib, "free disk space"))
    elif free < WARN_FREE_BYTES:
        out.append(check("disk", WARN, gib, "free disk space (worktrees and builds need room)"))
    else:
        out.append(check("disk", OK, gib))
    return out


# ------------------------------------------------------------------ ports

def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def check_ports(production: bool) -> list[Check]:
    out = []
    for name, port in PORTS.items():
        if production and name == "frontend":
            continue
        if port_free(port):
            out.append(check(f"port {port}", OK, f"127.0.0.1:{port} is free ({name})"))
        else:
            out.append(check(f"port {port}", FAIL, f"127.0.0.1:{port} is in use ({name})",
                             f"stop the program using port {port}"))
    return out


# ------------------------------------------------------------------ budget and projects

def check_budget() -> list[Check]:
    raw = os.environ.get("VF_MODEL_CALL_BUDGET", "")
    try:
        value = int(raw or 0)
    except ValueError:
        return [check("model call budget", WARN, "VF_MODEL_CALL_BUDGET is not a number (treated as invalid)",
                      "set VF_MODEL_CALL_BUDGET to 0")]
    if value:
        return [check("model call budget", WARN, f"VF_MODEL_CALL_BUDGET={value}: real model calls are allowed",
                      "set VF_MODEL_CALL_BUDGET=0 unless a supervised run is intended")]
    return [check("model call budget", OK, "VF_MODEL_CALL_BUDGET=0 (no model calls)")]


def check_projects() -> list[Check]:
    from pydantic import TypeAdapter

    from .projects import ProjectSpec, catalog_path
    try:
        specs = TypeAdapter(list[ProjectSpec]).validate_json(catalog_path().read_bytes())
    except Exception:
        return [check("projects", FAIL, f"catalog {catalog_path()} does not load", "fix backend/projects.json")]
    listing = ", ".join(f"{s.name}: execution {'enabled' if s.permissions.agent_execution else 'disabled'}"
                        for s in specs)
    return [check("projects", OK, f"{len(specs)} project(s) in the catalog; {listing}")]


# ------------------------------------------------------------------ run

def run_checks(production: bool = False) -> list[Check]:
    out = []
    for step in (check_python, check_database, lambda: check_frontend(production), check_providers,
                 check_workspaces, lambda: check_ports(production), check_budget, check_projects):
        try:
            out.extend(step())
        except Exception as error:
            out.append(check("doctor", FAIL, f"a check crashed: {type(error).__name__}", "report this"))
    return out


def render(checks: list[Check], as_json: bool) -> str:
    if as_json:
        text = json.dumps([asdict(c) for c in checks], indent=2)
    else:
        lines = []
        for c in checks:
            lines.append(f"[{c.status.upper():4}] {c.name}: {c.detail}")
            if c.fix:
                lines.append(f"       fix: {c.fix}")
        counts = {s: sum(c.status == s for c in checks) for s in (OK, WARN, FAIL)}
        lines.append(f"{counts[OK]} ok, {counts[WARN]} warn, {counts[FAIL]} fail")
        text = "\n".join(lines)
    from .secretscan import find_secret
    return "doctor output withheld: it matched the secret filter" if find_secret(text) else text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.app.doctor", description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--production", action="store_true", help="single-process start: skip the dev server port")
    args = parser.parse_args(argv)
    checks = run_checks(args.production)
    print(render(checks, args.json))
    return 1 if any(c.status == FAIL for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
