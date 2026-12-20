"""T-MODEL-SWITCH: standard model lists, and changing model, effort and mode between turns."""
import io
import json
import threading
from pathlib import Path

import pytest

from backend.app import audit, database as db
from backend.app.adapters.claude import ClaudeAdapter
from backend.app.adapters.codex import CodexAdapter
from backend.app.adapters.mock import MockAdapter
from backend.app.events import event
from backend.app.orchestration import Budget
from backend.app.sessions import SessionManager
from backend.tests.test_adapters import SID, events, frames, setup
from backend.tests.test_local import lo  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS  # noqa: F401
from backend.tests.test_workbench import audit_rows, create, hanging_sends, wait_for, workbench  # noqa: F401 - fixtures

from sqlalchemy import select
from sqlalchemy.orm import Session


class Recording(MockAdapter):
    """Mock with a standard model list that records the settings each turn ran with."""
    models = (("alpha", "Alpha"), ("beta", "Beta"))
    seen = []
    script = ()

    def __init__(self):
        super().__init__(self.script)

    def turn(self, ctx, text):
        type(self).seen.append((ctx.model, ctx.effort, ctx.mode))
        yield from super().turn(ctx, text)


@pytest.fixture
def switch(workbench, monkeypatch):  # noqa: F811
    client, base, scripted = workbench
    Recording.seen = []
    app = client.app
    monkeypatch.setitem(app.state.sessions.adapters, "mock", Recording)
    return client, base


def patch(client, url, **body):
    return client.patch(url + "/settings", json=body)


def test_options_without_a_catalog_list_the_standard_models(switch):
    client, base = switch
    option = client.get(base).json()["providers"][0]
    assert [(m["id"], m["label"]) for m in option["models"]] == [
        (None, "Provider default"), ("alpha", "Alpha"), ("beta", "Beta")]
    assert all(m["modes"] == ["plan", "ask"] for m in option["models"])


def test_real_adapters_declare_their_standard_models():
    assert dict(ClaudeAdapter.models) == {"opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku"}
    assert CodexAdapter.list_models.__func__ and not hasattr(CodexAdapter, "models")


def test_change_model_effort_and_mode_applies_from_the_next_turn(switch, lo):
    client, base = switch
    url, session = create(client, base, model="alpha", mode="plan")
    assert client.post(url + "/messages", json={"text": "one"}).status_code == 200
    response = patch(client, url, model="beta", effort="high", mode="ask")
    assert response.status_code == 200, response.text
    assert response.json()["model"] == "beta" and response.json()["mode"] == "ask"
    assert client.post(url + "/messages", json={"text": "two"}).status_code == 200
    assert Recording.seen[-1] == ("beta", "high", "ask")
    detail = client.get(url).json()
    assert (detail["model"], detail["effort"], detail["mode"]) == ("beta", "high", "ask")
    [entry] = audit_rows(client, "workbench.settings")
    assert entry["data"] == dict(model="beta", effort="high", mode="ask", changed=["effort", "mode", "model"])
    with Session(lo.engine) as s:
        changed = s.scalars(select(db.SessionEvent).filter_by(session_id=session["id"], kind="settings.changed")).all()
        assert [e.data for e in changed] == [dict(model="beta", effort="high", mode="ask")]


def test_provider_reported_model_does_not_replace_the_requested_default(switch):
    client, base = switch
    url, session = create(client, base)
    assert session["model"] == "mock-agent"
    assert client.post(url + "/messages", json={"text": "first"}).json()["outcome"] == "completed"
    assert patch(client, url, effort="high").json()["model"] == "mock-agent"
    assert client.post(url + "/messages", json={"text": "second"}).json()["outcome"] == "completed"
    assert Recording.seen == [(None, None, "ask"), (None, "high", "ask")]


def test_model_can_go_back_to_the_provider_default(switch):
    client, base = switch
    url, _ = create(client, base, model="alpha")
    assert patch(client, url, model=None).json()["model"] is None


