"""T-PLAN-APPROVE: Claude's ExitPlanMode becomes an approval card; approving it leaves Plan mode."""
import base64
import json
import queue
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import audit, main
from backend.app.adapters.claude import ClaudeAdapter, MAX_PLAN
from backend.app.adapters.mock import MockAdapter
from backend.app.adapters.wire import ModeMismatch
from backend.app.execution import OPERATOR
from backend.app.sessions import SessionManager
from backend.tests.test_adapters import setup
from backend.tests.test_attachments import image_bytes
from backend.tests.test_local import lo  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_workbench import Budget, audit_rows, create, hanging_sends, wait_for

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


# ---------------------------------------------------------------- delivery (T-PLAN-DELIVERY)
# The real ClaudeAdapter against a synthetic CLI process: what the session records must follow what
# was actually written to that process and what it reports afterwards. No CLI and no model runs.

class FakeCli:
    """Plays: init, ExitPlanMode request, then (after an allow) an Edit request and the result."""

    def __init__(self, argv, plan_write="ok", after_allow=None, init_modes=("plan", "default")):
        self.session = argv[argv.index("--session-id") + 1]
        self.plan_write, self.after_allow, self.init_modes = plan_write, after_allow, list(init_modes)
        self.queue, self.sent, self.exit, self.turns, self.root = queue.Queue(), [], None, 0, ""

    def push(self, **msg):
        self.queue.put(json.dumps(msg))

    def ask(self, key, tool, data):
        self.push(type="control_request", request_id=key, request=dict(
            subtype="can_use_tool", tool_name=tool, input=data, tool_use_id="toolu_" + key))

    def done(self):
        self.push(type="result", subtype="success", is_error=False, session_id=self.session, stop_reason="end_turn")

    def send(self, line):
        msg = json.loads(line)
        self.sent.append(msg)
        if msg["type"] == "control_request":
            self.push(type="control_response", response=dict(
                subtype="success", request_id=msg["request_id"], response={}))
            if msg["request"]["subtype"] == "interrupt":
                self.done()
        elif msg["type"] == "user":
            mode = self.init_modes[min(self.turns, len(self.init_modes) - 1)]
            self.turns += 1
            self.push(type="system", subtype="init", session_id=self.session, permissionMode=mode)
            if self.turns == 1:
                self.ask("plan", "ExitPlanMode", {"plan": PLAN})
            else:
                self.done()
        elif msg["response"]["request_id"] == "plan" and msg["response"]["response"]["behavior"] == "allow":
            if self.plan_write == "error":
                raise BrokenPipeError("synthetic")
            if self.plan_write == "dies":
                self.exit = 1
                self.queue.put(None)
                return
            for reported in self.after_allow or ():
                self.push(type="system", subtype="status", status=None, permissionMode=reported,
                          session_id=self.session)
            self.ask("edit", "Edit", {"file_path": self.root + "/src/taunt.py"})
        else:
            self.done()

    def lines(self, cancel, deadline):
        while True:
            if cancel.is_set():
                raise InterruptedError
            if time.monotonic() > deadline:
                raise TimeoutError
            try:
                line = self.queue.get(timeout=0.02)
            except queue.Empty:
                continue
            if line is None:
                return
            yield line

    def answers(self):
        return {m["response"]["request_id"]: m["response"]["response"]["behavior"]
                for m in self.sent if m["type"] == "control_response"}

    def poll(self):
        return self.exit

    def finish(self):
        return self.exit or 0

    def kill(self):
        pass


class SyntheticClaude(ClaudeAdapter):
    real = False  # no model behind it, so no call budget is spent


