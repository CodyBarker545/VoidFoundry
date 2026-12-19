"""Milestone D human change approval bound to the branch patch (sessions.py, branches.py).
Projects with a `validation` section merge or integrate only with a current approval; it goes
stale on a new branch commit, a target (base) change, a policy change or a profile change.
Synthetic repository, real Git worktrees, scripted mock agent; no model runs."""
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import local as lm
from backend.app.correction import CorrectionPolicy
from backend.app.gitsafe import git
from backend.tests.test_execution import commit
from backend.tests.test_execution_core import rig  # noqa: F401
from backend.tests.test_review import ADDED, review_rig  # noqa: F401
from backend.tests.test_validation_loop import edit

ZERO = "0" * 64


@pytest.fixture
def kept(review_rig):
    """A validated task branch waiting for review in a project with a validation section."""
    def make(**options):
        r = review_rig.run([[edit("src/calc.py", ADDED)]], **dict(dict(review=None), **options))
        assert r["out"]["status"] == "proposed", r["out"]
        sid, pid, client = r["out"]["session_id"], r["pid"], r["client"]
        base = f"/api/projects/{pid}/sessions/{sid}"
        return dict(r, sid=sid, base=base, view=lambda: client.get(f"{base}/review").json())
    return make


def approve(r, patch=None, **extra):
    patch = patch or r["view"]()["approval"]["patch_sha256"]
    return r["client"].post(f"{r['base']}/approval", json=dict(patch_sha256=patch, **extra))


def merge(r):
    return r["client"].post(f"{r['base']}/merge", json={})


def branch_commit(review_rig, r, name, text):
    with Session(review_rig.engine) as s:
        path = s.get(db.AgentSession, r["sid"]).workspace["path"]
    (Path(path) / name).write_text(text)
    git(["add", "-A"], cwd=path)
    lm.lgit(["commit", "-q", "--no-verify", "-m", "later"], cwd=path)


def test_the_approval_lifecycle_and_its_guards(kept, review_rig):
    """One kept flow: guarded routes (before any approval exists), missing, bad payloads, approve,
    revoke, approve again, merge."""
    r = kept()
    view = r["view"]()
    # Existing review fields keep their shapes; approval and reviews are additive.
    assert {"session_id", "outcome", "state", "branch", "base_revision", "files", "findings", "provider",
            "telemetry"} <= set(view)
    approval = view["approval"]
    assert approval["required"] is True and approval["state"] == "missing" and len(approval["patch_sha256"]) == 64
    assert view["reviews"] is None  # review is not configured for this project
    patch = approval["patch_sha256"]
    # Guarded routes: refused, and no ChangeApproval row is written (checked before any approval).
    from fastapi.testclient import TestClient
    bare = TestClient(r["client"].app, base_url="http://localhost")
    assert bare.post(f"{r['base']}/approval", json=dict(patch_sha256=patch)).status_code == 403
    assert bare.post(f"{r['base']}/approval", json=dict(patch_sha256=patch),
                     headers={"x-void-foundry": "local", "origin": "http://evil.example"}).status_code == 403
    assert bare.post(f"{r['base']}/approval/revoke", headers={"x-void-foundry": "local"}).status_code == 403
    with Session(review_rig.engine) as s:
        assert not s.scalars(select(db.ChangeApproval)).all()
    # Missing approval: merge refused; approval needs the shown patch; bad payloads are 422.
    assert merge(r).json()["detail"]["code"] == "approval_missing"
    assert approve(r, patch=ZERO).json()["detail"]["code"] == "changed"
    for bad in (dict(patch_sha256="xyz"), dict(patch_sha256=ZERO, approved=True), dict(patch_sha256=ZERO, findings=[])):
        assert r["client"].post(f"{r['base']}/approval", json=bad).status_code == 422
    # Approve, revoke: merge refused as revoked, target untouched.
    r_ = approve(r)
    assert r_.status_code == 200 and r_.json()["state"] == "approved"
    assert r["view"]()["approval"]["state"] == "approved"
    assert r["client"].post(f"{r['base']}/approval/revoke").json()["revoked"] == 1
    assert merge(r).json()["detail"]["code"] == "approval_revoked"
    assert (review_rig.root / "src" / "calc.py").read_text() != ADDED
    # Approve again: merge succeeds.
    assert approve(r).json()["state"] == "approved"
    result = merge(r)
    assert result.status_code == 200 and result.json()["merged"] is True
    assert (review_rig.root / "src" / "calc.py").read_text() == ADDED
    with Session(review_rig.engine) as s:
        rows = s.scalars(select(db.ChangeApproval)).all()
        assert len(rows) == 2 and sum(row.revoked_at is not None for row in rows) == 1
        [row] = [row for row in rows if row.revoked_at is None]
        assert row.decided_by == "local-operator" and row.patch_sha256 == patch


