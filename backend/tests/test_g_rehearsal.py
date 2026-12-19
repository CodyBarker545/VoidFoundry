"""T-BE-26, Milestone G rehearsal on a disposable synthetic repository (mock adapters only; no model
runs, VF_MODEL_CALL_BUDGET=0). One walk through the real application of the exact supervised path an
operator uses for a project: chat plan, plan approval, run, kept branch, cross-provider manual review,
change approval, merge, post-merge validation, rollback. Plus the execution-disabled guard and the
recover() startup fix (RECOVERY.md known gap 1)."""
import hashlib
import logging
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import execution as ex
from backend.app import local as lm
from backend.app.gitsafe import git
from backend.tests.test_execution import approve_all
from backend.tests.test_execution_core import Fake, executions, plan_reply, rig, scoped  # noqa: F401
from backend.tests.test_orchestration import send
from backend.tests.test_review import reply
from backend.tests.test_integration import revert, settled, target
from backend.tests.test_manual_review import approve_it, finish, gated, post
from backend.tests.test_review import ADDED, passing_checks, review_rig  # noqa: F401
from backend.tests.test_validation_loop import GOOD


def tree_of(root, rev):
    return git(["rev-parse", f"{rev}^{{tree}}"], cwd=root).strip()


def hashes(folder: Path) -> dict[str, str]:
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture
def spy(monkeypatch):
    """Record every child process command line; the rehearsal must never push."""
    seen = []
    real = subprocess.Popen

    class Recording(real):
        def __init__(self, args, *a, **k):
            seen.append(" ".join(map(str, args)) if isinstance(args, (list, tuple)) else str(args))
            super().__init__(args, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", Recording)
    return seen


def audit_actions(client):
    rows = client.get("/api/audit", params=dict(limit=500)).json()
    return [(row["action"], row["subject_type"]) for row in reversed(rows)]


def test_supervised_review_merge_and_rollback_on_a_disposable_repo(review_rig, real_checks, spy, tmp_path):  # the one real-validation end to end
    root = review_rig.root
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel.txt").write_text("untouched\n")
    outside_before = hashes(outside)
    assert git(["remote"], cwd=root).strip() == ""  # no remote: a push could not go anywhere

    # 1-3. Chat plan, plan approval and run: the first (mock) automatic reviewer is another provider
    # that fails, so the task completes with a kept, blocked branch that needs the cross-provider review.
    r = gated(review_rig, [[{"fail": "provider"}], [reply()]])
    client, pid, sid = r["client"], r["pid"], r["sid"]
    run = r["state"]
    assert run.state == "completed", run.detail
    with Session(review_rig.engine) as s:
        assert s.scalars(select(db.PlanApproval)).all(), "the plan was approved before the run"
    [execution] = executions(review_rig.engine)
    assert execution.state == "completed" and execution.output["status"] == "blocked"
    branch = r["out"]["branch"]
    base_tip = lm.branch_tip(root, target(root))
    assert git(["rev-parse", branch], cwd=root).strip() == r["tip"] != base_tip  # kept branch, not merged
    assert (root / "src" / "calc.py").read_text() == GOOD

    # 4. The merge gate refuses before the cross-provider review passes; nothing moved.
    refused = approve_it(r)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "cross_provider_review_required"
    blocked = client.post(f"{r['base']}/merge", json={})
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] in {"findings",
        "approval_missing", "cross_provider_review_required"}, blocked.text
    assert lm.branch_tip(root, target(root)) == base_tip and (root / "src" / "calc.py").read_text() == GOOD

    # 5. Cross-provider manual review passes (another provider than the implementer).
    started = post(r)
    assert started.status_code == 202, started.text
    review = finish(r, started.json()["review_id"])
    assert review["state"] == "passed" and review["revision"] == r["tip"]
    assert review["provider"] == "codex"
    with Session(review_rig.engine) as s:
        [stored] = s.scalars(select(db.ManualReview)).all()
        assert stored.same_provider is False and stored.state == "passed" and stored.revision == r["tip"]

    # 6. Change approval bound to the shown patch.
    approved = approve_it(r)
    assert approved.status_code == 200 and approved.json()["state"] == "approved"
    with Session(review_rig.engine) as s:
        [row] = s.scalars(select(db.ChangeApproval)).all()
        assert row.session_id == sid and row.decided_by == "local-operator"

    # 7. Merge into the target branch: the merge commit and the file contents on the target.
    merged = client.post(f"{r['base']}/merge", json=dict(confirm=True))
    assert merged.status_code == 200, merged.text
    result = merged.json()
    assert result["merged"] is True and result["target_before"] == base_tip
    merge_commit = result["commit"]
    assert lm.branch_tip(root, target(root)) == merge_commit != base_tip
    assert base_tip in git(["rev-list", "--parents", "-n1", merge_commit], cwd=root).split()[1:]
    assert (root / "src" / "calc.py").read_text() == ADDED
    assert git(["show", f"{merge_commit}:src/calc.py"], cwd=root) == ADDED
    assert not git(["status", "--porcelain"], cwd=root).strip()

    # 8. Post-merge integration validation records a validated integration with a revert control.
    body = settled(r, result["integration_id"])
    assert body["state"] == "validated" and body["merge_commit"] == merge_commit and body["can_revert"] is True
    assert body["target_before"] == base_tip

    # 9. Rollback through the app's revert route: content returns, history shows the revert.
    out = revert(r, result["integration_id"])
    assert out.status_code == 200, out.text
    reverted = out.json()
    assert reverted["reverted"] is True and reverted["integration"]["state"] == "reverted"
    assert reverted["integration"]["reverted_by"] == "local-operator"
    tip = lm.branch_tip(root, target(root))
    assert tip == reverted["commit"] != merge_commit
    assert git(["rev-parse", f"{tip}^"], cwd=root).strip() == merge_commit  # history keeps merge, then revert
    assert tree_of(root, tip) == tree_of(root, base_tip)  # target content is the pre-merge state again
    assert (root / "src" / "calc.py").read_text() == GOOD and not git(["status", "--porcelain"], cwd=root).strip()
    assert git(["log", "--first-parent", "--format=%H", "-3"], cwd=root).split() == [tip, merge_commit, git(
        ["rev-parse", f"{merge_commit}^1"], cwd=root).strip()]

    # 10. A second rollback of the same merge is refused cleanly and changes nothing.
    again = revert(r, result["integration_id"])
    assert again.status_code == 409 and again.json()["detail"]["code"] == "state"
    assert lm.branch_tip(root, target(root)) == tip

    # 11. The audit chain has the expected entries, in order, and verifies.
    actions = audit_actions(client)
    assert actions == EXPECTED_AUDIT, actions
    rows = client.get("/api/audit", params=dict(limit=500)).json()
    assert client.get("/api/audit/verify").json() == dict(ok=True, rows=len(rows), first_bad_seq=None, reason=None)

    # 12. Nothing was pushed and nothing outside the disposable repository and its worktrees changed.
    assert not [c for c in spy if "git" in c.lower() and " push" in c.lower()], "a push was attempted"
    assert git(["remote"], cwd=root).strip() == ""
    assert hashes(outside) == outside_before