def test_codex_refuses_clearing_explicit_overrides_and_can_still_turn(switch, monkeypatch):
    client, base = switch

    class OfflineCodex(Recording, CodexAdapter):
        @classmethod
        def list_models(cls):
            return cls.models

        def apply_settings(self, ctx, changed):
            assert "mode" not in changed
            yield from super().apply_settings(ctx, changed)

    monkeypatch.setitem(client.app.state.sessions.adapters, "mock", OfflineCodex)
    url, _ = create(client, base, mode="plan")
    assert patch(client, url, model=None, effort=None).status_code == 200
    assert patch(client, url, model="alpha", effort="high").status_code == 200
    assert patch(client, url, model="beta").status_code == 200
    before = client.get(url).json()
    accepted = audit_rows(client, "workbench.settings")
    for key in ("model", "effort"):
        refused = patch(client, url, **{key: None, "mode": "ask"})
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "provider_default"
        assert "Start a new session" in refused.json()["detail"]["detail"]
        after = client.get(url).json()
        assert [after[k] for k in ("model", "effort", "mode")] == [before[k] for k in ("model", "effort", "mode")]
    assert audit_rows(client, "workbench.settings") == accepted

    assert client.post(url + "/messages", json={"text": "still usable"}).json()["outcome"] == "completed"
    assert OfflineCodex.seen[-1] == ("beta", "high", "plan")


@pytest.mark.parametrize("body", [
    dict(model="not-a-model"),
    dict(mode="auto"),            # above the project's ceiling (ask)
    dict(effort="extreme"),       # not a level
    dict(mode=None),
    {},
])
def test_refused_changes_leave_the_session_as_it_was(switch, body):
    client, base = switch
    url, _ = create(client, base, model="alpha", mode="plan")
    before = client.get(url).json()
    response = patch(client, url, **body)
    assert response.status_code in (409, 422), response.text
    after = client.get(url).json()
    assert [after[k] for k in ("model", "mode", "effort")] == [before[k] for k in ("model", "mode", "effort")]


def test_refused_while_a_turn_runs_and_after_the_session_ended(switch):
    client, base = switch
    Recording.script = [[{"hang": True}]]
    url, _ = create(client, base, model="alpha")
    with hanging_sends(client, [url]) as (pool, sends):
        sends.append(pool.submit(client.post, url + "/messages", json={"text": "go"}))
        wait_for(lambda: client.get(url).json()["running"])
        busy = patch(client, url, model="beta")
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "busy"
    Recording.script = ()
    url, _ = create(client, base, model="alpha")
    assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 200
    ended = patch(client, url, model="beta")
    assert ended.status_code == 409 and ended.json()["detail"]["code"] == "state"


def test_the_catalog_still_limits_the_models(switch, lo, monkeypatch):
    client, base = switch
    spec = client.app.state.active[lo.pid]
    prefs = dict(orchestrator=dict(provider="mock", model="beta"))
    monkeypatch.setattr(type(spec), "preferences", property(lambda self: {
        k: type("P", (), v | dict(model=v.get("model")))() for k, v in prefs.items()}), raising=False)
    ids = [m["id"] for m in client.get(base).json()["providers"][0]["models"]]
    assert ids == [None, "beta"]


# ---- adapters: the new values reach the provider

def test_claude_relaunches_with_the_new_flags_and_resumes_the_conversation():
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    assert events(adapter, ctx)[-1].kind == "turn.completed"
    argvs = []

    def spawn(ref, argv):
        argvs.append(argv)
        worker.incoming = frames(ClaudeAdapter)
        return worker

    worker.spawn = spawn
    adapter.sequence = 0  # the replayed frames carry ids from vf-1
    ctx.model, ctx.effort = "sonnet", "high"
    started = list(adapter.apply_settings(ctx, {"model", "effort"}))
    argv = argvs[0]
    assert started[0].kind == "session.resumed"
    assert argv[argv.index("--model") + 1] == "sonnet" and argv[argv.index("--effort") + 1] == "high"
    assert argv[argv.index("--resume") + 1] == SID and "--session-id" not in argv
    assert argv[argv.index("--permission-mode") + 1] == "default"


