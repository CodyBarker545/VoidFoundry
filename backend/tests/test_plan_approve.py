"""T-PLAN-APPROVE: Claude's ExitPlanMode becomes an approval card; approving it leaves Plan mode."""
import json

import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.app.adapters.claude import ClaudeAdapter, MAX_PLAN
from backend.app.adapters.mock import MockAdapter
from backend.app.execution import OPERATOR
from backend.tests.test_adapters import setup
from backend.tests.test_local import lo  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_workbench import audit_rows, create, hanging_sends, wait_for

PLAN = "# Plan\n\n1. Add the taunt tests\n2. Fix `taunt()`\n"
ASK = {"ask": "mode_change", "details": {"tool": "ExitPlanMode", "to": "ask", "plan": PLAN}}


# ---------------------------------------------------------------- the Claude adapter

def exit_plan(data, *, mode="plan", answer="allow", spoken=None, cancelled=False):
    adapter, ctx, _, _ = setup(ClaudeAdapter)
    ctx.mode = mode
    seen, sent = [], []

    def decide(kind, details):
        seen.append((kind, details))
        ctx.deny_message = spoken
        return answer

    ctx.decide, adapter.write = decide, sent.append
    if cancelled:
        ctx.cancel.set()
    adapter.permission(ctx, dict(request_id="r1", request=dict(
        subtype="can_use_tool", tool_name="ExitPlanMode", input=data, tool_use_id="toolu_1")))
    return seen[0], sent[0]["response"]["response"], ctx


def test_exit_plan_mode_is_an_approval_with_the_plan_and_allow_writes_the_input_back():
    data = {"plan": PLAN}
    (kind, details), result, _ = exit_plan(data)
    assert kind == "mode_change" and details["plan"] == PLAN
    assert details["tool"] == "ExitPlanMode" and details["to"] == "ask" and "blocked" not in details
    assert result == dict(behavior="allow", updatedInput=data)


def test_keep_planning_denies_and_tells_claude_what_the_user_said():
    spoken = "The user wants to keep planning. Stay in Plan mode and revise the plan. The user's note: add tests"
    _, result, ctx = exit_plan({"plan": PLAN}, answer="deny", spoken=spoken)
    assert result == dict(behavior="deny", message=spoken) and ctx.deny_message is None
    _, result, _ = exit_plan({"plan": PLAN}, answer="deny")  # no spoken reason: the platform default
    assert result["behavior"] == "deny" and result["message"] == "Denied by platform policy"


def test_a_cancelled_session_or_one_outside_plan_mode_denies_even_after_allow():
    (_, details), result, _ = exit_plan({"plan": PLAN}, cancelled=True)
    assert result["behavior"] == "deny" and details["blocked"]
    (_, details), result, _ = exit_plan({"plan": PLAN}, mode="ask")
    assert result["behavior"] == "deny" and "Plan mode" in details["blocked"]


@pytest.mark.parametrize("data", [{}, {"plan": "  "}, {"plan": 7}, {"plan": "x" * (MAX_PLAN + 1)}])
def test_an_empty_odd_or_oversized_plan_is_refused_with_a_reason(data):
    (_, details), result, _ = exit_plan(data)
    assert result["behavior"] == "deny" and details["blocked"] and len(details["plan"]) < 100


def test_a_secret_in_the_plan_never_reaches_the_event_and_is_denied():
    secret = "sk-" + "a1B2c3D4" * 5
    (_, details), result, _ = exit_plan({"plan": f"use {secret}"})
    assert result["behavior"] == "deny" and secret not in json.dumps(details)
    assert details["plan"] == "[withheld: looks like a secret]"


def test_enter_plan_mode_keeps_its_current_behaviour_denied():
    adapter, ctx, _, _ = setup(ClaudeAdapter)
    seen, sent = [], []
    ctx.decide, adapter.write = lambda kind, details: seen.append(kind) or "allow", sent.append
    adapter.permission(ctx, dict(request_id="r1", request=dict(
        subtype="can_use_tool", tool_name="EnterPlanMode", input={}, tool_use_id="toolu_1")))
    assert seen == ["mode_change"] and sent[0]["response"]["response"]["behavior"] == "deny"


# ---------------------------------------------------------------- the session manager

def planning(lo, monkeypatch, ceiling="ask"):  # noqa: F811
    spec = lo.make(mode_ceiling=ceiling)

    class Scripted(MockAdapter):
        script = ()

        def __init__(self):
            super().__init__(self.script)

    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    monkeypatch.setenv("VF_SCHEDULER", "0")
    monkeypatch.setattr(main, "catalog", lambda: [spec])
    app = main.create(lo.engine, {}, adapters={"mock": Scripted}, local_worker=lo.local)
    return app, Scripted