@contextmanager
def claude_session(lo, monkeypatch, ceiling="ask", **cli):  # noqa: F811
    """A Plan-mode session whose first turn is waiting on the plan card."""
    planning(lo, monkeypatch, ceiling=ceiling)  # the environment and the catalog
    app = main.create(lo.engine, {}, adapters={"mock": SyntheticClaude}, local_worker=lo.local)
    made = []

    def spawn(ref, argv):
        made.append(FakeCli(argv, **cli))
        made[-1].root = ref.path.replace("\\", "/")
        return made[-1]

    monkeypatch.setattr(lo.local, "spawn", spawn)
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as client:
        url, _ = create(client, f"/api/projects/{lo.pid}/sessions", mode="plan")
        with hanging_sends(client, [url]) as (pool, sends):
            sends.append(pool.submit(client.post, url + "/messages", json={"text": "Plan it"}))
            card = wait_card(client, url, "mode_change")
            yield Card(client, url, made[0], sends[0], card)


def wait_card(client, url, kind):
    return wait_for(lambda: next((e["data"] for e in client.get(url + "/events").json()["events"]
                                  if e["kind"] == "approval.requested" and e["data"]["kind"] == kind), None))


@dataclass
class Card:
    client: TestClient
    url: str
    cli: FakeCli
    sending: object
    request: dict

    def answer(self, request=None):
        key = (request or self.request)["request_id"]
        assert self.client.post(self.url + "/approvals/" + key, json={"decision": "allow"}).status_code == 200

    def outcome(self):
        return self.sending.result(timeout=10).json()["outcome"]

    def events(self, kind):
        return [e["data"] for e in self.client.get(self.url + "/events").json()["events"] if e["kind"] == kind]

    def mode(self):
        return self.client.get(self.url).json()["mode"]

    def again(self):
        return self.client.post(self.url + "/messages", json={"text": "Next"})


def assert_not_applied(card, reason):
    assert card.mode() == "plan" and card.events("settings.changed") == []
    assert audit_rows(card.client, "workbench.plan_approved") == []
    [row] = audit_rows(card.client, "workbench.plan_approve_failed")
    assert row["data"]["mode"] == "plan" and row["data"]["reason"] == reason and PLAN not in json.dumps(row)
    assert "plan_approve_failed" in [w["code"] for w in card.events("session.warning")]


def assert_refused_next_turn(card):
    turns = card.cli.turns
    reply = card.again()
    assert reply.status_code >= 400 and "End this session" in reply.text and card.cli.turns == turns


@pytest.mark.parametrize("after_allow", [("default",), ("plan", "default")], ids=["new-mode", "queued-old-first"])
def test_a_delivered_approval_ends_in_ask_and_the_very_next_edit_is_eligible(lo, monkeypatch, after_allow):  # noqa: F811
    with claude_session(lo, monkeypatch, after_allow=after_allow) as card:
        card.answer()
        edit = wait_card(card.client, card.url, "file_change")
        assert card.mode() == "ask"  # applied before the CLI's next request was read
        card.answer(edit)
        assert card.outcome() == "completed" and card.cli.answers() == {"plan": "allow", "edit": "allow"}
        kinds = [e["kind"] for e in card.client.get(card.url + "/events").json()["events"]]
        assert kinds.index("approval.resolved") < kinds.index("settings.changed")
        assert len(audit_rows(card.client, "workbench.plan_approved")) == 1
        assert card.again().json()["outcome"] == "completed"


@pytest.mark.parametrize("plan_write", ["error", "dies"])
def test_an_allow_that_never_reaches_the_cli_leaves_plan_and_stops_the_session(lo, monkeypatch, plan_write):  # noqa: F811
    with claude_session(lo, monkeypatch, plan_write=plan_write) as card:
        card.answer()
        assert card.outcome() == "failed"
        assert_not_applied(card, "delivery_unknown")
        assert_refused_next_turn(card)


def test_a_cancel_between_the_decision_and_the_write_leaves_plan(lo, monkeypatch):  # noqa: F811
    decide = SessionManager._decide

    def cancel_after(manager, sid, kind, details):
        decision = decide(manager, sid, kind, details)
        manager.live[sid].ctx.cancel.set()
        return decision

    monkeypatch.setattr(SessionManager, "_decide", cancel_after)
    with claude_session(lo, monkeypatch) as card:
        card.answer()
        assert card.outcome() == "interrupted" and card.cli.answers() == {"plan": "deny"}
        assert_not_applied(card, "cancelled")


