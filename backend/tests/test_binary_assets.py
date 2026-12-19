"""T-BE-36: a valid .glb on a local branch is allowed but flagged (GP-ASSET-1) so the branch is
"blocked" until the operator confirms; every other binary stays refused (GP-FS-6). The gate diff no
longer embeds binary content (a 5.5 MiB .glb must not hit the 4 MiB Git output limit) and the
approval still binds the exact bytes through the blob ids. Disposable repositories, scripted mock
adapters, a fake check runner; no model runs (VF_MODEL_CALL_BUDGET=0).

The mock adapter writes text only, so binary content is written straight into the session worktree
(workbench tests) or through a patched `LocalWorker.agent_write` (task tests), as an agent's own
tool would."""
import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app import assets, database as db, exitgate, gitsafe, main, projects, review as rv, validation as v
from backend.app import local as lm
from backend.app.adapters.mock import MockAdapter
from backend.app.gitsafe import git
from backend.app.worker import WorkspaceRef
from backend.tests.test_assets import tiny_glb
from backend.tests.test_execution_core import rig  # noqa: F401
from backend.tests.test_local import lo  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_runtime import events_of
from backend.tests.test_review import ADDED, passing_checks, review_rig, reply  # noqa: F401
from backend.tests.test_validation_loop import edit

