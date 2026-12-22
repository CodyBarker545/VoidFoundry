"""Supervised native vs Foundry comparison (compare.py): prepare, launch, report, clean.

No real model is ever called. The native side is a fake CLI (a small Python script written under the
test's temp folder that prints recorded stream-json); the Foundry side is the mock adapter (`--test-fake`).
VF_MODEL_CALL_BUDGET is only raised so that the launch budget check can pass; nothing real consumes it.
Every repository is synthetic and lives under pytest's temp folder inside VoidFoundryWorkspaces.
"""
import json
import time
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import compare as cmp
from backend.app import database as db
from backend.app import evaluation as ev
from backend.app.adapters.claude import ClaudeAdapter
from backend.app.gitsafe import git
from backend.app.policy import WORKSPACES
from backend.tests.conftest import schema_copy

TASK = Path(db.ROOT) / "backend/benchmarks/compare-task.json"

FAKE = r'''
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, "cfg.json")))
if "--version" in sys.argv:
    print(cfg.get("version", "2.1.347") + " (Claude Code)")
    sys.exit(0)
prompt = sys.stdin.read()
with open(os.path.join(here, "calls.jsonl"), "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "prompt": prompt}) + "\n")
mode = cfg["mode"]
print(json.dumps({"type": "system", "subtype": "init"}))
if mode == "fail":
    sys.exit(3)
if mode in ("fix", "fix_nousage"):
    with open(os.path.join("src", "slug.py"), "w", newline="\n") as f:
        f.write("import re\n\n\ndef slugify(text):\n    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')\n")
result = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 3}
if mode == "fix":
    result.update(usage={"input_tokens": 6, "output_tokens": 50, "cache_creation_input_tokens": 300,
                         "cache_read_input_tokens": 900}, total_cost_usd=0.05)
print(json.dumps(result))
'''


def write_fake(folder: Path, mode="fix", version="2.1.347") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "fake_claude.py").write_text(FAKE, encoding="utf-8")
    (folder / "cfg.json").write_text(json.dumps(dict(mode=mode, version=version)), encoding="utf-8")
    return folder / "fake_claude.py"


def calls(fake: Path) -> list[dict]:
    log = fake.parent / "calls.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.fixture
def rig(tmp_path, schema_template, monkeypatch):
    assert tmp_path.is_relative_to(WORKSPACES)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    engine = schema_copy(schema_template, tmp_path / "cmp.db")
    engine.dispose()
    return dict(tmp=tmp_path, work=tmp_path / "bench", database=str(tmp_path / "cmp.db"),
                fake=write_fake(tmp_path / "fake"))


def prep(rig, **over):
    args = dict(model="claude-test-model", max_calls=4, timeout=60, database=rig["database"],
                cli_path=str(rig["fake"]), test_fake=True, workdir=rig["work"])
    args.update(over)
    return cmp.prepare(TASK, **args)


def launch(plan_file, plan, **over):
    args = dict(confirm=plan["plan_hash"], allow_real=True, test_fake=True)
    args.update(over)
    return cmp.launch(plan_file, **args)


# ------------------------------------------------------------ prepare

@pytest.mark.slow
def test_prepare_is_deterministic_and_makes_two_separate_copies(rig):
    first_file, first = prep(rig)
    second_file, second = prep(rig)
    assert first["commit"] == second["commit"] and len(first["commit"]) == 40
    assert first["folder"] != second["folder"] and first["plan_hash"] != second["plan_hash"]
    native, foundry = (Path(first["copies"][n]["path"]) for n in ("native", "foundry"))
    assert native != foundry and native.parent == foundry.parent == Path(first["folder"])
    for copy in (native, foundry):
        assert git(["rev-parse", "HEAD"], cwd=copy).strip() == first["commit"]
        assert git(["status", "--porcelain"], cwd=copy) == "" and git(["remote"], cwd=copy).strip() == ""
    assert (native / "src/slug.py").read_text(encoding="utf-8") == (foundry / "src/slug.py").read_text(encoding="utf-8")
    assert first["plan_hash"] == cmp.plan_hash(json.loads(first_file.read_text(encoding="utf-8")))
    assert first["provider"] == "claude" and first["model"] == "claude-test-model"
    assert first["max_model_calls"] == 4 and first["timeout_seconds"] == 60
    assert first["cli_version"] == ClaudeAdapter.version and Path(first["cli_path"]) == rig["fake"].resolve()
    assert calls(rig["fake"]) == []  # prepare only asked for the version: no model call, no run
    text = cmp.summary_text(first_file, first)
    assert text.splitlines()[-1] == f"plan hash: {first['plan_hash']}" and "claude-test-model" in text
    assert "--permission-mode acceptEdits" in text and "--max-turns 4" in text
    assert Path(first["folder"]).is_relative_to(WORKSPACES)
    assert second_file.parent != first_file.parent