def test_claude_before_any_message_starts_fresh_with_the_same_session_id():
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    list(adapter.start(ctx))
    argvs = []

    def spawn(ref, argv):
        argvs.append(argv)
        worker.incoming = frames(ClaudeAdapter)
        return worker

    worker.spawn = spawn
    adapter.sequence = 0
    ctx.mode = "plan"
    list(adapter.apply_settings(ctx, {"mode"}))
    argv = argvs[0]
    assert "--resume" not in argv and argv[argv.index("--session-id") + 1] == SID
    assert argv[argv.index("--permission-mode") + 1] == "plan"


def test_codex_sends_model_and_effort_on_the_next_turn_without_a_relaunch():
    adapter, ctx, worker, _ = setup(CodexAdapter)
    list(adapter.start(ctx))
    ctx.model, ctx.effort = "gpt-5", "low"
    assert list(adapter.apply_settings(ctx, {"model", "effort"})) == []
    assert list(adapter.turn(ctx, "synthetic"))[-1].kind == "turn.completed"
    turn = next(m for m in worker.sent if m.get("method") == "turn/start")
    assert turn["params"]["model"] == "gpt-5" and turn["params"]["effort"] == "low"


@pytest.mark.parametrize(("replay_thread", "replay_turn", "before_reply", "outcome"), [
    pytest.param("synthetic-thread", "t1", True, "turn.completed", id="same-thread"),
    pytest.param("wrong-thread", "t1", True, "turn.failed", id="wrong-thread"),
    pytest.param("synthetic-thread", "", True, "turn.failed", id="invalid-turn-id"),
    pytest.param("synthetic-thread", "t1", False, "turn.failed", id="after-reply"),
])
def test_codex_mode_change_resumes_the_same_thread_with_the_new_sandbox(
    replay_thread, replay_turn, before_reply, outcome,
):
    adapter, ctx, worker, _ = setup(CodexAdapter)
    assert events(adapter, ctx)[-1].kind == "turn.completed"
    argvs = []
    recorded = frames(CodexAdapter)
    initialize, resume, turn_reply = recorded[:3]
    resume["result"].update(approvalPolicy="on-request", sandbox={"type": "readOnly"})
    turn_reply["result"]["turn"]["id"] = "t2"
    prior_usage = next(f["params"]["tokenUsage"] for f in recorded
                       if f.get("method") == "thread/tokenUsage/updated")
    replay = dict(method="thread/tokenUsage/updated",
                  params=dict(threadId=replay_thread, turnId=replay_turn, tokenUsage=prior_usage))
    current_usage = prior_usage | {"total": {k: 2 * v for k, v in prior_usage["total"].items()}}
    current = dict(method="thread/tokenUsage/updated",
                   params=dict(threadId="synthetic-thread", turnId="t2", tokenUsage=current_usage))
    completed = dict(method="turn/completed",
                     params=dict(threadId="synthetic-thread", turn=dict(id="t2", status="completed")))
    between = [replay, turn_reply] if before_reply else [turn_reply, replay]
    frames_ = [initialize, resume, *between, current, completed]

    def spawn(ref, argv):
        argvs.append(argv)
        worker.incoming = [dict(f) for f in frames_]
        worker.sent.clear()
        return worker

    worker.spawn = spawn
    adapter.sequence = 0  # the replayed frames carry ids from 1
    ctx.mode = "plan"
    result = list(adapter.apply_settings(ctx, {"mode"}))
    assert result[0].kind == "session.resumed"
    start = next(m for m in worker.sent if m.get("method") == "thread/resume")
    assert start["params"]["threadId"] == adapter.thread and start["params"]["approvalPolicy"] == "on-request"
    assert start["params"]["sandbox"] == "read-only"

    ctx.model, ctx.effort = "gpt-5", "low"
    second_turn = list(adapter.turn(ctx, "synthetic continuation"))
    turn_request = next(m for m in worker.sent if m.get("method") == "turn/start")
    assert turn_request["params"]["model"] == "gpt-5" and turn_request["params"]["effort"] == "low"
    assert second_turn[-1].kind == outcome
    if outcome == "turn.completed":
        [context_usage] = [ev.data for ev in second_turn if ev.kind == "context.usage"]
        assert context_usage["tokens"] == 26
        [usage] = [ev.data for ev in second_turn if ev.kind == "usage"]
        assert usage["input_tokens"] == 8 and usage["usage_updates"] == 1
    else:
        assert second_turn[-1].data["error"] == "protocol" and worker.killed