# T-BE-27 closed the gaps this rehearsal found: run creation, the manual review request and the revert
# are audited now. The second (refused) revert in step 10 writes nothing.
EXPECTED_AUDIT = [("plan.approve", "plan"), ("plan.approve", "plan"), ("run.create", "run"),
                  ("review.request", "session"), ("change.approve", "session"), ("branch.merge", "session"),
                  ("integration.revert", "integration")]


# ---------------------------------------------------------------- execution-disabled guard

def disabled_client(rig):
    spec = rig.make()
    perms = spec.permissions.model_copy(update=dict(agent_execution=False))
    rig.state["spec"] = spec.model_copy(update=dict(permissions=perms))
    return rig.client(None)


def test_a_project_without_agent_execution_cannot_run_dispatch_or_start_a_session(rig):
    """Execution-disabled is enforced at every real entry point, not assumed."""
    spec_on = rig.make()
    fake = Fake(chat=[plan_reply(scoped("fix", "gameplay_engineer", scope=["src/**", "tests/**"]))])
    rig.state["spec"] = spec_on.model_copy(update=dict(
        permissions=spec_on.permissions.model_copy(update=dict(agent_execution=False))))
    client = rig.client(fake)
    with client:
        pid = client.get("/api/workspace").json()["projects"][0]["id"]
        base = f"/api/projects/{pid}/chat"
        cid = client.post(base, json={}).json()["id"]
        message, _ = send(client, base, cid, "Plan it", intent="plan", provider="mock")
        assert message["meta"].get("plan", {}).get("version") == 1
        # Conversation and planning still work; the plan can be approved without running it.
        approve_all(client, base, cid)
        # Run creation refuses (Executor.check_runnable, execution.py:686-687, returned as 409 by tasks.py:176-178).
        r = client.post(f"/api/projects/{pid}/runs", json=dict(conversation_id=cid, version=1))
        assert r.status_code == 409 and "Agent execution is disabled" in str(r.json()), r.text
        # Approve-and-run refuses (chat.py:621-622).
        r = client.post(f"{base}/{cid}/plan/approve-all", json=dict(version=1, run=True))
        assert r.status_code == 403, r.text
        # Workbench session start refuses (workbench.py:155-156 and sessions.py:243-244).
        r = client.post(f"/api/projects/{pid}/sessions", json=dict(provider="mock", model="mock", mode="ask"))
        assert r.status_code == 409 and r.json()["detail"]["code"] == "disabled", r.text
        # Resume, re-execute and branch and integration actions refuse (tasks.py:236-237,246-247; branches.py:80-81; integration.py:341-342).
        assert client.post(f"/api/projects/{pid}/runs/none/resume").status_code == 403
        assert client.get(f"/api/projects/{pid}/runs/none/reexecute-preview").status_code == 403
        assert client.post(f"/api/projects/{pid}/runs/none/reexecute", json={}).status_code in (403, 422)
        assert client.post(f"/api/projects/{pid}/sessions/none/merge", json={}).status_code == 409
        assert client.post(f"/api/projects/{pid}/integrations/none/revert").status_code == 409
        # Nothing was created: no run, no execution, no session.
        with Session(rig.engine) as s:
            assert not s.scalars(select(db.PlanRun)).all() and not s.scalars(select(db.TaskExecution)).all()
            assert not s.scalars(select(db.AgentSession)).all()
        # The scheduler has nothing to dispatch.
        client.app.state.executor.tick()
        assert not executions(rig.engine)


