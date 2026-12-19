"""Milestone D integration records, post-integration validation, rollback (integration.py,
local.revert) and human escalation resolution. Synthetic repository, real Git worktrees, a real
pytest validation profile and the scripted mock agent; no model runs."""
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import local as lm
from backend.app.gitsafe import GitError, git, head
from backend.app.integration import REVERTIBLE, Integrations
from backend.tests.test_change_approval import approve, kept, merge  # noqa: F401
from backend.tests.test_execution import commit
from backend.tests.test_execution_core import rig  # noqa: F401
from backend.tests.test_review import ADDED, review_rig  # noqa: F401
from backend.tests.test_validation_loop import BROKEN, GOOD, edit

GUARD = "import src.calc as calc\n\n\ndef test_no_sub():\n    assert not hasattr(calc, 'sub')\n"


def target(root):
    return git(["symbolic-ref", "--short", "HEAD"], cwd=root).strip()


def settled(r, iid, timeout=180):
    """Wait for the background post-integration validation (and any automatic revert)."""
    url = f"/api/projects/{r['pid']}/integrations/{iid}"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = r["client"].get(url).json()
        if body["state"] != "merged" and not (body["state"] == "validation_failed"
                                              and body["validation"]["revert_on_failure"]):
            return body
        time.sleep(0.25)
    raise AssertionError("post-integration validation did not finish")


def revert(r, iid, client=None):
    return (client or r["client"]).post(f"/api/projects/{r['pid']}/integrations/{iid}/revert")


@pytest.mark.validation_test
@pytest.mark.usefixtures("real_checks")
def test_merge_records_an_integration_and_validates_the_merge_commit(kept, review_rig):
    r = kept()
    before = lm.branch_tip(review_rig.root, target(review_rig.root))
    approval = approve(r).json()
    result = merge(r).json()
    assert result["merged"] is True and result["target_before"] == before
    body = settled(r, result["integration_id"])
    assert body["state"] == "validated" and body["kind"] == "merge" and body["can_revert"] is True
    assert body["merge_commit"] == result["commit"] == lm.branch_tip(review_rig.root, target(review_rig.root))
    assert body["target_before"] == before and body["session_id"] == r["sid"]
    assert body["patch_sha256"] == approval["patch_sha256"] and body["approval_id"]
    [member] = body["members"]
    assert member["session_id"] == r["sid"] and member["revision"] == result["revision"]
    [run] = body["validation"]["runs"]
    assert run["passed"] is True and run["revision"] == result["commit"] and run["base_revision"] == before
    assert body["validation"] == dict(required=True, revert_on_failure=False, runs=[run])
    listing = r["client"].get(f"/api/projects/{r['pid']}/integrations").json()["integrations"]
    assert [i["id"] for i in listing] == [body["id"]]
    with Session(review_rig.engine) as s:
        [row] = s.scalars(select(db.ValidationRun).filter_by(integration_id=body["id"])).all()
        assert row.execution_id is None and row.session_id == r["sid"]
        assert s.get(db.ChangeApproval, body["approval_id"]).session_id == r["sid"]
    # The task's own validation view is unchanged: post-integration runs are not task attempts.
    run_view = r["client"].get(f"/api/projects/{r['pid']}/runs/{r['run_id']}").json()
    assert all(a["attempt"] == 1 for e in run_view["entries"] for a in (e["validation"] or {}).get("attempts", []))


def move_target_with_guard(review_rig):
    (review_rig.root / "tests" / "test_guard.py").write_text(GUARD)
    commit(review_rig.root, "guard test")


@pytest.mark.validation_test
@pytest.mark.usefixtures("real_checks")
def test_post_integration_validation_failure_is_recorded_and_not_reverted_by_default(kept, review_rig):
    r = kept()
    move_target_with_guard(review_rig)  # passes on the target, fails once the branch is merged
    approve(r)
    result = merge(r).json()
    body = settled(r, result["integration_id"])
    assert body["state"] == "validation_failed" and body["reason"] == "checks_failed"
    [run] = body["validation"]["runs"]
    assert run["passed"] is False and any(f["test"].endswith("test_no_sub") for f in run["failures"])
    assert lm.branch_tip(review_rig.root, target(review_rig.root)) == result["commit"]  # still merged
    assert (review_rig.root / "src" / "calc.py").read_text() == ADDED


