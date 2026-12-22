"""T-PUSH-APPROVE: in a human-driven local session a recognised push gets an approval card every
time and runs only on "Allow once"; everywhere else it stays refused, without a card.

Nothing here runs git push: the adapters only answer scripted permission requests."""
import json
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import execution as ex
from backend.app.adapters.acp import AcpAdapter
from backend.app.adapters.claude import PUSH_DENY, ClaudeAdapter
from backend.app.adapters.codex import CodexAdapter
from backend.app.adapters.mock import MockAdapter
from backend.app.gitsafe import head
from backend.app.plans import PlanTask
from backend.app.profiles import profiles as load_profiles
from backend.app.sessions import PLATFORM, SessionManager
from backend.tests.dirworker import DirWorker
from backend.tests.test_local import Sent, events_of, lo, local_ctx, run_git  # noqa: F401 - fixture
from backend.tests.test_runtime import approvals, task

PUSH = "git push origin main"
LONG = "git push origin " + "x" * 4000
SECRET = "git push https://x-access-token:ghp_" + "a1B2c3D4" * 5 + "@example.invalid/r.git"
OPERATOR = "local-operator"
ADAPTERS = ("claude", "codex", "acp")


def rows(engine, sid):
    with Session(engine) as s:
        return [(a.details, a.decision, a.decided_by) for a in s.scalars(
            select(db.SessionApproval).filter_by(session_id=sid).order_by(db.SessionApproval.created_at))]


def resolved(engine, sid):
    return [(e["decision"], e["reason"]) for e in events_of(engine, sid, "approval.resolved")]


def claude_ask(ctx, command, **extra):
    """True when the adapter told Claude to run the command."""
    adapter = ClaudeAdapter()
    adapter.process = Sent()
    data = dict(command=command, **extra.pop("data", {}))
    adapter.permission(ctx, dict(request_id=str(uuid.uuid4()), request=dict(
        subtype="can_use_tool", tool_name="Bash", input=data, tool_use_id="toolu_1", **extra)))
    return adapter.process.sent[-1]["response"]["response"]["behavior"] == "allow"


def codex_ask(ctx, command, **extra):
    adapter = CodexAdapter()
    adapter.process, adapter.files = Sent(), {}
    adapter.approval(ctx, 1, "item/commandExecution/requestApproval", dict(itemId="i1", command=command, **extra))
    return adapter.process.sent[-1]["result"]["decision"] == "accept"


def acp_ask(ctx, command, options=("allow_once", "reject_once"), **raw):
    adapter = AcpAdapter(argv=("agent",), version="1", mode_ids={"ask": "ask"})
    sent = []
    adapter.session, adapter.calls, adapter.send = "s1", {}, lambda **msg: sent.append(msg)
    adapter.permission(ctx, 1, dict(
        sessionId="s1", options=[dict(optionId=kind, kind=kind) for kind in options],
        toolCall=dict(toolCallId="c1", kind="execute", rawInput=dict(command=command, **raw))))
    return sent[-1]["result"]["outcome"].get("optionId") == "allow_once"


ASK = {"claude": claude_ask, "codex": codex_ask, "acp": acp_ask}


def session(lo, mode="ask"):
    m = lo.manager()
    sid = lo.human(m, mode)
    live = m.live[sid]
    live.ctx.deadline = time.monotonic() + 20
    return m, sid, live


