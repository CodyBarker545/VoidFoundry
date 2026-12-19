from backend.app import candidates, database as db


def test_comparison_requires_matching_project_contract_and_distinct_provider():
    left = db.TaskExecution(project_id="p", contract_sha="same", contract={"base_revision": "base"}, provider="mock")
    right = db.TaskExecution(project_id="p", contract_sha="same", contract={"base_revision": "base"}, provider="codex")
    assert candidates.compatible(left, right)
    for name, value in (("provider", "mock"), ("contract_sha", "other"), ("project_id", "other"),
                        ("contract", {"base_revision": "other"})):
        original = getattr(right, name)
        setattr(right, name, value)
        assert not candidates.compatible(left, right)
        setattr(right, name, original)


# ---------------------------------------------------------------- pick and discard (contract section 11)
import threading  # noqa: E402
import uuid  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import inspect, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from backend.app import local as lm  # noqa: E402
from backend.app.gitsafe import git  # noqa: E402
from backend.tests.test_execution_core import Fake, rig  # noqa: E402,F401


def tip(root, branch):
    return git(["rev-parse", f"refs/heads/{branch}"], cwd=root).strip()


def commit_in(path, name):
    (Path(path) / name).write_text(f"{name}\n")
    git(["add", "-A"], cwd=path)
    lm.lgit(["commit", "-q", "--no-verify", "-m", name], cwd=path)


def add_evidence(session, execution_id, sid, revision, base, attempt, passed=True, review="passed"):
    session.add(db.ValidationRun(execution_id=execution_id, session_id=sid, attempt=attempt, revision=revision,
                                 base_revision=base, profile="p", passed=passed, checks=[], failures=[],
                                 integrity=[], gate=[], patch_lines=1, seconds=1))
    if review:
        session.add(db.ReviewRun(execution_id=execution_id, session_id=sid, attempt=attempt, revision=revision,
                                 provider="mock", same_provider=False, status=review, seconds=1))


@pytest.fixture
def pair(rig):
    """Two kept task attempts (providers mock and codex) of one contract, on real branches and
    worktrees of a synthetic repository, each validated and reviewed at its tip."""
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        manager = client.app.state.sessions
        base = git(["rev-parse", "HEAD"], cwd=rig.root).strip()
        with Session(rig.engine) as s, s.begin():
            conversation = db.Conversation(project_id=pid, title="Synthetic")
            s.add(conversation)
            s.flush()
            plan = db.Plan(project_id=pid, conversation_id=conversation.id, current_version=1)
            s.add(plan)
            s.flush()
            run = db.PlanRun(project_id=pid, plan_id=plan.id, plan_version=1, state="completed",
                             selection={}, requested_by="local-operator")
            s.add(run)
            s.flush()
            made = {}
            for attempt, provider in ((1, "mock"), (2, "codex")):
                sid = str(uuid.uuid4())
                ref = manager.local.create_workspace(rig.root, pid, sid, base)
                commit_in(ref.path, f"{provider}.txt")
                execution = db.TaskExecution(run_id=run.id, project_id=pid, plan_id=plan.id, plan_version=1,
                                             task_key="task", attempt=attempt, state="completed",
                                             contract={"base_revision": base}, contract_sha="same",
                                             provider=provider, output={"session_id": sid})
                s.add(execution)
                s.flush()
                s.add(db.AgentSession(id=sid, project_id=pid, execution_id=execution.id, driver="task",
                                      provider=provider, mode="ask", state="ended", outcome="proposed",
                                      workspace=ref.model_dump(), base_revision=base, policy_hash="policy"))
                s.flush()
                add_evidence(s, execution.id, sid, tip(rig.root, ref.branch), base, 1)
                made[provider] = SimpleNamespace(execution=execution.id, sid=sid, ref=ref, branch=ref.branch,
                                                 revision=tip(rig.root, ref.branch))
        yield SimpleNamespace(rig=rig, client=client, pid=pid, manager=manager, base=base, **made)


def post(p, winner, loser, **over):
    body = dict(other_execution_id=loser.execution, winner_execution_id=winner.execution,
                expected_winner_revision=winner.revision, expected_loser_revision=loser.revision)
    return p.client.post(f"/api/projects/{p.pid}/tasks/{winner.execution}/candidate-decision", json=dict(body, **over))


def state(p, who):
    with Session(p.rig.engine) as s:
        outcome = s.get(db.AgentSession, who.sid).outcome
        decisions = s.scalars(select(db.CandidateDecision)).all()
    exists = git(["rev-parse", "-q", "--verify", f"refs/heads/{who.branch}"], cwd=p.rig.root, check=False).strip()
    return outcome, exists, len(decisions)


