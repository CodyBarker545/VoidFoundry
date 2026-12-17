from datetime import datetime, timezone

from sqlalchemy.orm import Session

from backend.app import database as db
from backend.tests.test_execution_core import Fake, rig  # noqa: F401

CLAUDE = dict(input_tokens=100, output_tokens=50, cache_creation_input_tokens=10, cache_read_input_tokens=20,
              turns=1, cli_cost_usd_by_turn=[0.5])
CODEX = dict(input_tokens=1000, cached_input_tokens=400, output_tokens=200, turns=1)
ZERO = dict(input_tokens=0, output_tokens=0, turns=1)
D = lambda day: datetime(2026, 12, day, 10, tzinfo=timezone.utc)  # noqa: E731


def seed(engine, pid, other):
    """Synthetic rows across every usage source; `other` is a second project that must never show."""
    with Session(engine) as s, s.begin():
        s.add(db.Project(id=other, name="Other", path="/synthetic/other"))
        s.flush()
        for project in (pid, other):
            conv = db.Conversation(project_id=project, title="c")
            s.add(conv)
            s.flush()
            plan = db.Plan(project_id=project, conversation_id=conv.id, current_version=1)
            s.add(plan)
            s.flush()
            run = db.PlanRun(project_id=project, plan_id=plan.id, plan_version=1, state="completed",
                             selection=[], requested_by="local")
            s.add(run)
            s.flush()
            ex = db.TaskExecution(run_id=run.id, project_id=project, plan_id=plan.id, plan_version=1, task_key="t1",
                                  attempt=1, state="completed", contract={"role": "qa_engineer"}, contract_sha="x",
                                  provider="codex", model="gpt", usage=CODEX, created_at=D(3))
            s.add(ex)
            s.flush()
            mk = lambda **kw: db.AgentSession(project_id=project, mode="edit", state="ended", base_revision="b",  # noqa: E731
                                              policy_hash="p", **kw)
            task_session = mk(execution_id=ex.id, driver="task", provider="claude", model="opus", usage=CLAUDE,
                              created_at=D(4))
            human = mk(driver="human", provider="claude", model="opus", usage=ZERO, created_at=D(5))
            reviewer = mk(driver="review", provider="claude", model="opus", usage=CLAUDE, created_at=D(5))
            s.add_all([task_session, human, reviewer])
            s.flush()
            s.add_all([
                db.Message(conversation_id=conv.id, revision=1, request={}, route="chat", role="assistant",
                           meta=dict(provider="claude", model="opus", usage=CLAUDE), created_at=D(3)),
                db.Message(conversation_id=conv.id, revision=2, request={}, route="chat", role="assistant",
                           meta=dict(provider="mock", model="m", usage=None), created_at=D(3)),
                db.Message(conversation_id=conv.id, revision=3, request={}, route="chat", role="user", meta=dict(usage=CLAUDE)),
                db.AnalysisJob(project_id=project, kind="analyze", provider="codex", state="complete", usage=CODEX,
                               created_at=D(6)),
                db.ReviewRun(execution_id=ex.id, session_id=task_session.id, attempt=1, revision="r", provider="claude",
                             model="opus", same_provider=True, status="passed", seconds=1, usage=CLAUDE, created_at=D(6)),
                db.ReviewRun(execution_id=ex.id, session_id=task_session.id, attempt=2, revision="r", provider="codex",
                             model="gpt", same_provider=False, status="passed", seconds=1, usage=None),
                db.ManualReview(project_id=project, session_id=task_session.id, revision="r", provider="codex",
                                model="gpt", usage=CODEX, created_at=D(7)),
            ])