MIB = 1024 * 1024
BIG = tiny_glb(bytes(range(256)) * (int(5.5 * MIB) // 256))  # a valid GLB of about 5.5 MiB
FINDING = "GP-ASSET-1 binary 3D asset: review required"
CHECK = v.Check(name="tests", kind="test", program=str(Path(sys.executable).resolve()), parser="exit_code",
                timeout=30, args=("-c", "pass"))
GLB = "src/models/hero.glb"


def code(response, status=409):
    assert response.status_code == status, response.text
    return response.json()["detail"]


@pytest.fixture
def wb(lo, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(v, "VALIDATIONS", tmp_path / "validation")
    monkeypatch.setattr(v, "BASE_CACHE", tmp_path / "validation-cache")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("VF_SCHEDULER", "0")
    real = v.validate
    runner = lambda check, cwd, roots: v.CheckRun(name=check.name, kind=check.kind, exit_code=0, seconds=0.1)  # noqa: E731
    monkeypatch.setattr(v, "validate", lambda root, rev, profile, **kw: real(root, rev, profile, runner=runner, **kw))
    clients = []

    class Scripted(MockAdapter):
        script = ()

        def __init__(self):
            super().__init__(self.script)

    class Reviewer(MockAdapter):
        script = ()

        def __init__(self):
            super().__init__([list(self.script)])

    def start(files, *, spec_policy=None, review=None):
        """A workbench session that writes `files` ({path: bytes}) into its worktree, then Keep."""
        spec = lo.make(mode_ceiling="auto", **(spec_policy or {}))
        spec = spec.model_copy(update=dict(
            permissions=spec.permissions.model_copy(update=dict(providers=("mock", "codex"))),
            validation=projects.ValidationSetup(profile=v.ValidationProfile(checks=(CHECK,)), review=review or projects.ReviewPolicy(
                mode="off", opt_out_reason="the cross-provider rule is tested separately"))))
        monkeypatch.setattr(main, "catalog", lambda: [spec])
        app = main.create(lo.engine, {}, adapters={"mock": Scripted, "codex": Reviewer}, local_worker=lo.local)
        client = TestClient(app, base_url="http://localhost", headers=HEADERS)
        client.__enter__()
        clients.append(client)
        Scripted.script = [[edit("src/feature.py", "value = 1\n")]]
        base = f"/api/projects/{lo.pid}/sessions"
        row = client.post(base, json={"provider": "mock", "mode": "auto"}).json()
        sid, url = row["id"], f"{base}/{row['id']}"
        assert client.post(url + "/messages", json={"text": "go"}).json()["outcome"] == "completed"
        worktree = lo.worktrees / lo.pid / sid
        for path, data in files.items():
            (worktree / path).parent.mkdir(parents=True, exist_ok=True)
            (worktree / path).write_bytes(data)  # the agent's own tool would write the bytes like this
        kept = client.post(url + "/end", json={"outcome": "keep"})
        w = SimpleNamespace(engine=lo.engine, client=client, url=url, sid=sid, branch=row["branch"], worktree=worktree, kept=kept,
                            app=app, assets=f"/api/projects/{lo.pid}/changes/{sid}/assets")
        w.tip = lambda: git(["rev-parse", row["branch"]], cwd=lo.repo).strip()
        w.view = lambda: client.get(url + "/review").json()
        w.override = lambda: client.post(url + "/validation-override", json=dict(revision=w.tip(), reason="hand tested"))
        w.approve = lambda: client.post(url + "/approval", json=dict(patch_sha256=w.view()["approval"]["patch_sha256"]))
        w.merge = lambda confirm=False: client.post(url + "/merge", json=dict(confirm=confirm))
        return w

    yield SimpleNamespace(start=start, lo=lo, Reviewer=Reviewer)
    for client in clients:
        client.__exit__(None, None, None)


def findings_of(w):
    return [f["rule"] for f in events_of(w.engine, w.sid, "checkpoint.created")[-1]["violations"]]


# ---------------------------------------------------------------- the main flow
def test_a_big_valid_glb_is_kept_as_one_finding_listed_served_and_merged_only_after_confirmation(wb):
    assert len(BIG) > gitsafe.MAX_OUTPUT
    w = wb.start({GLB: BIG})
    assert w.kept.status_code == 200, w.kept.text  # no keep_failed from the Git output limit
    assert w.client.get(w.url).json()["outcome"] == "blocked" and findings_of(w) == [FINDING]
    assert [f["path"] for f in events_of(w.engine, w.sid, "checkpoint.created")[-1]["violations"]] == [GLB]
    assert w.client.get(w.url).json()["outcome"] == "blocked"

    # The asset listing and the serve route return the exact bytes.
    listed = w.client.get(w.assets).json()["assets"]
    assert [(a["path"], a["size"], a["valid"], a["sha256"]) for a in listed] == [
        (GLB, len(BIG), True, hashlib.sha256(BIG).hexdigest())]
    served = w.client.get(f"{w.assets}/{GLB}")
    assert served.status_code == 200 and served.headers["content-type"] == "model/gltf-binary"
    assert served.content == BIG

    # Approval and merge need the operator: the finding must be confirmed, and the approval exists.
    assert w.override().status_code == 201
    assert w.approve().status_code == 200
    assert code(w.merge())["code"] == "findings"
    merged = w.merge(confirm=True)
    assert merged.status_code == 200 and merged.json()["merged"] is True, merged.text
    blob = gitsafe.git_bytes(["cat-file", "blob", f"main:{GLB}"], cwd=wb.lo.repo, limit=8 * MIB)
    assert blob == BIG

    # Post-merge validation ran against the merge commit, and the revert works.
    iid = merged.json()["integration_id"]
    for thread in list(w.app.state.integrations.threads):
        thread.join(60)
    url = f"/api/projects/{wb.lo.pid}/integrations/{iid}"
    state = w.client.get(url).json()
    assert state["state"] == "validated" and state["can_revert"] is True
    reverted = w.client.post(url + "/revert")
    assert reverted.status_code == 200 and reverted.json()["reverted"] is True
    assert git(["ls-tree", "-r", "--name-only", "main"], cwd=wb.lo.repo).count("hero.glb") == 0


def test_the_approval_binds_the_exact_bytes_one_changed_byte_makes_it_stale(wb):
    w = wb.start({GLB: BIG})
    assert w.override().status_code == 201
    first = w.view()["approval"]["patch_sha256"]
    assert w.approve().status_code == 200
    assert w.view()["approval"]["approved"] and not w.view()["approval"]["stale"]
    # One byte of the .glb changes (still a valid GLB): same path, same size, other blob.
    changed = bytearray(BIG)
    changed[-1] ^= 0x01
    (w.worktree / GLB).write_bytes(bytes(changed))
    git(["add", "-A"], cwd=w.worktree)
    lm.lgit(["commit", "-q", "--no-verify", "-m", "one byte"], cwd=w.worktree)
    second = w.view()["approval"]["patch_sha256"]
    assert second != first
    assert w.view()["approval"]["stale"]
    refused = w.merge(confirm=True)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "validation_stale"
    assert code(w.approve())["code"] == "validation_stale"
    # And at the hash level: the same path with different bytes is a different patch.
    base = w.view()["approval"]["revision"]
    assert lm.revision_patch(wb.lo.repo, git(["merge-base", "main", w.branch], cwd=wb.lo.repo).strip(), base) == second


def test_the_gate_diff_carries_blob_ids_not_binary_content(wb):
    w = wb.start({GLB: BIG})
    ref = WorkspaceRef(project_id=wb.lo.pid, session_id=w.sid, user="local", path=str(w.worktree),
                       base_revision="0" * 40, branch=w.branch)
    start_tree = git(["rev-parse", "main^{tree}"], cwd=wb.lo.repo).strip()
    raw, numstat, diff = lm.LocalWorker(roots={wb.lo.pid: wb.lo.repo}).changes(ref, start_tree)
    assert len(diff.encode()) < 64 * 1024 and "Binary files" in diff
    blob = git(["rev-parse", f"{w.branch}:{GLB}"], cwd=wb.lo.repo).strip()
    assert f"..{blob}" in diff


# ---------------------------------------------------------------- refusals stay refusals
def test_other_binaries_are_still_refused_as_binary_content(wb):
    w = wb.start({"src/models/pic.png": b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8})
    assert w.kept.status_code == 200 and w.client.get(w.url).json()["outcome"] == "blocked"
    assert findings_of(w) == ["GP-FS-6 binary content"]


def test_a_renamed_binary_is_not_a_glb(wb):
    w = wb.start({"src/models/hero.glb.png": BIG})
    assert findings_of(w) == ["GP-FS-6 binary content"]


@pytest.mark.parametrize("name,data,reason", [
    ("bad magic", b"nope" + BIG[4:], "missing glTF magic"),
    ("wrong length", BIG + b"\x00\x00\x00\x00", "declared length does not match"),
    ("not glb at all", b"\x00\x01\x02 just bytes" * 8, "shorter than a GLB header|missing glTF magic|declared length"),
])
def test_an_invalid_glb_is_refused_with_the_reason(wb, name, data, reason):
    import re
    w = wb.start({GLB: data})
    rules = findings_of(w)
    assert len(rules) == 1 and rules[0].startswith("GP-FS-6 invalid 3D asset: ") and FINDING not in rules
    assert re.search(reason, rules[0])


def test_a_glb_over_the_asset_limit_is_refused_with_the_reason(wb, monkeypatch):
    monkeypatch.setattr(assets, "MAX_ASSET_BYTES", len(BIG) - 1)
    w = wb.start({GLB: BIG})
    assert findings_of(w) == ["GP-FS-6 invalid 3D asset: larger than the 50 MiB asset limit"]


def test_the_text_size_limit_does_not_apply_to_an_accepted_glb_but_still_does_to_text(wb):
    w = wb.start({GLB: BIG, "src/big.py": ("x = 1\n" * 4000).encode()}, spec_policy=dict(max_file_bytes=1024))
    assert findings_of(w) == ["GP-FS-6 file size limit", FINDING] or sorted(findings_of(w)) == sorted(
        [FINDING, "GP-FS-6 file size limit"])


def test_a_glb_outside_the_writable_path_classes_is_refused_as_before(wb):
    w = wb.start({"art/hero.glb": BIG})
    rules = findings_of(w)
    assert FINDING in rules and any(r != FINDING and not r.startswith("GP-ASSET") for r in rules)
    assert w.client.get(w.url).json()["outcome"] == "blocked"


def test_file_count_and_executable_mode_still_apply_to_a_glb(wb):
    w = wb.start({f"src/m{i}.glb": tiny_glb(bytes([i]) * 8) for i in range(3)}, spec_policy=dict(max_files=2))
    assert "GP-FS-6 file count limit" in findings_of(w)


# ---------------------------------------------------------------- gate unit level
def gate_inputs(path, status="A", mode="100644", after="a" * 40, numstat="-\t-\t"):
    raw = f":000000 {mode} {'0' * 40} {after} {status}\0{path}\0"
    return raw, numstat + path + "\0", f"diff --git a/{path} b/{path}\nBinary files /dev/null and b/{path} differ\n"


GATE = dict(allow=("src/**",), task=("src/**",), deny=(), max_files=5, max_file_bytes=100, base_revision="b" * 40,
            start_tree="c" * 40)


def test_the_gate_only_accepts_a_glb_when_the_caller_supplies_a_checker():
    raw, numstat, diff = gate_inputs("src/a.glb")
    refused = exitgate.review(raw, numstat, diff, **GATE)
    assert [v["rule"] for v in refused["violations"]] == ["GP-FS-6 binary content"]  # platform mode is unchanged
    flagged = exitgate.review(raw, numstat, diff, glb_check=lambda oid: (10, None), **GATE)
    assert [v["rule"] for v in flagged["violations"]] == [FINDING]
    assert flagged["manifest"]["files"][0]["blob_after"] == "a" * 40
    upper = gate_inputs("src/A.GLB")
    assert [v["rule"] for v in exitgate.review(*upper, glb_check=lambda oid: (10, None), **GATE)["violations"]] == [FINDING]


def test_the_gate_never_flags_a_symlink_or_executable_glb_as_just_an_asset():
    raw, numstat, diff = gate_inputs("src/a.glb", mode="100755")
    rules = [v["rule"] for v in exitgate.review(raw, numstat, diff, glb_check=lambda oid: (10, None), **GATE)["violations"]]
    assert "GP-FS-7 executable or special mode" in rules and FINDING in rules


def test_a_checker_that_fails_to_read_the_blob_refuses_the_file():
    raw, numstat, diff = gate_inputs("src/a.glb")

    def broken(oid):
        raise OSError("gone")

    rules = [v["rule"] for v in exitgate.review(raw, numstat, diff, glb_check=broken, **GATE)["violations"]]
    assert rules == ["GP-FS-6 invalid 3D asset: the file could not be read"]


# ---------------------------------------------------------------- a protected path still needs a cross-provider review
def test_a_glb_in_a_protected_path_still_needs_the_cross_provider_review_even_after_confirm(wb):
    w = wb.start({GLB: BIG}, review=projects.ReviewPolicy(require_cross_provider=("src/**",)))
    assert findings_of(w) == [FINDING]
    assert w.override().status_code == 201
    assert code(w.approve())["code"] == "cross_provider_review_required"
    assert code(w.merge(confirm=True))["code"] in ("cross_provider_review_required", "approval_missing")
    wb.Reviewer.script = [reply()]
    started = w.client.post(w.url + "/review", json=dict(revision=w.tip()))
    assert started.status_code == 202, started.text
    worker = w.app.state.sessions.manual_workers.get(started.json()["review_id"])
    if worker is not None:
        worker.join(60)
    assert w.client.get(f"{w.url}/reviews/{started.json()['review_id']}").json()["state"] == "passed"
    assert w.approve().status_code == 200
    assert code(w.merge())["code"] == "findings"  # the passing review does not replace the operator's confirm
    assert w.merge(confirm=True).json()["merged"] is True

# ---------------------------------------------------------------- reviewer prompt
@pytest.mark.slow
def test_the_reviewer_prompt_has_path_size_and_blob_id_but_not_the_bytes(lo):  # noqa: F811
    base = git(["rev-parse", "HEAD"], cwd=lo.repo).strip()
    git(["checkout", "-q", "-b", "side"], cwd=lo.repo)
    (lo.repo / "src" / "models").mkdir()
    (lo.repo / "src" / "models" / "hero.glb").write_bytes(BIG)
    (lo.repo / "src" / "note.py").write_text("X = 1\n")
    git(["add", "-A"], cwd=lo.repo)
    lm.lgit(["commit", "-q", "--no-verify", "-m", "glb"], cwd=lo.repo)
    tip = git(["rev-parse", "HEAD"], cwd=lo.repo).strip()
    blob = git(["rev-parse", f"{tip}:src/models/hero.glb"], cwd=lo.repo).strip()
    diff, files, lines = rv.branch_diff(lo.repo, base, tip)
    assert sorted(files) == ["src/models/hero.glb", "src/note.py"] and lines == 1
    assert f"binary file \"src/models/hero.glb\": {len(BIG)} bytes, blob {blob} (content not shown)" in diff
    assert len(diff) < 4096 and "X = 1" in diff
    contract = SimpleNamespace(model_dump=lambda mode="json": {k: "" for k in rv.CONTRACT_FIELDS})
    text = rv.prompt(contract, diff, {"VF-X": "rule"})
    assert blob in text and "glTF" not in text and len(text) < 8192
    git(["checkout", "-q", "main"], cwd=lo.repo)


# ---------------------------------------------------------------- a task (planned) session
def test_a_task_session_branch_with_a_glb_gets_the_same_finding_and_is_listed_and_served(review_rig, rig, monkeypatch):  # noqa: F811
    original = lm.LocalWorker.agent_write

    def writes_binary(self, ref, rel, text):
        if rel == GLB:  # the agent's own tool writing bytes, which the mock's text edit cannot
            target = Path(ref.path) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(BIG)
        else:
            original(self, ref, rel, text)

    monkeypatch.setattr(lm.LocalWorker, "agent_write", writes_binary)
    r = review_rig.run([[edit(GLB, "")]], review=None)
    out = r["out"]
    assert out["status"] == "blocked", out
    assert [f["rule"] for f in out["findings"]] == [FINDING]
    with Session(review_rig.engine) as s:
        [patch] = s.query(db.Patch).filter_by(project_id=r["pid"]).all()
        change = patch.id
    base = f"/api/projects/{r['pid']}/changes/{change}/assets"
    listed = r["client"].get(base).json()["assets"]
    assert [(a["path"], a["valid"], a["size"]) for a in listed] == [(GLB, True, len(BIG))]
    served = r["client"].get(f"{base}/{GLB}")
    assert served.status_code == 200 and served.content == BIG
    assert served.headers["content-type"] == "model/gltf-binary"


def test_a_task_with_validation_and_review_treats_the_asset_finding_as_a_flag_not_a_failure(review_rig, rig, passing_checks, monkeypatch):  # noqa: F811
    original = lm.LocalWorker.agent_write

    def writes_binary(self, ref, rel, text):
        if rel == GLB:
            target = Path(ref.path) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(BIG)
        else:
            original(self, ref, rel, text)

    monkeypatch.setattr(lm.LocalWorker, "agent_write", writes_binary)
    r = review_rig.run([[edit("src/calc.py", ADDED), edit(GLB, "")]], [[reply()]])
    out = r["out"]
    assert out["status"] == "blocked", out
    assert [f["rule"] for f in out["findings"]] == [FINDING]
    assert out["validation"]["status"] == "passed" and out["validation"]["attempts"] == 1, out["validation"]
    assert out["validation"]["review"]["status"] == "passed" and not out["validation"].get("escalation")
    with Session(review_rig.engine) as s:
        [run] = s.query(db.ValidationRun).all()
        assert run.passed is True and not run.gate
        assert s.query(db.ReviewRun).count() == 1 and s.query(db.Escalation).count() == 0
    session_url = f"/api/projects/{r['pid']}/sessions/{out['session_id']}"
    patch = r["client"].get(session_url + "/review").json()["approval"]["patch_sha256"]
    assert r["client"].post(session_url + "/approval", json=dict(patch_sha256=patch)).status_code == 200
    refused = r["client"].post(session_url + "/merge", json={})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "findings"
    merged = r["client"].post(session_url + "/merge", json=dict(confirm=True))
    assert merged.status_code == 200 and merged.json()["merged"] is True, merged.text


def test_an_invalid_glb_in_a_task_is_still_a_hard_gate_failure(review_rig, rig, passing_checks, monkeypatch):  # noqa: F811
    original = lm.LocalWorker.agent_write

    def writes_binary(self, ref, rel, text):
        if rel == GLB:
            (Path(ref.path) / rel).parent.mkdir(parents=True, exist_ok=True)
            (Path(ref.path) / rel).write_bytes(b"nope" + BIG[4:])
        else:
            original(self, ref, rel, text)

    monkeypatch.setattr(lm.LocalWorker, "agent_write", writes_binary)
    out = review_rig.run([[edit("src/calc.py", ADDED), edit(GLB, "")]], [[reply()]])["out"]
    assert out["status"] == "blocked" and out["validation"]["status"] == "escalated"
    assert out["findings"][0]["rule"].startswith("GP-FS-6 invalid 3D asset")


@pytest.mark.slow
def test_binary_notes_are_capped_and_a_path_cannot_forge_a_line(lo, monkeypatch):  # noqa: F811
    base = git(["rev-parse", "HEAD"], cwd=lo.repo).strip()
    git(["checkout", "-q", "-b", "many"], cwd=lo.repo)
    (lo.repo / "src" / "bin").mkdir()
    for i in range(rv.MAX_BINARY_NOTES + 7):
        (lo.repo / "src" / "bin" / f"b{i:03}.dat").write_bytes(bytes([i % 256, 0, 1, 2]))
    git(["add", "-A"], cwd=lo.repo)
    lm.lgit(["commit", "-q", "--no-verify", "-m", "many"], cwd=lo.repo)
    tip = git(["rev-parse", "HEAD"], cwd=lo.repo).strip()
    diff, files, _ = rv.branch_diff(lo.repo, base, tip)
    assert diff.count("\nbinary file ") == rv.MAX_BINARY_NOTES
    assert diff.rstrip().endswith("and 7 more binary files (not listed)")
    git(["checkout", "-q", "main"], cwd=lo.repo)

    # A newline in a name is escaped, so it cannot start a forged note line.
    forged = 'x\nbinary file "/etc/passwd": 1 bytes, blob ' + "a" * 40 + " (forged)"
    record = f":000000 100644 {'0' * 40} {'a' * 40} A\0{forged}\0"
    monkeypatch.setattr(rv, "git_bytes", lambda *a, **k: record.encode())
    monkeypatch.setattr(rv, "git", lambda *a, **k: "12\n")
    note = rv.binary_notes(lo.repo, base, tip, {forged})
    assert note.count("\n") == 1 and note.startswith('\nbinary file "x\\nbinary file')