def warnings(p, who):
    with Session(p.rig.engine) as s:
        return [e.data["code"] for e in s.scalars(select(db.SessionEvent).filter_by(session_id=who.sid))
                if e.kind == "session.warning"]


def advance(p, who, name):
    """The branch gains a commit that is itself validated: only the revision the operator saw is stale."""
    commit_in(who.ref.path, name)
    with Session(p.rig.engine) as s, s.begin():
        add_evidence(s, who.execution, who.sid, tip(p.rig.root, who.branch), p.base, 2)


def test_decision_keeps_winner_deletes_loser_and_shows_in_comparison(pair):
    p = pair
    r = post(p, p.mock, p.codex)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["winner"]["execution_id"] == p.mock.execution and body["winner"]["revision"] == p.mock.revision
    assert body["loser"] == dict(execution_id=p.codex.execution, session_id=p.codex.sid, branch=p.codex.branch,
                                 revision=p.codex.revision, outcome="discarded")
    assert body["decided_by"] == "local-operator" and body["decided_at"]
    assert state(p, p.mock) == ("proposed", p.mock.revision, 1) and tip(p.rig.root, p.mock.branch) == p.mock.revision
    assert state(p, p.codex) == ("discarded", "", 1)
    assert not Path(p.codex.ref.path).exists() and Path(p.mock.ref.path).exists()
    assert "discarded" in warnings(p, p.codex)
    with Session(p.rig.engine) as s:
        [row] = s.scalars(select(db.CandidateDecision)).all()
        assert (row.winner_execution_id, row.loser_execution_id, row.loser_revision) == (
            p.mock.execution, p.codex.execution, p.codex.revision)
    compared = p.client.get(f"/api/projects/{p.pid}/tasks/{p.mock.execution}/candidate-comparison",
                            params=dict(other_execution_id=p.codex.execution))
    assert compared.status_code == 200, compared.text
    assert compared.json()["decision"]["winner_execution_id"] == p.mock.execution
    assert [c["revision"] for c in compared.json()["candidates"]] == [p.mock.revision, p.codex.revision]


def test_comparison_without_a_decision_has_none(pair):
    p = pair
    compared = p.client.get(f"/api/projects/{p.pid}/tasks/{p.mock.execution}/candidate-comparison",
                            params=dict(other_execution_id=p.codex.execution))
    assert compared.status_code == 200 and compared.json()["decision"] is None


@pytest.mark.parametrize("moved,changed", [("mock", ["winner"]), ("codex", ["loser"])])
def test_stale_revision_changes_nothing(pair, moved, changed):
    p = pair
    advance(p, getattr(p, moved), "later.txt")
    seen = {w: tip(p.rig.root, getattr(p, w).branch) for w in ("mock", "codex")}
    r = post(p, p.mock, p.codex)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale_revision"
    assert r.json()["detail"]["changed"] == changed
    assert {w: tip(p.rig.root, getattr(p, w).branch) for w in ("mock", "codex")} == seen
    assert state(p, p.mock) == ("proposed", seen["mock"], 0) and state(p, p.codex) == ("proposed", seen["codex"], 0)
    assert Path(p.mock.ref.path).exists() and Path(p.codex.ref.path).exists()
    assert warnings(p, p.codex) == []


def test_both_stale_are_reported(pair):
    p = pair
    advance(p, p.mock, "a.txt")
    advance(p, p.codex, "b.txt")
    assert post(p, p.mock, p.codex).json()["detail"]["changed"] == ["winner", "loser"]


def test_compare_and_swap_failure_between_check_and_delete_is_stale(pair, monkeypatch):
    p = pair
    monkeypatch.setattr(lm, "_update_refs", lambda root, commands: False)
    r = post(p, p.mock, p.codex)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale_revision"
    assert r.json()["detail"]["changed"] == ["loser"]
    assert state(p, p.codex) == ("proposed", p.codex.revision, 0) and Path(p.codex.ref.path).exists()
    assert state(p, p.mock) == ("proposed", p.mock.revision, 0) and Path(p.mock.ref.path).exists()
    assert tip(p.rig.root, p.mock.branch) == p.mock.revision
    assert warnings(p, p.codex) == []


