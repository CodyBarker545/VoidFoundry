"""T-BE-9: manual re-review of a kept task branch (contract section 8). Real Git worktrees on a
synthetic repository (the review_rig of test_review.py); reviewers are scripted mock adapters, so
no model runs (VF_MODEL_CALL_BUDGET=0). Validation checks are replaced by passing results."""
import threading
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import projects, review as rv
from backend.app.gitsafe import git
from backend.tests.test_execution import commit
from backend.tests.test_review import ADDED, finding, passing_checks, reply, review_rig  # noqa: F401
from backend.tests.test_execution_core import rig  # noqa: F401
from backend.tests.test_validation_loop import edit, rows

WAIT = 60  # seconds, a bound on a real signal (thread join), never a pause
OFF = projects.ReviewPolicy(mode="off", opt_out_reason="Synthetic manual review test")


def kept(rig, reviews=(), **options):
    options.setdefault("review", OFF)
    r = rig.run([[edit("src/calc.py", ADDED)]], reviews, **options)
    assert r["out"]["status"] in ("proposed", "blocked"), r["out"]
    sid = r["out"]["session_id"]
    r.update(sid=sid, manager=r["client"].app.state.sessions,
             base=f"/api/projects/{r['pid']}/sessions/{sid}", tip=git(["rev-parse", r["out"]["branch"]], cwd=rig.root).strip())
    return r


def post(r, revision=None, sid=None):
    url = f"/api/projects/{r['pid']}/sessions/{sid or r['sid']}/review"
    return r["client"].post(url, json=dict(revision=r["tip"] if revision is None else revision))


def finish(r, review_id):
    worker = r["manager"].manual_workers.get(review_id)
    if worker is not None:
        worker.join(WAIT)
        assert not worker.is_alive()
    got = r["client"].get(f"{r['base']}/reviews/{review_id}")
    assert got.status_code == 200, got.text
    return got.json()


def code(response):
    assert response.status_code == 409, response.text
    return response.json()["detail"]["code"]


def test_manual_review_is_accepted_and_polled_to_passed(review_rig, passing_checks):
    r = kept(review_rig, [[reply()]])
    first = post(r)
    assert first.status_code == 202, first.text
    body = first.json()
    assert body == dict(review_id=body["review_id"], session_id=r["sid"], revision=r["tip"],
                        validation_attempt=1, trigger="manual", state="running")
    done = finish(r, body["review_id"])
    assert (done["state"], done["trigger"], done["validation_attempt"], done["revision"]) == ("passed", "manual", 1, r["tip"])
    assert done["provider"] == "codex" and done["reason"] is None and done["findings"] == []
    assert done["started_at"] and done["finished_at"]
    listed = r["client"].get(f"{r['base']}/review").json()["reviews"]
    assert [(x["review_id"], x["trigger"], x["validation_attempt"], x["status"]) for x in listed] == [
        (body["review_id"], "manual", 1, "passed")]
    assert "review_pending" not in r["client"].get(f"{r['base']}/review").json()


def test_findings_are_recorded_and_a_reviewed_revision_is_not_reviewed_again(review_rig, passing_checks):
    r = kept(review_rig, [[reply(finding())]])
    done = finish(r, post(r).json()["review_id"])
    assert done["state"] == "findings"
    assert [(f["severity"], f["path"], f["rule"]) for f in done["findings"]] == [("blocking", "src/calc.py", "VF-CORRECTNESS")]
    assert code(post(r)) == "already_reviewed"


def test_a_failed_review_records_a_reason_and_can_be_retried(review_rig, passing_checks):
    r = kept(review_rig, [[{"fail": "provider"}], [reply()]])
    failed = finish(r, post(r).json()["review_id"])
    assert failed["state"] == "failed" and "the reviewer session ended failed" in failed["reason"]
    retry = post(r)
    assert retry.status_code == 202 and retry.json()["review_id"] != failed["review_id"]
    assert finish(r, retry.json()["review_id"])["state"] == "passed"
    assert code(post(r)) == "already_reviewed"


def test_manual_reviews_do_not_touch_the_automatic_numbering(review_rig, passing_checks):
    r = kept(review_rig, [[{"fail": "provider"}], [reply()]], review=projects.ReviewPolicy())
    [auto] = rows(review_rig.engine, db.ReviewRun)
    assert (auto.attempt, auto.status) == (1, "failed")
    done = finish(r, post(r).json()["review_id"])
    assert done["state"] == "passed" and done["validation_attempt"] == 1
    assert [(x.id, x.attempt, x.status) for x in rows(review_rig.engine, db.ReviewRun)] == [(auto.id, 1, "failed")]
    assert len(rows(review_rig.engine, db.ManualReview)) == 1
    listed = r["client"].get(f"{r['base']}/review").json()["reviews"]
    assert [(x["trigger"], x["attempt"], x["status"]) for x in listed] == [("automatic", 1, "failed"), ("manual", None, "passed")]
    again = r["client"].get(f"{r['base']}/reviews/{auto.id}").json()
    assert (again["trigger"], again["state"], again["review_id"]) == ("automatic", "failed", auto.id)