def test_prepare_refuses_version_mismatch_and_unsafe_input(rig):
    write_fake(rig["fake"].parent, version="9.9.9")
    with pytest.raises(ev.Refused, match="verified version"):
        prep(rig)
    assert not rig["work"].exists() or not list(rig["work"].iterdir())
    write_fake(rig["fake"].parent)
    with pytest.raises(ev.Refused, match="only for tests"):
        prep(rig, test_fake=False)
    with pytest.raises(ev.Refused, match="invalid model"):
        prep(rig, model="bad model!")
    with pytest.raises(ev.Refused, match="call"):
        prep(rig, max_calls=0)
    with pytest.raises(ev.Refused, match="inside the Void Foundry workspaces"):
        prep(rig, workdir=Path(db.ROOT).parent / "elsewhere-compare-test")
    with pytest.raises(ev.Refused, match="does not exist"):
        prep(rig, database=str(rig["tmp"] / "missing.db"))


# ------------------------------------------------------------ launch refusals

def test_launch_refusals_run_nothing(rig, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "10")
    plan_file, plan = prep(rig)
    with pytest.raises(ev.Refused, match="--confirm"):
        launch(plan_file, plan, confirm="0" * 64)
    with pytest.raises(ev.Refused, match="--allow-real"):
        launch(plan_file, plan, allow_real=False)
    with pytest.raises(ev.Refused, match="--test-fake"):
        launch(plan_file, plan, test_fake=False)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "3")  # plan limit is 4
    with pytest.raises(ev.Refused, match="VF_MODEL_CALL_BUDGET"):
        launch(plan_file, plan)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "10")
    edited = dict(plan, model="another-model")  # edited after prepare, hash not updated
    plan_file.write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(ev.Refused, match="edited after prepare"):
        launch(plan_file, plan)
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    (Path(plan["copies"]["native"]["path"]) / "src/slug.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ev.Refused, match="native copy changed"):
        launch(plan_file, plan)
    git(["checkout", "--", "src/slug.py"], cwd=Path(plan["copies"]["native"]["path"]))
    (Path(plan["copies"]["foundry"]["path"]) / "stray.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ev.Refused, match="foundry copy changed"):
        launch(plan_file, plan)
    assert calls(rig["fake"]) == [] and not (Path(plan["folder"]) / cmp.REPORT_JSON).exists()


# ------------------------------------------------------------ full fake run

@pytest.mark.slow
def test_full_fake_run_reports_both_sides_and_cleans(rig, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    plan_file, plan = prep(rig)
    report = launch(plan_file, plan)
    folder = Path(plan["folder"])
    native, foundry = report["native"], report["foundry"]
    # Native: one run, in copy A, with the flags the plan states and the prompt on standard input.
    [call] = calls(rig["fake"])
    assert Path(call["cwd"]).resolve() == (folder / "native").resolve()
    assert call["argv"] == plan["native_command"][3:] and "-p" in call["argv"]  # [python, -I, script] then flags
    assert call["argv"][call["argv"].index("--permission-mode") + 1] == "acceptEdits"
    assert call["argv"][call["argv"].index("--max-turns") + 1] == "4"
    assert call["argv"][call["argv"].index("--model") + 1] == "claude-test-model"
    assert call["prompt"] == ev.load_suite(TASK).tasks[0].prompt
    assert (folder / "native-stream.jsonl").is_file()
    # Both sides verified, with a diff against the same starting commit.
    for side in (native, foundry):
        assert side["verified"] and side["verification"] == "verified" and side["checks"]["failed"] == 0
        assert side["seconds_to_verified"] == side["total_seconds"] >= 0
        assert side["diff"]["files"] == ["src/slug.py"] and "re.sub" in side["diff"]["text"]
    assert native["stop_reason"] == "completed" and native["calls"] == dict(kind="cli_num_turns", value=3)
    assert foundry["calls"] == dict(kind="foundry_budget_units", value=0)  # mock adapter spends no call
    # Reported usage only: native reported tokens and a cost, the mock reported fewer fields.
    assert native["usage"]["cache_read"] == 900 and native["usage"]["cli_cost_usd"] == 0.05
    assert "requests" not in native["usage"] and "cli_cost_usd" not in foundry["usage"]
    assert report["faster"] in ("native", "foundry", None)
    on_disk = json.loads((folder / cmp.REPORT_JSON).read_text(encoding="utf-8"))
    assert on_disk["plan_hash"] == plan["plan_hash"] and on_disk["native"]["diff"]["files"] == ["src/slug.py"]
    markdown = (folder / cmp.REPORT_MD).read_text(encoding="utf-8")
    assert "not reported" in markdown and "Seconds to a verified result" in markdown
    # Foundry's result stayed on a kept branch in copy B; copy A holds the native commit.
    assert git(["branch", "--list", "vf/*"], cwd=folder / "foundry").strip()
    assert git(["rev-parse", "HEAD"], cwd=folder / "native").strip() == native["revision"]
    # A second launch of the same plan is refused.
    with pytest.raises(ev.Refused, match="already launched|changed since prepare"):
        launch(plan_file, plan)
    # Clean removes exactly the plan folder, not its sibling.
    sibling_file, sibling = prep(rig)
    cmp.clean(plan_file)
    assert not folder.exists() and Path(sibling["folder"]).is_dir() and sibling_file.is_file()
    with Session(db.database(Path(rig["database"]))) as s:
        assert s.scalar(select(db.AgentSession.outcome)) in ("proposed", "blocked")


@pytest.mark.slow
def test_missing_usage_stays_absent(rig, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    write_fake(rig["fake"].parent, mode="fix_nousage")
    plan_file, plan = prep(rig)
    report = launch(plan_file, plan)
    assert report["native"]["usage"] == {} and report["native"]["verified"]
    assert "not reported" in (Path(plan["folder"]) / cmp.REPORT_MD).read_text(encoding="utf-8")


@pytest.mark.slow
def test_native_failure_is_recorded_and_not_retried(rig, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    write_fake(rig["fake"].parent, mode="fail")
    plan_file, plan = prep(rig)
    report = launch(plan_file, plan)
    assert len(calls(rig["fake"])) == 1  # one attempt, no retry
    native = report["native"]
    assert native["stop_reason"] == "exit_code_3" and not native["verified"]
    assert native["verification"] == "not verified" and native["seconds_to_verified"] is None
    assert native["usage"] == {} and native["diff"]["text"] is None and native["checks"]["failing"] == ["no_change"]
    assert report["foundry"]["verified"] and report["faster"] is None  # Foundry still ran, once


# ------------------------------------------------------------ Foundry side: deny immediately

def supervised_task(steps):
    task = ev.load_suite(TASK).tasks[0]
    return ev.Task.model_validate(dict(task.model_dump(), mock_script=[steps]))


@pytest.mark.slow
def test_foundry_denies_non_edit_requests_at_once_and_allows_edits(rig):
    task = supervised_task([
        {"ask": "network", "details": {"url": "https://example.invalid"}},
        {"ask": "command", "details": {"command": "echo hi"}},
        {"ask": "file_change", "details": {"paths": ["src/slug.py"]}},
        {"edit": "src/slug.py", "content": "import re\n\n\ndef slugify(text):\n    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')\n"}])
    repo = ev.make_repo(rig["work"], task)
    engine = db.database(Path(rig["database"]))
    try:
        started = time.monotonic()
        result, used = ev.run_supervised(engine, repo, task, provider="mock", model="m", max_model_calls=0,
                                         timeout=600, allow_real=True)
        assert time.monotonic() - started < 120  # an unanswered request would wait for the 600 s timeout
        assert result.outcome == "verified" and used == 0 and result.branch and result.revision
        with Session(engine) as s:
            rows = {r.kind: r for r in s.scalars(select(db.SessionApproval).filter_by(session_id=result.session_id))}
        assert {k: (r.decision, r.decided_by) for k, r in rows.items()} == {
            "network": ("deny", "benchmark-policy"), "command": ("deny", "benchmark-policy"),
            "file_change": ("allow", "benchmark-policy")}
        assert repo.is_dir()  # the caller's repository and the kept branch are not deleted
    finally:
        engine.dispose()


def test_plain_session_manager_is_unchanged(rig):
    """The hook is a subclass: the standard manager still waits for a human decision."""
    assert ev.SupervisedSessionManager.__mro__[1] is ev.SessionManager
    assert ev.SessionManager._decide is not ev.SupervisedSessionManager._decide


# ------------------------------------------------------------ clean guard

def test_clean_refuses_folders_it_did_not_create(rig):
    plan_file, plan = prep(rig)

    def forged(**over):
        data = dict(plan, **over)
        data["plan_hash"] = cmp.plan_hash({k: v for k, v in data.items() if k != "plan_hash"})
        path = rig["tmp"] / "forged-plan.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    outside = rig["tmp"].parent / "compare-outside-guard"
    outside.mkdir(exist_ok=True)
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    try:
        with pytest.raises(PermissionError):
            cmp.clean(forged(folder=str(outside)))
        unmarked = rig["work"] / "compare-nomarker"
        unmarked.mkdir()
        with pytest.raises(PermissionError):
            cmp.clean(forged(folder=str(unmarked)))
        with pytest.raises(PermissionError):
            cmp.clean(forged(folder=str(WORKSPACES)))
        with pytest.raises(ev.Refused, match="its hash"):
            plan_file.write_text(json.dumps(dict(plan, model="x")), encoding="utf-8")
            cmp.clean(plan_file)
        assert (outside / "keep.txt").is_file() and unmarked.is_dir() and Path(plan["folder"]).is_dir()
    finally:
        for path in (outside / "keep.txt", outside):
            path.unlink() if path.is_file() else path.rmdir()


@pytest.mark.slow
def test_main_command_flow_and_refusals(rig, monkeypatch, capsys):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    base = ["--test-fake"]
    assert cmp.main(["prepare", "--task", str(TASK), "--model", "claude-test-model", "--max-model-calls", "4",
                     "--timeout-seconds", "60", "--database", rig["database"], "--cli-path", str(rig["fake"]),
                     "--workdir", str(rig["work"]), *base]) == 0
    out = capsys.readouterr().out
    digest = out.strip().splitlines()[-1].split()[-1]
    plan_file = next(rig["work"].glob("compare-*/plan.json"))
    assert cmp.main(["launch", "--plan", str(plan_file), "--confirm", "bad", "--allow-real", *base]) == 2
    assert "refused" in capsys.readouterr().out and calls(rig["fake"]) == []
    assert cmp.main(["launch", "--plan", str(plan_file), "--confirm", digest, "--allow-real", *base]) == 0
    assert "clean --plan" in capsys.readouterr().out
    assert cmp.main(["clean", "--plan", str(plan_file)]) == 0
    assert not plan_file.parent.exists()


# ------------------------------------------------------------ review fix round

def resign(plan_file, plan, **over):
    data = dict(plan, **over)
    for key in [k for k, v in over.items() if v is None]:
        del data[key]
    data["plan_hash"] = cmp.plan_hash({k: v for k, v in data.items() if k != "plan_hash"})
    plan_file.write_text(json.dumps(data), encoding="utf-8")
    return data


@pytest.mark.slow
def test_same_request_cap_on_both_sides(rig, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    plan_file, plan = prep(rig)
    assert plan["foundry_command"][-2:] == ["--max-turns", "4"] and plan["native_command"][-4:-2] == ["--max-turns", "4"]
    report = launch(plan_file, plan)
    [call] = calls(rig["fake"])
    assert call["argv"][call["argv"].index("--max-turns") + 1] == "4"
    assert report["native"]["max_turns"] == report["foundry"]["max_turns"] == 4
    assert report["foundry"]["launch_tail"] == ["--max-turns", "4"]  # what the Foundry adapter appends
    assert "--max-turns" in plan_file.read_text(encoding="utf-8")
    assert "agentic turns, not API requests" in report["notes"][0]


@pytest.mark.parametrize("collision", [False, True])
def test_capped_adapter_argv_matches_the_plan_template(monkeypatch, tmp_path, collision):
    """The real adapter plus the cap builds exactly the argv the plan shows (session id aside)."""
    from types import SimpleNamespace
    from backend.app.adapters.wire import Wire
    seen = []

    def capture(self, ctx, argv):
        seen.append(argv)
        raise RuntimeError("stop before any process")

    monkeypatch.setattr(Wire, "launch", capture)
    monkeypatch.setenv("HOME", str(tmp_path))  # the adapter looks for a taken board-tool name in the home config
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    if collision:
        (tmp_path / ".claude.json").write_text('{"mcpServers":{"void_foundry_board":{}}}', encoding="utf-8")
    template = cmp.foundry_command("claude-test-model", 4)
    adapter = cmp.CappedClaudeAdapter(4, approved_argv=template)
    sid = "12345678-1234-5678-1234-567812345678"
    ctx = SimpleNamespace(mode="auto", mode_ceiling="auto", local=True, model="claude-test-model", effort=None, push_card=False,
                          ref=SimpleNamespace(session_id=sid))
    with pytest.raises(RuntimeError):
        list(adapter.start(ctx))
    argv = [sid if a == "<session-uuid>" else a for a in template]
    assert seen[0] == argv
    assert ("--mcp-config" in seen[0]) is not collision
    assert adapter.launch_tail == ["--max-turns", "4"]


def test_fake_cli_must_be_a_script(rig):
    exe = rig["tmp"] / "claude.exe"
    exe.write_text("x", encoding="utf-8")
    with pytest.raises(ev.Refused, match="never an executable"):
        prep(rig, cli_path=str(exe))


@pytest.mark.slow
def test_second_launch_after_a_crash_is_refused_by_the_lock(rig, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    plan_file, plan = prep(rig)

    def boom(*a, **k):
        raise RuntimeError("crash")

    monkeypatch.setattr(cmp, "run_foundry", boom)
    with pytest.raises(RuntimeError):
        launch(plan_file, plan)
    assert (Path(plan["folder"]) / cmp.LOCK).is_file() and len(calls(rig["fake"])) == 1
    with pytest.raises(ev.Refused, match="launched.lock"):
        launch(plan_file, plan)
    assert len(calls(rig["fake"])) == 1  # native did not run again
    with pytest.raises(ev.Refused, match="launched.lock"):
        cmp._take_lock(Path(plan["folder"]))


@pytest.mark.slow
def test_default_database_is_inside_the_plan_folder_and_never_the_app_database(rig, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    app_db = rig["tmp"] / "app.db"
    monkeypatch.setenv("VF_DATABASE", str(app_db))
    plan_file, plan = prep(rig, database=None)
    folder = Path(plan["folder"])
    assert Path(plan["database"]).parent == folder and Path(plan["database"]).is_file()
    assert not app_db.exists()
    launch(plan_file, plan)
    engine = db.database(Path(plan["database"]))
    try:
        with Session(engine) as s:
            assert s.scalar(select(db.AgentSession.id)) is not None
    finally:
        engine.dispose()
    assert not app_db.exists()
    # Naming the app database is refused at prepare and at launch.
    shutil_copy = rig["tmp"] / "x.db"
    shutil_copy.write_bytes(Path(plan["database"]).read_bytes())
    monkeypatch.setenv("VF_DATABASE", str(shutil_copy))
    with pytest.raises(ev.Refused, match="app database"):
        prep(rig, database=str(shutil_copy))
    plan_file2, plan2 = prep(rig)
    data = resign(plan_file2, plan2, database=str(shutil_copy))
    with pytest.raises(ev.Refused, match="app database"):
        launch(plan_file2, data)


@pytest.mark.slow
def test_plan_commands_and_missing_keys_are_clean_refusals(rig, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    plan_file, plan = prep(rig)
    data = resign(plan_file, plan, native_command=[*plan["native_command"], "--dangerously-skip-permissions"])
    with pytest.raises(ev.Refused, match="command line"):
        launch(plan_file, data)
    data = resign(plan_file, plan, foundry_command=plan["foundry_command"][:-2])
    with pytest.raises(ev.Refused, match="command line"):
        launch(plan_file, data)
    for key in ("copies", "native_command", "cli_path", "database", "max_model_calls"):
        data = resign(plan_file, plan, **{key: None})
        with pytest.raises(ev.Refused, match="missing a field"):
            launch(plan_file, data)
    assert calls(rig["fake"]) == []
    # A real-run plan (no --test-fake) refuses when Foundry's resolved executable differs from the plan's.
    other = write_fake(rig["tmp"] / "fake2")
    monkeypatch.setattr(cmp, "resolve_cli", lambda name: [str(rig["fake"].resolve())])
    real_file, real_plan = cmp.prepare(TASK, model="claude-test-model", max_calls=4, timeout=60,
                                       database=rig["database"], workdir=rig["work"])
    monkeypatch.setattr(cmp, "resolve_cli", lambda name: [str(other.resolve())])
    with pytest.raises(ev.Refused, match="executable changed"):
        launch(real_file, real_plan, test_fake=False)
    assert calls(rig["fake"]) == [] and calls(other) == []


@pytest.mark.slow
def test_gate_findings_and_notes_are_reported(rig, monkeypatch):
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    data = json.loads(TASK.read_text(encoding="utf-8"))
    data["tasks"][0]["mock_script"][0].append({"edit": "docs_extra.md", "content": "outside src\n"})
    task_file = rig["tmp"] / "task-outside.json"
    task_file.write_text(json.dumps(data), encoding="utf-8")
    plan_file, plan = cmp.prepare(task_file, model="claude-test-model", max_calls=4, timeout=60,
                                  database=rig["database"], cli_path=str(rig["fake"]), test_fake=True,
                                  workdir=rig["work"])
    report = launch(plan_file, plan)
    foundry = report["foundry"]
    assert foundry["outcome"] == "failed" and foundry["gate_findings"] and foundry["failed_only_on_findings"]
    assert foundry["stop_reason"] == "failed" and report["native"]["verified"]
    assert any("only on exit-gate findings" in n for n in report["notes"])
    markdown = (Path(plan["folder"]) / cmp.REPORT_MD).read_text(encoding="utf-8")
    assert "Foundry gate findings" in markdown and "Gate findings" in markdown


@pytest.mark.slow
def test_timeout_note_and_kill_errors_do_not_stop_the_report(rig, monkeypatch):
    class Dead:
        pid = 1

        def kill(self):
            raise OSError("gone")

    with monkeypatch.context() as inner:
        inner.setattr(cmp.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no taskkill")))
        cmp._kill_tree(Dead())  # swallowed
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "4")
    plan_file, plan = prep(rig)
    original = cmp.run_native

    def timed_out(*a, **k):
        side = original(*a, **k)
        return dict(side, stop_reason="timeout")

    monkeypatch.setattr(cmp, "run_native", timed_out)
    report = launch(plan_file, plan)
    assert any("timed out and was killed" in n for n in report["notes"])


def test_clean_command_says_what_it_leaves(rig, monkeypatch, capsys):
    plan_file, plan = prep(rig)
    assert cmp.main(["clean", "--plan", str(plan_file)]) == 0
    out = capsys.readouterr().out
    assert "not deleted" in out and "worktree" in out and "rows" in out