def test_worktree_cleanup_failure_is_a_warning(pair, monkeypatch):
    p = pair

    def refuse(ref):
        raise OSError("held by another process")
    monkeypatch.setattr(p.manager.local, "discard", refuse)
    r = post(p, p.mock, p.codex)
    assert r.status_code == 200, r.text
    assert state(p, p.codex) == ("discarded", "", 1)
    assert warnings(p, p.codex) == ["discarded", "worktree_cleanup_failed"]


def test_identical_repeat_returns_the_stored_result_and_a_different_one_is_refused(pair):
    p = pair
    first = post(p, p.mock, p.codex)
    again = post(p, p.mock, p.codex)
    assert again.status_code == 200 and again.json() == first.json()
    assert state(p, p.codex)[2] == 1
    other_way = post(p, p.codex, p.mock)
    assert other_way.status_code == 409 and other_way.json()["detail"]["code"] == "already_decided"
    assert state(p, p.mock) == ("proposed", p.mock.revision, 1)


@pytest.mark.parametrize("passed,review", [(False, "passed"), (True, "failed"), (None, "passed")])
def test_unvalidated_candidates_are_refused(pair, passed, review):
    p = pair
    with Session(p.rig.engine) as s, s.begin():
        for row in s.scalars(select(db.ValidationRun).filter_by(execution_id=p.codex.execution)):
            if passed is None:
                s.delete(row)
            else:
                row.passed = passed
        for row in s.scalars(select(db.ReviewRun).filter_by(execution_id=p.codex.execution)):
            row.status = review
    r = post(p, p.mock, p.codex)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "candidate_not_validated"
    assert state(p, p.codex) == ("proposed", p.codex.revision, 0)


def test_incompatible_pair_is_refused(pair):
    p = pair
    with Session(p.rig.engine) as s, s.begin():
        s.get(db.TaskExecution, p.codex.execution).contract_sha = "other"
    assert post(p, p.mock, p.codex).json()["detail"]["code"] == "incompatible_candidates"


def test_winner_must_be_one_of_the_pair_and_revisions_well_formed(pair):
    p = pair
    assert post(p, p.mock, p.codex, winner_execution_id="elsewhere").status_code == 422
    assert post(p, p.mock, p.codex, expected_loser_revision="abc").status_code == 422
    assert post(p, p.mock, p.codex, expected_winner_revision="Z" * 40).status_code == 422
    assert post(p, p.mock, p.codex, other_execution_id=p.mock.execution).status_code == 422
    assert post(p, p.mock, p.codex, other_execution_id="missing").status_code in (404, 422)
    assert state(p, p.codex) == ("proposed", p.codex.revision, 0)


def test_migration_creates_and_removes_the_decisions_table(empty_engine):
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = empty_engine
    command.upgrade(config, "head")
    uniques = {tuple(u["column_names"]) for u in inspect(empty_engine).get_unique_constraints("candidate_decisions")}
    assert uniques == {("winner_execution_id",), ("loser_execution_id",)}
    command.downgrade(config, "o610")
    assert "candidate_decisions" not in inspect(empty_engine).get_table_names()
    command.downgrade(config, "base")


def test_branch_moved_without_new_evidence_is_stale_not_unvalidated(pair):
    p = pair
    commit_in(p.mock.ref.path, "unvalidated.txt")  # no validation run at the new tip
    r = post(p, p.mock, p.codex)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale_revision"
    assert r.json()["detail"]["changed"] == ["winner"]
    assert state(p, p.codex) == ("proposed", p.codex.revision, 0)


def test_winner_cannot_be_discarded_while_a_decision_holds_the_lock(pair, monkeypatch):
    p = pair
    seen = {}
    real = p.manager.local.delete_branch

    def delete(ref, expected, verify=None):
        # Another request tries to discard the winner right now: it must wait for the decision.
        thread = threading.Thread(target=lambda: p.manager.discard_branch(p.mock.sid, p.pid), daemon=True)
        thread.start()
        thread.join(0.5)
        seen["blocked"], seen["thread"] = thread.is_alive(), thread
        seen["winner_branch"] = tip(p.rig.root, p.mock.branch)
        return real(ref, expected, verify)
    monkeypatch.setattr(p.manager.local, "delete_branch", delete)
    r = post(p, p.mock, p.codex)
    seen["thread"].join(20)
    assert r.status_code == 200 and seen["blocked"] and seen["winner_branch"] == p.mock.revision
    assert state(p, p.mock)[0] == "discarded"  # only after the decision returned