def get(client, pid, **params):
    response = client.get(f"/api/projects/{pid}/analytics/usage", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def by_key(body):
    return {r["key"]: r for r in body["rows"]}


def test_sources_totals_and_kind(rig):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        seed(rig.engine, pid, "other-project")
        body = get(client, pid, group_by="kind")
        rows = by_key(body)
        # chat: one complete message with usage, one with a provider but no usage; the user message is not a call.
        calls = {k: r["calls"] for k, r in rows.items()}
        # The task execution has a worker session, so only the session is counted; review sessions are not doubled.
        assert calls == dict(chat=2, analysis=1, session=2, review=1, manual_review=1)
        assert body["totals"]["calls"] == 7
        assert body["rows"][0]["key"] == "chat"  # most calls first, then key order
        assert [r["key"] for r in body["rows"]] == ["chat", "session", "analysis", "manual_review", "review"]


def test_none_zero_and_unavailable(rig):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        seed(rig.engine, pid, "other-project")
        rows = by_key(get(client, pid, group_by="provider"))
        # codex: analysis + manual review, both report input and cached input but no output cache write or cost.
        codex = rows["codex"]
        assert codex["calls"] == 2 and codex["uncached_input"] == 1200 and codex["cache_read"] == 800
        assert codex["output"] == 400 and codex["cache_write"] is None and codex["cli_cost_usd"] is None
        assert "cache_write" in codex["unavailable"] and "output" not in codex["unavailable"]
        # claude: two chat/review sessions report everything; the human session reports zeros (0 is a number).
        claude = rows["claude"]
        assert claude["calls"] == 4  # chat, task session, human session, review run
        assert claude["output"] == 150 and claude["uncached_input"] == 300
        assert claude["cache_write"] == 30 and "cache_write" in claude["unavailable"]  # human session lacks it
        assert claude["cli_cost_usd"] == 1.5
        # mock: one call with no usage at all.
        mock = rows["mock"]
        assert mock["calls"] == 1 and mock["output"] is None and set(mock["unavailable"]) >= {"output", "cli_cost_usd"}
        assert get(client, pid, group_by="provider")["totals"]["output"] == 550


def test_zero_is_not_none(rig):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        seed(rig.engine, pid, "other-project")
        human = by_key(get(client, pid, group_by="day", since="2026-12-05", until="2026-12-05"))["2026-12-05"]
        assert human["calls"] == 1 and human["uncached_input"] == 0 and human["output"] == 0
        assert human["cache_read"] is None and "cache_read" in human["unavailable"]


def test_each_group_by(rig):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        seed(rig.engine, pid, "other-project")
        assert set(by_key(get(client, pid, group_by="model"))) == {"opus", "gpt", "m", "unknown"}
        assert by_key(get(client, pid, group_by="role")).keys() == {"orchestrator", "analysis", "qa_engineer", "reviewer", "unknown"}
        task = by_key(get(client, pid, group_by="task"))
        assert task["t1"]["calls"] == 3 and task["unknown"]["calls"] == 4  # task session, review, manual review; the rest has no task
        day = by_key(get(client, pid, group_by="day"))
        assert set(day) == {"2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07"}
        assert day["2026-12-03"]["calls"] == 2
        assert get(client, pid)["group_by"] == "provider"
        assert client.get(f"/api/projects/{pid}/analytics/usage", params=dict(group_by="bogus")).status_code == 422


def test_since_until(rig):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        seed(rig.engine, pid, "other-project")
        body = get(client, pid, group_by="kind", since="2026-12-06", until="2026-12-07")
        assert body["since"] == "2026-12-06" and body["until"] == "2026-12-07"
        assert {r["key"]: r["calls"] for r in body["rows"]} == dict(analysis=1, review=1, manual_review=1)
        assert get(client, pid, group_by="kind", since="2026-12-07T10:00:01+00:00")["totals"]["calls"] == 0
        assert client.get(f"/api/projects/{pid}/analytics/usage", params=dict(since="nope")).status_code == 422


def test_isolation_and_unknown_project(rig):
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        before = get(client, pid, group_by="kind")["totals"]["calls"]
        seed(rig.engine, pid, "other-project")
        assert get(client, pid, group_by="kind")["totals"]["calls"] == before + 7
        assert client.get("/api/projects/other-project/analytics/usage").status_code == 404
        assert client.get("/api/projects/missing/analytics/usage").status_code == 404
        assert client.get(f"/api/projects/{pid}/analytics/usage", headers={"X-Void-Foundry": "bad"}).status_code == 403


def test_row_cap_and_order(rig, monkeypatch):
    from backend.app import analytics
    monkeypatch.setattr(analytics, "MAX_ROWS", 3)
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        seed(rig.engine, pid, "other-project")
        body = get(client, pid, group_by="day")
        assert len(body["rows"]) == 3
        counts = [r["calls"] for r in body["rows"]]
        assert counts == sorted(counts, reverse=True)
        assert body["totals"]["calls"] >= sum(counts)  # totals cover every call, not only the capped rows