def test_review_is_active_while_another_runs_and_concurrent_requests_start_one(review_rig, passing_checks, monkeypatch):
    r = kept(review_rig, [[reply()]])
    gate, entered, real = threading.Event(), threading.Event(), rv.run

    def held(*args, **kwargs):
        entered.set()
        assert gate.wait(WAIT)
        return real(*args, **kwargs)

    monkeypatch.setattr(rv, "run", held)
    start = threading.Barrier(2)
    answers = []

    def attempt():
        start.wait(WAIT)
        answers.append(post(r))

    threads = [threading.Thread(target=attempt, daemon=True) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT)
    assert sorted(a.status_code for a in answers) == [202, 409]
    loser = next(a for a in answers if a.status_code == 409)
    assert loser.json()["detail"]["code"] == "review_active"
    winner = next(a for a in answers if a.status_code == 202).json()
    assert entered.wait(WAIT)
    running = r["client"].get(f"{r['base']}/reviews/{winner['review_id']}").json()
    assert running["state"] == "running" and running["finished_at"] is None  # the lock is not held by the worker
    assert code(post(r)) == "review_active"
    gate.set()
    assert finish(r, winner["review_id"])["state"] == "passed"
    assert len(rows(review_rig.engine, db.ManualReview)) == 1


def test_a_cross_provider_policy_without_another_provider_is_refused(review_rig, passing_checks):
    r = kept(review_rig, providers=("mock",), review=projects.ReviewPolicy(require_cross_provider=("src/**",)))
    assert r["out"]["status"] == "blocked"  # the automatic review failed closed
    assert code(post(r)) == "no_other_provider"
    assert not rows(review_rig.engine, db.ManualReview)


def test_request_validation_lookup_and_a_moved_or_discarded_branch(review_rig, passing_checks):
    r = kept(review_rig, [[reply()]])
    for bad in ("abc", "Z" * 40, "a" * 39, ""):
        assert post(r, bad).status_code == 422
    assert r["client"].post(f"{r['base']}/review", json={}).status_code == 422
    assert post(r, sid="missing").status_code == 404
    review_id = post(r).json()["review_id"]
    finish(r, review_id)
    assert r["client"].get(f"{r['base']}/reviews/unknown").status_code == 404
    other = r["manager"].row(r["sid"]) and rows(review_rig.engine, db.ManualReview)[0].review_session_id
    assert other
    assert r["client"].get(f"/api/projects/{r['pid']}/sessions/{other}/reviews/{review_id}").status_code == 404
    assert r["client"].get(f"/api/projects/other/sessions/{r['sid']}/reviews/{review_id}").status_code == 404
    # then the branch moves on (the reviewed tip is already reviewed, so branch_changed must win first)
    old = r["tip"]
    path_obj = Path(r["manager"].row(r["sid"]).workspace["path"])
    (path_obj / "extra.txt").write_text("more\n")
    commit(path_obj, "unvalidated change")
    new = git(["rev-parse", "HEAD"], cwd=path_obj).strip()
    assert new != old
    stale = post(r, old)
    assert code(stale) == "branch_changed" and "git" not in stale.json()["detail"]["detail"].lower()
    assert code(post(r, new)) == "validation_missing"
    assert r["client"].post(f"{r['base']}/discard").status_code == 200
    assert code(post(r, new)) == "state"