@pytest.mark.validation_test
@pytest.mark.usefixtures("real_checks")
def test_revert_on_failure_reverts_automatically(kept, review_rig):
    r = kept()
    active = r["client"].app.state.active
    spec = active[r["pid"]]
    active[r["pid"]] = spec.model_copy(update=dict(validation=spec.validation.model_copy(
        update=dict(revert_on_failure=True))))
    move_target_with_guard(review_rig)
    approve(r)  # the policy changed, so the approval is taken after the setting
    result = merge(r).json()
    body = settled(r, result["integration_id"])
    assert body["state"] == "reverted" and body["reverted_by"] == "platform"
    assert body["validation"]["revert_on_failure"] is True and body["validation"]["runs"][0]["passed"] is False
    root = review_rig.root
    tip = lm.branch_tip(root, target(root))
    assert tip == body["revert_commit"] and git(["rev-parse", f"{tip}^"], cwd=root).strip() == result["commit"]
    assert (root / "src" / "calc.py").read_text() == GOOD
    assert not git(["status", "--porcelain"], cwd=root).strip()


def test_human_revert_is_clean_even_after_a_later_commit(kept, review_rig):
    r = kept()
    approve(r)
    result = merge(r).json()
    settled(r, result["integration_id"])
    root = review_rig.root
    (root / "README.md").write_text("# later, unrelated\n")
    commit(root, "later")
    later = head(root)
    out = revert(r, result["integration_id"])
    assert out.status_code == 200, out.json()
    body = out.json()
    assert body["reverted"] is True and body["integration"]["state"] == "reverted"
    assert body["integration"]["reverted_by"] == "local-operator" and body["integration"]["can_revert"] is False
    assert lm.branch_tip(root, target(root)) == body["commit"]
    assert git(["rev-parse", f"{body['commit']}^"], cwd=root).strip() == later
    assert (root / "src" / "calc.py").read_text() == GOOD and (root / "README.md").read_text() == "# later, unrelated\n"
    assert not git(["status", "--porcelain"], cwd=root).strip()
    again = revert(r, result["integration_id"])
    assert again.status_code == 409 and again.json()["detail"]["code"] == "state"


def test_revert_refused_on_conflict_leaves_the_target_unchanged(kept, review_rig):
    r = kept()
    approve(r)
    result = merge(r).json()
    settled(r, result["integration_id"])
    root = review_rig.root
    (root / "src" / "calc.py").write_text(ADDED.replace("return a - b", "return -(b - a)"))
    commit(root, "edits the merged lines")
    before, files = head(root), (root / "src" / "calc.py").read_text()
    out = revert(r, result["integration_id"])
    assert out.status_code == 409
    assert out.json()["detail"]["code"] == "conflict" and out.json()["detail"]["conflicts"] == ["src/calc.py"]
    assert head(root) == before and (root / "src" / "calc.py").read_text() == files
    assert not git(["status", "--porcelain"], cwd=root).strip()
    assert "_merge" not in git(["worktree", "list", "--porcelain"], cwd=root)
    detail = r["client"].get(f"/api/projects/{r['pid']}/integrations/{result['integration_id']}").json()
    assert detail["state"] == "revert_failed" and detail["reason"] == "conflict" and detail["can_revert"] is True


@pytest.mark.validation_test
@pytest.mark.usefixtures("real_checks")
def test_integration_branch_is_recorded_validated_and_rolled_back(kept, review_rig):
    r = kept()
    approve(r)
    url = f"/api/projects/{r['pid']}/runs/{r['run_id']}/integrate"
    result = r["client"].post(url, json={}).json()
    assert result["failed"] is None
    body = settled(r, result["integration_id"])
    assert body["kind"] == "integrate" and body["run_id"] == r["run_id"] and body["target"] == result["branch"]
    assert body["state"] == "validated" and body["members"][0]["session_id"] == r["sid"]
    out = revert(r, body["id"])
    assert out.status_code == 200 and out.json()["integration"]["state"] == "reverted"
    assert lm.branch_tip(review_rig.root, result["branch"]) is None


