"""Deterministic write-scope evaluation. Default deny.

A workspace path is writable only if it
  * matches a glob of a path class the role may write (operator policy),
  * matches a glob of the task's approved write scope (plan),
  * matches no read-only or denied path class, and
  * is not a built-in protected path (agent instructions, VCS, secrets, platform files).
"""
import re
from functools import lru_cache
from pathlib import PurePosixPath

GLOB_CHARS = re.compile(r"^[A-Za-z0-9_.\-/*?\[\]]{1,200}$")
PATH_CHARS = re.compile(r"^[A-Za-z0-9_.\- /()\[\]+@,]{1,300}$")
PROTECTED_NAMES = {"agents.md", "claude.md", "credentials", "auth.json", ".mcp.json"}
PROTECTED_PREFIXES = (".git", ".env", ".ssh", ".aws", ".codex", ".claude", ".vscode", ".idea")
PROTECTED_SUFFIXES = (".key", ".pem", ".pfx", ".p12", ".keystore", ".exe", ".dll", ".bat", ".cmd", ".ps1")


def valid_glob(pattern: str) -> str:
    if (not GLOB_CHARS.fullmatch(pattern) or pattern.startswith("/") or "//" in pattern
            or any(part in ("..", ".") for part in pattern.split("/"))):
        raise ValueError(f"invalid glob {pattern!r}")
    return pattern


def normalize(path: str) -> str:
    """Canonical project-relative POSIX path or ValueError. No anchors, traversal or devices."""
    if not isinstance(path, str) or "\\" in path or not PATH_CHARS.fullmatch(path):
        raise ValueError("invalid path characters")
    parts = path.split("/")
    if path.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise ValueError("path must be relative without traversal")
    for part in parts:
        if part.endswith((" ", ".")) or ":" in part:
            raise ValueError("invalid path component")
        stem = part.split(".")[0].upper()
        if stem in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}:
            raise ValueError("reserved device name")
    return str(PurePosixPath(*parts))


def protected(path: str) -> bool:
    for part in path.lower().split("/"):
        if part in PROTECTED_NAMES or part.startswith(PROTECTED_PREFIXES) or part.endswith(PROTECTED_SUFFIXES):
            return True
    return False


@lru_cache(maxsize=512)
def _compile(pattern: str):
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append(r"(?:[^/]+/)*")
            i += 3
        elif pattern.startswith("**", i):
            out.append(r".*")
            i += 2
        elif pattern[i] == "*":
            out.append(r"[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append(r"[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", re.I)


def matches(path: str, patterns) -> bool:
    return any(_compile(p).match(path) for p in patterns)


def writable(path: str, allow, task, deny) -> tuple[bool, str]:
    """Returns (allowed, rule id). Rule ids are recorded in events and manifests."""
    try:
        path = normalize(path)
    except ValueError:
        return False, "GP-FS-2 invalid path"
    if protected(path):
        return False, "GP-PROT protected path"
    if matches(path, deny):
        return False, "GP-FS-5 denied or read-only class"
    if not matches(path, allow):
        return False, "GP-CORE-2 outside role write classes"
    if not matches(path, task):
        return False, "GP-CORE-2 outside task write scope"
    return True, "allowed"


WILDCARD = re.compile(r"[*?\[]")


def _prefix(pattern: str) -> tuple[list[str], bool]:
    """Literal leading segments of a glob, and whether a wildcard follows them."""
    literal = []
    for part in valid_glob(pattern).casefold().split("/"):
        if WILDCARD.search(part):
            return literal, True
        literal.append(part)
    return literal, False


def globs_overlap(a: str, b: str) -> bool:
    """Whether some path could match both globs. Conservative: false only when the
    literal leading segments diverge, or a literal path cannot match the other glob's
    longer literal prefix. Used for write-scope leases (C18)."""
    (pa, wild_a), (pb, wild_b) = _prefix(a), _prefix(b)
    if not wild_a and not wild_b:
        return pa == pb
    n = min(len(pa), len(pb))
    if pa[:n] != pb[:n]:
        return False
    if not wild_a and len(pa) < len(pb):  # "src" can never match "src/ui/**"
        return False
    if not wild_b and len(pb) < len(pa):
        return False
    return True


def scopes_overlap(a, b) -> bool:
    return any(globs_overlap(x, y) for x in a for y in b)