def test_a_worker_exception_ends_failed_not_running(review_rig, passing_checks, monkeypatch):
    r = kept(review_rig)

    def boom(*args, **kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(rv, "run", boom)
    done = finish(r, post(r).json()["review_id"])
    assert done["state"] == "failed" and done["reason"] == "the review stopped unexpectedly"
    assert "secret" not in str(done)


def test_a_review_left_running_by_a_previous_process_is_interrupted_at_startup(review_rig, passing_checks):
    r = kept(review_rig)
    with Session(review_rig.engine) as s, s.begin():
        stuck = db.ManualReview(project_id=r["pid"], session_id=r["sid"], revision=r["tip"], state="running", findings=[])
        s.add(stuck)
        s.flush()
        stuck_id = stuck.id
    r["manager"].recover()  # what Executor.recover calls at application start
    done = finish(r, stuck_id)
    assert (done["state"], done["reason"]) == ("failed", "interrupted") and done["finished_at"]


def test_migration_creates_and_removes_the_manual_reviews_table(empty_engine):
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = empty_engine
    command.upgrade(config, "head")
    assert "manual_reviews" in inspect(empty_engine).get_table_names()
    cols = {c["name"] for c in inspect(empty_engine).get_columns("manual_reviews")}
    assert {"session_id", "revision", "validation_attempt", "state", "reason", "findings", "finished_at"} <= cols
    command.downgrade(config, "p620")
    assert "manual_reviews" not in inspect(empty_engine).get_table_names()
    command.downgrade(config, "base")


# ---------------------------------------------------------------- merge gate (most recent completed review decides)

CROSS = projects.ReviewPolicy(require_cross_provider=("src/**",))


def gated(rig, reviews):
    r = kept(rig, reviews, review=CROSS)
    r["view"] = lambda: r["client"].get(f"{r['base']}/review").json()
    return r


def approve_it(r):
    return r["client"].post(f"{r['base']}/approval", json=dict(patch_sha256=r["view"]()["approval"]["patch_sha256"]))


def add_manual(rig, r, state, *, same_provider=False, severity=None, revision=None, later=True, minutes=None):
    from datetime import UTC, datetime, timedelta
    base = datetime.now(UTC).replace(tzinfo=None)
    moment = base + (timedelta(minutes=minutes) if minutes is not None else timedelta(hours=1 if later else -1))
    with Session(rig.engine) as s, s.begin():
        s.add(db.ManualReview(
            project_id=r["pid"], session_id=r["sid"], revision=revision or r["tip"], state=state, provider="codex",
            same_provider=same_provider, created_at=moment, finished_at=None if state == "running" else moment,
            findings=[dict(severity=severity, path="src/calc.py", line=1, evidence="x", rule="VF-CORRECTNESS")] if severity else []))


def refused(response):
    assert response.status_code == 409 and response.json()["detail"]["code"] == "cross_provider_review_required", response.text


def test_a_passing_manual_cross_provider_review_replaces_a_failed_automatic_one(review_rig, passing_checks):
    r = gated(review_rig, [[{"fail": "provider"}], [reply()]])
    assert r["out"]["status"] == "blocked"
    refused(approve_it(r))
    assert finish(r, post(r).json()["review_id"])["state"] == "passed"
    assert approve_it(r).status_code == 200
    merged = r["client"].post(f"{r['base']}/merge", json=dict(confirm=True))
    assert merged.status_code == 200, merged.text


def test_the_gate_after_a_failed_automatic_review_counts_only_a_passing_cross_provider_same_revision_manual_one(review_rig, passing_checks):
    r = gated(review_rig, [[{"fail": "provider"}]])
    refused(approve_it(r))  # the automatic review failed and nothing else exists
    add_manual(review_rig, r, "passed", revision="0" * 40, minutes=60)
    refused(approve_it(r))  # a manual review of another revision does not count
    add_manual(review_rig, r, "passed", same_provider=True, minutes=61)
    refused(approve_it(r))  # a manual review on the implementer's provider does not satisfy the gate
    add_manual(review_rig, r, "findings", severity="blocking", minutes=62)
    refused(approve_it(r))  # a manual review with blocking findings does not satisfy the gate
    add_manual(review_rig, r, "findings", severity="nit", minutes=63)
    assert approve_it(r).status_code == 200  # the most recent one decides: non-blocking findings pass


def test_the_gate_after_a_passing_automatic_review_is_overridden_only_by_a_later_completed_failure(review_rig, passing_checks):
    r = gated(review_rig, [[reply()]])
    assert code(post(r)) == "already_reviewed"  # a completed automatic review also blocks a manual one
    add_manual(review_rig, r, "running", minutes=60)
    assert approve_it(r).status_code == 200  # a running manual review does not block the passing automatic one
    add_manual(review_rig, r, "failed", minutes=61)
    refused(approve_it(r))  # a later failed manual review overrides the passing automatic one
    add_manual(review_rig, r, "running", minutes=62)
    refused(approve_it(r))  # a running one is ignored: were it counted, the gate would open


def test_a_worker_that_cannot_start_leaves_the_review_failed_not_running(review_rig, passing_checks, monkeypatch):
    from types import SimpleNamespace

    from backend.app import sessions

    r = kept(review_rig, [[reply()]])

    class Refuses:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("no threads")

    monkeypatch.setattr(sessions, "threading", SimpleNamespace(
        Thread=Refuses, Event=threading.Event, Lock=threading.Lock, RLock=threading.RLock))
    refused_start = post(r)
    monkeypatch.undo()
    assert refused_start.status_code == 409 and refused_start.json()["detail"]["code"] == "review_start_failed"
    [row] = rows(review_rig.engine, db.ManualReview)
    assert (row.state, row.reason) == ("failed", "the review could not be started") and row.finished_at
    retry = post(r)  # not stuck on review_active
    assert retry.status_code == 202
    assert finish(r, retry.json()["review_id"])["state"] == "passed"