@pytest.mark.parametrize("cli", [dict(after_allow=("default", "plan")), dict(after_allow=("acceptEdits",)),
                                 dict(init_modes=("plan", "plan"))], ids=["status", "wider", "next-init"])
def test_a_cli_that_reports_another_mode_stops_the_session(lo, monkeypatch, cli):  # noqa: F811
    with claude_session(lo, monkeypatch, **cli) as card:
        card.answer()
        if "init_modes" in cli:
            card.answer(wait_card(card.client, card.url, "file_change"))
            assert card.outcome() == "completed"
            assert card.again().json()["outcome"] == "failed"
        else:
            assert card.outcome() == "failed"
        assert card.events("turn.failed")[-1]["error"] == "mode_mismatch"
        assert "mode_mismatch" in [w["code"] for w in card.events("session.warning")]
        assert len(audit_rows(card.client, "workbench.mode_mismatch")) == 1
        assert_refused_next_turn(card)


def test_a_ceiling_lowered_to_plan_while_the_card_is_open_refuses_approve(lo, monkeypatch):  # noqa: F811
    with claude_session(lo, monkeypatch) as card:
        card.client.app.state.active[lo.pid] = lo.make(mode_ceiling="plan")
        card.answer()
        assert card.outcome() == "completed" and card.cli.answers()["plan"] == "deny"
        [resolved] = card.events("approval.resolved")
        assert resolved["decided_by"] == "platform" and "operator ceiling" in resolved["reason"]
        assert card.mode() == "plan"


def test_an_approval_takes_the_current_policy_so_the_next_turn_is_accepted(lo, monkeypatch):  # noqa: F811
    with claude_session(lo, monkeypatch, ceiling="auto") as card:
        card.client.app.state.active[lo.pid] = lo.make(mode_ceiling="ask")
        card.answer()
        card.answer(wait_card(card.client, card.url, "file_change"))
        assert card.outcome() == "completed" and card.mode() == "ask"
        reply = card.again()
        assert reply.status_code == 200 and reply.json()["outcome"] == "completed", reply.text


def test_a_delivered_allow_that_cannot_be_recorded_stops_the_session(lo, monkeypatch):  # noqa: F811
    record = audit.record

    def failing(s, *, action, **kwargs):
        if action == "workbench.plan_approved":
            raise RuntimeError("synthetic storage failure")
        return record(s, action=action, **kwargs)

    monkeypatch.setattr(audit, "record", failing)
    with claude_session(lo, monkeypatch) as card:
        card.answer()
        assert card.outcome() == "failed" and card.mode() == "plan"
        assert card.events("settings.changed") == []
        assert_refused_next_turn(card)


# ---------------------------------------------------------------- mode reports (T-REVIEW3)

class OverLimitCli(FakeCli):
    """Calls more tools than the cap allows, then reports another mode while being interrupted."""

    def send(self, line):
        msg = json.loads(line)
        self.sent.append(msg)
        if msg["type"] == "user":
            self.turns += 1
            self.push(type="assistant", session_id=self.session, message=dict(content=[
                dict(type="tool_use", id=f"toolu_{n}", name="Read", input={"file_path": "a"}) for n in range(3)]))
        else:
            self.push(type="control_response", response=dict(
                subtype="success", request_id=msg["request_id"], response={}))
            if msg["request"]["subtype"] == "interrupt":
                self.push(type="system", subtype="status", status=None, permissionMode="bypassPermissions",
                          session_id=self.session)


