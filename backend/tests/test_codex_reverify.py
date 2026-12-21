"""Human-approved Codex re-verification (codex_reverify.py): prepare, record, refusals, clean.

No real model is ever called and the real Codex CLI is never run. The CLI is a fake `.py` script written under
the test's temp folder that speaks the app-server JSON-RPC shapes the adapter uses. VF_MODEL_CALL_BUDGET is only
raised so that the budget check can pass; nothing real consumes it. Every repository is synthetic and lives
under pytest's temp folder inside VoidFoundryWorkspaces.
"""
import json
import re
from pathlib import Path

import pytest

from backend.app import codex_reverify as rv
from backend.app import database as db
from backend.app.adapters.codex import CodexAdapter
from backend.app.gitsafe import git
from backend.app.policy import WORKSPACES
from backend.tests.test_local import local_ctx

FAKE = r'''
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, "cfg.json")))
if "--version" in sys.argv:
    print("codex-cli " + cfg.get("version", "0.178.0"))
    sys.exit(0)
with open(os.path.join(here, "calls.jsonl"), "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")


def out(value):
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()


mode = cfg["mode"]
for line in sys.stdin:
    msg = json.loads(line)
    with open(os.path.join(here, "received.jsonl"), "a") as log:
        log.write(line)
    method = msg.get("method")
    if method == "initialize":
        if mode == "badreply":
            out({"id": msg["id"], "error": {"code": -1, "message": "no"}})
        else:
            out({"id": msg["id"], "result": {"userAgent": "codex/0.178.0"}})
    elif method == "thread/start":
        here_cwd = os.getcwd()
        reply = {"thread": {"id": "th1", "cliVersion": "0.178.0"}, "model": "m", "cwd": here_cwd,
                 "approvalPolicy": "on-request", "approvalsReviewer": "user",
                 "sandbox": {"type": "workspaceWrite", "writableRoots": [here_cwd]}}
        for key, value in cfg.get("override", {}).items():
            target = reply
            *parents, leaf = key.split(".")
            for part in parents:
                target = target[part]
            if value == "__delete__":
                del target[leaf]
            else:
                target[leaf] = value
        out({"id": msg["id"], "result": reply})
    elif method == "turn/start":
        if mode == "hang":
            time.sleep(60)
        out({"id": msg["id"], "result": {"turn": {"id": "t1", "status": "inProgress"}}})
        out({"method": "turn/started", "params": {"threadId": "th1", "turn": {"id": "t1"}}})
        out({"id": "srv1", "method": "item/fileChange/requestApproval",
             "params": {"threadId": "th1", "turnId": "t1", "itemId": "i1"}})
        out({"id": "srv2", "method": "item/tool/call", "params": {}})
        if cfg.get("secret"):
            out({"method": "item/agentMessage/delta", "params": {"delta": "api_key=abcdef0123456789"}})
    elif msg.get("id") == "srv2":
        out({"method": "turn/completed", "params": {"threadId": "th1", "turn": {"id": "t1", "status": "completed"}}})
        break
'''


def write_fake(folder: Path, mode="ok", version="0.178.0", **extra) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "fake_codex.py").write_text(FAKE, encoding="utf-8")
    (folder / "cfg.json").write_text(json.dumps(dict(mode=mode, version=version, **extra)), encoding="utf-8")
    return folder / "fake_codex.py"


def lines(fake: Path, name: str) -> list[dict]:
    path = fake.parent / name
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


@pytest.fixture
def rig(tmp_path, monkeypatch):
    assert tmp_path.is_relative_to(WORKSPACES)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    return dict(tmp=tmp_path, work=tmp_path / "bench", fake=write_fake(tmp_path / "fake"))


def prep(rig, **over):
    args = dict(model="codex-test-model", timeout=30, cli_path=str(rig["fake"]), test_fake=True, workdir=rig["work"])
    args.update(over)
    return rv.prepare(**args)