def test_the_approval_goes_stale_per_bound_field(kept, review_rig):
    """One kept flow walks the bound fields. Policy and profile changes are in-memory and restored,
    which returns the approval to approved; then a branch commit, then a target move (irreversible)."""
    r = kept()
    approve(r)
    app = r["client"].app
    assert r["view"]()["approval"]["state"] == "approved"
    # policy_hash
    active = app.state.active
    spec = active[r["pid"]]
    active[r["pid"]] = spec.model_copy(update=dict(validation=spec.validation.model_copy(
        update=dict(correction=CorrectionPolicy(max_rounds=1)))))
    assert merge(r).json()["detail"] == dict(code="approval_stale", detail="policy_hash")
    active[r["pid"]] = spec
    assert r["view"]()["approval"]["state"] == "approved"
    # profile_version
    profiles = app.state.profiles
    original = profiles["gameplay_engineer"]
    profiles["gameplay_engineer"] = original.model_copy(update=dict(version="f" * 64))
    assert merge(r).json()["detail"] == dict(code="approval_stale", detail="profile_version")
    profiles["gameplay_engineer"] = original
    assert r["view"]()["approval"]["state"] == "approved"
    # revision and patch_sha256: a new branch commit
    branch_commit(review_rig, r, "src/extra.py", "X = 1\n")
    detail = merge(r).json()["detail"]
    assert detail["code"] == "approval_stale" and {"revision", "patch_sha256"} <= set(detail["detail"].split(","))
    assert r["view"]()["approval"]["state"] == "stale"
    approve(r)  # the operator looks again and approves the new patch
    assert r["view"]()["approval"]["state"] == "approved"
    # target_revision: the target moves
    (review_rig.root / "README.md").write_text("# Synthetic, moved on\n")
    commit(review_rig.root, "target moved")
    assert merge(r).json()["detail"] == dict(code="approval_stale", detail="target_revision")
    moved = r["view"]()["approval"]
    assert moved["state"] == "stale" and "target_revision" in moved["stale"]
    approve(r)
    assert merge(r).json()["merged"] is True


def test_integration_needs_a_current_approval(kept, review_rig):
    """One kept flow: missing, approved then invalidated by a moved target (no run branch), re-approved, integrated."""
    r = kept()
    url = f"/api/projects/{r['pid']}/runs/{r['run_id']}/integrate"
    assert r["client"].post(url, json={}).json()["detail"]["code"] == "approval_missing"
    approve(r)
    (review_rig.root / "README.md").write_text("# Synthetic, moved on\n")
    commit(review_rig.root, "target moved")
    assert r["client"].post(url, json={}).json()["detail"] == dict(code="approval_stale", detail="target_revision")
    assert not git(["branch", "--list", f"vf/run-{r['run_id']}"], cwd=review_rig.root).strip()
    approve(r)
    result = r["client"].post(url, json={}).json()
    assert result["failed"] is None and len(result["merged"]) == 1
    git(["branch", "-D", result["branch"]], cwd=review_rig.root)


def test_projects_without_validation_merge_as_before(kept, review_rig):
    r = kept(validation=False)
    view = r["view"]()
    assert view["approval"]["required"] is False and view["approval"]["state"] == "missing"
    assert merge(r).json()["merged"] is True
    assert (review_rig.root / "src" / "calc.py").read_text() == ADDED


def test_a_commit_after_the_approval_check_is_never_merged(kept, review_rig, monkeypatch):
    """The branch advances between the approval check and the merge: the merge is refused."""
    r = kept()
    approve(r)
    manager = r["client"].app.state.sessions
    original = manager._require_approval

    def check_then_advance(*a, **kw):
        pins = original(*a, **kw)
        branch_commit(review_rig, r, "src/sneaky.py", "SNEAKY = True\n")
        return pins

    monkeypatch.setattr(manager, "_require_approval", check_then_advance)
    detail = merge(r).json()["detail"]
    assert detail == dict(code="approval_stale", detail="revision")
    assert not (review_rig.root / "src" / "sneaky.py").exists()
    assert (review_rig.root / "src" / "calc.py").read_text() != ADDED


