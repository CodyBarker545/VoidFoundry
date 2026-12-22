"""Milestone F evaluation foundation: the benchmark runner, results, routes and migration.

Mock adapter only: no model is called (VF_MODEL_CALL_BUDGET stays 0 except where a test sets it for a
scripted stand-in that is never a real CLI). Every repository is synthetic and lives under pytest's
temp folder inside VoidFoundryWorkspaces.
"""
import copy
import json
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import evaluation as ev
from backend.app import main
from backend.app.adapters.mock import MockAdapter
from backend.app.policy import WORKSPACES
from backend.app.providers import Mock
from backend.tests.conftest import schema_copy
from backend.tests.test_orchestration import HEADERS

SMOKE = Path(db.ROOT) / "backend/benchmarks/smoke.json"


class FakeReal(MockAdapter):
    """Scripted stand-in that counts as a real adapter for the budget; it never starts a CLI."""
    real = True


@pytest.fixture
def rig(tmp_path, schema_template, monkeypatch):
    assert tmp_path.is_relative_to(WORKSPACES)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "0")
    engine = schema_copy(schema_template, tmp_path / "ev.db")
    work = tmp_path / "bench"
    yield engine, work
    engine.dispose()


def smoke():
    return ev.load_suite(SMOKE)


def one_task(extra_steps=()):
    data = json.loads(SMOKE.read_text(encoding="utf-8"))
    data["tasks"] = data["tasks"][:1]
    data["tasks"][0]["mock_script"][0].extend(extra_steps)
    return ev.Suite.model_validate(data)


def rows(engine, run_id):
    with Session(engine) as s:
        return s.scalars(select(db.BenchmarkResult).filter_by(run_id=run_id)
                         .order_by(db.BenchmarkResult.created_at, db.BenchmarkResult.task_key)).all()


# ------------------------------------------------------------ suite format

def test_suite_parses_and_hashes():
    suite = smoke()
    assert [t.key for t in suite.tasks] == ["fix_add", "fix_mul"]
    assert suite.digest() == smoke().digest() and len(suite.digest()) == 64
    data = json.loads(SMOKE.read_text(encoding="utf-8"))
    data["tasks"][0]["prompt"] += " Again."
    assert ev.Suite.model_validate(data).digest() != suite.digest()


@pytest.mark.parametrize("change", [
    lambda d: d["tasks"][0]["verify"][0].update(args=["-c", "print(1)"]),
    lambda d: d["tasks"][0]["verify"][0].update(args=["missing.py"]),
    lambda d: d["tasks"][0]["files"].update({".git/hooks/x": "boom"}),
    lambda d: d["tasks"][0]["files"].update({"../escape.py": "x"}),
    lambda d: d["tasks"].append(copy.deepcopy(d["tasks"][0])),
    lambda d: d["tasks"][0].update(program="C:/Windows/System32/cmd.exe"),
])
def test_suite_refuses_unsafe_or_malformed(change):
    data = json.loads(SMOKE.read_text(encoding="utf-8"))
    change(data)
    with pytest.raises(ValidationError):
        ev.Suite.model_validate(data)