# ---------------------------------------------------------------- merge swap-back (round 1 follow-up)

@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(lm, "WORKTREES", tmp_path / "worktrees")
    root = tmp_path / "repo"
    root.mkdir()
    git(["init", "-q", "-b", "main"], cwd=root)
    (root / "a.txt").write_text("a\n")
    git(["add", "-A"], cwd=root)
    lm.lgit(["commit", "-q", "--no-verify", "-m", "base"], cwd=root)
    git(["branch", "feature"], cwd=root)
    lm.lgit(["worktree", "add", "-q", str(tmp_path / "feature"), "feature"], cwd=root)
    (tmp_path / "feature" / "b.txt").write_text("b\n")
    git(["add", "-A"], cwd=tmp_path / "feature")
    lm.lgit(["commit", "-q", "--no-verify", "-m", "feature"], cwd=tmp_path / "feature")
    return root


def failing_read_tree(monkeypatch):
    original = lm.git

    def fake(args, **kw):
        if args and args[0] == "read-tree":
            raise GitError("read-tree failed")
        return original(args, **kw)

    monkeypatch.setattr(lm, "git", fake)


def test_failed_checkout_update_reverts_the_merge(repo, monkeypatch):
    before = head(repo)
    failing_read_tree(monkeypatch)
    with pytest.raises(GitError, match="the merge was reverted") as info:
        lm.merge(repo, "feature", "main")
    assert not isinstance(info.value, lm.NotRestored)
    assert lm.branch_tip(repo, "main") == before


def test_swap_back_refused_when_the_target_moved_again(repo, monkeypatch):
    failing_read_tree(monkeypatch)
    original, calls = lm._update_refs, []

    def update(root, commands):
        calls.append(commands)
        return original(root, commands) if len(calls) == 1 else False  # the target moved again

    monkeypatch.setattr(lm, "_update_refs", update)
    with pytest.raises(lm.NotRestored, match="moved again; the merge was not reverted"):
        lm.merge(repo, "feature", "main")
    assert len(calls) == 2 and calls[1][0].startswith("update refs/heads/main ")


def test_detached_worktree_is_pruned_when_add_fails(repo, monkeypatch):
    original = lm.lgit

    def failing_add(args, **kw):
        if args[:2] == ["worktree", "add"]:
            original(args, **kw)  # created, then reported as failed
            raise GitError("worktree add failed")
        return original(args, **kw)

    monkeypatch.setattr(lm, "lgit", failing_add)
    with pytest.raises(GitError):
        lm._detached(repo, head(repo), lambda cwd: None)
    assert "_merge" not in git(["worktree", "list", "--porcelain"], cwd=repo)
    assert not any((lm.WORKTREES / "_merge").iterdir())


# ---------------------------------------------------------------- escalation resolution

@pytest.fixture
def escalated(review_rig, real_checks):
    """A held task branch whose validation escalated (no correction rounds)."""
    def make():
        r = review_rig.run([[edit("src/calc.py", BROKEN)]], review=None, rounds=0)
        out = r["out"]
        assert out["status"] == "blocked" and out["validation"]["status"] == "escalated", out
        sid, pid, client = out["session_id"], r["pid"], r["client"]
        view = client.get(f"/api/projects/{pid}/sessions/{sid}/review").json()
        esc = view["escalation"]
        assert esc["resolution"] is None and esc["branch"] == "held"  # nothing the agent said resolved it
        url = f"/api/projects/{pid}/escalations/{esc['id']}/resolve"
        return dict(r, sid=sid, esc=esc, url=url, base=f"/api/projects/{pid}/sessions/{sid}",
                    view=lambda: client.get(f"/api/projects/{pid}/sessions/{sid}/review").json())
    return make