def rec(plan_file, plan, **over):
    args = dict(confirm=plan["plan_hash"], allow_real=True, test_fake=True)
    args.update(over)
    return rv.record(plan_file, **args)


def fixtures_state() -> dict:
    root = Path(db.ROOT) / "backend/tests/fixtures"
    return {str(p): p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}


# ------------------------------------------------------------ prepare

def test_prepare_calls_no_model_and_states_the_plan(rig):
    plan_file, plan = prep(rig)
    assert plan["provider"] == "codex" and plan["model"] == "codex-test-model" and plan["max_model_calls"] == 1
    assert plan["cli_version"] == "0.178.0" and plan["adapter_verified_version"] == CodexAdapter.version
    assert plan["version_is_verified"] is False and plan["timeout_seconds"] == 30
    assert plan["argv"][-3:] == ["app-server", "--listen", "stdio://"]
    assert [r["method"] for r in plan["requests"]] == ["initialize", "initialized", "thread/start", "turn/start"]
    assert plan["plan_hash"] == rv.plan_hash(json.loads(plan_file.read_text(encoding="utf-8")))
    assert Path(plan["folder"]).name.startswith("codex-reverify-")
    repo = Path(plan["repo"])
    assert git(["rev-parse", "HEAD"], cwd=repo).strip() == plan["commit"] and git(["status", "--porcelain"], cwd=repo) == ""
    # --version was the only call: no session log, no received requests
    assert [c["argv"] for c in lines(rig["fake"], "calls.jsonl")] == []
    text = rv.summary_text(plan_file, plan)
    for needle in ("no model was called", "codex-test-model", "call limit", "timeout", plan["cli_path"], "0.178.0",
                   "app-server --listen stdio://", plan["plan_hash"], "--allow-real"):
        assert needle in text


def test_prepare_is_deterministic_in_its_commit(rig):
    assert prep(rig)[1]["commit"] == prep(rig)[1]["commit"]


def test_prepare_refusals(rig, tmp_path):
    for bad in (dict(model="bad model!"), dict(max_calls=2), dict(timeout=0), dict(timeout=99999),
                dict(workdir=Path(db.ROOT))):
        with pytest.raises(rv.Refused):
            prep(rig, **bad)


def test_fake_cli_must_be_a_script_and_only_with_test_fake(rig):
    with pytest.raises(rv.Refused, match="tests"):
        prep(rig, test_fake=False)
    exe = rig["tmp"] / "codex.exe"
    exe.write_bytes(b"MZ")
    with pytest.raises(rv.Refused, match=r"\.py"):
        prep(rig, cli_path=str(exe))
    assert not rig["work"].exists() or not list(rig["work"].glob("codex-reverify-*"))


def test_adapter_argv_and_requests_match_the_plan():
    source = (Path(db.ROOT) / "backend/app/adapters/codex.py").read_text(encoding="utf-8")
    assert 'argv = ["codex", "app-server", "--listen", "stdio://"]' in source
    assert rv.APP_SERVER == ["app-server", "--listen", "stdio://"]
    params = {r["method"]: r["params"] for r in rv.requests("m", "/x")}
    start = params["thread/start"]
    assert (start["sandbox"], start["approvalPolicy"], start["approvalsReviewer"], start["config"]) == (
        "workspace-write", "on-request", "user", {"web_search": "disabled"})
    for key in ("cwd", "sandbox", "approvalPolicy", "approvalsReviewer", "config", "model"):
        assert f'"{key}"' in source or f"{key}=" in source
    worker, ctx = local_ctx(CodexAdapter, [], path="/work/fixture")
    list(CodexAdapter().start(ctx))
    init = next(frame["params"] for frame in worker.sent if frame.get("method") == "initialize")
    assert init["clientInfo"] == params["initialize"]["clientInfo"]
    assert init["capabilities"] == {"experimentalApi": True}
    assert "capabilities" not in params["initialize"]


# ------------------------------------------------------------ record