def test_load_suite_refuses_invalid_file(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{\"name\": \"x\"}", encoding="utf-8")
    with pytest.raises(ev.Refused):
        ev.load_suite(path)


# ------------------------------------------------------------ mock run

@pytest.mark.slow
def test_mock_run_records_one_result_per_attempt(rig):
    engine, work = rig
    run_id = ev.run_suite(engine, smoke(), provider="mock", model="m", repetitions=1, max_model_calls=0,
                          max_seconds=120, workdir=work, profile_revision="rev1")
    results = {r.task_key: r for r in rows(engine, run_id)}
    assert set(results) == {"fix_add", "fix_mul"}
    assert results["fix_add"].outcome == "verified" and results["fix_mul"].outcome == "failed"
    assert results["fix_add"].checks["passed"] == 1 and results["fix_add"].checks["failed"] == 0
    assert results["fix_mul"].checks["failing"] == ["check"]
    assert results["fix_add"].session_id and results["fix_add"].usage == {}
    with Session(engine) as s:
        run = s.get(db.EvaluationRun, run_id)
        assert (run.state, run.stop_reason) == ("completed", None)
        assert run.budget == dict(max_model_calls=0, max_seconds=120, repetitions=1)
        assert run.used["model_calls"] == 0
        assert run.configuration["provider"] == "mock" and run.configuration["model"] == "m"
        assert run.configuration["strategy"] == "single-agent" and run.configuration["profile_revision"] == "rev1"
        assert len(run.configuration["configuration_version"]) == 64
        assert run.suite == "smoke" and run.suite_hash == smoke().digest()
    info = ev.summary(engine, run_id)
    assert info["attempts"] == 2 and info["verified_rate"] == 0.5 and info["median_seconds"] is not None
    assert info["usage"] == dict(totals={}, reported_by={})
    # Synthetic repositories lived only under the work folder and are gone.
    assert work.is_relative_to(WORKSPACES) and not list(work.iterdir())


@pytest.mark.slow
def test_repetitions_multiply_attempts(rig):
    engine, work = rig
    run_id = ev.run_suite(engine, one_task(), provider="mock", model="m", repetitions=2, max_model_calls=0,
                          max_seconds=120, workdir=work)
    assert sorted(r.repetition for r in rows(engine, run_id)) == [1, 2]


def test_absent_usage_stays_absent(rig):
    engine, work = rig
    suite = one_task([{"usage": {"input_tokens": 7, "output_tokens": 2}}])
    run_id = ev.run_suite(engine, suite, provider="mock", model="m", repetitions=1, max_model_calls=0,
                          max_seconds=120, workdir=work)
    usage = rows(engine, run_id)[0].usage
    assert usage["uncached_input"] == 7 and usage["output"] == 2
    assert "cache_read" not in usage and "cli_cost_usd" not in usage
    info = ev.summary(engine, run_id)
    assert info["usage"]["totals"] == {"uncached_input": 7, "output": 2, "turns": 1}
    assert "cache_read" not in info["usage"]["totals"]


# ------------------------------------------------------------ budgets

@pytest.mark.slow
def test_budget_stop_by_model_calls(rig, monkeypatch):
    engine, work = rig
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "50")
    adapters = {"claude": lambda script: FakeReal(script)}
    run_id = ev.run_suite(engine, smoke(), provider="claude", model="m", repetitions=1, max_model_calls=1,
                          max_seconds=120, allow_real=True, workdir=work, adapters=adapters)
    got = rows(engine, run_id)
    assert sorted(r.outcome for r in got).count("skipped") == 1 and len(got) == 2
    with Session(engine) as s:
        run = s.get(db.EvaluationRun, run_id)
        assert (run.state, run.stop_reason) == ("stopped", "budget")
        assert run.used["model_calls"] == 1 and run.used["stopped_by"] == "model_calls"
    assert ev.summary(engine, run_id)["attempts"] == 1


def test_environment_budget_caps_the_run(rig, monkeypatch):
    engine, work = rig
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    adapters = {"claude": lambda script: FakeReal(script)}
    run_id = ev.run_suite(engine, smoke(), provider="claude", model="m", repetitions=1, max_model_calls=99,
                          max_seconds=120, allow_real=True, workdir=work, adapters=adapters)
    with Session(engine) as s:
        run = s.get(db.EvaluationRun, run_id)
        assert run.state == "stopped" and run.used["model_calls"] == 1


@pytest.mark.slow
def test_budget_stop_by_time_with_injected_clock(rig):
    engine, work = rig
    ticks = iter(range(0, 10_000, 60))
    run_id = ev.run_suite(engine, smoke(), provider="mock", model="m", repetitions=3, max_model_calls=0,
                          max_seconds=150, workdir=work, clock=lambda: next(ticks))
    got = rows(engine, run_id)
    assert len(got) == 6 and {r.outcome for r in got} >= {"skipped"} and sum(r.outcome != "skipped" for r in got) >= 1
    with Session(engine) as s:
        run = s.get(db.EvaluationRun, run_id)
        assert (run.state, run.stop_reason, run.used["stopped_by"]) == ("stopped", "budget", "seconds")


def test_real_provider_refused_without_flag_or_budget(rig, monkeypatch):
    engine, work = rig

    def boom(script):
        raise AssertionError("adapter must not be created")

    adapters = {"claude": boom}
    with pytest.raises(ev.Refused):  # no flag, no budget
        ev.run_suite(engine, smoke(), provider="claude", model="m", repetitions=1, max_model_calls=5,
                     max_seconds=60, workdir=work, adapters=adapters)
    with pytest.raises(ev.Refused):  # flag, but a zero environment budget
        ev.run_suite(engine, smoke(), provider="claude", model="m", repetitions=1, max_model_calls=5,
                     max_seconds=60, allow_real=True, workdir=work, adapters=adapters)
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "5")
    with pytest.raises(ev.Refused):  # budget, but no flag
        ev.run_suite(engine, smoke(), provider="claude", model="m", repetitions=1, max_model_calls=5,
                     max_seconds=60, workdir=work, adapters=adapters)
    with Session(engine) as s:
        assert s.scalar(select(db.EvaluationRun)) is None