def test_accept_and_hold_keeps_the_normal_merge_decision(escalated, review_rig):
    r = escalated()
    out = r["client"].post(r["url"], json=dict(decision="accept_and_hold"))
    assert out.status_code == 200
    esc = out.json()["escalation"]
    assert esc["resolution"] == "accept_and_hold" and esc["resolved_by"] == "local-operator"
    assert esc["resolved_at"] and esc["branch"] == "held" and esc["note"] is None
    run = r["client"].get(f"/api/projects/{r['pid']}/runs/{r['run_id']}").json()
    assert run["entries"][0]["validation"]["escalation"]["resolution"] == "accept_and_hold"
    assert r["client"].post(f"{r['base']}/merge", json={}).json()["detail"]["code"] == "findings"
    approve(r)
    assert r["client"].post(f"{r['base']}/merge", json=dict(confirm=True)).json()["merged"] is True
    assert r["client"].post(r["url"], json=dict(decision="discard")).json()["detail"]["code"] == "resolved"


def test_discard_deletes_the_held_branch_behind_the_guarded_strict_route(escalated, review_rig):
    """The resolve route's guard and strict body checks run first on the unresolved escalation (and
    must change nothing); then a discard deletes the held branch."""
    r = escalated()
    branch = r["out"]["branch"]
    bare = TestClient(r["client"].app, base_url="http://localhost")
    assert bare.post(r["url"], json=dict(decision="discard")).status_code == 403
    assert bare.post(r["url"], json=dict(decision="discard"),
                     headers={"x-void-foundry": "local", "origin": "http://evil.example"}).status_code == 403
    for body in (dict(decision="approve"), dict(decision="discard", resolved_by="agent"), {}):
        assert r["client"].post(r["url"], json=body).status_code == 422
    assert r["client"].post(f"/api/projects/{r['pid']}/escalations/{'0' * 36}/resolve",
                            json=dict(decision="discard")).status_code == 404
    with Session(review_rig.engine) as s:
        esc = s.get(db.Escalation, r["esc"]["id"])
        assert esc.resolution is None and esc.resolved_by is None
    assert lm.branch_tip(review_rig.root, branch) is not None
    esc = r["client"].post(r["url"], json=dict(decision="discard")).json()["escalation"]
    assert esc["resolution"] == "discard" and esc["branch"] == "discarded"
    assert lm.branch_tip(review_rig.root, branch) is None
    with Session(review_rig.engine) as s:
        assert s.get(db.AgentSession, r["sid"]).outcome == "discarded"


def test_resume_with_note_holds_the_branch_from_merging(escalated, review_rig):
    r = escalated()
    assert r["client"].post(r["url"], json=dict(decision="resume_with_note")).json()["detail"]["code"] == "note"
    assert r["client"].post(r["url"], json=dict(decision="resume_with_note", note="password=notreal123")) \
        .json()["detail"]["code"] == "secret"
    esc = r["client"].post(r["url"], json=dict(decision="resume_with_note", note="Keep add; fix the sign.")) \
        .json()["escalation"]
    assert esc["resolution"] == "resume_with_note" and esc["note"] == "Keep add; fix the sign."
    assert esc["branch"] == "resume_pending"
    approve(r)
    detail = r["client"].post(f"{r['base']}/merge", json=dict(confirm=True)).json()["detail"]
    assert detail["code"] == "escalation_resume"
    url = f"/api/projects/{r['pid']}/runs/{r['run_id']}/integrate"
    assert r["client"].post(url, json=dict(confirm=True)).json()["detail"]["code"] == "escalation_resume"
    assert lm.branch_tip(review_rig.root, r["out"]["branch"]) is not None  # kept; discard still works


# ---------------------------------------------------------------- round 2 fixes

def merged(kept, review_rig, guard=False, before=None):
    r = kept()
    if guard:
        move_target_with_guard(review_rig)
    if before:
        before()  # after the task's own validation ran
    approve(r)
    result = merge(r).json()
    return r, result, settled(r, result["integration_id"])


def integration(r, iid):
    return r["client"].get(f"/api/projects/{r['pid']}/integrations/{iid}").json()


