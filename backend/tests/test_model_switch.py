"""T-MODEL-SWITCH: standard model lists, and changing model, effort and mode between turns."""
import pytest

from backend.app import database as db
from backend.app.adapters.claude import ClaudeAdapter
from backend.app.adapters.codex import CodexAdapter
from backend.app.adapters.mock import MockAdapter
from backend.app.sessions import SessionManager
from backend.tests.test_adapters import SID, events, frames, setup
from backend.tests.test_local import lo  # noqa: F401 - fixture
from backend.tests.test_orchestration import HEADERS  # noqa: F401
from backend.tests.test_workbench import audit_rows, create, hanging_sends, wait_for, workbench  # noqa: F401 - fixtures

import json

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


def test_model_can_go_back_to_the_provider_default(switch):
    client, base = switch
    url, _ = create(client, base, model="alpha")
    assert patch(client, url, model=None).json()["model"] is None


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


def test_codex_mode_change_resumes_the_same_thread_with_the_new_sandbox():
    adapter, ctx, worker, _ = setup(CodexAdapter)
    events(adapter, ctx)
    argvs = []
    frames_ = frames(CodexAdapter)
    frames_[1]["result"]["approvalPolicy"] = "on-request"
    frames_[1]["result"]["sandbox"] = {"type": "readOnly"}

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


# ---- review fixes: the CURRENT policy governs, failures are audited, a given resume id survives

def replace_policy(client, lo, spec):
    client.app.state.active[lo.pid] = spec


def test_a_lowered_ceiling_refuses_a_mode_the_session_started_under(switch, lo):
    client, base = switch
    url, _ = create(client, base, model="alpha", mode="ask")
    spec = client.app.state.active[lo.pid]
    replace_policy(client, lo, spec.model_copy(update=dict(execution=spec.execution.model_copy(
        update=dict(mode_ceiling="plan")))))
    refused = patch(client, url, mode="auto")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "mode"
    assert client.get(url).json()["mode"] == "ask"
    assert audit_rows(client, "workbench.settings_failed")[-1]["data"] == dict(attempted=dict(mode="auto"), code="mode")


def test_disabled_agent_execution_refuses_every_change(switch, lo):
    client, base = switch
    url, _ = create(client, base, model="alpha", mode="plan")
    spec = client.app.state.active[lo.pid]
    replace_policy(client, lo, spec.model_copy(update=dict(permissions=spec.permissions.model_copy(
        update=dict(agent_execution=False)))))
    for body in (dict(model="beta"), dict(effort="low"), dict(mode="ask")):
        response = patch(client, url, **body)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "disabled", body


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
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    return codex


def test_codex_models_come_from_the_cli_catalog_once(fresh_codex, monkeypatch):
    calls = []

    def ask():
        calls.append(1)
        return [("gpt-6.3-astra", "GPT 6.3 Astra"), ("gpt-6.2-sol", "GPT 6.2 Sol")]

    monkeypatch.setattr(fresh_codex, "_ask_models", ask)
    assert fresh_codex.CodexAdapter.list_models() == (("gpt-6.3-astra", "GPT 6.3 Astra"), ("gpt-6.2-sol", "GPT 6.2 Sol"))
    fresh_codex.CodexAdapter.list_models()
    assert len(calls) == 1


def test_codex_models_fall_back_to_the_config_model(fresh_codex, monkeypatch, tmp_path):
    def broken():
        raise TimeoutError

    monkeypatch.setattr(fresh_codex, "_ask_models", broken)
    (tmp_path / "config.toml").write_text('model = "gpt-6.3-astra"\n[other]\nmodel = "x"\n', encoding="utf8")
    assert fresh_codex.CodexAdapter.list_models() == (("gpt-6.3-astra", "gpt-6.3-astra"),)


def test_codex_models_are_empty_when_nothing_is_known(fresh_codex, monkeypatch):
    monkeypatch.setattr(fresh_codex, "_ask_models", lambda: (_ for _ in ()).throw(FileNotFoundError()))
    assert fresh_codex.CodexAdapter.list_models() == ()


def test_the_cli_catalog_reply_is_parsed_and_hidden_models_dropped(fresh_codex, monkeypatch):
    import io
    sent = []
    reply = [{"id": 1, "result": {}}, {"id": 2, "result": {"data": [
        {"id": "a", "model": "gpt-6.3-astra", "displayName": "Astra", "hidden": False},
        {"id": "b", "model": "old", "displayName": "Old", "hidden": True}]}}]

    class Process:
        stdin = type("In", (), {"write": lambda self, s: sent.append(json.loads(s)), "flush": lambda self: None})()
        stdout = io.StringIO("".join(json.dumps(r) + "\n" for r in reply))
        def kill(self): pass

    monkeypatch.setattr(fresh_codex, "resolve_cli", lambda name: ["codex.exe"])
    monkeypatch.setattr(fresh_codex.subprocess, "Popen", lambda *a, **k: Process())
    assert fresh_codex._ask_models() == [("gpt-6.3-astra", "Astra")]
    assert [m.get("method") for m in sent] == ["initialize", "initialized", "model/list"]


def test_the_form_lists_the_cli_models_for_codex(switch, monkeypatch):
    client, base = switch

    class Listed(Recording):
        models = ()
        @classmethod
        def list_models(cls):
            return (("gpt-6.3-astra", "GPT 6.3 Astra"),)

    monkeypatch.setitem(client.app.state.sessions.adapters, "mock", Listed)
    models = client.get(base).json()["providers"][0]["models"]
    assert [(m["id"], m["label"]) for m in models] == [(None, "Provider default"), ("gpt-6.3-astra", "GPT 6.3 Astra")]


def test_a_rejected_rate_limit_event_carries_its_status_and_reset_time():
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    sent = frames(ClaudeAdapter)
    sent.insert(-1, {"type": "rate_limit_event", "rate_limit_info": {
        "status": "rejected", "resetsAt": 1766000000, "rateLimitType": "five_hour", "secret": "ignored"},
        "session_id": SID})
    worker.incoming = sent
    notices = [e for e in events(adapter, ctx) if e.kind == "provider.other" and e.data.get("method") == "rate_limit_event"]
    assert [e.data for e in notices] == [dict(method="rate_limit_event", status="rejected",
                                              resets_at=1766000000, limit_type="five_hour")]