def test_a_mode_mismatch_while_settling_at_the_tool_call_limit_stops_the_session(lo, monkeypatch):  # noqa: F811
    planning(lo, monkeypatch)
    spec = lo.make(mode_ceiling="ask", max_tool_calls=2)
    monkeypatch.setattr(main, "catalog", lambda: [spec])
    app = main.create(lo.engine, {}, adapters={"mock": ClaudeAdapter}, local_worker=lo.local)
    made = []
    monkeypatch.setattr(lo.local, "spawn", lambda ref, argv: made.append(OverLimitCli(argv)) or made[-1])
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as client:
        url, row = create(client, f"/api/projects/{lo.pid}/sessions")
        manager, sid = client.app.state.sessions, row["id"]
        monkeypatch.setattr(manager, "budget", Budget(3))
        assert client.post(url + "/messages", json={"text": "Go"}).json()["outcome"] == "failed"
        events = client.get(url + "/events").json()["events"]
        assert [e["data"]["error"] for e in events if e["kind"] == "turn.failed"] == ["tool_call_limit"]
        assert [e["data"]["code"] for e in events if e["kind"] == "session.warning"
                and e["data"]["code"] == "mode_mismatch"] == ["mode_mismatch"]
        assert len(audit_rows(client, "workbench.mode_mismatch")) == 1
        for reply in (client.post(url + "/messages", json={"text": "Next"}),
                      client.patch(url + "/settings", json={"mode": "plan"})):
            assert reply.status_code == 409 and reply.json()["detail"]["code"] == "settings_sync", reply.text
        assert manager.budget.units == 2 and manager.row(sid).turns == 1 and made[0].turns == 1 == len(made)


def approved_then(reports, *, mode="plan"):
    """The adapter after an approved and written plan, then CLI reports in this order."""
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    ctx.mode, adapter.session, adapter.process = mode, "s", worker

    def delivery(delivered):
        assert delivered is True
        ctx.mode = "ask"

    def decide(kind, details):
        ctx.on_delivery = delivery
        return "allow"

    ctx.decide, adapter.write = decide, lambda data: None
    adapter.permission(ctx, dict(request_id="r1", request=dict(
        subtype="can_use_tool", tool_name="ExitPlanMode", input={"plan": PLAN}, tool_use_id="toolu_1")))
    for subtype, reported in reports:
        adapter.system(dict(type="system", subtype=subtype, session_id="s", permissionMode=reported), ctx)
    return adapter, ctx


@pytest.mark.parametrize("reports", [
    [("status", "plan"), ("status", "default")],
    [("init", "plan"), ("status", "plan"), ("status", "manual")],
])
def test_a_plan_report_queued_before_the_new_mode_is_accepted(reports):
    approved_then(reports)


@pytest.mark.parametrize("reports", [
    [("status", "default"), ("status", "plan")],
    [("status", "plan"), ("init", "default"), ("init", "plan")],
    [("status", "acceptEdits")],
    [("status", "plan"), ("status", "bypassPermissions")],
])
def test_after_the_new_mode_or_with_a_wider_one_it_is_a_mismatch(reports):
    with pytest.raises(ModeMismatch):
        approved_then(reports)


def status_frame(mode):
    return dict(type="system", subtype="status", status=None, permissionMode=mode)


def ack(n, **response):
    return dict(type="control_response", response=dict(subtype="success", request_id=f"vf-{n}", response=response))


def test_a_mode_status_before_the_initialize_reply_is_checked():
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    worker.incoming[:0] = [status_frame("acceptEdits")]
    with pytest.raises(ModeMismatch):
        list(adapter.start(ctx))
    assert worker.killed


def test_a_mode_change_accepts_its_own_report_and_refuses_another():
    for reported, ok in (("plan", True), ("default", True), ("acceptEdits", False)):
        adapter, ctx, worker, _ = setup(ClaudeAdapter)
        list(adapter.start(ctx))
        worker.incoming[:0] = [status_frame(reported), ack(2, mode="plan")]
        if ok:
            adapter.set_mode(ctx, "plan")
            assert ctx.mode == "plan"
            with pytest.raises(ModeMismatch):  # the change is over: only the new mode matches
                adapter.check_mode(ctx, status_frame("default"))
        else:
            with pytest.raises(ModeMismatch):
                adapter.set_mode(ctx, "plan")


def test_a_settings_mode_change_restarts_and_checks_reports_against_the_new_mode():
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    list(adapter.start(ctx))
    ctx.mode = "plan"
    worker.argv, worker.incoming = None, [status_frame("plan"), ack(2)]
    list(adapter.apply_settings(ctx, {"mode"}))
    assert worker.argv[worker.argv.index("--permission-mode") + 1] == "plan"