def test_full_fake_session_records_candidate_and_declines_requests(rig, monkeypatch):
    before = fixtures_state()
    plan_file, plan = prep(rig)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    result = rec(plan_file, plan)
    folder = Path(plan["folder"])
    assert result["stop_reason"] == "completed" and result["turn_status"] == "completed"
    assert result["thread_cli_version"] == "0.178.0" and result["cli_version"] == "0.178.0"
    assert result["methods"]["item/fileChange/requestApproval"] == 1 and result["methods"]["item/tool/call"] == 1
    candidate = [json.loads(x) for x in (folder / rv.CANDIDATE).read_text(encoding="utf-8").splitlines()]
    assert len(candidate) == result["server_lines"] == 7 and candidate[-1]["method"] == "turn/completed"
    writes = [json.loads(x) for x in (folder / rv.WRITES).read_text(encoding="utf-8").splitlines()]
    assert [w.get("method") for w in writes[:4]] == ["initialize", "initialized", "thread/start", "turn/start"]
    assert writes[3]["params"]["threadId"] == "th1" and writes[2]["params"]["cwd"] == plan["repo"]
    replies = {w["id"]: w for w in writes if "method" not in w}
    assert replies["srv1"]["result"] == {"decision": "decline"} and replies["srv2"]["error"]["code"] == -32601
    assert len(lines(rig["fake"], "calls.jsonl")) == 1  # exactly one session
    assert lines(rig["fake"], "calls.jsonl")[0]["argv"] == ["app-server", "--listen", "stdio://"]
    assert (folder / rv.RESULT).is_file() and (folder / rv.LOCK).is_file()
    assert fixtures_state() == before  # the repository's fixtures are never written
    assert not (Path(db.ROOT) / "backend/tests/fixtures/codex-0.178.0").exists()


def test_refusals_run_nothing(rig, monkeypatch):
    plan_file, plan = prep(rig)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    for over, text in ((dict(confirm="0" * 64), "--confirm"), (dict(allow_real=False), "--allow-real"),
                       (dict(test_fake=False), "--test-fake")):
        with pytest.raises(rv.Refused, match=text):
            rec(plan_file, plan, **over)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    with pytest.raises(rv.Refused, match="VF_MODEL_CALL_BUDGET"):
        rec(plan_file, plan)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    # an edited plan (a different model) no longer matches its hash, even with the matching confirm
    edited = json.loads(plan_file.read_text(encoding="utf-8"))
    edited["model"] = "other-model"
    plan_file.write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(rv.Refused, match="hash"):
        rec(plan_file, plan)
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    # a changed repository
    (Path(plan["repo"]) / "extra.txt").write_text("x", encoding="utf-8")
    with pytest.raises(rv.Refused, match="repository changed"):
        rec(plan_file, plan)
    assert lines(rig["fake"], "calls.jsonl") == [] and not (Path(plan["folder"]) / rv.LOCK).exists()


def test_changed_cli_and_malformed_plans_are_clean_refusals(rig, monkeypatch):
    plan_file, plan = prep(rig)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    write_fake(rig["fake"].parent, version="0.179.0")
    with pytest.raises(rv.Refused, match="executable changed"):
        rec(plan_file, plan)
    write_fake(rig["fake"].parent)
    broken = {k: v for k, v in plan.items() if k not in ("plan_hash", "argv")}
    broken["plan_hash"] = rv.plan_hash(broken)
    plan_file.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(rv.Refused, match="missing a field"):
        rec(plan_file, broken)
    plan_file.write_text("not json", encoding="utf-8")
    with pytest.raises(rv.Refused, match="cannot be read"):
        rec(plan_file, plan)


def test_second_record_is_refused_by_the_lock(rig, monkeypatch):
    plan_file, plan = prep(rig)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    (Path(plan["folder"]) / rv.LOCK).write_text("crashed", encoding="utf-8")  # a crashed earlier attempt
    with pytest.raises(rv.Refused, match="already recorded"):
        rec(plan_file, plan)
    (Path(plan["folder"]) / rv.LOCK).unlink()
    rec(plan_file, plan)
    with pytest.raises(rv.Refused, match="already recorded"):
        rec(plan_file, plan)
    with pytest.raises(rv.Refused, match="record.lock"):
        rv.take_lock(Path(plan["folder"]))
    assert len(lines(rig["fake"], "calls.jsonl")) == 1  # no retry, no second session