# ---- review fixes: the CURRENT policy governs, failures are audited, a given resume id survives

def replace_policy(client, lo, spec):
    client.app.state.active[lo.pid] = spec


def test_a_lowered_ceiling_refuses_a_mode_the_session_started_under(switch, lo, monkeypatch):
    client, base = switch
    url, session = create(client, base, model="alpha", mode="ask")
    manager = client.app.state.sessions
    spec = client.app.state.active[lo.pid]
    replace_policy(client, lo, spec.model_copy(update=dict(execution=spec.execution.model_copy(
        update=dict(mode_ceiling="plan")))))
    refused = patch(client, url, mode="auto")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "mode"
    assert client.get(url).json()["mode"] == "ask"
    assert audit_rows(client, "workbench.settings_failed")[-1]["data"] == dict(attempted=dict(mode="auto"), code="mode")

    with monkeypatch.context() as mp:
        mp.setattr(manager.live[session["id"]].adapter, "real", True)
        mp.setattr(manager, "budget", Budget(1))
        refused = client.post(url + "/messages", json={"text": "go"})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "mode"
        assert manager.budget.remaining == 1 and not Recording.seen
    assert patch(client, url, mode="plan").status_code == 200
    assert client.post(url + "/messages", json={"text": "go"}).json()["outcome"] == "completed"
    assert Recording.seen == [("alpha", None, "plan")]


def test_disabled_agent_execution_refuses_every_change(switch, lo):
    client, base = switch
    url, _ = create(client, base, model="alpha", mode="plan")
    spec = client.app.state.active[lo.pid]
    replace_policy(client, lo, spec.model_copy(update=dict(permissions=spec.permissions.model_copy(
        update=dict(agent_execution=False)))))
    for body in (dict(model="beta"), dict(effort="low"), dict(mode="ask")):
        response = patch(client, url, **body)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "disabled", body


def test_human_turn_uses_current_provider_and_scope_even_after_reservation(switch, lo, monkeypatch):
    client, base = switch
    url, session = create(client, base, model="alpha")
    manager, spec = client.app.state.sessions, client.app.state.active[lo.pid]
    monkeypatch.setattr(manager.live[session["id"]].adapter, "real", True)
    monkeypatch.setattr(manager, "budget", Budget(1))
    for policy, code in (
        (spec.model_copy(update=dict(permissions=spec.permissions.model_copy(
            update=dict(providers=())))), "provider"),
        (spec.model_copy(update=dict(execution=spec.execution.model_copy(
            update=dict(path_classes={})))), "policy_changed"),
    ):
        with monkeypatch.context() as mp:
            send = manager.send

            def after_reservation(*args):
                replace_policy(client, lo, policy)
                return send(*args)

            mp.setattr(manager, "send", after_reservation)
            refused = client.post(url + "/messages", json={"text": "go"})
            assert refused.status_code == 409 and refused.json()["detail"]["code"] == code
            assert manager.budget.remaining == 1 and not Recording.seen
            assert client.get(url).json()["turns"] == 0
            replace_policy(client, lo, spec)