def test_a_transport_lost_right_after_the_plan_write_is_unknown_delivery(lo, monkeypatch):  # noqa: F811
    write = SyntheticClaude.write

    def lose(adapter, data):
        write(adapter, data)
        response = data.get("response", {})
        if response.get("request_id") == "plan":
            adapter.process = None

    monkeypatch.setattr(SyntheticClaude, "write", lose)
    with claude_session(lo, monkeypatch) as card:
        card.answer()
        assert card.outcome() == "failed" and card.cli.answers() == {"plan": "allow"}
        assert_not_applied(card, "delivery_unknown")
        assert_refused_next_turn(card)


# ---------------------------------------------------------------- contradicted approval (T-REVIEW4)

def mode_status(mode, session="s"):
    return dict(type="system", subtype="status", status=None, permissionMode=mode, session_id=session)


def edit_request(key="r2"):
    return dict(request_id=key, request=dict(subtype="can_use_tool", tool_name="Edit",
                                             input={"file_path": "a.py"}, tool_use_id="toolu_2"))


def approved_cli(lo, monkeypatch, after_allow, *, ending="success", edit=True):  # noqa: F811
    """A CLI that reports `after_allow` once the plan is allowed, then edits and/or ends the turn."""
    class Contradicting(FakeCli):
        def send(self, line):
            msg = json.loads(line)
            if (msg["type"] == "control_response" and msg["response"]["request_id"] == "plan"
                    and msg["response"]["response"]["behavior"] == "allow" and not edit):
                self.sent.append(msg)
                for reported in after_allow:
                    self.push(type="system", subtype="status", status=None, permissionMode=reported,
                              session_id=self.session)
                if ending == "interrupted":
                    return  # the result follows the operator's interrupt
                self.push(type="result", subtype=ending, is_error=ending != "success", session_id=self.session,
                          stop_reason="end_turn")
                return
            super().send(line)

    monkeypatch.setitem(globals(), "FakeCli", Contradicting)  # claude_session builds its CLI from this name
    return claude_session(lo, monkeypatch, after_allow=after_allow)


def assert_quarantined(card):
    assert card.outcome() == "failed"
    assert card.events("turn.failed")[-1]["error"] == "mode_mismatch"
    assert card.events("turn.completed") == [] and card.events("turn.interrupted") == []
    assert len(audit_rows(card.client, "workbench.mode_mismatch")) == 1
    turns = card.cli.turns
    for reply in (card.again(), card.client.patch(card.url + "/settings", json={"mode": "plan"})):
        assert reply.status_code == 409 and reply.json()["detail"]["code"] == "settings_sync", reply.text
    assert card.cli.turns == turns


@pytest.mark.parametrize("ending", ["success", "error_during_execution", "interrupted"])
def test_a_plan_report_that_is_never_contradicted_stops_the_session(lo, monkeypatch, ending):  # noqa: F811
    with approved_cli(lo, monkeypatch, ("plan",), ending=ending, edit=False) as card:
        manager = card.client.app.state.sessions
        budget = Budget(3)
        monkeypatch.setattr(manager, "budget", budget)
        card.answer()
        if ending == "interrupted":
            wait_for(lambda: card.events("settings.changed"))
            assert card.client.post(card.url + "/interrupt").status_code == 200
        assert_quarantined(card)
        assert budget.units == 3


def test_a_request_after_an_unresolved_plan_report_is_never_asked(lo, monkeypatch):  # noqa: F811
    with approved_cli(lo, monkeypatch, ("plan",)) as card:
        card.answer()
        assert_quarantined(card)
        assert [e["kind"] for e in card.events("approval.requested")] == ["mode_change"]
        assert "edit" not in card.cli.answers()


@pytest.mark.parametrize("after_allow", [("plan", "default"), ("plan", "manual"), ()])
def test_a_resolved_or_absent_report_stays_healthy(lo, monkeypatch, after_allow):  # noqa: F811
    edit = "default" in after_allow
    with approved_cli(lo, monkeypatch, after_allow, edit=edit) as card:
        card.answer()
        if edit:
            card.answer(wait_card(card.client, card.url, "file_change"))
        assert card.outcome() == "completed" and card.mode() == "ask"
        assert card.again().json()["outcome"] == "completed"


