"""Milestone E first slice: .glb run outputs on a Changes card, read from the kept branch.

Registration is derived, not stored: the listing is computed from the kept branch at its current
commit (files added or modified relative to the patch's base revision), so there is no table and
nothing is written to the project. Blobs are read with `git cat-file`, never from a working tree.
No generation, approval or placement workflow exists yet. Invalid files are listed with a reason
and are never served; files over the size cap are listed as too large and refused with 413.
"""
import hashlib
import re
import struct

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from . import database as db
from .chat import guard
from .gitsafe import GitError, git, git_bytes

MAX_ASSET_BYTES = 50 * 1024 * 1024
MAX_ASSETS = 100
GLB_MEDIA_TYPE = "model/gltf-binary"
BRANCH = re.compile(r"vf/[0-9a-f-]{36}")
REVISION = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
JSON_CHUNK = 0x4E4F534A


def glb_problem(data: bytes) -> str | None:
    """None when the header is a well formed glTF 2.0 binary, else a short reason."""
    if len(data) < 20:
        return "file is shorter than a GLB header"
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF":
        return "missing glTF magic"
    if version != 2:
        return f"unsupported GLB version {version}"
    if length != len(data):
        return "declared length does not match the file size"
    chunk_length, chunk_type = struct.unpack_from("<II", data, 12)
    if chunk_type != JSON_CHUNK:
        return "first chunk is not JSON"
    if chunk_length == 0 or 20 + chunk_length > len(data):
        return "JSON chunk length is invalid"
    return None


def valid_path(path: str) -> bool:
    if not path or len(path) > 400 or path.startswith("/") or "\\" in path or "\x00" in path or ":" in path:
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def changed_glbs(root, base: str, branch: str) -> list[tuple[str, str]]:
    """(path, blob id) of regular .glb files the branch adds or modifies relative to base."""
    raw = git_bytes(["diff", "--raw", "-z", "--no-renames", "--diff-filter=AM", base, branch, "--"],
                    cwd=root, timeout=30).split(b"\x00")
    found = []
    for meta, name in zip(raw[0::2], raw[1::2]):
        fields = meta.decode("ascii", errors="replace").lstrip(":").split()
        path = name.decode("utf-8", errors="replace")
        if len(fields) >= 4 and fields[1] in ("100644", "100755") and path.lower().endswith(".glb") \
                and valid_path(path):
            found.append((path, fields[3]))
    return found[:MAX_ASSETS]


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}/changes/{change_id}/assets", dependencies=[Depends(guard)])

    def source(request: Request, project_id: str, change_id: str):
        """(project root, branch, base revision) of the change; 404 for anything unknown."""
        spec = request.app.state.active.get(project_id)
        if not spec:
            raise HTTPException(404)
        with Session(engine) as s:
            patch = s.get(db.Patch, change_id)
            if patch is None or patch.project_id != project_id:
                raise HTTPException(404)
            branch = (patch.manifest or {}).get("branch")
            base = patch.base_revision
        return spec.root, branch, base

    def listing(root, branch, base):
        """Assets on the branch tip, or None when the change has no live branch."""
        if not (isinstance(branch, str) and BRANCH.fullmatch(branch) and REVISION.fullmatch(base or "")):
            return None
        try:
            if not git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=root, check=False).strip():
                return None
            files = changed_glbs(root, base, branch)
            out = []
            for path, oid in files:
                size = int(git(["cat-file", "-s", oid], cwd=root, timeout=10).strip())
                item = dict(path=path, size=size, sha256=None, valid=False, too_large=size > MAX_ASSET_BYTES,
                            reason=None)
                if item["too_large"]:
                    item["reason"] = "larger than the 50 MiB preview limit"
                else:
                    data = git_bytes(["cat-file", "blob", oid], cwd=root, timeout=30, limit=MAX_ASSET_BYTES + 1)
                    item["sha256"] = hashlib.sha256(data).hexdigest()
                    item["reason"] = glb_problem(data)
                    item["valid"] = item["reason"] is None
                out.append(item)
            return out, dict((p, o) for p, o in files)
        except (GitError, ValueError):
            raise HTTPException(409, "The branch could not be read") from None

    @api.get("")
    def list_assets(request: Request, project_id: str, change_id: str):
        root, branch, base = source(request, project_id, change_id)
        found = listing(root, branch, base)
        return dict(read_only=True, branch_available=found is not None,
                    assets=found[0] if found else [], max_bytes=MAX_ASSET_BYTES)

    @api.get("/{path:path}")
    def get_asset(request: Request, project_id: str, change_id: str, path: str):
        root, branch, base = source(request, project_id, change_id)
        found = listing(root, branch, base) if valid_path(path) else None
        item = next((a for a in found[0] if a["path"] == path), None) if found else None
        if item is None:
            raise HTTPException(404)
        if item["too_large"]:
            raise HTTPException(413, "Asset is larger than the 50 MiB preview limit")
        if not item["valid"]:
            raise HTTPException(409, "Asset is not a valid GLB")
        try:
            data = git_bytes(["cat-file", "blob", found[1][path]], cwd=root, timeout=30, limit=MAX_ASSET_BYTES + 1)
        except GitError:
            raise HTTPException(409, "The branch could not be read") from None
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise HTTPException(409, "Asset changed while reading")
        return Response(data, media_type=GLB_MEDIA_TYPE, headers={
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    return api
