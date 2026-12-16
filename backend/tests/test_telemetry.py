"""Token telemetry: per-provider normalization, turn accounting and session totals (no model calls)."""
import copy
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app import execution as ex
from backend.app.adapters.claude import ClaudeAdapter
from backend.app.adapters.codex import CodexAdapter
from backend.app.plans import PlanTask
from backend.app.profiles import profiles as load_profiles
from backend.app.task_driver import AGENT_FIELDS, prompt_for
from backend.app.telemetry import FIELDS, accumulate, normalize
from backend.tests.test_adapters import events, setup
from backend.tests.test_local import edit, lo  # noqa: F401 - fixture
from backend.tests.test_runtime import task


def test_normalize_marks_unavailable_metrics():
    claude = normalize("claude", dict(input_tokens=8, cache_creation_input_tokens=38322, cache_read_input_tokens=113575,
                                      output_tokens=486, requests=4, turns=1, cli_cost_usd_by_turn=[0.31]))
    assert (claude["uncached_input"], claude["cache_write"], claude["cache_read"], claude["output"]) == (
        8, 38322, 113575, 486)
    assert claude["requests"] == 4 and claude["cli_cost_usd"] == 0.31
    assert claude["unavailable"] == ["reasoning_output"]
    codex = normalize("codex", dict(input_tokens=1000, cached_input_tokens=600, output_tokens=50,
                                    reasoning_output_tokens=20, turns=1))
    assert (codex["uncached_input"], codex["cache_read"], codex["reasoning_output"]) == (400, 600, 20)
    assert codex["cache_write"] is None and codex["cli_cost_usd"] is None and codex["requests"] is None
    assert set(codex["unavailable"]) == {"cache_write", "requests", "cli_cost_usd"}
    empty = normalize("claude", None)
    assert empty["unavailable"] == list(FIELDS)


def test_sessions_sum_turns_and_keep_cli_cost_per_turn():
    total = accumulate(None, dict(input_tokens=2, cache_read_input_tokens=100, requests=2, cli_cost_usd=0.1))
    total = accumulate(total, dict(input_tokens=3, cache_read_input_tokens=50, requests=1))
    assert (total["input_tokens"], total["cache_read_input_tokens"], total["requests"], total["turns"]) == (5, 150, 3, 2)
    assert total["cli_cost_usd_by_turn"] == [0.1, None]
    later = accumulate(accumulate(None, dict(input_tokens=1)), dict(input_tokens=1, cli_cost_usd=0.2))
    assert later["cli_cost_usd_by_turn"] == [None, 0.2]  # aligned with turns
    assert "cli_cost_usd_by_turn" not in accumulate(None, dict(input_tokens=1))
    # Whether a CLI's cost figure is per turn or per process is not established: no session total.
    assert normalize("claude", total)["cli_cost_usd"] is None


def test_claude_turn_reports_requests_and_cli_cost():
    adapter, ctx, worker, _ = setup(ClaudeAdapter)
    starts = sum(1 for f in worker.incoming if isinstance(f, dict) and f.get("type") == "stream_event"
                 and f["event"]["type"] == "message_start")
    for f in worker.incoming:
        if isinstance(f, dict) and f.get("type") == "result":
            f["total_cost_usd"] = 0.0125
    usage = next(e for e in events(adapter, ctx) if e.kind == "usage").data
    assert usage["requests"] == starts >= 1 and usage["cli_cost_usd"] == 0.0125


def test_codex_turn_usage_is_the_growth_of_the_thread_total():
    adapter, ctx, worker, _ = setup(CodexAdapter)
    i = next(n for n, f in enumerate(worker.incoming)
             if isinstance(f, dict) and f.get("method") == "thread/tokenUsage/updated")
    first = copy.deepcopy(worker.incoming[i])
    first["params"]["tokenUsage"]["total"].update(inputTokens=3, outputTokens=2, totalTokens=5)
    first["params"]["tokenUsage"]["last"].update(inputTokens=3, outputTokens=2, totalTokens=5)
    second = worker.incoming[i]["params"]["tokenUsage"]
    second["last"].update(inputTokens=5, outputTokens=3, totalTokens=8)  # total stays 8/5/13
    worker.incoming.insert(i, first)
    result = list(adapter.start(ctx))
    adapter.totals = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}  # an earlier turn
    result = list(adapter.turn(ctx, "synthetic"))
    usage = next(e for e in result if e.kind == "usage").data
    assert (usage["input_tokens"], usage["output_tokens"], usage["usage_updates"]) == (7, 4, 2)
    per_request = [e.data["input_tokens"] for e in result if e.kind == "context.usage" and "input_tokens" in e.data]
    assert per_request == [3, 5]
    assert adapter.totals["input_tokens"] == 8


def test_session_usage_and_reports_carry_telemetry(lo):
    from backend.app.adapters.mock import MockAdapter
    turns = [[edit("src/a.py", "A = 1\n"), {"usage": {"input_tokens": 10, "output_tokens": 2}}],
             [{"usage": {"input_tokens": 4, "output_tokens": 1}}]]
    m = lo.manager(adapters={"mock": lambda: MockAdapter(turns)})
    sid = lo.human(m)
    m.send(sid, "one")
    m.send(sid, "two")
    usage = m.row(sid).usage
    assert (usage["turns"], usage["input_tokens"], usage["output_tokens"]) == (2, 14, 3)  # summed, not replaced
    result = m.end(sid, "propose")
    assert result["telemetry"]["turns"] == 2 and result["telemetry"]["uncached_input"] == 14
    m.discard_branch(sid, lo.pid)


def test_task_prompt_carries_only_what_the_agent_can_use(tmp_path):
    from backend.app import projects
    from backend.tests.test_runtime import POLICY
    (tmp_path / "AGENTS.md").write_text("x")
    spec = projects.ProjectSpec(
        name="S", root=tmp_path, marker="AGENTS.md", default=True, profiles=("gameplay_engineer",),
        permissions=dict(conversation=True, planning=True, agent_execution=True, providers=["mock"]),
        execution=POLICY)
    profiles = load_profiles()
    t = PlanTask.model_validate(task("greet", "gameplay_engineer", "Implement greet", write_scope=["src/**"]))
    contract = ex.build_contract(spec, profiles, SimpleNamespace(project_id=str(uuid.uuid4()), id="plan-1"), 1, t,
                                 "a" * 40, "f" * 64)
    prompt = prompt_for(contract, profiles["gameplay_engineer"], [])
    for binding in (contract.policy_hash, contract.fingerprint, contract.base_revision, contract.project_id,
                    contract.profile_version):
        assert binding not in prompt
    assert "Implement greet" in prompt and "src/**" in prompt
    assert profiles["gameplay_engineer"].instructions[:80] in prompt.replace("\\n", "\n")
    assert set(AGENT_FIELDS) < set(type(contract).model_fields)