def test_an_unresolved_plan_report_refuses_a_request_before_any_decision():
    adapter, ctx = approved_then([("status", "plan")])
    asked = []
    ctx.decide = lambda kind, details: asked.append(kind) or "allow"
    with pytest.raises(ModeMismatch):
        adapter.permission(ctx, edit_request())
    assert asked == []


@pytest.mark.parametrize("frame", ["before-initialize", "before-mode-reply"])
def test_a_status_of_another_session_neither_passes_nor_fails_the_mode_check(frame):
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    foreign = mode_status("bypassPermissions", "00000000-0000-4000-8000-00000000ffff")
    if frame == "before-initialize":
        worker.incoming[:0] = [foreign]
        list(adapter.start(ctx))
    else:
        list(adapter.start(ctx))
        worker.incoming[:0] = [foreign, ack(2, mode="plan")]
        adapter.set_mode(ctx, "plan")
    assert not worker.killed
    notice = adapter.system(foreign, ctx)
    assert notice.kind == "provider.other" and notice.data == {"method": "status"}


def test_a_status_of_another_session_cannot_resolve_a_plan_report():
    adapter, ctx = approved_then([("status", "plan")])
    adapter.system(mode_status("default", "another"), ctx)
    with pytest.raises(ModeMismatch):
        adapter.permission(ctx, edit_request())


@pytest.mark.parametrize("mismatch", ["ordinary", "tool-cap"])
def test_every_endpoint_of_a_quarantined_session(lo, monkeypatch, mismatch):  # noqa: F811
    planning(lo, monkeypatch)
    spec = lo.make(mode_ceiling="ask", max_tool_calls=2)
    monkeypatch.setattr(main, "catalog", lambda: [spec])
    app = main.create(lo.engine, {}, adapters={"mock": SyntheticClaude}, local_worker=lo.local)
    made = []
    over = OverLimitCli if mismatch == "tool-cap" else WrongModeCli
    monkeypatch.setattr(lo.local, "spawn", lambda ref, argv: made.append(over(argv)) or made[-1])
    image = dict(media_type="image/png", data=base64.b64encode(image_bytes()).decode("ascii"))
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as client:
        url, row = create(client, f"/api/projects/{lo.pid}/sessions")
        manager, sid = client.app.state.sessions, row["id"]
        assert client.post(url + "/messages", json={"text": "Go"}).json()["outcome"] == "failed"

        def recorded():
            events = client.get(url + "/events").json()["events"]
            return [e["kind"] for e in events], manager.live[sid].checkpoints

        before = recorded()
        assert "turn.checkpoint" in before[0] or mismatch == "tool-cap"
        refused = {"message": client.post(url + "/messages", json={"text": "Next"}),
                   "settings": client.patch(url + "/settings", json={"mode": "plan"}),
                   "attachment": client.post(url + "/attachments", json=image),
                   "rewind": client.post(url + "/rewind", json={"checkpoint": 1})}
        for name, reply in refused.items():
            assert reply.status_code == 409 and reply.json()["detail"]["code"] == "settings_sync", (name, reply.text)
        kept = client.post(url + "/end", json={"outcome": "keep"})
        assert kept.status_code == 409 and kept.json()["detail"]["code"] == "failed_turn", kept.text
        assert recorded() == before
        folder = lo.engine.url.database
        assert not list((Path(folder).resolve().parent / "attachments").glob("*"))
        assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 200
        assert client.get(url).json()["state"] == "ended"


class WrongModeCli(FakeCli):
    """Ends its turn normally after reporting a mode the session does not have."""

    def send(self, line):
        msg = json.loads(line)
        if msg["type"] != "user":
            return super().send(line)
        self.sent.append(msg)
        self.turns += 1
        self.push(type="system", subtype="status", status=None, permissionMode="bypassPermissions",
                  session_id=self.session)