# ---------------------------------------------------------------- recover() startup fix

def test_recover_continues_when_one_workspace_cannot_be_deleted(rig, monkeypatch, caplog):
    real = shutil.rmtree

    def rmtree(path, *a, **k):
        if Path(path).name == "locked":
            raise PermissionError(13, "The process cannot access the file SECRET-TOKEN-123", str(path))
        return real(path, *a, **k)

    with rig.client(Fake()) as c:
        executor = c.app.state.executor
        root = rig.tmp / "ws-root"
        root.mkdir()
        executor.root = root
        for name in ("a", "locked", "z"):  # the stuck folder sits between two that can be deleted
            (root / name).mkdir()
            (root / name / "f.txt").write_text("x")
        monkeypatch.setattr(shutil, "rmtree", rmtree)
        with caplog.at_level(logging.WARNING, logger=ex.log.name):
            executor.recover()  # must not raise
        assert sorted(p.name for p in root.iterdir()) == ["locked"]
        text = " ".join(rec.getMessage() for rec in caplog.records)
        assert "locked" in text and "SECRET-TOKEN-123" not in text
        # The parent==root guard is unchanged: nothing that is not a direct child of the root is touched.
        monkeypatch.setattr(shutil, "rmtree", real)
        nested = root / "locked" / "inner"
        nested.mkdir()
        assert ex.discard_workspace(nested, root) is True and nested.exists()
        assert ex.discard_workspace(root, root) is True and root.exists()
        executor.root = rig.tmp / "unused"
