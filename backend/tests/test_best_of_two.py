"""Best of two (Milestone D, opt-in): one task dispatched to Claude and Codex under one contract.
Local mode, real Git worktrees of a synthetic repository, scripted mock adapters registered under
the `claude` and `codex` names, platform validation with substituted passing checks. No model runs
(VF_MODEL_CALL_BUDGET=0)."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app import database as db
from backend.app import execution as ex
from backend.app import local as lm
from backend.app import main, projects
from backend.app import validation as v
from backend.app.adapters.mock import MockAdapter
from backend.app.correction import CorrectionPolicy
from backend.app.gitsafe import git
from backend.tests.test_execution import commit
from backend.tests.test_execution_core import Fake, executions, plan_reply, rig, scoped, settle, start  # noqa: F401
from backend.tests.test_orchestration import HEADERS
from backend.tests.test_validation_loop import GOOD, TEST, TESTS, edit

CLAUDE_EDIT = GOOD + "\n\ndef sub(a, b):\n    return a - b\n"
CODEX_EDIT = GOOD + "\n\ndef mul(a, b):\n    return a * b\n"


def build(spec, *, providers=("mock", "claude", "codex"), **execution) -> projects.ProjectSpec:
    """Re-validate a rig spec with other permitted providers and execution settings."""
    data = spec.model_dump()
    data["permissions"] = dict(data["permissions"], providers=list(providers))
    data["execution"] = dict(data["execution"], **execution)
    return projects.ProjectSpec.model_validate(data)


@pytest.fixture
def pair_rig(rig, monkeypatch, tmp_path):
    monkeypatch.setattr(v, "VALIDATIONS", tmp_path / "validation")
    monkeypatch.setattr(v, "BASE_CACHE", tmp_path / "validation-cache")
    (rig.root / "src" / "__init__.py").write_text("")
    (rig.root / "src" / "calc.py").write_text(GOOD)
    (rig.root / "tests" / "test_calc.py").write_text(TEST)
    commit(rig.root, "calc")
    monkeypatch.setattr(v, "execute", lambda root, revision, profile, *, runner: (
        v.CheckRun(name=TESTS.name, kind=TESTS.kind, exit_code=0, seconds=0, parsed=v.Parsed(total=3)),))
    opened = []

    def run(*, claude=None, codex=None, tasks=None, best_of_two=True, only=None, **execution):
        base = rig.make(mode_ceiling="ask", role_write=dict(gameplay_engineer=["source", "tests"],
                                                            qa_engineer=["tests"]))
        spec = build(base, best_of_two=best_of_two, concurrency=execution.pop("concurrency", 2), **execution)
        spec = spec.model_copy(update=dict(validation=projects.ValidationSetup(
            profile=v.ValidationProfile(checks=(TESTS,)), correction=CorrectionPolicy(max_rounds=0),
            review=projects.ReviewPolicy(mode="off", opt_out_reason="Synthetic review opt-out"))))
        rig.state["spec"] = spec
        scripts = dict(claude=claude if claude is not None else [[edit("src/calc.py", CLAUDE_EDIT)]],
                       codex=codex if codex is not None else [[edit("src/calc.py", CODEX_EDIT)]])
        fake = Fake(chat=[plan_reply(*(tasks or [scoped("fix", "gameplay_engineer", scope=["src/**", "tests/**"])]))])
        app = main.create(rig.engine, {}, chat_providers={"mock": fake}, local_worker=lm.LocalWorker(),
                          adapters={name: (lambda script=script: MockAdapter([list(t) for t in script]))
                                    for name, script in scripts.items() if only is None or name in only})
        client = TestClient(app, base_url="http://localhost", headers=HEADERS)
        client.__enter__()
        opened.append(client)
        pid, base_url, cid, run_id = start(client, None)
        return SimpleNamespace(client=client, pid=pid, cid=cid, run_id=run_id, spec=spec, base_url=base_url,
                               executor=app.state.executor, engine=rig.engine, root=rig.root)

    yield SimpleNamespace(run=run, engine=rig.engine, root=rig.root, rig=rig)
    for client in opened:
        client.__exit__(None, None, None)


def settled(p, ticks=1):
    for _ in range(ticks):
        p.executor.tick()
        settle(p.client, timeout=120)


def run_state(p, run_id=None):
    with Session(p.engine) as s:
        run = s.get(db.PlanRun, run_id or p.run_id)
        return run.state, run.detail


def view(p):
    return p.client.get(f"/api/projects/{p.pid}/runs/{p.run_id}").json()["entries"][0]


def decide(p, winner, loser, **over):
    body = dict(other_execution_id=loser["id"], winner_execution_id=winner["id"],
                expected_winner_revision=tip(p, winner), expected_loser_revision=tip(p, loser))
    return p.client.post(f"/api/projects/{p.pid}/tasks/{winner['id']}/candidate-decision", json=dict(body, **over))


def tip(p, execution):
    return git(["rev-parse", f"refs/heads/{execution['output']['branch']}"], cwd=p.root).strip()


# ---------------------------------------------------------------- configuration and policy hash

def test_best_of_two_needs_both_providers_local_mode_and_concurrency(tmp_path):
    def spec(providers=("claude", "codex"), **execution):
        execution = dict(dict(concurrency=2), **execution)
        return projects.ProjectSpec(
            name="Synthetic", root=tmp_path, marker=None, profiles=("gameplay_engineer",),
            permissions=dict(conversation=True, planning=True, agent_execution=True, providers=list(providers)),
            execution=dict(roles=["gameplay_engineer"], best_of_two=True,
                           path_classes=dict(source=dict(globs=["src/**"], protection="writable")),
                           role_write=dict(gameplay_engineer=["source"]), **execution))

    assert spec().execution.best_of_two is True
    for providers in (("claude",), ("codex",), ("claude", "mock")):
        with pytest.raises(ValidationError, match="both claude and codex"):
            spec(providers)
    with pytest.raises(ValidationError, match="local mode"):
        spec(mode="isolated")
    with pytest.raises(ValidationError, match="concurrency of at least 2"):
        spec(concurrency=1)
    with pytest.raises(ValidationError, match="agent bindings"):
        spec(agent_bindings=dict(gameplay_engineer=dict(agent="a", fingerprint="0" * 64, model="m")))
    assert projects.ExecutionPolicy().best_of_two is False  # opt-in only


def test_flag_changes_the_policy_hash_and_off_keeps_existing_hashes(tmp_path):
    spec = projects.ProjectSpec(name="Synthetic", root=tmp_path, marker=None,
                                permissions=dict(providers=["claude", "codex"]))
    on = spec.model_copy(update=dict(execution=spec.execution.model_copy(update=dict(best_of_two=True, concurrency=2))))
    plain = spec.model_copy(update=dict(execution=spec.execution.model_copy(update=dict(concurrency=2))))
    assert ex.policy_hash(on) != ex.policy_hash(plain)
    # Off is a runtime default and is not hashed, so approvals bound before the field existed stay valid.
    assert ex.policy_hash(spec) == ex.policy_hash(spec.model_copy(deep=True))
    legacy = spec.execution.model_dump(mode="json")
    del legacy["best_of_two"]
    for name, default in ex.RUNTIME_DEFAULTS.items():
        if legacy.get(name) == default:
            del legacy[name]
    bound = dict(permissions=spec.permissions.model_dump(mode="json"), execution=legacy)
    assert ex.policy_hash(spec) == ex.digest(bound)


# ---------------------------------------------------------------- dispatch

def test_off_dispatches_one_attempt_as_before(pair_rig):
    p = pair_rig.run(best_of_two=False)
    settled(p, 2)
    [only] = executions(p.engine)
    assert only.attempt == 1 and only.state == "completed"
    assert run_state(p)[0] == "completed"
    assert view(p)["attempts"] == [] and view(p)["awaiting_decision"] is False


def test_on_starts_two_attempts_on_two_providers_under_one_contract(pair_rig):
    p = pair_rig.run()
    settled(p)
    first, second = executions(p.engine)
    assert {first.provider, second.provider} == {"claude", "codex"}
    assert first.provider == "codex"  # the role's default preference leads
    assert (first.attempt, second.attempt) == (1, 2)
    assert first.contract_sha == second.contract_sha and first.contract == second.contract
    assert (first.state, second.state) == ("completed", "completed")
    outs = [first.output, second.output]
    assert outs[0]["branch"] != outs[1]["branch"] and outs[0]["session_id"] != outs[1]["session_id"]
    assert all(o["status"] == "proposed" and o["validation"]["status"] == "passed" for o in outs)
    with Session(p.engine) as s:
        sessions = {a.execution_id: a for a in s.scalars(select(db.AgentSession))}
        assert {sessions[first.id].provider, sessions[second.id].provider} == {"claude", "codex"}
        pairs = {e.execution_id: e.data["sibling"] for e in s.scalars(select(db.TaskEvent).filter_by(kind="pair"))}
    assert pairs == {first.id: second.id, second.id: first.id}


def test_both_kept_means_awaiting_decision_and_the_apis_show_both(pair_rig):
    p = pair_rig.run()
    settled(p, 2)
    state, detail = run_state(p)
    assert state == "active" and detail == "Waiting for your decision on: fix"
    entry = view(p)
    assert entry["awaiting_decision"] is True
    assert sorted(a["provider"] for a in entry["attempts"]) == ["claude", "codex"]
    listed = p.client.get(f"/api/projects/{p.pid}/tasks").json()["executions"]
    assert sorted(e["provider"] for e in listed) == ["claude", "codex"]
    # Ticking again changes nothing: no third attempt, the run keeps waiting.
    settled(p)
    assert len(executions(p.engine)) == 2 and run_state(p)[0] == "active"


def test_decision_through_candidate_decision_completes_the_task(pair_rig):
    p = pair_rig.run()
    settled(p)
    left, right = view(p)["attempts"]
    compared = p.client.get(f"/api/projects/{p.pid}/tasks/{left['id']}/candidate-comparison",
                            params=dict(other_execution_id=right["id"]))
    assert compared.status_code == 200, compared.text
    assert sorted(c["provider"] for c in compared.json()["candidates"]) == ["claude", "codex"]
    decided = decide(p, left, right)
    assert decided.status_code == 200, decided.text
    settled(p)
    assert run_state(p)[0] == "completed"
    entry = view(p)
    assert entry["awaiting_decision"] is False
    assert entry["execution"]["id"] == left["id"]  # the winner stands for the task
    # The loser's branch is gone, the winner's stays for the normal merge review.
    assert not git(["branch", "--list", right["output"]["branch"]], cwd=p.root).strip()
    assert git(["branch", "--list", left["output"]["branch"]], cwd=p.root).strip()


def test_one_attempt_failing_leaves_the_other_as_the_single_result(pair_rig):
    p = pair_rig.run(claude=[[{"fail": "error"}]])
    settled(p, 2)
    rows = {r.provider: r for r in executions(p.engine)}
    assert rows["claude"].state == "failed" and rows["codex"].state == "completed"
    assert run_state(p)[0] == "completed"
    entry = view(p)
    assert entry["awaiting_decision"] is False
    assert entry["execution"]["provider"] == "codex" and len(entry["attempts"]) == 2


def test_both_failing_fails_the_task(pair_rig):
    p = pair_rig.run(claude=[[{"fail": "error"}]], codex=[[{"fail": "error"}]])
    settled(p, 2)
    assert {r.state for r in executions(p.engine)} == {"failed"}
    assert run_state(p)[0] == "failed"


def test_a_discarded_candidate_leaves_the_survivor_standing(pair_rig):
    p = pair_rig.run()
    settled(p)
    left, right = view(p)["attempts"]
    out = p.client.post(f"/api/projects/{p.pid}/sessions/{right['output']['session_id']}/discard")
    assert out.status_code == 200, out.text
    settled(p)
    assert run_state(p)[0] == "completed"
    assert view(p)["execution"]["id"] == left["id"] and view(p)["awaiting_decision"] is False


# ---------------------------------------------------------------- concurrency and attempt limits

def test_a_pair_takes_two_slots_so_other_tasks_wait(pair_rig):
    first = scoped("one", "gameplay_engineer", scope=["src/one/**"])
    second = scoped("two", "gameplay_engineer", scope=["src/two/**"])
    p = pair_rig.run(tasks=[first, second], codex=[[edit("src/one/x.py", "X = 1\n")]],
                     claude=[[edit("src/one/y.py", "Y = 1\n")]])
    p.executor.tick()
    settle(p.client, timeout=120)
    keys = [(r.task_key, r.provider) for r in executions(p.engine)]
    # Concurrency 2 is one pair: the second task was not dispatched in the same pass.
    assert {k for k, _ in keys} == {"one"} and len(keys) == 2


def test_the_pair_counts_as_one_attempt_against_the_limit(pair_rig):
    p = pair_rig.run(max_attempts=1)
    settled(p)
    left, right = view(p)["attempts"]
    assert decide(p, left, right).status_code == 200
    settled(p)
    assert run_state(p)[0] == "completed"
    again = p.client.post(f"/api/projects/{p.pid}/runs", json=dict(conversation_id=p.cid, version=1, tasks=["fix"]))
    assert again.status_code == 409 and "attempt limit" in str(again.json())


def test_each_failed_pair_uses_one_attempt_and_the_limit_is_counted_in_pairs(pair_rig):
    p = pair_rig.run(max_attempts=2, claude=[[{"fail": "error"}]], codex=[[{"fail": "error"}]])
    settled(p, 2)
    assert run_state(p)[0] == "failed"
    retry = dict(conversation_id=p.cid, version=1, tasks=["fix"])
    second = p.client.post(f"/api/projects/{p.pid}/runs", json=retry)
    assert second.status_code == 201, second.text
    settled(p, 2)
    rows = executions(p.engine)
    assert [r.attempt for r in rows] == [1, 2, 3, 4] and len({r.contract_sha for r in rows}) == 1
    assert {r.state for r in rows} == {"failed"}
    third = p.client.post(f"/api/projects/{p.pid}/runs", json=retry)
    assert third.status_code == 409 and "attempt limit" in str(third.json())


# ---------------------------------------------------------------- integration, provider loss, preview

def integrate(p, monkeypatch):
    """POST integrate with the merge itself replaced by a capture of the session ids it would merge."""
    seen = []
    monkeypatch.setattr(p.client.app.state.sessions, "integrate",
                        lambda project_id, root, name, base, sids, **kw: seen.append(list(sids)) or dict(
                            integration_id=None, branch=name))
    monkeypatch.setattr(p.client.app.state.integrations, "validate_later", lambda *a, **k: None)
    response = p.client.post(f"/api/projects/{p.pid}/runs/{p.run_id}/integrate", json={})
    return response, seen


def test_integrate_refuses_while_a_decision_is_pending(pair_rig, monkeypatch):
    p = pair_rig.run()
    settled(p, 2)
    response, seen = integrate(p, monkeypatch)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "decision_pending"
    assert "fix" in response.json()["detail"]["detail"] and seen == []


def test_integrate_takes_the_decided_winner_not_the_loser(pair_rig, monkeypatch):
    p = pair_rig.run()
    settled(p, 2)
    left, right = view(p)["attempts"]
    for winner, loser in ((right, left),):  # the higher attempt wins: the old rule would also pick it
        assert decide(p, winner, loser).status_code == 200
    settled(p)
    response, seen = integrate(p, monkeypatch)
    assert response.status_code == 200, response.text
    assert seen == [[right["output"]["session_id"]]]


def test_integrate_takes_the_lower_attempt_when_it_won(pair_rig, monkeypatch):
    p = pair_rig.run()
    settled(p, 2)
    left, right = view(p)["attempts"]
    assert decide(p, left, right).status_code == 200
    settled(p)
    response, seen = integrate(p, monkeypatch)
    assert response.status_code == 200, response.text
    assert seen == [[left["output"]["session_id"]]]


def test_integrate_takes_the_surviving_attempt_when_the_other_failed(pair_rig, monkeypatch):
    p = pair_rig.run(claude=[[{"fail": "error"}]])  # claude is attempt 2, so the later attempt failed
    settled(p, 2)
    response, seen = integrate(p, monkeypatch)
    assert response.status_code == 200, response.text
    [good] = [r for r in executions(p.engine) if r.state == "completed"]
    assert good.provider == "codex" and seen == [[good.output["session_id"]]]


def test_integrate_without_the_flag_is_unchanged(pair_rig, monkeypatch):
    p = pair_rig.run(best_of_two=False)
    settled(p, 2)
    [only] = executions(p.engine)
    response, seen = integrate(p, monkeypatch)
    assert response.status_code == 200, response.text
    assert seen == [[only.output["session_id"]]]


def test_a_missing_provider_fails_one_row_and_names_it(pair_rig):
    p = pair_rig.run(only=("codex",))
    settled(p, 2)
    [row] = executions(p.engine)
    assert row.state == "failed" and row.error == "provider" and row.attempt == 1
    state, detail = run_state(p)
    assert state == "failed" and "claude" in detail and "best of two" in detail
    with Session(p.engine) as s:
        events = [e.summary for e in s.scalars(select(db.TaskEvent).filter_by(execution_id=row.id, kind="failed"))]
    assert events == ["Best of two needs both providers; unavailable: claude"]
    # The failed row still counts against max_attempts (one of the two rows of a pair).


def test_reexecute_preview_over_a_pair_run(pair_rig):
    p = pair_rig.run(claude=[[{"fail": "error"}]], codex=[[{"fail": "error"}]])
    settled(p, 2)
    assert run_state(p)[0] == "failed"
    preview = p.client.get(f"/api/projects/{p.pid}/runs/{p.run_id}/reexecute-preview")
    assert preview.status_code == 200, preview.text
    assert [task["key"] for task in preview.json()["tasks"]] == ["fix"]


def test_concurrency_three_runs_one_pair_and_leaves_a_slot_idle(pair_rig):
    first = scoped("one", "gameplay_engineer", scope=["src/one/**"])
    second = scoped("two", "gameplay_engineer", scope=["src/two/**"])
    p = pair_rig.run(tasks=[first, second], concurrency=3, codex=[[edit("src/one/x.py", "X = 1\n")]],
                     claude=[[edit("src/one/y.py", "Y = 1\n")]])
    settled(p)
    assert sorted({r.task_key for r in executions(p.engine)}) == ["one"] and len(executions(p.engine)) == 2
