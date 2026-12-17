"""Audit chain and guarded operator routes on disposable SQLite databases and Git repositories."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import logging

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app import audit, baselines, database as db, main
from backend.tests.test_candidates import pair, post as decide  # noqa: F401 (fixture)
from backend.tests.test_change_approval import approve, kept, merge  # noqa: F401 (fixture)
from backend.tests.test_execution_core import rig  # noqa: F401
from backend.tests.test_integration import escalated  # noqa: F401
from backend.tests.test_orchestration import HEADERS, PLAN, Scripted, fenced, send, setup  # noqa: F401 (fixture)
from backend.tests.test_review import review_rig  # noqa: F401


def append(target, subject="session", *, project_id=None, action="branch.discard", data=None):
    audit.record(target, action=action, actor="local-operator", project_id=project_id,
                 subject_type="session", subject_id=subject, data={} if data is None else data)


def entries(client, **filters):
    response = client.get("/api/audit", params=filters)
    assert response.status_code == 200, response.json()
    return response.json()


def added(client, previous, action, pid, kind, subject, data):
    newest, *older = entries(client)
    assert older == previous
    expected = dict(action=action, actor="local-operator", project_id=pid,
                    subject_type=kind, subject_id=subject, data=data)
    assert {key: newest[key] for key in expected} == expected
    assert client.get("/api/audit/verify").json() == dict(
        ok=True, rows=len(previous) + 1, first_bad_seq=None, reason=None)
    return [newest, *older]


@pytest.fixture
def migrated(empty_engine):
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = empty_engine
    command.upgrade(config, "q630")
    assert not inspect(empty_engine).has_table("audit_log")
    command.upgrade(config, "r640")
    return empty_engine, config


def test_chain_links_and_matches_canonical_hash_after_reopen(schema_engine):
    for seq in range(1, 4):
        append(schema_engine, str(seq), data={"z": seq, "a": {"y": "café", "x": 1}})
    schema_engine.dispose()
    client = TestClient(main.create(schema_engine, {}), base_url="http://localhost", headers=HEADERS)
    rows = entries(client)
    assert [row["seq"] for row in rows] == [3, 2, 1]
    previous = "0" * 64
    for entry in reversed(rows):
        assert entry["prev_hash"] == previous
        assert entry["created_at"].endswith("+00:00")
        payload = {key: value for key, value in entry.items() if key not in {"id", "hash"}}
        previous = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        assert entry["hash"] == previous
    assert audit.verify(schema_engine) == dict(ok=True, rows=3, first_bad_seq=None, reason=None)


def test_session_append_rolls_back_with_the_action(schema_engine):
    with Session(schema_engine) as session:
        session.add(db.Project(name="Synthetic", path="synthetic"))
        session.flush()
        append(session)
        append(session)
        assert session.scalars(select(db.AuditLog.seq).order_by(db.AuditLog.seq)).all() == [1, 2]
        session.rollback()
    assert audit.verify(schema_engine) == dict(ok=True, rows=0, first_bad_seq=None, reason=None)
    with Session(schema_engine) as session:
        assert session.scalar(select(db.Project)) is None
    append(schema_engine)
    with Session(schema_engine) as session:
        assert session.scalar(select(db.AuditLog.seq)) == 1


def test_migration_blocks_updates_and_deletes_then_downgrades(migrated):
    engine, config = migrated
    assert {field["name"] for field in inspect(engine).get_columns("audit_log")} == {
        "id", "created_at", "seq", "project_id", "actor", "action", "subject_type", "subject_id",
        "data", "prev_hash", "hash",
    }
    append(engine)
    for sql in ("UPDATE audit_log SET data = '{}' WHERE seq = 1", "DELETE FROM audit_log WHERE seq = 1"):
        with pytest.raises(IntegrityError, match="append-only"), engine.begin() as conn:
            conn.execute(text(sql))
    assert audit.verify(engine) == dict(ok=True, rows=1, first_bad_seq=None, reason=None)
    command.downgrade(config, "q630")
    assert not inspect(engine).has_table("audit_log")
    command.upgrade(config, "r640")
    assert audit.verify(engine) == dict(ok=True, rows=0, first_bad_seq=None, reason=None)


@pytest.mark.parametrize(("replacement", "reason"), [("{}", "hash_mismatch"), ("{", "invalid_payload")])
def test_verification_reports_first_tampered_row(migrated, replacement, reason):
    engine, _ = migrated
    for ordinal in range(3):
        append(engine, str(ordinal), data={"ordinal": ordinal})
    with engine.begin() as conn:
        conn.execute(text("DROP TRIGGER audit_log_no_update"))
        conn.execute(text("UPDATE audit_log SET data = :replacement WHERE seq = 2"), {"replacement": replacement})
    assert audit.verify(engine) == dict(ok=False, rows=3, first_bad_seq=2, reason=reason)


@pytest.mark.parametrize(("statements", "row_count", "first_bad_seq", "reason"), [
    pytest.param(("DELETE FROM audit_log WHERE seq = 2",), 2, 3, "sequence_gap", id="deleted-middle"),
    pytest.param((
        "UPDATE audit_log SET seq = 4 WHERE seq = 2",
        "UPDATE audit_log SET seq = 2 WHERE seq = 3",
        "UPDATE audit_log SET seq = 3 WHERE seq = 4",
    ), 3, 2, "previous_hash_mismatch", id="swapped-sequences"),
    pytest.param(("UPDATE audit_log SET actor = 'other-operator' WHERE seq = 2",),
                 3, 2, "hash_mismatch", id="changed-actor"),
    pytest.param(("UPDATE audit_log SET created_at = '2000-01-01 00:00:00' WHERE seq = 2",),
                 3, 2, "hash_mismatch", id="changed-created-at"),
    pytest.param((f"""
        INSERT INTO audit_log
            (id, created_at, seq, project_id, actor, action, subject_type, subject_id, data, prev_hash, hash)
        SELECT 'forged-id', created_at, seq + 1, project_id, actor, action, subject_type,
               subject_id, data, hash, '{audit.GENESIS}'
        FROM audit_log WHERE seq = 3
    """,), 4, 4, "hash_mismatch", id="forged-tail"),
])
def test_verification_reports_chain_tampering(migrated, statements, row_count, first_bad_seq, reason):
    engine, _ = migrated
    for ordinal in range(3):
        append(engine, str(ordinal))
    with engine.begin() as conn:
        conn.execute(text("DROP TRIGGER audit_log_no_update"))
        conn.execute(text("DROP TRIGGER audit_log_no_delete"))
        for statement in statements:
            conn.execute(text(statement))
    # A deleted middle entry is reported at the first surviving row after the gap.
    assert audit.verify(engine) == dict(ok=False, rows=row_count, first_bad_seq=first_bad_seq, reason=reason)


def test_concurrent_engine_and_session_appends_are_gapless(schema_engine):
    def write(ordinal):
        if ordinal % 2:
            append(schema_engine, str(ordinal))
        else:
            with Session(schema_engine) as session, session.begin():
                session.add(db.Project(name="Synthetic", path=f"synthetic-{ordinal}"))
                session.flush()
                append(session, str(ordinal))

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write, range(24)))
    with Session(schema_engine) as session:
        rows = session.scalars(select(db.AuditLog).order_by(db.AuditLog.seq)).all()
        assert [row.seq for row in rows] == list(range(1, 25))
        assert {row.subject_id for row in rows} == {str(i) for i in range(24)}
    assert audit.verify(schema_engine) == dict(ok=True, rows=24, first_bad_seq=None, reason=None)


def test_nested_credentials_are_redacted_before_hashing(schema_engine):
    synthetic = "ghp_" + "x" * 24
    append(schema_engine, data={"outer": [synthetic, {"password": "synthetic-password", "status": "held"}]})
    with Session(schema_engine) as session:
        data = session.scalar(select(db.AuditLog.data))
    assert data == {"outer": ["[redacted]", {"password": "[redacted]", "status": "held"}]}
    assert audit.verify(schema_engine)["ok"]


def test_listing_filters_pages_limit_and_guard(schema_engine):
    append(schema_engine, project_id="alpha")
    append(schema_engine, project_id="beta")
    append(schema_engine, project_id="alpha", action="branch.merge")
    append(schema_engine, project_id="alpha")
    client = TestClient(main.create(schema_engine, {}), base_url="http://localhost")
    for path in ("/api/audit", "/api/audit/verify"):
        assert client.get(path).status_code == 403
        assert client.get(path, headers={**HEADERS, "origin": "http://example.test"}).status_code == 403
    client.headers.update(HEADERS)
    assert [r["seq"] for r in entries(client, project_id="alpha", limit=2)] == [4, 3]
    assert [r["seq"] for r in entries(client, project_id="alpha", action="branch.discard")] == [4, 1]
    assert [r["seq"] for r in entries(client, project_id="alpha", action="branch.discard",
                                      before_seq=4, limit=500)] == [1]
    assert client.get("/api/audit?limit=501").status_code == 422
    assert client.get("/api/audit?limit=0").status_code == 422


def test_change_approval_revocation_and_merge_audit_rows(kept):
    r = kept()
    client, pid, sid = r["client"], r["pid"], r["sid"]
    previous = entries(client)
    assert merge(r).status_code == 409
    assert approve(r, patch="0" * 64).status_code == 409
    assert entries(client) == previous

    binding = r["view"]()["approval"]
    approval_data = dict(patch_sha256=binding["patch_sha256"], revision=binding["revision"], outcome="approved")
    response = approve(r)
    assert response.status_code == 200 and "audit_record_failed" not in response.json()
    previous = added(client, previous, "change.approve", pid, "session", sid, approval_data)
    response = client.post(f"{r['base']}/approval/revoke")
    assert response.status_code == 200 and response.json()["revoked"] == 1
    previous = added(client, previous, "change.revoke", pid, "session", sid, dict(revoked=1))
    assert approve(r).status_code == 200
    previous = added(client, previous, "change.approve", pid, "session", sid, approval_data)
    response = merge(r)
    assert response.status_code == 200 and response.json()["merged"]
    result = response.json()
    assert "audit_record_failed" not in result
    added(client, previous, "branch.merge", pid, "session", sid,
          dict(outcome="merged", commit=result["commit"], revision=result["revision"],
               integration_id=result["integration_id"]))


def fail_audit_record(*args, **kwargs):
    raise RuntimeError("synthetic storage failure")


def test_merge_succeeds_and_schedules_validation_when_audit_fails(kept, monkeypatch, caplog):
    r = kept()
    client = r["client"]
    assert approve(r).status_code == 200
    previous = entries(client)
    scheduled = []

    def validate_later(integration_id, spec):
        scheduled.append((integration_id, spec))

    monkeypatch.setattr(client.app.state.integrations, "validate_later", validate_later)
    monkeypatch.setattr(audit, "record", fail_audit_record)
    response = merge(r)
    assert response.status_code == 200
    result = response.json()
    assert result["merged"] is True
    assert result["audit_record_failed"] is True
    assert result["integration_id"]
    assert scheduled == [(result["integration_id"], client.app.state.active[r["pid"]])]
    assert entries(client) == previous
    assert ("backend.app.branches", logging.ERROR,
            f"audit record failed after commit: action=branch.merge project_id={r['pid']} "
            f"subject_id={r['sid']} (RuntimeError)") in caplog.record_tuples
    assert "synthetic storage failure" not in caplog.text


def test_approval_succeeds_when_audit_fails(kept, monkeypatch):
    r = kept()
    previous = entries(r["client"])
    monkeypatch.setattr(audit, "record", fail_audit_record)
    response = approve(r)
    assert response.status_code == 200
    assert response.json()["state"] == "approved"
    assert response.json()["audit_record_failed"] is True
    assert r["view"]()["approval"]["state"] == "approved"
    assert entries(r["client"]) == previous


def test_noop_revoke_writes_no_audit_row(kept):
    r = kept()
    client = r["client"]
    previous = entries(client)
    response = client.post(f"{r['base']}/approval/revoke")
    assert response.status_code == 200
    assert response.json() == dict(session_id=r["sid"], revoked=0)
    assert entries(client) == previous


def test_branch_discard_writes_one_audit_row(kept):
    r = kept()
    client = r["client"]
    previous = entries(client)
    assert client.post(f"{r['base']}/discard").status_code == 200
    added(client, previous, "branch.discard", r["pid"], "session", r["sid"], dict(outcome="discarded"))


@pytest.mark.parametrize("action", ["discard", "approval/revoke"])
def test_unknown_session_branch_action_writes_no_audit_row(kept, action):
    r = kept()
    client = r["client"]
    previous = entries(client)
    response = client.post(f"/api/projects/{r['pid']}/sessions/unknown-session/{action}")
    assert response.status_code == 409
    assert entries(client) == previous


def test_candidate_decision_audit_is_idempotent(pair):
    previous = entries(pair.client)
    winner, loser = pair.mock, pair.codex
    assert decide(pair, winner, loser).status_code == 200
    with Session(pair.rig.engine) as session:
        decision_id = session.scalar(select(db.CandidateDecision.id))
    after = added(pair.client, previous, "candidate.decide", pair.pid, "candidate_decision", decision_id,
                  dict(winner_execution_id=winner.execution, loser_execution_id=loser.execution,
                       winner_revision=winner.revision, loser_revision=loser.revision, outcome="discarded"))
    assert decide(pair, winner, loser).status_code == 200
    assert entries(pair.client) == after


def test_stale_candidate_decision_writes_no_audit_row(pair):
    previous = entries(pair.client)
    response = decide(pair, pair.mock, pair.codex, expected_winner_revision="0" * 40)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "stale_revision"
    assert entries(pair.client) == previous


def test_plan_approve_and_approve_all_each_append_once(setup):
    with setup["client"](Scripted([fenced("vf-plan", PLAN)])) as client:
        pid, = client.app.state.active
        base = f"/api/projects/{pid}/chat"
        cid = client.post(base, json={}).json()["id"]
        send(client, base, cid, "Build the taunt feature", intent="plan")
        url = f"{base}/{cid}/plan"
        plan_id = client.get(f"{base}/{cid}").json()["plan"]["id"]
        target = "taunt_rules"
        assert client.post(f"{url}/approve", json=dict(version=2, target=target)).status_code == 409
        assert not entries(client)
        assert client.post(f"{url}/approve", json=dict(version=1, target=target)).status_code == 200
        with Session(setup["engine"]) as session:
            fingerprint = session.scalar(select(db.PlanApproval.fingerprint).filter_by(plan_id=plan_id, target=target))
        previous = added(client, [], "plan.approve", pid, "plan", plan_id,
                         dict(version=1, target=target, fingerprint=fingerprint))
        assert client.post(f"{url}/approve-all", json=dict(version=1)).status_code == 200
        with Session(setup["engine"]) as session:
            fingerprint = session.scalar(select(db.PlanApproval.fingerprint).filter_by(plan_id=plan_id, target="plan"))
        added(client, previous, "plan.approve_all", pid, "plan", plan_id, dict(version=1, fingerprint=fingerprint))


def test_accept_regressions_audits_length_without_note(pair):
    with Session(pair.rig.engine) as session, session.begin():
        run = session.scalar(select(db.ValidationRun).filter_by(execution_id=pair.mock.execution))
        validation_id = run.id
        baseline = db.ValidationBaseline(project_id=pair.pid, revision=run.base_revision, profile=run.profile, checks=[])
        session.add(baseline)
        session.flush()
        baseline_id = baseline.id
        run.regression = baselines.Regression(baseline_id=baseline_id, findings=[
            baselines.Finding(check="tests", kind="slower", baseline=1, actual=3),
        ]).model_dump(mode="json")
    url = f"/api/projects/{pair.pid}/validation-runs/{validation_id}/accept-regressions"
    previous = entries(pair.client)
    note = "Slower due to added fixtures."
    assert pair.client.post(url, json=dict(note=f"  {note}  ")).status_code == 200
    after = added(pair.client, previous, "regression.accept", pair.pid, "validation_run", validation_id,
                  dict(baseline_id=baseline_id, revision=pair.mock.revision, note_length=len(note)))
    assert pair.client.post(url, json=dict(note="different note")).status_code == 200
    assert entries(pair.client) == after


def test_accept_unknown_validation_run_writes_no_audit_row(pair):
    previous = entries(pair.client)
    response = pair.client.post(f"/api/projects/{pair.pid}/validation-runs/unknown-run/accept-regressions",
                                json=dict(note="Synthetic acceptance note."))
    assert response.status_code == 404
    assert entries(pair.client) == previous


def test_escalation_resolution_audits_decision_without_note(escalated):
    r = escalated()
    client = r["client"]
    previous = entries(client)
    body = dict(decision="resume_with_note", note="Review the synthetic branch again.")
    assert client.post(r["url"], json=body).status_code == 200
    after = added(client, previous, "escalation.resolve", r["pid"], "escalation", r["esc"]["id"],
                  dict(decision="resume_with_note", outcome="resume_pending"))
    assert client.post(r["url"], json=body).status_code == 409
    assert entries(client) == after
