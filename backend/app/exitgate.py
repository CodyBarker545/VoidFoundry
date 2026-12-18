"""Exit gate: the platform's re-check of a change set before it becomes a patch.

It only parses Git's machine output (raw records, numstat and the binary diff). It never
runs Git itself, so it can judge output streamed back from the worker without touching
the agent-controlled repository. Any violation rejects the whole patch.

Rules, per changed path:
  * canonical relative path (scope.normalize), inside role, task and deny globs, not protected;
  * regular file mode only: symlinks (120000) and gitlinks (160000) are refused, and a file
    may not become executable (new 100755 or a 100644 -> 100755 change);
  * text only (Git reports no binary numstat), added bytes within the per-file limit. One
    exception, only when the caller supplies `glb_check` (local mode): a valid .glb within the
    asset limit is kept as a GP-ASSET-1 finding for the operator to confirm; a broken or
    oversized one is refused (GP-FS-6 invalid 3D asset). Every other binary stays refused;
  * no credential values in added lines;
and for the whole set: file count limit, and every diff section accounted for by a raw record.
"""
from hashlib import sha256

from .scope import normalize, protected, writable
from .secretscan import find_secret

GATE = "patch gate"
REGULAR = "100644"
ASSET_FINDING = "GP-ASSET-1 binary 3D asset: review required"
REFUSED_MODES = {"120000": "GP-FS-7 symbolic link", "160000": "GP-FS-7 submodule"}
CHANGE = {"A": "added", "M": "modified", "D": "deleted", "T": "modified"}


def parse_raw(raw: str) -> list[dict]:
    """Records of `git diff --raw -z --no-renames --no-abbrev`."""
    items, records = raw.split("\0"), []
    for i in range(0, len(items) - 1, 2):
        meta, name = items[i], items[i + 1]
        if not meta.startswith(":"):
            raise ValueError("malformed raw diff record")
        old_mode, new_mode, before, after, status = meta[1:].split(" ")
        records.append(dict(path=name, old_mode=old_mode, new_mode=new_mode, before=before,
                            after=after, status=status[:1]))
    return records


def parse_numstat(numstat: str) -> dict[str, tuple[int, int, bool]]:
    """path -> (added, removed, binary) from `git diff --numstat -z --no-renames`."""
    counts = {}
    for record in filter(None, numstat.split("\0")):
        added, removed, name = record.split("\t", 2)
        binary = added == "-" or removed == "-"
        counts[name] = (0 if binary else int(added), 0 if binary else int(removed), binary)
    return counts


def split_diff(diff: str, paths) -> tuple[dict[str, str], list[str]]:
    """Diff text per path, plus headers that match no raw record (never trusted)."""
    headers = {f"diff --git a/{p} b/{p}": p for p in paths}
    sections, unknown, current = {}, [], None
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git "):
            header = line.rstrip("\r\n")
            current = headers.get(header)
            if current is None:
                unknown.append(header[:200])
            else:
                sections[current] = ""
        if current is not None:
            sections[current] += line
    return sections, unknown


def added_text(section: str) -> str:
    return "".join(line[1:] for line in section.splitlines(keepends=True)
                   if line.startswith("+") and not line.startswith("+++"))


def review(raw: str, numstat: str, diff: str, *, allow, task, deny, max_files: int, max_file_bytes: int,
           claimed=(), base_revision: str, start_tree: str, glb_check=None) -> dict:
    """Returns dict(manifest, diff, violations). Violations are empty only for a clean patch.

    glb_check(blob_id) -> (size, problem or None) judges a binary .glb blob; the diff the gate
    reads carries only its blob ids (never the bytes), so approval binds the exact content."""
    violations = []

    def refuse(rule, path):
        violations.append(dict(rule=rule, path=path, detail=GATE))

    try:
        records = parse_raw(raw)
        counts = parse_numstat(numstat)
    except ValueError:
        records, counts = [], {}
        refuse("GP-FS-2 unreadable change set", None)
    sections, unknown = split_diff(diff, [r["path"] for r in records])
    for header in unknown:
        refuse("GP-FS-2 unaccounted diff section", header)
    if len(records) > max_files:
        refuse("GP-FS-6 file count limit", None)
    files = []
    for r in records:
        name = r["path"]
        ok, rule = writable(name, allow, task, deny)
        if not ok:
            refuse(rule, name)
        if r["status"] != "D":
            if r["new_mode"] in REFUSED_MODES:
                refuse(REFUSED_MODES[r["new_mode"]], name)
            elif r["new_mode"] != REGULAR and r["new_mode"] != r["old_mode"]:
                refuse("GP-FS-7 executable or special mode", name)
        added, removed, binary = counts.get(name, (0, 0, False))
        text = added_text(sections.get(name, ""))
        if binary and glb_check and name.lower().endswith(".glb") and r["status"] != "D" \
                and set(r["after"]) != {"0"}:
            try:
                _, problem = glb_check(r["after"])
            except Exception:
                problem = "the file could not be read"
            refuse(f"GP-FS-6 invalid 3D asset: {problem}" if problem else ASSET_FINDING, name)
        elif binary:
            refuse("GP-FS-6 binary content", name)
        elif len(text.encode("utf-8")) > max_file_bytes:
            refuse("GP-FS-6 file size limit", name)
        if "\x00" in text:
            refuse("GP-FS-6 binary content", name)
        if find_secret(text):
            refuse("GP-CRED-2 credential value", name)
        files.append(dict(path=name, change=CHANGE.get(r["status"], "modified"), lines_added=added,
                          lines_removed=removed,
                          blob_before=None if set(r["before"]) == {"0"} else r["before"],
                          blob_after=None if set(r["after"]) == {"0"} else r["after"],
                          mode=r["new_mode"], protected_hit=protected(name)))
    actual = {f["path"] for f in files}
    claims = set()
    for c in claimed:
        try:
            claims.add(normalize(c))
        except ValueError:
            claims.add(c)
    manifest = dict(base_revision=base_revision, start_tree=start_tree, files=files,
                    unclaimed=sorted(actual - claims), claimed_unchanged=sorted(claims - actual),
                    patch_sha256=sha256(diff.encode()).hexdigest())
    return dict(manifest=manifest, diff=diff, violations=violations)