def test_settings_write_failures_roll_back_all_metadata_and_quarantine(switch, lo, monkeypatch):
    """Run a fake relaunch against a real transaction with row, timeline and audit faults."""
    client, base = switch
    manager = client.app.state.sessions
    applied, stopped = [], []

    def apply(self, ctx, changed):
        applied.append((ctx.model, ctx.mode))
        yield event("session.resumed", provider_session="synthetic-resume")

    monkeypatch.setattr(Recording, "apply_settings", apply, raising=False)
    monkeypatch.setattr(Recording, "abort", lambda self: stopped.append(self), raising=False)

    def raise_after(method, matches):
        def wrapper(*args, **kwargs):
            result = method(*args, **kwargs)
            if matches(args, kwargs):
                raise RuntimeError("synthetic write failure")
            return result
        return wrapper

    faults = (
        (manager, "_update", lambda args, kwargs: kwargs.get("transaction") is not None),
        (manager, "_record", lambda args, kwargs: args[1].kind == "settings.changed"),
        (audit, "record", lambda args, kwargs: kwargs["action"] == "workbench.settings"),
    )
    for obj, name, matches in faults:
        url, session = create(client, base, model="alpha")
        sid = session["id"]
        old = manager.row(sid)
        with monkeypatch.context() as mp:
            mp.setattr(obj, name, raise_after(getattr(obj, name), matches))
            result = patch(client, url, model="beta", mode="plan")
        assert result.status_code == 409 and result.json()["detail"]["code"] == "settings_sync"
        assert applied[-1] == ("beta", "plan") and stopped[-1] is manager.live[sid].adapter
        row = manager.row(sid)
        assert (row.model, row.mode, row.provider_session) == (old.model, old.mode, old.provider_session)
        with Session(lo.engine) as s:
            assert s.scalar(select(db.SessionEvent).filter_by(session_id=sid, kind="settings.changed")) is None
        assert not audit_rows(client, "workbench.settings")
        assert audit_rows(client, "workbench.settings_failed")[-1]["data"]["code"] == "settings_sync"
        refused = client.post(url + "/messages", json={"text": "go"})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "settings_sync"
        assert row.turns == 0 and not Recording.seen
        assert client.post(url + "/end", json={"outcome": "discard"}).status_code == 200


def test_failed_settings_returns_audit_failure_flag(switch, monkeypatch):
    client, base = switch
    url, _ = create(client, base, model="alpha")

    def audit_unavailable(*args, **kwargs):
        raise RuntimeError("synthetic audit failure")

    monkeypatch.setattr(audit, "record", audit_unavailable)
    refused = patch(client, url, mode="auto")
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["code"] == "mode" and detail["audit_record_failed"] is True