def test_protocol_mismatch_is_the_result_and_not_retried(rig, monkeypatch):
    plan_file, plan = prep(rig)
    write_fake(rig["fake"].parent, mode="badreply")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    result = rec(plan_file, plan)
    assert result["stop_reason"] == "protocol_mismatch" and result["turn_status"] is None
    assert len(lines(rig["fake"], "calls.jsonl")) == 1
    assert [x["method"] for x in lines(rig["fake"], "received.jsonl")] == ["initialize"]


@pytest.mark.slow
def test_timeout_is_recorded_and_the_process_is_killed(rig, monkeypatch):
    plan_file, plan = prep(rig, timeout=2)
    write_fake(rig["fake"].parent, mode="hang")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    result = rec(plan_file, plan)
    assert result["stop_reason"] == "timeout" and result["seconds"] < 20
    assert len(lines(rig["fake"], "calls.jsonl")) == 1


# ------------------------------------------------------------ clean and command

def test_clean_refuses_folders_it_did_not_create(rig, tmp_path):
    plan_file, plan = prep(rig)
    other = rig["tmp"] / "codex-reverify-ffffffff"
    other.mkdir()
    with pytest.raises(PermissionError):
        rv.guard_folder(other)  # no marker
    (other / rv.MARKER).write_text("something-else", encoding="utf-8")
    with pytest.raises(PermissionError):
        rv.guard_folder(other)
    with pytest.raises(PermissionError):
        rv.guard_folder(WORKSPACES)
    forged = dict(plan, folder=str(other))
    forged["plan_hash"] = rv.plan_hash(forged)
    plan_file.write_text(json.dumps(forged), encoding="utf-8")
    with pytest.raises(PermissionError):
        rv.clean(plan_file)
    assert other.exists()
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    assert rv.clean(plan_file) == Path(plan["folder"]).resolve() and not Path(plan["folder"]).exists()


def test_main_command_flow_and_refusals(rig, monkeypatch, capsys):
    base = ["--cli-path", str(rig["fake"]), "--workdir", str(rig["work"]), "--test-fake"]
    assert rv.main(["prepare", "--model", "codex-test-model", "--timeout-seconds", "30", *base]) == 0
    shown = capsys.readouterr().out
    plan_file = re.search(r'--plan "([^"]+)"', shown)[1]
    digest = re.search(r"plan hash: ([0-9a-f]{64})", shown)[1]
    assert rv.main(["record", "--plan", plan_file, "--confirm", digest, "--test-fake"]) == 2
    assert "refused: --allow-real is required" in capsys.readouterr().out
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    assert rv.main(["record", "--plan", plan_file, "--confirm", digest, "--allow-real", "--test-fake"]) == 0
    printed = capsys.readouterr().out
    assert "stop=completed" in printed and "review and redact" in printed
    assert "decline" not in printed and "srv1" not in printed  # the raw stream is never printed
    assert rv.main(["clean", "--plan", plan_file]) == 0
    assert not Path(plan_file).exists()


# ------------------------------------------------------------ settings check, finally, secrets, job object