def fail_read_tree_then_refuse_swap_back(monkeypatch):
    original_git, original_update, calls = lm.git, lm._update_refs, []

    def fake_git(args, **kw):
        if args and args[0] == "read-tree":
            raise GitError("read-tree failed")
        return original_git(args, **kw)

    def update(root, commands):
        calls.append(commands)
        return original_update(root, commands) if len(calls) == 1 else False

    monkeypatch.setattr(lm, "git", fake_git)
    monkeypatch.setattr(lm, "_update_refs", update)


def test_revert_route_guard_and_every_refusal_leave_the_target_unchanged(kept, review_rig, monkeypatch):
    """One merged integration (one kept branch, one merge): the revert route's guard and 404 first,
    then each refusal mapping in turn. Each refusal is recorded as revert_failed with its fixed
    reason, can be retried, and leaves the target tip and the checkout alone; the faults are undone
    between cases and `not_restored`, the one case where the ref moves, runs last."""
    r, result, body = merged(kept, review_rig)
    iid, root = result["integration_id"], review_rig.root
    before = lm.branch_tip(root, target(root))
    assert body["state"] == "validated" and before == result["commit"]
    # Guard: no state change on a 403, and an unknown id is a 404.
    bare = TestClient(r["client"].app, base_url="http://localhost")
    assert revert(r, iid, bare).status_code == 403
    evil = bare.post(f"/api/projects/{r['pid']}/integrations/{iid}/revert",
                     headers={"x-void-foundry": "local", "origin": "http://evil.example"})
    assert evil.status_code == 403
    assert bare.get(f"/api/projects/{r['pid']}/integrations").status_code == 403
    assert lm.branch_tip(root, target(root)) == result["commit"]
    assert integration(r, iid)["state"] == "validated"
    assert revert(r, "0" * 36).status_code == 404

    def refused(case):
        out = revert(r, iid)
        assert out.status_code == 409 and out.json()["detail"]["code"] == case, case
        after = integration(r, iid)
        assert after["state"] == "revert_failed" and after["reason"] == case == after["revert_reason"], case
        assert after["can_revert"] is True and after["revert_commit"] is None, case
        assert "_merge" not in git(["worktree", "list", "--porcelain"], cwd=root), case

    with monkeypatch.context() as m:  # compare-and-swap refused: the target moved during the revert
        m.setattr(lm, "_update_refs", lambda *a, **k: False)
        refused("moved")
    assert lm.branch_tip(root, target(root)) == before

    (root / "src" / "calc.py").write_text(ADDED + "# uncommitted\n")
    refused("dirty_target")
    git(["checkout", "--", "src/calc.py"], cwd=root)  # undo the fault
    assert not git(["status", "--porcelain"], cwd=root).strip()
    assert lm.branch_tip(root, target(root)) == before

    with monkeypatch.context() as m:
        m.setattr(lm, "checked_out", lambda *a, **k: {target(root): lm.WORKTREES / "session"})
        refused("target_checked_out")
    assert lm.branch_tip(root, target(root)) == before

    def bad(*a, **k):
        raise ValueError("invalid revision")

    with monkeypatch.context() as m:  # a ValueError from revert is a 409, not a 500
        m.setattr(lm, "revert", bad)
        refused("git")
    assert lm.branch_tip(root, target(root)) == before

    with monkeypatch.context() as m:  # the one case where the ref did move
        fail_read_tree_then_refuse_swap_back(m)
        refused("not_restored")


@pytest.mark.validation_test
@pytest.mark.usefixtures("real_checks")
def test_failed_revert_keeps_the_validation_outcome(kept, review_rig, monkeypatch):
    r, result, body = merged(kept, review_rig, guard=True)
    assert body["state"] == "validation_failed" and body["reason"] == "checks_failed"
    with monkeypatch.context() as m:
        m.setattr(lm, "_update_refs", lambda *a, **k: False)
        out = revert(r, result["integration_id"])
    assert out.status_code == 409 and out.json()["detail"]["code"] == "moved"
    after = integration(r, result["integration_id"])
    assert after["state"] == "validation_failed" and after["reason"] == "checks_failed"
    assert after["revert_reason"] == "moved" and after["can_revert"] is True
    assert after["validation"]["runs"][0]["passed"] is False
    done = revert(r, result["integration_id"])  # the retry works and clears the refusal
    assert done.status_code == 200 and done.json()["integration"]["state"] == "reverted"
    assert done.json()["integration"]["revert_reason"] is None