def test_a_failed_relaunch_keeps_the_old_values_marks_the_session_and_is_audited(switch, lo, monkeypatch):
    client, base = switch
    url, session = create(client, base, model="alpha", mode="plan")
    before = client.get(url).json()

    def broken(self, ctx, changed):
        raise RuntimeError("cannot start")
        yield  # pragma: no cover

    monkeypatch.setattr(Recording, "apply_settings", broken, raising=False)
    response = patch(client, url, model="beta", mode="ask")
    assert response.status_code == 409 and response.json()["detail"]["code"] == "adapter"
    after = client.get(url).json()
    assert [after[k] for k in ("model", "mode", "effort")] == [before[k] for k in ("model", "mode", "effort")]
    live = client.app.state.sessions.live[session["id"]]
    assert live.ctx.mode == "plan" and live.failed_turn
    assert audit_rows(client, "workbench.settings_failed")[-1]["data"] == dict(
        attempted=dict(model="beta", mode="ask"), code="adapter")
    assert not audit_rows(client, "workbench.settings")
    refused = client.post(url + "/messages", json={"text": "go"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "settings_sync"
    assert not Recording.seen


def test_a_constructor_given_resume_id_survives_a_relaunch_before_any_message():
    adapter, ctx, worker, _ = setup(ClaudeAdapter, resume=SID)
    list(adapter.start(ctx))
    argvs = []

    def spawn(ref, argv):
        argvs.append(argv)
        worker.incoming = frames(ClaudeAdapter)
        return worker

    worker.spawn = spawn
    adapter.sequence = 0
    ctx.model = "haiku"
    list(adapter.apply_settings(ctx, {"model"}))
    assert argvs[0][argvs[0].index("--resume") + 1] == SID


# ---- Codex model list: the CLI's catalog, else the user's config

@pytest.fixture
def fresh_codex(monkeypatch, tmp_path):
    from backend.app.adapters import codex
    monkeypatch.setattr(codex, "_models", None)
    monkeypatch.setattr(codex, "_model_fallback", ())
    monkeypatch.setattr(codex, "_model_retry_at", 0.0)
    monkeypatch.setattr(codex, "_model_refresh", None)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(codex, "resolve_cli", lambda name: ["codex.exe"])
    return codex


@pytest.fixture
def model_process(fresh_codex, monkeypatch):
    class Output(io.StringIO):
        def __init__(self, replies, reading, release):
            super().__init__("".join(json.dumps(reply) + "\n" for reply in replies))
            self.reading = reading
            self.release = release

        def readline(self, size=-1):
            self.reading.set()
            if not self.release.wait(5):
                raise TimeoutError("fake process did not release")
            return super().readline(size)

    class Process:
        def __init__(self, replies):
            self.stdin = io.StringIO()
            self.reading = threading.Event()
            self.release = threading.Event()
            self.stdout = Output(replies, self.reading, self.release)
            self.kills = self.waits = 0
            self.sent = []

        def poll(self):
            return 1 if self.kills else None

        def kill(self):
            self.kills += 1
            self.release.set()

        def wait(self, *, timeout):
            assert timeout > 0 and self.kills == 1
            self.sent = [json.loads(line) for line in self.stdin.getvalue().splitlines()]
            self.waits += 1

    process = None
    launched = []

    def fake_popen(argv, **kwargs):
        assert process is not None
        launched.append((argv, kwargs))
        cwd = Path(kwargs["cwd"])
        assert cwd.parent == fresh_codex.policy.WORKSPACES and list(cwd.iterdir()) == []
        return process

    def arrange(*items):
        nonlocal process
        replies = [{"id": 1, "result": {}}]
        if items:
            replies.append({"id": 2, "result": {"data": items}})
        process = Process(replies)
        return process, launched

    monkeypatch.setattr(fresh_codex.subprocess, "Popen", fake_popen)
    try:
        yield arrange
    finally:
        if process:
            process.release.set()
        refresh = fresh_codex._model_refresh
        if refresh:
            refresh.join(6)
            assert not refresh.is_alive()


def finish_refresh(codex, process):
    assert process.reading.wait(3)
    refresh = codex._model_refresh
    assert refresh is not None
    process.release.set()
    refresh.join(3)
    assert not refresh.is_alive()


def test_codex_models_come_from_the_cli_catalog_once(fresh_codex, model_process):
    process, launched = model_process({"model": "gpt-6.3-astra", "displayName": "Astra"})
    assert fresh_codex.CodexAdapter.list_models() == ()
    assert process.reading.wait(3)
    # A second options request returns while the first probe still waits on I/O.
    assert fresh_codex.CodexAdapter.list_models() == ()
    assert not process.release.is_set()
    finish_refresh(fresh_codex, process)
    assert fresh_codex.CodexAdapter.list_models() == (("gpt-6.3-astra", "Astra"),)
    assert len(launched) == 1


def test_codex_models_fall_back_to_the_config_model(fresh_codex, model_process, monkeypatch, tmp_path):
    clock = iter([100.0, 100.0, 101.0, 106.0])
    monkeypatch.setattr(fresh_codex, "monotonic", lambda: next(clock))
    (tmp_path / "config.toml").write_text('model = "custom-model"\n[other]\nmodel = "x"\n', encoding="utf8")
    failed, launched = model_process()
    assert fresh_codex.CodexAdapter.list_models() == ()
    finish_refresh(fresh_codex, failed)
    fallback = (("custom-model", "custom-model"),)
    assert fresh_codex.CodexAdapter.list_models() == fallback
    assert len(launched) == 1

    recovered, _ = model_process({"model": "gpt-6.3-astra", "displayName": "Astra"})
    assert fresh_codex.CodexAdapter.list_models() == fallback
    finish_refresh(fresh_codex, recovered)
    assert fresh_codex.CodexAdapter.list_models() == (("gpt-6.3-astra", "Astra"), *fallback)
    assert len(launched) == 2


def test_codex_models_are_empty_when_nothing_is_known(fresh_codex, model_process, monkeypatch):
    def broken_config():
        raise RuntimeError("synthetic parser failure")

    for read_failure in (False, True):
        if read_failure:
            monkeypatch.setattr(fresh_codex, "_configured_model", broken_config)
        monkeypatch.setattr(fresh_codex, "_model_retry_at", 0.0)
        process, launched = model_process()
        assert fresh_codex.CodexAdapter.list_models() == ()
        finish_refresh(fresh_codex, process)
        assert fresh_codex._model_refresh is None
        assert fresh_codex.CodexAdapter.list_models() == ()
        assert len(launched) == (2 if read_failure else 1) and process.waits == 1


def test_the_cli_catalog_reply_is_parsed_and_hidden_models_dropped(fresh_codex, model_process, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-billing-key")
    monkeypatch.setenv("VF_MODEL_TEST_MARKER", "synthetic-marker")
    process, launched = model_process(
        {"id": "a", "model": "gpt-6.3-astra", "displayName": "Astra", "hidden": False},
        {"id": "b", "model": "old", "displayName": "Old", "hidden": True})
    process.release.set()
    assert fresh_codex._ask_models() == [("gpt-6.3-astra", "Astra")]
    [(argv, kwargs)] = launched
    assert argv == ["codex.exe", "app-server", "--listen", "stdio://"]
    assert all(key not in kwargs["env"] for key in ("OPENAI_API_KEY", "VF_MODEL_TEST_MARKER"))
    assert "CODEX_HOME" in kwargs["env"]
    assert not Path(kwargs["cwd"]).exists()
    assert [m.get("method") for m in process.sent] == ["initialize", "initialized", "model/list"]
    assert process.waits == process.kills == 1 and process.stdin.closed and process.stdout.closed

    timed_out, _ = model_process()
    with pytest.raises(TimeoutError):
        fresh_codex._ask_models(timeout=0.1)
    assert timed_out.waits == timed_out.kills == 1
    assert timed_out.stdin.closed and timed_out.stdout.closed
    assert not Path(launched[-1][1]["cwd"]).exists()


def test_the_form_lists_the_cli_models_for_codex(switch, monkeypatch):
    client, base = switch

    class Listed(Recording):
        models = ()
        pending = True

        @classmethod
        def model_catalog_pending(cls):
            return cls.pending

        @classmethod
        def list_models(cls):
            return () if cls.pending else (("gpt-6.3-astra", "GPT 6.3 Astra"),)

    monkeypatch.setitem(client.app.state.sessions.adapters, "mock", Listed)
    pending = client.get(base).json()["providers"][0]
    assert pending["model_catalog_pending"] is True
    assert [(m["id"], m["label"]) for m in pending["models"]] == [(None, "Provider default")]
    Listed.pending = False
    ready = client.get(base).json()["providers"][0]
    assert "model_catalog_pending" not in ready
    assert [(m["id"], m["label"]) for m in ready["models"]] == [
        (None, "Provider default"), ("gpt-6.3-astra", "GPT 6.3 Astra")]


def test_a_rejected_rate_limit_event_carries_its_status_and_reset_time():
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    sent = frames(ClaudeAdapter)
    sent.insert(-1, {"type": "rate_limit_event", "rate_limit_info": {
        "status": "rejected", "resetsAt": 1766000000, "rateLimitType": "five_hour", "secret": "ignored"},
        "session_id": SID})
    sent[-1:-1] = [
        {"type": "system", "subtype": "status", "status": "compacting", "session_id": SID},
        {"type": "system", "subtype": "status", "error": {"message": "synthetic private text"}, "session_id": SID},
        {"type": "status", "status": "failed", "message": "synthetic private text", "session_id": SID},
    ]
    worker.incoming = sent
    notices = [e.data for e in events(adapter, ctx)
               if e.kind == "provider.other" and e.data.get("method") in ("rate_limit_event", "status")]
    assert notices == [
        dict(method="rate_limit_event", status="rejected", resets_at=1766000000, limit_type="five_hour"),
        dict(method="status"),
        dict(method="status", error="provider error"),
        dict(method="status", error="provider error"),
    ]