def writes_of(plan) -> list[dict]:
    path = Path(plan["folder"]) / rv.WRITES
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("override", [
    {"sandbox.type": "dangerFullAccess"},
    {"sandbox.type": "readOnly"},
    {"approvalPolicy": "never"},
    {"approvalsReviewer": "auto"},
    {"cwd": "C:/somewhere/else"},
    {"sandbox.writableRoots": ["C:/Windows"]},
    {"sandbox": "__delete__"},
    {"approvalPolicy": "__delete__"},
    {"approvalsReviewer": "__delete__"},
    {"cwd": "__delete__"},
    {"sandbox.type": "__delete__"},
], ids=lambda o: "-".join(f"{k}={v}" for k, v in o.items()))
def test_settings_mismatch_sends_no_turn_but_writes_everything(rig, monkeypatch, override):
    plan_file, plan = prep(rig)
    write_fake(rig["fake"].parent, override=override)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    result = rec(plan_file, plan)
    assert result["stop_reason"] == "settings_mismatch" and result["turn_status"] is None
    assert "turn/start" not in [w.get("method") for w in writes_of(plan)]
    assert "turn/start" not in [x["method"] for x in lines(rig["fake"], "received.jsonl")]
    folder = Path(plan["folder"])
    assert len((folder / rv.CANDIDATE).read_text(encoding="utf-8").splitlines()) == 2
    assert (folder / rv.RESULT).is_file()


def test_codex_home_is_an_allowed_writable_root(rig, monkeypatch, tmp_path):
    plan_file, plan = prep(rig)
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    write_fake(rig["fake"].parent, override={"sandbox.writableRoots": [plan["repo"], str(home / "memories")]})
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    assert rec(plan_file, plan)["stop_reason"] == "completed"


def test_unexpected_exception_keeps_what_was_streamed(rig, monkeypatch):
    plan_file, plan = prep(rig)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    original = rv.Session.read
    seen = []

    def boom(self, deadline):
        if len(seen) >= 3:
            raise RuntimeError("injected")
        seen.append(1)
        return original(self, deadline)

    monkeypatch.setattr(rv.Session, "read", boom)
    with pytest.raises(RuntimeError):
        rec(plan_file, plan)
    folder = Path(plan["folder"])
    assert len((folder / rv.CANDIDATE).read_text(encoding="utf-8").splitlines()) == 3
    assert [w.get("method") for w in writes_of(plan)[:4]] == ["initialize", "initialized", "thread/start", "turn/start"]
    result = json.loads((folder / rv.RESULT).read_text(encoding="utf-8"))
    assert result["stop_reason"] == "unexpected_error"


def test_secret_like_content_is_flagged_by_count_not_match(rig, monkeypatch, capsys):
    base = ["--cli-path", str(rig["fake"]), "--workdir", str(rig["work"]), "--test-fake"]
    write_fake(rig["fake"].parent, secret=True)
    assert rv.main(["prepare", "--model", "codex-test-model", "--timeout-seconds", "30", *base]) == 0
    shown = capsys.readouterr().out
    assert "workspace-write + on-request" in shown and "MCP servers, hooks and plugins" in shown
    assert "0.178 Windows sandbox is unverified" in shown
    plan_file = re.search(r'--plan "([^"]+)"', shown)[1]
    digest = re.search(r"plan hash: ([0-9a-f]{64})", shown)[1]
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    assert rv.main(["record", "--plan", plan_file, "--confirm", digest, "--allow-real", "--test-fake"]) == 0
    printed = capsys.readouterr().out
    assert "secret-like content found; redact before sharing (1 line(s))" in printed
    assert "abcdef0123456789" not in printed
    result = json.loads((Path(plan_file).parent / rv.RESULT).read_text(encoding="utf-8"))
    assert result["secret_scan"] == dict(found=True, lines=1) and "abcdef0123456789" not in json.dumps(result)


def test_clean_run_has_no_secret_flag(rig, monkeypatch):
    plan_file, plan = prep(rig)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    result = rec(plan_file, plan)
    assert result["secret_scan"] == dict(found=False, lines=0) and "secret_warning" not in result


def test_session_runs_in_the_local_job_object_helper(rig, monkeypatch):
    plan_file, plan = prep(rig)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    made = []
    original = rv.LocalProcess

    def spy(*a, **k):
        made.append(original(*a, **k))
        return made[-1]

    monkeypatch.setattr(rv, "LocalProcess", spy)
    rec(plan_file, plan)
    assert len(made) == 1 and made[0].stopped.is_set() and made[0].proc.poll() is not None