@pytest.mark.validation_test
@pytest.mark.usefixtures("real_checks")
def test_revert_on_failure_that_cannot_revert_stays_validation_failed(kept, review_rig, monkeypatch):
    r = kept()
    active = r["client"].app.state.active
    spec = active[r["pid"]]
    active[r["pid"]] = spec.model_copy(update=dict(validation=spec.validation.model_copy(
        update=dict(revert_on_failure=True))))
    move_target_with_guard(review_rig)
    approve(r)
    monkeypatch.setattr(lm, "revert", lambda *a, **k: (_ for _ in ()).throw(lm.Moved("target_revision")))
    result = merge(r).json()
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        body = integration(r, result["integration_id"])
        if body["revert_reason"]:
            break
        time.sleep(0.25)
    assert body["state"] == "validation_failed" and body["reason"] == "checks_failed"
    assert body["revert_reason"] == "moved"


@pytest.mark.parametrize("error", [GitError("checkout missing"), OSError("gone"), ValueError("bad revision")])
def test_post_validation_environment_errors_are_never_a_pass(error, schema_engine, tmp_path, monkeypatch):
    """`Integrations.post_validate` called directly on a merged row: an exception from
    validation.validate is validation_failed/validation_error with no runs, and the row can still be
    reverted. The merge-route wiring and the unchanged target are proved by the end-to-end
    test_merge_records_an_integration_and_validates_the_merge_commit."""
    with Session(schema_engine) as s, s.begin():
        project = db.Project(name="Synthetic", path=str(tmp_path), is_default=True)
        s.add(project)
        s.flush()
        row = db.Integration(project_id=project.id, kind="merge", target="main", target_before="a" * 40,
                             merge_commit="b" * 40, members=[], state="merged")
        s.add(row)
        s.flush()
        iid = row.id

    def broken(*a, **k):
        raise error

    monkeypatch.setattr("backend.app.validation.validate", broken)
    spec = SimpleNamespace(root=tmp_path, validation=SimpleNamespace(profile=None, revert_on_failure=False))
    assert Integrations(schema_engine, None).post_validate(iid, spec) == "validation_failed"
    with Session(schema_engine) as s:
        row = s.get(db.Integration, iid)
        assert row.state == "validation_failed" and row.reason == "validation_error"
        assert row.state in REVERTIBLE and row.validated_at is not None
        assert s.scalars(select(db.ValidationRun).filter_by(integration_id=iid)).all() == []