def run_card(app, adapter, answer, ceiling_note=None, lo=None):
    """Start a Plan-mode session whose turn asks to leave Plan mode; answer the card; return the facts."""
    adapter.script = [[ASK]]
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as client:
        base = f"/api/projects/{lo.pid}/sessions"
        url, _ = create(client, base, mode="plan")
        with hanging_sends(client, [url]) as (pool, sends):
            sending = pool.submit(client.post, url + "/messages", json={"text": "Plan it"})
            sends.append(sending)
            card = wait_for(lambda: next((e["data"] for e in client.get(url + "/events").json()["events"]
                                          if e["kind"] == "approval.requested"), None))
            reply = client.post(url + "/approvals/" + card["request_id"], json=answer)
            outcome = sending.result(timeout=10).json()["outcome"]
        events = client.get(url + "/events").json()["events"]
        session = client.get(url).json()
        return dict(card=card, reply=reply, events=events, session=session, outcome=outcome,
                    audit=audit_rows(client, "workbench.plan_approved"))


def test_approve_leaves_plan_mode_records_the_switch_and_audits_it(lo, monkeypatch):
    app, adapter = planning(lo, monkeypatch)
    got = run_card(app, adapter, {"decision": "allow"}, lo=lo)
    assert got["card"]["kind"] == "mode_change" and got["card"]["details"]["plan"] == PLAN
    assert "blocked" not in got["card"]["details"] and got["outcome"] == "completed"
    assert got["session"]["mode"] == "ask"
    kinds = [e["kind"] for e in got["events"]]
    assert kinds.index("approval.resolved") < kinds.index("settings.changed")
    [resolved] = [e["data"] for e in got["events"] if e["kind"] == "approval.resolved"]
    assert (resolved["decision"], resolved["decided_by"]) == ("allow", OPERATOR)
    [changed] = [e["data"] for e in got["events"] if e["kind"] == "settings.changed"]
    assert changed["mode"] == "ask"
    [row] = got["audit"]
    assert row["actor"] == OPERATOR and row["data"]["mode"] == "ask" and PLAN not in json.dumps(row)


def test_keep_planning_stays_in_plan_mode(lo, monkeypatch):
    app, adapter = planning(lo, monkeypatch)
    got = run_card(app, adapter, {"decision": "deny", "note": "also cover the edge cases"}, lo=lo)
    assert got["session"]["mode"] == "plan" and got["audit"] == []
    assert not [e for e in got["events"] if e["kind"] == "settings.changed"]
    [resolved] = [e["data"] for e in got["events"] if e["kind"] == "approval.resolved"]
    assert resolved["decision"] == "deny" and "edge cases" not in json.dumps(got["events"])


def test_a_policy_that_forbids_leaving_plan_mode_shows_the_reason_and_refuses_approve(lo, monkeypatch):
    app, adapter = planning(lo, monkeypatch, ceiling="plan")
    got = run_card(app, adapter, {"decision": "allow"}, lo=lo)
    assert "operator ceiling" in got["card"]["details"]["blocked"]
    assert got["session"]["mode"] == "plan" and got["audit"] == []
    [resolved] = [e["data"] for e in got["events"] if e["kind"] == "approval.resolved"]
    assert resolved["decision"] == "deny" and resolved["decided_by"] == "platform"
    assert not [e for e in got["events"] if e["kind"] == "settings.changed"]


def test_allow_for_session_on_a_plan_is_a_single_approval_and_a_secret_note_is_refused(lo, monkeypatch):
    app, adapter = planning(lo, monkeypatch)
    adapter.script = [[ASK]]
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as client:
        url, _ = create(client, f"/api/projects/{lo.pid}/sessions", mode="plan")
        with hanging_sends(client, [url]) as (pool, sends):
            sends.append(pool.submit(client.post, url + "/messages", json={"text": "Plan it"}))
            card = wait_for(lambda: next((e["data"] for e in client.get(url + "/events").json()["events"]
                                          if e["kind"] == "approval.requested"), None))
            secret = "sk-" + "a1B2c3D4" * 5
            assert client.post(url + "/approvals/" + card["request_id"],
                               json={"decision": "deny", "note": secret}).status_code == 422
            assert client.post(url + "/approvals/" + card["request_id"],
                               json={"decision": "allow_session"}).status_code == 200
            sends[0].result(timeout=10)
        assert client.get(url).json()["mode"] == "ask"
