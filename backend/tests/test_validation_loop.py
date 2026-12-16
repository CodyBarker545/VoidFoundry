"""Milestone D wired into task runs (validation_loop.py): validate, correct in the same session, or
escalate. Local mode with real Git worktrees and a real pytest profile on a synthetic repository;
the agent is the scripted MockAdapter, so no model runs (VF_MODEL_CALL_BUDGET=0)."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import execution as ex
from backend.app import local as lm
from backend.app import main, projects, validation as v
from backend.app.adapters.mock import MockAdapter
from backend.app.correction import CorrectionPolicy
from backend.app.gitsafe import git
from backend.tests.test_execution import commit
from backend.tests.test_execution_core import Fake, drive, executions, plan_reply, rig, scoped, start  # noqa: F401
from backend.tests.test_orchestration import HEADERS

PY = str(Path(sys.executable).resolve())
TESTS = v.Check(name="tests", kind="test", program=PY, parser="pytest", timeout=120,
                args=("-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider", "tests"))
GOOD = "def add(a, b):\n    return a + b\n"
BROKEN = "def add(a, b):\n    return a - b\n"
TEST = ("from src.calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n\n\n"
        "def test_zero():\n    assert add(0, 0) == 0\n")


def edit(path, content):
    return {"edit": path, "content": content}


@pytest.fixture
def loop(rig, monkeypatch, tmp_path):
    monkeypatch.setattr(v, "VALIDATIONS", tmp_path / "validation")
    monkeypatch.setattr(v, "BASE_CACHE", tmp_path / "validation-cache")
    (rig.root / "src" / "__init__.py").write_text("")
    (rig.root / "src" / "calc.py").write_text(GOOD)
    (rig.root / "tests" / "test_calc.py").write_text(TEST)
    commit(rig.root, "calc")
    prompts = []

    class Agent(MockAdapter):
        def turn(self, ctx, text):
            prompts.append(text)
            yield from super().turn(ctx, text)

    def run(turns, *, profile=(TESTS,), rounds=2, validation=True, writes=("source", "tests")):
        spec = rig.make(mode_ceiling="ask", role_write=dict(gameplay_engineer=list(writes), qa_engineer=["tests"]))
        if validation:
            spec = spec.model_copy(update=dict(validation=projects.ValidationSetup(
                profile=v.ValidationProfile(checks=tuple(profile)), correction=CorrectionPolicy(max_rounds=rounds))))
        rig.state["spec"] = spec
        fake = Fake(chat=[plan_reply(scoped("fix", "gameplay_engineer", scope=["src/**", "tests/**"]))])
        app = main.create(rig.engine, {}, chat_providers={"mock": fake},
                          adapters={"mock": lambda: Agent([list(t) for t in turns])}, local_worker=lm.LocalWorker())
        client = TestClient(app, base_url="http://localhost", headers=HEADERS)
        client.__enter__()
        pid, _, _, run_id = start(client, None)
        state = drive(client, run_id, timeout=180)
        row = executions(rig.engine)[-1]
        view = client.get(f"/api/projects/{pid}/runs/{run_id}").json()
        return dict(client=client, pid=pid, run_id=run_id, state=state, row=row, out=row.output or {},
                    view=view["entries"][0])

    opened = []

    def tracked(*a, **kw):
        result = run(*a, **kw)
        opened.append(result)
        return result

    yield SimpleNamespace(run=tracked, prompts=prompts, root=rig.root, engine=rig.engine)
    for r in opened:
        sid = r["out"].get("session_id")
        if sid and r["out"].get("branch"):
            r["client"].post(f"/api/projects/{r['pid']}/sessions/{sid}/discard")
        r["client"].__exit__(None, None, None)



def rows(engine, model):
    with Session(engine) as s:
        return s.scalars(select(model).order_by(model.created_at)).all()


def test_passes_first_time(loop):
    r = loop.run([[edit("src/calc.py", GOOD + "\n\ndef sub(a, b):\n    return a - b\n")]])
    assert r["state"].state == "completed" and r["out"]["status"] == "proposed"
    assert r["out"]["validation"] == dict(status="passed", attempts=1, rounds=0)
    [run] = rows(loop.engine, db.ValidationRun)
    assert run.passed and run.checks[0]["total"] == 3 and not run.failures  # test_calc (2) + test_taunt
    assert not rows(loop.engine, db.CorrectionRequest) and len(loop.prompts) == 1
    assert r["view"]["validation"]["attempts"][0]["passed"] is True


def test_fixed_in_the_second_round_through_the_same_session(loop):
    r = loop.run([[edit("src/calc.py", BROKEN)], [edit("src/calc.py", GOOD)]])
    assert r["out"]["status"] == "proposed"
    assert r["out"]["validation"] == dict(status="passed", attempts=2, rounds=1)
    first, second = rows(loop.engine, db.ValidationRun)
    assert not first.passed and {f["detail"] for f in first.failures} == {"test_regression"} and second.passed
    [request] = rows(loop.engine, db.CorrectionRequest)
    assert request.round == 1 and "tests/test_calc.py::test_add" in request.message
    # The correction went into the same session as a second turn, with the failing evidence.
    assert len(loop.prompts) == 2 and loop.prompts[1] == request.message and "Must not:" in request.message
    with Session(loop.engine) as s:
        session = s.scalar(select(db.AgentSession).filter_by(execution_id=r["row"].id))
        assert session.turns == 2 and session.outcome == "proposed"
    # The branch holds the corrected code.
    assert git(["show", f"{r['out']['branch']}:src/calc.py"], cwd=loop.root) == GOOD
    view = r["view"]["validation"]
    assert [a["passed"] for a in view["attempts"]] == [False, True] and view["corrections"][0]["round"] == 1


def test_fails_twice_and_escalates_holding_the_branch(loop):
    r = loop.run([[edit("src/calc.py", BROKEN)], [edit("src/calc.py", BROKEN + "# tried\n")]])
    out = r["out"]
    assert r["state"].state == "completed" and out["status"] == "blocked"
    assert out["validation"]["status"] == "escalated"
    assert out["validation"]["escalation"]["trigger"] == "ineffective_correction"
    [escalation] = rows(loop.engine, db.Escalation)
    assert len(escalation.package["attempts"]) == 2 and "abandon" in escalation.package["options"]
    # Merging needs the operator's explicit confirmation, like review-gate findings.
    url = f"/api/projects/{r['pid']}/sessions/{out['session_id']}/merge"
    assert r["client"].post(url, json={}).json()["detail"]["code"] == "findings"
    assert r["view"]["validation"]["escalation"]["trigger"] == "ineffective_correction"


def test_correction_rounds_are_bounded_by_the_project_setting(loop):
    r = loop.run([[edit("src/calc.py", BROKEN)]], rounds=0)
    assert r["out"]["validation"]["escalation"]["trigger"] == "rounds_exhausted"
    assert not rows(loop.engine, db.CorrectionRequest) and len(loop.prompts) == 1


def test_weakening_tests_during_a_correction_escalates(loop):
    weakened = "from src.calc import add\n\n\ndef test_zero():\n    assert add(0, 0) == 0\n"
    r = loop.run([[edit("src/calc.py", BROKEN)], [edit("tests/test_calc.py", weakened)]])
    out = r["out"]
    assert out["status"] == "blocked" and out["validation"]["escalation"]["trigger"] == "test_weakening"
    second = rows(loop.engine, db.ValidationRun)[1]
    assert any(f["detail"] == "test removed" and f["test"] == "test_add" for f in second.integrity)


def test_a_missing_tool_goes_to_the_operator_without_a_correction(loop):
    missing = v.Check(name="lint", kind="lint", program="C:/no/such/linter.exe")
    r = loop.run([[edit("src/calc.py", GOOD + "# ok\n")]], profile=(missing,))
    assert r["out"]["validation"]["escalation"]["trigger"] == "environment"
    assert not rows(loop.engine, db.CorrectionRequest) and len(loop.prompts) == 1
    [run] = rows(loop.engine, db.ValidationRun)
    assert run.failures[0]["route"] == "operator"


def test_no_profile_keeps_the_previous_behaviour(loop):
    r = loop.run([[edit("src/calc.py", BROKEN)]], validation=False)
    assert r["out"]["status"] == "proposed" and "validation" not in r["out"]
    assert not rows(loop.engine, db.ValidationRun) and r["view"]["validation"] is None


def test_a_validation_profile_binds_approvals_only_when_set(rig):
    plain = rig.make()
    setup = projects.ValidationSetup(profile=v.ValidationProfile(checks=(TESTS,)))
    with_profile = plain.model_copy(update=dict(validation=setup))
    stricter = plain.model_copy(update=dict(validation=setup.model_copy(update=dict(
        correction=CorrectionPolicy(max_rounds=1)))))
    legacy = ex.digest(dict(permissions=plain.permissions.model_dump(mode="json"),
                            execution={k: val for k, val in plain.execution.model_dump(mode="json").items()
                                       if ex.RUNTIME_DEFAULTS.get(k, object()) != val}))
    assert ex.policy_hash(plain) == legacy
    assert len({ex.policy_hash(plain), ex.policy_hash(with_profile), ex.policy_hash(stricter)}) == 3