# ------------------------------------------------------------ operator command

@pytest.mark.slow
def test_cli_run_show_and_refusal(rig, monkeypatch, capsys):
    engine, work = rig
    monkeypatch.setattr(db, "database", lambda path=None: engine)
    monkeypatch.setattr(ev, "WORKSPACES", work.parent)
    code = ev.main(["run", "--suite", str(SMOKE), "--provider", "mock", "--model", "m", "--repetitions", "1",
                    "--max-model-calls", "0", "--max-seconds", "120", "--note", "operator text"])
    out = capsys.readouterr().out
    assert code == 0 and "state=completed" in out and "rate=50%" in out
    with Session(engine) as s:
        run = s.scalar(select(db.EvaluationRun))
        run_id = run.id
        assert run.note_length == len("operator text") and "operator text" not in json.dumps(run.configuration)
    assert ev.main(["show", run_id]) == 0
    shown = capsys.readouterr().out
    assert "fix_add #1 verified" in shown and "fix_mul #1 failed" in shown
    assert ev.main(["show", "nope"]) == 1
    capsys.readouterr()
    code = ev.main(["run", "--suite", str(SMOKE), "--provider", "claude", "--model", "m",
                    "--max-model-calls", "3", "--max-seconds", "60"])
    assert code == 2 and "--allow-real" in capsys.readouterr().out
    with Session(engine) as s:
        assert len(s.scalars(select(db.EvaluationRun)).all()) == 1


# ------------------------------------------------------------ routes

def seeded(engine, runs=3):
    with Session(engine) as s, s.begin():
        for i in range(runs):
            run = db.EvaluationRun(suite="smoke", suite_hash="0" * 64, state="completed", budget={}, used=dict(
                model_calls=0, seconds=1.0), configuration=dict(provider="mock", model="m", strategy="single-agent"),
                note_length=0)
            s.add(run)
            s.flush()
            s.add_all([db.BenchmarkResult(run_id=run.id, task_key="t", repetition=1, outcome="verified",
                                          checks={}, seconds=2.0, usage={"output": 3}),
                       db.BenchmarkResult(run_id=run.id, task_key="u", repetition=1, outcome="failed",
                                          checks={}, seconds=4.0, usage={})])
        return run.id


def test_routes_list_show_guard_and_caps(rig):
    engine, _ = rig
    last = seeded(engine)
    app = FastAPI()
    app.include_router(ev.router(engine))
    client = TestClient(app, base_url="http://localhost")
    assert client.get("/api/evaluation/runs").status_code == 403
    assert client.get("/api/evaluation/runs/x", headers={"origin": "http://evil.test"}).status_code == 403
    client.headers.update(HEADERS)
    listed = client.get("/api/evaluation/runs", params={"limit": 2}).json()
    assert listed["total"] == 3 and len(listed["runs"]) == 2
    assert listed["runs"][0]["verified_rate"] == 0.5 and listed["runs"][0]["usage"]["totals"] == {"output": 3}
    assert len(client.get("/api/evaluation/runs", params={"limit": 2, "offset": 2}).json()["runs"]) == 1
    detail = client.get(f"/api/evaluation/runs/{last}").json()
    assert detail["id"] == last and len(detail["results"]) == 2 and detail["median_seconds"] == 3.0
    assert len(client.get(f"/api/evaluation/runs/{last}", params={"limit": 1}).json()["results"]) == 1
    assert client.get("/api/evaluation/runs/missing").status_code == 404
    assert client.get("/api/evaluation/runs", params={"limit": 101}).status_code == 422
    assert client.get(f"/api/evaluation/runs/{last}", params={"limit": 501}).status_code == 422
    assert client.post("/api/evaluation/runs", headers=HEADERS).status_code == 405


def test_router_is_registered_on_the_app(rig):
    engine, _ = rig
    client = TestClient(main.create(engine, {"mock": Mock()}), base_url="http://localhost", headers=HEADERS)
    assert client.get("/api/evaluation/runs").json() == dict(total=0, runs=[])
    assert client.post("/api/evaluation/runs").status_code == 405  # no route starts a run


# ------------------------------------------------------------ migration

