"""Shared repository-state helper: tracked files whose only difference is line-ending conversion.

Foundry ignores the user's global Git config (so `core.autocrlf` is off). A file committed with
LF and checked out with CRLF therefore shows as modified after any timestamp change although its
content is unchanged. `status` is kept as the source of truth; entries that are plain unstaged
modifications are re-checked with `git diff --ignore-cr-at-eol --numstat` (name-only would still list them; numstat lists
only files with a real hunk, a mode change or a binary change), and dropped only if
that comparison reports no content difference and the working-tree bytes equal the index blob
once CRLF is normalized to LF on both sides (`--ignore-cr-at-eol` alone would also hide a changed final newline).
Over the size cap or on any read error the file is kept as changed. Staged changes, deletions, mode changes,
renames and untracked files are never dropped. The caller supplies the Git runner, so each caller
keeps its own hardened environment.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .gitsafe import MAX_OUTPUT, git_bytes

DIFF_ARGS = ["diff", "--ignore-cr-at-eol", "--numstat", "-z", "--no-ext-diff", "--no-textconv"]


def parse_status_z(out: str) -> list[tuple[str, str]]:
    """(XY, path) for each entry of `status --porcelain[=v1] -z`."""
    parts = out.split("\0")
    entries, i = [], 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        entries.append((entry[:2], entry[3:]))
        if any(c in "RC" for c in entry[:2]):  # original path is the next entry
            i += 1
    return entries


def same_content_after_eol(root: Path) -> Callable[[str], bool]:
    """Per-path check: working-tree bytes == index blob after CRLF -> LF on both. False on any doubt."""
    def same(path: str) -> bool:
        try:
            file = Path(root) / path
            if file.is_symlink() or file.stat().st_size > MAX_OUTPUT:
                return False
            blob = git_bytes(["cat-file", "blob", ":" + path], cwd=root, timeout=20, limit=MAX_OUTPUT)
            return blob.replace(b"\r\n", b"\n") == file.read_bytes().replace(b"\r\n", b"\n")
        except Exception:  # noqa: BLE001 - any failure keeps the file reported as changed
            return False
    return same


def drop_eol_only(entries: list[tuple[str, str]], diff_names: Callable[[], str | None],
                  same_content: Callable[[str], bool]) -> list[str] | None:
    """Paths still changed once line-ending-only edits are ignored; None if the comparison failed."""
    candidates = {path for xy, path in entries if xy == " M"}
    if not candidates:
        return [path for _, path in entries]
    out = diff_names()
    if out is None:
        return None
    changed = {record.split("\t", 2)[2] for record in out.split("\0") if record.count("\t") >= 2}
    return [path for xy, path in entries
            if not (xy == " M" and path not in changed and same_content(path))]