def answered(m, sid, live, provider, command, answer):
    """One request that must wait for the operator: answer its card, return whether it may run."""
    out = []
    thread = threading.Thread(target=lambda: out.append(ASK[provider](live.ctx, command)), daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not live.pending:
        assert thread.is_alive() and time.monotonic() < deadline, "no card was shown"
        time.sleep(0.01)
    assert m.resolve(sid, next(iter(live.pending.copy())), answer)
    thread.join(5)
    return out[0]


@pytest.mark.parametrize("provider", ADAPTERS)
@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_a_human_local_push_shows_a_card_every_time(lo, provider, mode):
    m, sid, live = session(lo, mode)
    assert live.ctx.push_card is True
    assert answered(m, sid, live, provider, PUSH, "allow") is True
    assert answered(m, sid, live, provider, PUSH, "deny") is False
    assert answered(m, sid, live, provider, PUSH, "allow_session") is True
    assert not live.grants
    assert answered(m, sid, live, provider, PUSH, "deny") is False
    assert [(d["command"], d["push"], by) for d, _, by in rows(lo.engine, sid)] == [(PUSH, True, OPERATOR)] * 4
    assert resolved(lo.engine, sid)[2] == ("allow", "operator, once: a push is never allowed for the session")
    m.end(sid, "discard")


@pytest.mark.parametrize("provider", ADAPTERS)
def test_an_earlier_session_grant_never_answers_a_push(lo, provider):
    m, sid, live = session(lo)
    live.grants["command"] = {PUSH}
    assert answered(m, sid, live, provider, PUSH, "deny") is False
    m.end(sid, "discard")


@pytest.mark.parametrize("provider", ADAPTERS)
def test_a_cancel_during_the_card_stops_the_push(lo, provider):
    m, sid, live = session(lo)
    original = live.ctx.decide

    def cancelled(kind, details):
        original(kind, details)
        live.ctx.cancel.set()
        return "allow"

    live.ctx.decide = cancelled
    live.ctx.deadline = time.monotonic() + 0.2
    assert ASK[provider](live.ctx, PUSH) is False
    m.end(sid, "discard")


def refused(lo, sid, live, ran):
    """Denied by the platform and recorded, without ever waiting for the operator."""
    assert ran is False
    [(details, decision, by)] = rows(lo.engine, sid)
    assert details["push"] is True and (decision, by) == ("deny", PLATFORM)
    assert "ghp_" not in json.dumps(details) and len(details.get("command", "")) <= 4000
    return details


@pytest.mark.parametrize("provider", ADAPTERS)
@pytest.mark.parametrize("command,mode,words", [
    (PUSH, "plan", "Plan mode"), (LONG, "ask", "too long"), (SECRET, "ask", "secret")])
def test_an_ineligible_push_is_refused_without_a_card(lo, provider, command, mode, words):
    m, sid, live = session(lo, mode)
    details = refused(lo, sid, live, ASK[provider](live.ctx, command))
    assert words in details["push_refused"] and words in resolved(lo.engine, sid)[0][1]
    m.end(sid, "discard")


@pytest.mark.parametrize("ask", [
    lambda ctx: claude_ask(ctx, PUSH, data=dict(dangerouslyDisableSandbox=True)),
    lambda ctx: claude_ask(ctx, PUSH, blocked_path="/elsewhere/x"),
    lambda ctx: claude_ask(ctx, PUSH, data=dict(description="ghp_" + "a1B2c3D4" * 5)),
    lambda ctx: codex_ask(ctx, PUSH, cwd="/"),
    lambda ctx: codex_ask(ctx, PUSH, kind="writeStdin"),
    lambda ctx: codex_ask(ctx, PUSH, availableDecisions=["decline"]),
    lambda ctx: codex_ask(ctx, PUSH, additionalPermissions={"network": {"enabled": True}}),
    lambda ctx: codex_ask(ctx, PUSH, environmentId="x" * 201),
    lambda ctx: acp_ask(ctx, PUSH, cwd="/elsewhere"),
    lambda ctx: acp_ask(ctx, PUSH, extra="argument"),
    lambda ctx: acp_ask(ctx, PUSH, options=("allow_always", "reject_once")),
], ids=["claude-bypass", "claude-path", "claude-secret-input", "codex-cwd", "codex-stdin", "codex-unoffered",
        "codex-wider", "codex-environment", "acp-cwd", "acp-arguments", "acp-no-allow-once"])
def test_a_push_whose_allow_cannot_be_honoured_never_shows_a_card(lo, ask):
    m, sid, live = session(lo)
    details = refused(lo, sid, live, ask(live.ctx))
    assert details["push_refused"]
    m.end(sid, "discard")


def mock_turn(m, sid, answers):
    live = m.live[sid]
    thread = threading.Thread(target=m.send, args=(sid, "go"), daemon=True)
    thread.start()
    seen = None
    for answer in answers:
        deadline = time.monotonic() + 5
        while not (waiting := [r for r in live.pending.copy() if r != seen]):
            assert thread.is_alive() and time.monotonic() < deadline, "no card was shown"
            time.sleep(0.01)
        seen = waiting[0]
        assert m.resolve(sid, seen, answer)
    thread.join(5)
    assert not thread.is_alive()


def test_the_mock_runs_an_allowed_push_and_asks_again(lo):
    m = lo.manager([{"shell": PUSH}] * 4)
    sid = lo.human(m, "auto")
    mock_turn(m, sid, ["allow", "deny", "allow_session", "deny"])
    assert [e["status"] for e in events_of(lo.engine, sid, "tool.completed")] == ["ok", "refused", "ok", "refused"]
    assert [by for _, _, by in approvals(lo.engine, sid)] == [OPERATOR] * 4
    assert not m.live[sid].grants
    m.end(sid, "discard")


@pytest.mark.parametrize("command,mode", [(PUSH, "plan"), (LONG, "ask"), (SECRET, "auto")])
def test_the_mock_refuses_an_ineligible_push_without_a_card(lo, command, mode):
    m = lo.manager([{"shell": command}])
    sid = lo.human(m, mode)
    m.send(sid, "go")
    [(details, decision, by)] = rows(lo.engine, sid)
    assert details["push_refused"] and (decision, by) == ("deny", PLATFORM)
    assert "ghp_" not in json.dumps(details) and len(details["command"]) <= 4000
    assert [e["reason"] for e in events_of(lo.engine, sid, "tool.completed")] == ["push denied"]
    m.end(sid, "discard")


@pytest.mark.parametrize("driver", ["task", "review", "isolated"])
def test_other_drivers_and_isolated_sessions_still_refuse_without_a_card(lo, driver):
    m = lo.manager([{"shell": PUSH}])
    if driver == "isolated":
        m = SessionManager(lo.engine, DirWorker(lo.tmp / "iso"), {"mock": lambda: MockAdapter([[{"shell": PUSH}]])})
        sid = lo.human(m, "auto", spec=lo.make(mode="isolated"))
    else:
        spec = lo.make()
        plan_task = PlanTask.model_validate(task("cooldown", "gameplay_engineer", "Cooldown", write_scope=["src/**"]))
        contract = ex.build_contract(spec, load_profiles(), SimpleNamespace(project_id=lo.pid, id="plan-1"), 1,
                                     plan_task, head(lo.repo), "f" * 64)
        if driver == "review":
            run_git(["branch", "vf/" + str(uuid.uuid4())], lo.repo)
            branch = run_git(["for-each-ref", "--format=%(refname:short)", "refs/heads/vf"], lo.repo).strip()
            sid = m.start(spec=spec, project_id=lo.pid, provider="mock", mode="plan", driver="review",
                          contract=contract, upstream_branches=(branch,))
        else:
            sid = m.start(spec=spec, project_id=lo.pid, provider="mock", mode="auto", driver="task",
                          contract=contract)
    assert m.live[sid].ctx.push_card is False
    m.send(sid, "go")
    assert approvals(lo.engine, sid) == [("command", "deny", PLATFORM)]
    assert resolved(lo.engine, sid) == [("deny", "agents never push")]
    m.end(sid, "discard")


@pytest.mark.parametrize("push_card", [False, True])
@pytest.mark.parametrize("mode", ["plan", "ask", "auto", "full"])
def test_claude_launch_rules(push_card, mode):
    worker, ctx = local_ctx(ClaudeAdapter, [], mode=mode)
    ctx.push_card = push_card
    list(ClaudeAdapter().start(ctx))
    settings = json.loads(worker.argv[worker.argv.index("--settings") + 1])
    rule = "ask" if push_card and mode != "full" else "deny"
    assert settings == {"permissions": {rule: PUSH_DENY}}


def test_claude_relaunches_with_the_rules_for_the_new_mode():
    worker, ctx = local_ctx(ClaudeAdapter, [], mode="plan")
    ctx.push_card = True
    adapter = ClaudeAdapter()
    list(adapter.start(ctx))
    ctx.mode = "auto"
    adapter.close = lambda _: None
    worker.__init__(ClaudeAdapter)
    adapter.sequence = 0
    list(adapter.apply_settings(ctx, {"mode"}))
    assert json.loads(worker.argv[worker.argv.index("--settings") + 1]) == {"permissions": {"ask": PUSH_DENY}}
