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


def test_listing_serving_and_read_only_guarantee(kept):
    """One kept change, read many ways: the list, a served file, and that none of it writes to the project."""
    client, base, root = kept["client"], kept["base"], kept["root"]
    state = lambda: (git(["status", "--porcelain"], cwd=root), git(["for-each-ref"], cwd=root))
    before = state()

    r = client.get(base)
    assert r.status_code == 200, "list"
    body = r.json()
    assert body["read_only"] is True and body["branch_available"] is True, "list flags"
    found = by_path(body)
    assert sorted(found) == ["models/bad.glb", "models/mod.glb", "models/new.glb"], "same.glb is unchanged"
    new = tiny_glb(b"abcd")
    assert found["models/new.glb"] == dict(path="models/new.glb", size=len(new), sha256=hashlib.sha256(new).hexdigest(),
                                           valid=True, too_large=False, reason=None), "new.glb entry"
    assert found["models/mod.glb"]["valid"] is True, "mod.glb valid"
    assert found["models/mod.glb"]["sha256"] == hashlib.sha256(tiny_glb(b"changed!")).hexdigest(), "mod.glb hash"
    assert found["models/bad.glb"]["valid"] is False and found["models/bad.glb"]["reason"], "bad.glb entry"

    r = client.get(f"{base}/models/new.glb")
    assert r.status_code == 200 and r.content == tiny_glb(b"abcd"), "serve new.glb"
    assert r.headers["content-type"] == "model/gltf-binary", "content-type"
    assert r.headers["x-content-type-options"] == "nosniff", "nosniff"
    assert r.headers["cache-control"] == "no-store", "cache-control"
    assert client.get(f"{base}/models/bad.glb").status_code == 409, "invalid header refused for preview"

    assert state() == before, "listing and serving wrote to the project checkout or refs"


def test_the_working_tree_is_not_the_source(kept):
    (kept["root"] / "models" / "new.glb").write_bytes(b"in the project checkout only")
    r = kept["client"].get(f"{kept['base']}/models/new.glb")
    assert r.status_code == 200 and r.content == tiny_glb(b"abcd")


def test_refusals_share_one_kept_change(kept):
    """Every refusal reads the same kept change: bad paths, 409, 413, 403, unknown ids and a git timeout."""
    from fastapi.testclient import TestClient
    client, base, pid = kept["client"], kept["base"], kept["pid"]

    for path in ["models/same.glb", "notes.txt", "models/missing.glb", "../models/new.glb",
                 "models/%2e%2e/models/new.glb", "%2e%2e/models/new.glb", "/models/new.glb",
                 "models%5Cnew.glb", "C:/x.glb", "models//new.glb"]:
        assert client.get(f"{base}/{path}").status_code == 404, f"404 expected for path {path!r}"

    # The server decodes %2f to "/" before routing, so it names the same listed path, nothing else.
    assert client.get(f"{base}/models%2fnew.glb").content == tiny_glb(b"abcd"), "encoded slash names the listed path"
    assert client.get(f"{base}/models%2fsame.glb").status_code == 404, "encoded slash, unchanged file"
    assert client.get(f"{base}/models%2F..%2Fmodels%2Fnew.glb").status_code == 404, "encoded traversal"

    bare = TestClient(client.app, base_url="http://localhost")
    assert bare.get(base).status_code == 403, "list without the guard header"
    assert bare.get(f"{base}/models/new.glb").status_code == 403, "serve without the guard header"
    assert client.get(f"/api/projects/{pid}/changes/nope/assets").status_code == 404, "unknown change id"
    assert client.get(f"/api/projects/nope/changes/{kept['patch_id']}/assets").status_code == 404, "unknown project id"

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(assets, "MAX_ASSET_BYTES", len(tiny_glb(b"abcd")) - 1)
        item = by_path(client.get(base).json())["models/new.glb"]
        assert item["too_large"] is True and item["valid"] is False and item["sha256"] is None, "oversize listing"
        assert client.get(f"{base}/models/new.glb").status_code == 413, "oversize refused with 413"

    import subprocess

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 30)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(assets, "git_bytes", slow)
        assert client.get(base).status_code == 409, "git timeout on list is 409"
        assert client.get(f"{base}/models/new.glb").status_code == 409, "git timeout on serve is 409"


def test_a_discarded_branch_lists_nothing(kept):
    client, pid, sid = kept["client"], kept["pid"], kept["out"]["session_id"]
    assert client.post(f"/api/projects/{pid}/sessions/{sid}/discard").status_code == 200
    body = client.get(kept["base"]).json()
    assert body["branch_available"] is False and body["assets"] == []


def test_glb_length_and_json_chunk_must_be_four_byte_aligned():
    good = tiny_glb()
    odd = good + b"\x00"  # declared length matches the file, but is not a multiple of four
    odd = odd[:8] + struct.pack("<I", len(odd)) + odd[12:]
    assert assets.glb_problem(odd) == "GLB length is not 4-byte aligned"
    json_length = struct.unpack_from("<I", good, 12)[0]
    misaligned = good[:12] + struct.pack("<I", json_length - 1) + good[16:]
    assert assets.glb_problem(misaligned) == "JSON chunk length is not 4-byte aligned"


@pytest.mark.parametrize("path,ok", [("models/a.glb", True), ("a.glb", True), ("", False), ("../a.glb", False),
                                     ("models/../a.glb", False), ("models\\a.glb", False), ("C:/a.glb", False),
                                     ("models/a\x00.glb", False), ("models//a.glb", False), ("/a.glb", False),
                                     ("models/./a.glb", False), ("models/", False), ("a/" + "b" * 400 + ".glb", False)])
def test_valid_path_rules(path, ok):
    assert assets.valid_path(path) is ok


def test_a_symlink_glb_on_the_branch_is_neither_listed_nor_served(kept, review_rig):
    with Session(review_rig.engine) as s:
        worktree = Path(s.get(db.AgentSession, kept["out"]["session_id"]).workspace["path"])
    blob = git(["hash-object", "-w", "--stdin"], cwd=worktree, input=b"models/new.glb").strip()
    git(["update-index", "--add", "--cacheinfo", f"120000,{blob},models/link.glb"], cwd=worktree)
    lm.lgit(["commit", "-q", "--no-verify", "-m", "symlink"], cwd=worktree)
    assert "models/link.glb" not in by_path(kept["client"].get(kept["base"]).json())
    assert kept["client"].get(f"{kept['base']}/models/link.glb").status_code == 404


def test_a_tag_with_the_branch_name_does_not_shadow_the_branch(kept):
    branch = git(["for-each-ref", "--format=%(refname:short)", "refs/heads/vf/"], cwd=kept["root"]).split()[0]
    git(["tag", branch, "HEAD"], cwd=kept["root"])  # a tag named like the branch, at the base commit
    assert "models/new.glb" in by_path(kept["client"].get(kept["base"]).json())
    assert kept["client"].get(f"{kept['base']}/models/new.glb").content == tiny_glb(b"abcd")
