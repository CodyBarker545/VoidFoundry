"""Milestone E first slice: .glb outputs listed from a kept branch and served for preview.
Synthetic repository, real Git worktrees, scripted mock agent; the GLB is built byte by byte."""
import hashlib
import json
import struct
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from backend.app import assets, database as db, local as lm
from backend.app.gitsafe import git
from backend.tests.test_execution import commit
from backend.tests.test_execution_core import rig  # noqa: F401
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_review import ADDED, review_rig  # noqa: F401
from backend.tests.test_validation_loop import edit


def tiny_glb(extra: bytes = b"") -> bytes:
    """A single-triangle glTF 2.0 binary (JSON chunk and BIN chunk), built by hand."""
    positions = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    document = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
                "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
                "buffers": [{"byteLength": len(positions)}],
                "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(positions), "target": 34962}],
                "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                               "min": [0, 0, 0], "max": [1, 1, 0]}]}
    body = json.dumps(document, separators=(",", ":")).encode()
    body += b" " * (-len(body) % 4)
    binary = positions + extra
    binary += b"\x00" * (-len(binary) % 4)
    total = 12 + 8 + len(body) + 8 + len(binary)
    return (struct.pack("<4sII", b"glTF", 2, total) + struct.pack("<II", len(body), 0x4E4F534A) + body
            + struct.pack("<II", len(binary), 0x004E4942) + binary)


def test_the_helper_builds_a_valid_glb_and_the_validator_names_each_defect():
    good = tiny_glb()
    assert assets.glb_problem(good) is None
    assert assets.glb_problem(good[:10]) == "file is shorter than a GLB header"
    assert assets.glb_problem(b"nope" + good[4:]) == "missing glTF magic"
    assert "version 1" in assets.glb_problem(good[:4] + struct.pack("<I", 1) + good[8:])
    assert "declared length" in assets.glb_problem(good + b"\x00\x00\x00\x00")
    assert assets.glb_problem(good[:16] + b"BIN\x00" + good[20:]) == "first chunk is not JSON"
    assert "JSON chunk length" in assets.glb_problem(good[:12] + struct.pack("<I", 10**6) + good[16:])


@pytest.fixture
def kept(review_rig, rig):
    """A kept task branch that modifies one .glb, adds a valid and a broken one, and a text file."""
    (rig.root / "models").mkdir()
    (rig.root / "models" / "mod.glb").write_bytes(tiny_glb())
    (rig.root / "models" / "same.glb").write_bytes(tiny_glb(b"1234"))
    commit(rig.root, "models")
    r = review_rig.run([[edit("src/calc.py", ADDED)]], review=None)
    assert r["out"]["status"] == "proposed", r["out"]
    with Session(review_rig.engine) as s:
        worktree = Path(s.get(db.AgentSession, r["out"]["session_id"]).workspace["path"])
    (worktree / "models" / "mod.glb").write_bytes(tiny_glb(b"changed!"))
    (worktree / "models" / "new.glb").write_bytes(tiny_glb(b"abcd"))
    (worktree / "models" / "bad.glb").write_bytes(b"not a model at all, just text bytes")
    (worktree / "notes.txt").write_text("not an asset\n")
    git(["add", "-A"], cwd=worktree)
    lm.lgit(["commit", "-q", "--no-verify", "-m", "assets"], cwd=worktree)
    with Session(review_rig.engine) as s:
        [patch] = s.query(db.Patch).filter_by(project_id=r["pid"]).all()
        patch_id = patch.id
    base = f"/api/projects/{r['pid']}/changes/{patch_id}/assets"
    return dict(r, base=base, root=review_rig.root, patch_id=patch_id)


def by_path(body):
    return {a["path"]: a for a in body["assets"]}


def test_lists_added_and_modified_glbs_with_size_hash_and_validity(kept):
    r = kept["client"].get(kept["base"])
    assert r.status_code == 200
    body = r.json()
    assert body["read_only"] is True and body["branch_available"] is True
    found = by_path(body)
    assert sorted(found) == ["models/bad.glb", "models/mod.glb", "models/new.glb"]  # same.glb is unchanged
    new = tiny_glb(b"abcd")
    assert found["models/new.glb"] == dict(path="models/new.glb", size=len(new), sha256=hashlib.sha256(new).hexdigest(),
                                           valid=True, too_large=False, reason=None)
    assert found["models/mod.glb"]["valid"] is True
    assert found["models/mod.glb"]["sha256"] == hashlib.sha256(tiny_glb(b"changed!")).hexdigest()
    assert found["models/bad.glb"]["valid"] is False and found["models/bad.glb"]["reason"]


def test_a_valid_glb_is_served_from_the_branch_with_safe_headers(kept):
    r = kept["client"].get(f"{kept['base']}/models/new.glb")
    assert r.status_code == 200 and r.content == tiny_glb(b"abcd")
    assert r.headers["content-type"] == "model/gltf-binary"
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"


def test_the_working_tree_is_not_the_source(kept, review_rig):
    (kept["root"] / "models" / "new.glb").write_bytes(b"in the project checkout only")
    r = kept["client"].get(f"{kept['base']}/models/new.glb")
    assert r.status_code == 200 and r.content == tiny_glb(b"abcd")


def test_invalid_header_is_listed_but_refused_for_preview(kept):
    assert kept["client"].get(f"{kept['base']}/models/bad.glb").status_code == 409


@pytest.mark.parametrize("path", ["models/same.glb", "notes.txt", "models/missing.glb", "../models/new.glb",
                                  "models/%2e%2e/models/new.glb", "%2e%2e/models/new.glb", "/models/new.glb",
                                  "models%5Cnew.glb", "C:/x.glb", "models//new.glb"])
def test_traversal_and_paths_outside_the_diff_are_404(kept, path):
    assert kept["client"].get(f"{kept['base']}/{path}").status_code == 404


def test_oversize_is_listed_as_too_large_and_refused_with_413(kept, monkeypatch):
    monkeypatch.setattr(assets, "MAX_ASSET_BYTES", len(tiny_glb(b"abcd")) - 1)
    item = by_path(kept["client"].get(kept["base"]).json())["models/new.glb"]
    assert item["too_large"] is True and item["valid"] is False and item["sha256"] is None
    assert kept["client"].get(f"{kept['base']}/models/new.glb").status_code == 413


def test_guard_and_unknown_ids(kept):
    from fastapi.testclient import TestClient
    bare = TestClient(kept["client"].app, base_url="http://localhost")
    assert bare.get(kept["base"]).status_code == 403
    assert bare.get(f"{kept['base']}/models/new.glb").status_code == 403
    pid = kept["pid"]
    assert kept["client"].get(f"/api/projects/{pid}/changes/nope/assets").status_code == 404
    assert kept["client"].get(f"/api/projects/nope/changes/{kept['patch_id']}/assets").status_code == 404


def test_nothing_is_written_to_the_project(kept):
    before = (git(["status", "--porcelain"], cwd=kept["root"]), git(["for-each-ref"], cwd=kept["root"]))
    kept["client"].get(kept["base"])
    kept["client"].get(f"{kept['base']}/models/new.glb")
    assert (git(["status", "--porcelain"], cwd=kept["root"]), git(["for-each-ref"], cwd=kept["root"])) == before


def test_a_discarded_branch_lists_nothing(kept):
    client, pid, sid = kept["client"], kept["pid"], kept["out"]["session_id"]
    assert client.post(f"/api/projects/{pid}/sessions/{sid}/discard").status_code == 200
    body = client.get(kept["base"]).json()
    assert body["branch_available"] is False and body["assets"] == []