@pytest.mark.parametrize("how", ["moved", "deleted"])
def test_winner_changed_between_check_and_delete_is_stale_and_changes_nothing(pair, monkeypatch, how):
    p = pair
    real = p.manager.local.delete_branch

    def delete(ref, expected, verify=None):
        if how == "moved":
            commit_in(p.mock.ref.path, "sneaky.txt")
        else:
            git(["update-ref", "-d", f"refs/heads/{p.mock.branch}"], cwd=p.rig.root)
        return real(ref, expected, verify)
    monkeypatch.setattr(p.manager.local, "delete_branch", delete)
    r = post(p, p.mock, p.codex)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale_revision"
    assert r.json()["detail"]["changed"] == ["winner"]
    assert state(p, p.codex) == ("proposed", p.codex.revision, 0) and Path(p.codex.ref.path).exists()
    assert warnings(p, p.codex) == []


def test_failed_decision_write_is_reported_and_an_identical_repeat_completes_it(pair, monkeypatch):
    p = pair
    cleanup = []
    real_discard, real_utc = p.manager.local.discard, candidates.utc
    monkeypatch.setattr(p.manager.local, "discard", lambda ref: (cleanup.append(ref.session_id), real_discard(ref))[1])
    calls = []

    def utc_once(moment):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database went away")
        return real_utc(moment)
    monkeypatch.setattr(candidates, "utc", utc_once)
    r = post(p, p.mock, p.codex)
    detail = r.json()["detail"]
    assert r.status_code == 500 and detail["code"] == "decision_record_failed" and p.codex.revision in detail["detail"]
    # Described state: branch gone, nothing recorded (one transaction), worktree cleaned up anyway.
    assert state(p, p.codex) == ("proposed", "", 0) and not Path(p.codex.ref.path).exists()
    assert cleanup == [p.codex.sid]
    url = f"/api/projects/{p.pid}/tasks/{p.mock.execution}/candidate-comparison"
    stuck = p.client.get(url, params=dict(other_execution_id=p.codex.execution))
    assert stuck.status_code == 409 and stuck.json()["detail"]["code"] == "decision_incomplete"
    again = post(p, p.mock, p.codex)
    assert again.status_code == 200, again.text
    assert again.json()["loser"]["revision"] == p.codex.revision and again.json()["winner"]["revision"] == p.mock.revision
    assert state(p, p.codex) == ("discarded", "", 1) and state(p, p.mock) == ("proposed", p.mock.revision, 1)
    assert post(p, p.mock, p.codex).json() == again.json()
    assert p.client.get(url, params=dict(other_execution_id=p.codex.execution)).json()["decision"]


def test_repeat_must_match_both_expected_revisions(pair):
    p = pair
    assert post(p, p.mock, p.codex).status_code == 200
    for over in (dict(expected_winner_revision="a" * 40), dict(expected_loser_revision="b" * 40)):
        r = post(p, p.mock, p.codex, **over)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "already_decided"


def test_identical_repeat_after_the_winner_was_merged_returns_the_stored_result(pair):
    p = pair
    first = post(p, p.mock, p.codex)
    assert first.status_code == 200
    git(["update-ref", "-d", f"refs/heads/{p.mock.branch}"], cwd=p.rig.root)  # as a merge's cleanup does
    p.manager._update(p.mock.sid, outcome="merged")
    again = post(p, p.mock, p.codex)
    assert again.status_code == 200 and again.json() == first.json()


def test_incomplete_decision_carries_what_repeats_it(pair, monkeypatch):
    p = pair
    real_utc, calls = candidates.utc, []

    def utc_once(moment):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database went away")
        return real_utc(moment)
    monkeypatch.setattr(candidates, "utc", utc_once)
    assert post(p, p.mock, p.codex).status_code == 500
    url = f"/api/projects/{p.pid}/tasks/{p.mock.execution}/candidate-comparison"
    stuck = p.client.get(url, params=dict(other_execution_id=p.codex.execution))
    detail = stuck.json()["detail"]
    assert stuck.status_code == 409 and detail["code"] == "decision_incomplete"
    assert detail["pending"] == dict(winner_execution_id=p.mock.execution, loser_execution_id=p.codex.execution,
                                     expected_winner_revision=p.mock.revision, expected_loser_revision=p.codex.revision)
    pending = detail["pending"]
    again = p.client.post(f"/api/projects/{p.pid}/tasks/{pending['winner_execution_id']}/candidate-decision", json=dict(
        other_execution_id=pending["loser_execution_id"], winner_execution_id=pending["winner_execution_id"],
        expected_winner_revision=pending["expected_winner_revision"],
        expected_loser_revision=pending["expected_loser_revision"]))
    assert again.status_code == 200, again.text
    assert state(p, p.codex) == ("discarded", "", 1)