def test_the_approved_commit_is_merged_by_sha(kept, review_rig, monkeypatch):
    """Even if the branch moves after the tip check, only the approved commit is merged, and the
    branch with its unreviewed commit is kept."""
    r = kept()
    approve(r)
    approved = r["view"]()["approval"]["revision"]
    original = lm._merge_in

    def advance_then_merge(cwd, branch, message, rev=None):
        branch_commit(review_rig, r, "src/sneaky.py", "SNEAKY = True\n")
        return original(cwd, branch, message, rev)

    monkeypatch.setattr(lm, "_merge_in", advance_then_merge)
    result = merge(r).json()
    assert result["merged"] is True
    assert (review_rig.root / "src" / "calc.py").read_text() == ADDED
    assert not (review_rig.root / "src" / "sneaky.py").exists()
    git(["merge-base", "--is-ancestor", approved, "HEAD"], cwd=review_rig.root)  # raises unless merged
    tip = lm.branch_tip(review_rig.root, r["out"]["branch"])
    assert tip is not None and tip != approved  # kept, not deleted with the unreviewed commit
    assert r["view"]()["approval"]["state"] == "stale"


def test_a_target_move_after_the_check_is_refused(kept, review_rig, monkeypatch):
    r = kept()
    approve(r)
    manager = r["client"].app.state.sessions
    original = manager._require_approval

    def check_then_move_target(*a, **kw):
        pins = original(*a, **kw)
        (review_rig.root / "README.md").write_text("# moved after the check\n")
        commit(review_rig.root, "moved after the check")
        return pins

    monkeypatch.setattr(manager, "_require_approval", check_then_move_target)
    assert merge(r).json()["detail"] == dict(code="approval_stale", detail="target_revision")
    assert (review_rig.root / "src" / "calc.py").read_text() != ADDED


def external_commit(root, name, text):
    """A separate Git process (not Void Foundry's gitsafe) advances the checked-out target."""
    import subprocess
    (root / name).write_text(text)
    ident = ["-c", "user.name=Someone", "-c", "user.email=someone@localhost", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *ident, "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", *ident, "commit", "-q", "--no-verify", "-m", "external"], cwd=root, check=True,
                   capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True,
                          text=True).stdout.strip()


def no_merge_worktrees(root):
    # This repository's worktrees only: other tests may hold their own temporary merges.
    return "_merge" not in git(["worktree", "list", "--porcelain"], cwd=root)


def test_an_external_target_commit_at_the_ref_update_is_refused(kept, review_rig, monkeypatch):
    """The target moves from another Git process at the last moment, after the merge commit is
    built and just before the ref update: the compare-and-swap refuses and nothing changes."""
    r = kept()
    approve(r)
    original, seen = lm._update_refs, {}

    def race(root, commands):
        seen["external"] = external_commit(review_rig.root, "README.md", "# external at the last moment\n")
        return original(root, commands)

    monkeypatch.setattr(lm, "_update_refs", race)
    assert merge(r).json()["detail"] == dict(code="approval_stale", detail="target_revision")
    target = git(["symbolic-ref", "--short", "HEAD"], cwd=review_rig.root).strip()
    assert lm.branch_tip(review_rig.root, target) == seen["external"]  # the external commit, not ours
    assert (review_rig.root / "src" / "calc.py").read_text() != ADDED
    assert not git(["status", "--porcelain"], cwd=review_rig.root).strip()
    assert no_merge_worktrees(review_rig.root)
    assert lm.branch_tip(review_rig.root, r["out"]["branch"]) == r["view"]()["approval"]["revision"]  # kept


def test_integration_refused_when_the_target_moves_after_the_check(kept, review_rig, monkeypatch):
    r = kept()
    approve(r)
    manager = r["client"].app.state.sessions
    original = manager._require_approval

    def check_then_move(*a, **kw):
        pins = original(*a, **kw)
        external_commit(review_rig.root, "README.md", "# moved after the check\n")
        return pins

    monkeypatch.setattr(manager, "_require_approval", check_then_move)
    url = f"/api/projects/{r['pid']}/runs/{r['run_id']}/integrate"
    assert r["client"].post(url, json={}).json()["detail"] == dict(code="approval_stale", detail="target_revision")
    assert not git(["branch", "--list", f"vf/run-{r['run_id']}"], cwd=review_rig.root).strip()


def test_integration_refused_when_the_target_moves_at_the_ref_write(kept, review_rig, monkeypatch):
    r = kept()
    approve(r)
    original = lm._update_refs

    def race(root, commands):
        assert any(c.startswith("verify refs/heads/") for c in commands)
        external_commit(review_rig.root, "README.md", "# moved at the ref write\n")
        return original(root, commands)

    monkeypatch.setattr(lm, "_update_refs", race)
    url = f"/api/projects/{r['pid']}/runs/{r['run_id']}/integrate"
    assert r["client"].post(url, json={}).json()["detail"] == dict(code="approval_stale", detail="target_revision")
    assert not git(["branch", "--list", f"vf/run-{r['run_id']}"], cwd=review_rig.root).strip()
    assert no_merge_worktrees(review_rig.root)