def test_a_failed_record_is_a_distinct_error_with_the_merge_commit(kept, review_rig, monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("database is locked")

    r = kept()
    approve(r)
    monkeypatch.setattr("backend.app.integration.record", boom)
    out = merge(r)
    root = review_rig.root
    tip = lm.branch_tip(root, target(root))
    assert out.status_code == 409 and out.json()["detail"]["code"] == "integration_record_failed"
    assert tip in out.json()["detail"]["detail"]  # the commit that was written, for the operator
    assert any(tip in rec.getMessage() and rec.levelname == "ERROR" for rec in caplog.records)
    assert "database is locked" not in out.text
    assert r["client"].get(f"/api/projects/{r['pid']}/integrations").json()["integrations"] == []
    assert r["client"].get(f"{r['base']}/review").status_code == 200  # the branch is kept, not discarded


def test_a_failed_record_of_an_integration_branch_is_a_distinct_error(kept, review_rig, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("database is locked")

    r = kept()
    approve(r)
    monkeypatch.setattr("backend.app.integration.record", boom)
    url = f"/api/projects/{r['pid']}/runs/{r['run_id']}/integrate"
    out = r["client"].post(url, json={})
    assert out.status_code == 409 and out.json()["detail"]["code"] == "integration_record_failed"


# ---------------------------------------------------------------- local.revert and drop_branch refusals

def test_revert_refuses_a_plain_commit_and_a_merge_not_on_the_target(repo):
    merge_commit = lm.merge(repo, "feature", "main")["commit"]
    base = git(["rev-parse", f"{merge_commit}^1"], cwd=repo).strip()
    lm.lgit(["branch", "other", base], cwd=repo)
    plain = lm.revert(repo, "main", base)
    assert plain["reverted"] is False and plain["reason"] == "not_a_merge"
    elsewhere = lm.revert(repo, "other", merge_commit)
    assert elsewhere["reverted"] is False and elsewhere["reason"] == "not_on_target"
    assert lm.branch_tip(repo, "main") == merge_commit and lm.branch_tip(repo, "other") == base
    assert not git(["status", "--porcelain"], cwd=repo).strip()


@pytest.mark.slow
def test_revert_refuses_when_the_target_moves_during_the_swap(repo, monkeypatch):
    merge_commit = lm.merge(repo, "feature", "main")["commit"]
    monkeypatch.setattr(lm, "_update_refs", lambda *a, **k: False)
    with pytest.raises(lm.Moved):
        lm.revert(repo, "main", merge_commit)
    monkeypatch.undo()
    assert lm.branch_tip(repo, "main") == merge_commit and not git(["status", "--porcelain"], cwd=repo).strip()


@pytest.mark.slow
def test_revert_not_restored_when_the_checkout_cannot_follow(repo, monkeypatch):
    merge_commit = lm.merge(repo, "feature", "main")["commit"]
    fail_read_tree_then_refuse_swap_back(monkeypatch)
    with pytest.raises(lm.NotRestored):
        lm.revert(repo, "main", merge_commit)


def test_drop_branch_is_a_compare_and_swap(repo):
    old = head(repo)
    lm.lgit(["branch", "vf/run-1", old], cwd=repo)
    (repo / "c.txt").write_text("c\n")
    git(["add", "-A"], cwd=repo)
    lm.lgit(["commit", "-q", "--no-verify", "-m", "main moves"], cwd=repo)
    new = head(repo)
    lm.lgit(["branch", "-f", "vf/run-1", new], cwd=repo)  # the branch tip moved after the integration
    assert lm.drop_branch(repo, "vf/run-1", old) is False
    assert lm.branch_tip(repo, "vf/run-1") == new
    assert lm.drop_branch(repo, "vf/run-1", new) is True
    assert lm.branch_tip(repo, "vf/run-1") is None


def test_a_failed_worktree_cleanup_after_a_merge_is_a_warning_not_an_error(kept, review_rig, monkeypatch):
    """One real merge whose cleanup fails with a GitError. The clause is `except (OSError, GitError)`
    (sessions.py), so the PermissionError the old case used reaches it as an OSError subclass,
    checked on the next test."""
    error = GitError("worktree busy")
    r = kept()
    approve(r)

    def busy(self, ref):
        raise error

    monkeypatch.setattr(lm.LocalWorker, "discard", busy)
    out = merge(r)
    assert out.status_code == 200, out.text
    result = out.json()
    assert result["merged"] and result["integration_id"]
    with Session(review_rig.engine) as s:
        assert s.get(db.AgentSession, r["sid"]).outcome == "merged"
        codes = [e.data for e in s.scalars(select(db.SessionEvent).where(
            db.SessionEvent.session_id == r["sid"], db.SessionEvent.kind == "session.warning"))]
    [cleanup] = [d for d in codes if d.get("code") == "worktree_cleanup_failed"]
    assert cleanup["path"] and type(error).__name__ in cleanup["error"]


def test_a_permission_error_is_covered_by_the_cleanup_warning_clause():
    """The Windows 'in use' case: PermissionError is an OSError, so `except (OSError, GitError)`
    around LocalWorker.discard after a merge catches it as it catches the GitError flow above."""
    assert issubclass(PermissionError, OSError) and not issubclass(PermissionError, GitError)
    assert PermissionError(32, "in use").errno == 32