def test_migration_upgrade_downgrade_single_head(empty_engine):
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = empty_engine
    assert ScriptDirectory.from_config(config).get_heads() == ["w690"]
    command.upgrade(config, "head")
    tables = set(inspect(empty_engine).get_table_names())
    assert {"evaluation_runs", "benchmark_results"} <= tables and "human_ratings" not in tables
    columns = {c["name"] for c in inspect(empty_engine).get_columns("benchmark_results")}
    assert {"run_id", "task_key", "repetition", "outcome", "checks", "seconds", "usage", "session_id"} <= columns
    command.downgrade(config, "r640")
    assert not {"evaluation_runs", "benchmark_results"} & set(inspect(empty_engine).get_table_names())
    command.upgrade(config, "head")
    command.downgrade(config, "base")


# ------------------------------------------------------------ fix round

def test_cli_database_option_and_unmigrated_refusal(rig, tmp_path, capsys):
    engine, _ = rig
    assert ev.main(["show", "nope", "--database", str(tmp_path / "ev.db")]) == 1
    out = capsys.readouterr().out
    assert f"database: {tmp_path / 'ev.db'}".replace("\\", "/") in out.replace("\\", "/")
    bare = tmp_path / "bare.db"
    db.database(bare).connect().close()  # an empty SQLite file, no tables
    assert ev.main(["show", "x", "--database", str(bare)]) == 2
    assert "not migrated to s650" in capsys.readouterr().out
    assert ev.main(["run", "--suite", str(SMOKE), "--provider", "mock", "--model", "m", "--max-model-calls", "0",
                    "--max-seconds", "5", "--database", str(bare)]) == 2
    assert "alembic upgrade head" in capsys.readouterr().out
    assert ev.main(["show", "x", "--database", str(tmp_path / "missing.db")]) == 2
    assert "does not exist" in capsys.readouterr().out
    assert not (tmp_path / "missing.db").exists()


def test_safe_remove_only_deletes_runner_folders(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    outside = tmp_path / "bench-outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    with pytest.raises(PermissionError):
        ev.safe_remove(outside, base)
    nested = base / "bench-a" / "bench-b"
    nested.mkdir(parents=True)
    with pytest.raises(PermissionError):
        ev.safe_remove(nested, base)
    other = base / "other"
    other.mkdir()
    with pytest.raises(PermissionError):
        ev.safe_remove(other, base)
    assert (outside / "keep.txt").exists() and nested.exists() and other.exists()
    mine = base / "bench-mine"
    mine.mkdir()
    ev.safe_remove(mine, base)
    assert not mine.exists()


def test_failure_path_cleans_up_and_marks_configuration(rig):
    from backend.app import local

    class Boom(MockAdapter):
        def turn(self, ctx, text):
            raise RuntimeError("adapter fault")
            yield

    engine, work = rig
    run_id = ev.run_suite(engine, one_task(), provider="mock", model="m", repetitions=1, max_model_calls=0,
                          max_seconds=120, workdir=work, adapters={"mock": lambda script: Boom(script)})
    assert [r.outcome for r in rows(engine, run_id)] == ["error"]
    assert not list(work.iterdir())
    assert not any(local.WORKTREES.rglob("*")) if local.WORKTREES.exists() else True
    with Session(engine) as s:
        assert s.get(db.EvaluationRun, run_id).configuration["profile_injected"] is False
        project = s.scalar(select(db.Project))
        assert project.name.startswith("benchmark ") and not Path(project.path).exists()


@pytest.mark.parametrize("path,provider", [("suite", "mock"), ("suite", "claude"), ("supervised", "mock"),
                                           ("supervised", "claude")])
def test_benchmark_sessions_are_unattended_so_a_push_is_refused_without_a_card(rig, monkeypatch, path, provider):
    """T-PUSH-APPROVE: benchmarks start "human" sessions that nobody watches. The "claude" cases use a
    scripted stand-in that spends a budget unit like a real adapter: no CLI and no model."""
    engine, work = rig
    if provider != "mock":
        monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "1")
    seen = []

    class Recording(MockAdapter):
        real = provider != "mock"

        def start(self, ctx):
            seen.append(ctx)
            yield from super().start(ctx)

    suite = one_task([{"shell": "git push origin main"}])
    options = dict(provider=provider, model="m", max_model_calls=1, allow_real=True,
                   adapters={provider: Recording})
    if path == "suite":
        ev.run_suite(engine, suite, repetitions=1, max_seconds=60, workdir=work, **options)
    else:
        repo = ev.make_repo(work, suite.tasks[0])
        ev.run_supervised(engine, repo, suite.tasks[0], timeout=60, **options)
    assert [ctx.push_card for ctx in seen] == [False]
    with Session(engine) as s:
        [approval] = [a for a in s.scalars(select(db.SessionApproval)) if a.details.get("push")]
    assert (approval.decision, approval.decided_by) == ("deny", "platform")
