"""Benchmark runner and results (Milestone F, evaluation foundation).

An operator starts a run from the command line (`python -m backend.app.evaluation run ...`); no route
starts one and an agent has no way to. A suite is a small JSON file of synthetic tasks. Each attempt
(task x repetition) builds a throwaway Git repository from the task's inline files in a fresh folder,
runs ONE single-agent session through the same SessionManager path the workbench uses (human driver,
local worktree, exit gate), then runs the suite's verification commands on the kept branch with the
platform validation runner (fixed interpreter, scrubbed environment, kill-on-close job). Results are
keyed by provider, model, profile revision, configuration version and strategy.

Budgets: `max_model_calls` becomes the same `Budget` counter the app gives its SessionManager (capped
by VF_MODEL_CALL_BUDGET), and SessionManager.send takes one unit before every real turn, so a run can
never spend more than either limit. `max_seconds` is checked before each attempt and bounds each
session. A mock run spends no model call. A non-mock provider needs `--allow-real` and a positive
VF_MODEL_CALL_BUDGET. Nothing here estimates usage: a field the provider did not report stays absent.
No operator note text is stored, only its length.

Limits to know before a real benchmark:
- The call budget is a per-process counter: the CLI and the server each hold their own copy of
  VF_MODEL_CALL_BUDGET, so running both can spend the budget twice.
- Suite files are trusted operator input. Their verification scripts run on the host with no sandbox
  (fixed interpreter and scrubbed environment only), so run only operator-reviewed suites, above all
  with real providers.
- The session driver is "human" with no human present. In `run_suite` a real run's non-edit tool request
  waits for an operator decision until the session timeout and is then denied. The supervised comparison
  (`run_supervised`, used by compare.py) uses SupervisedSessionManager instead: a non-edit request is
  denied at once and an edit request is allowed, so no request ever waits.
- The command is operator-only by convention (no route starts a run), not by an enforced boundary.
- `max_seconds` is checked before each attempt and bounds each session; verification runs after the
  session and can exceed it.
- `profile_revision` is a label: the single-agent session does not inject that profile
  (`profile_injected: false` in the configuration).
- Each attempt leaves one `projects` row named "benchmark <task key>" (its path is a deleted repo),
  because `agent_sessions` references it. Find them with `name LIKE 'benchmark %'`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, JsonValue, StringConstraints, field_validator, model_validator
from sqlalchemy import Engine, func, inspect, select
from sqlalchemy.orm import Session

from . import database as db
from .adapters.base import Adapter
from .adapters.claude import ClaudeAdapter
from .adapters.codex import CodexAdapter
from .adapters.mock import MockAdapter
from .execution import policy_hash
from .gitsafe import GitError, git, head
from .local import LocalWorker, _remove, branch_tip
from .orchestration import Budget
from .planning import Key, Strict
from .policy import WORKSPACES
from .projects import ProjectSpec
from .sessions import KEPT, SessionError, SessionManager
from .telemetry import normalize
from .validation import Check, ValidationProfile, execute

PROVIDERS = ("mock", "claude", "codex")
ROLE = "gameplay_engineer"
SOURCE_CLASS = "benchmark_source"
STATES = ("running", "completed", "stopped", "failed")
OUTCOMES = ("verified", "failed", "error", "skipped")
MAX_FAILING = 10
IDENT = ["-c", "user.name=Void Foundry Benchmark", "-c", "user.email=benchmark@example.invalid"]
REL = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.\-]*){0,5}$")
SCRIPT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_\-]*(?:/[A-Za-z0-9_][A-Za-z0-9_\-]*){0,4}\.py$")
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]

AdapterFactory = Callable[[tuple], Adapter]
ADAPTERS: dict[str, AdapterFactory] = {
    "mock": lambda script: MockAdapter(script),
    "claude": lambda script: ClaudeAdapter(),
    "codex": lambda script: CodexAdapter(),
}


class Refused(Exception):
    """The run was not started; the message is safe to show the operator."""


# ------------------------------------------------------------------ suite format

class Verify(Strict):
    """One verification command: the benchmark's own Python interpreter running a script that is
    part of the task's fixture. The program is never taken from the suite."""
    name: Name
    args: tuple[str, ...] = Field(min_length=1, max_length=8)
    timeout: int = Field(default=60, ge=1, le=300)

    @field_validator("args")
    @classmethod
    def script_first(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not SCRIPT.fullmatch(value[0]) or any(len(a) > 200 or "\0" in a or "\n" in a for a in value):
            raise ValueError("first argument must be a relative .py script of the fixture")
        return value


class Task(Strict):
    key: Key
    files: dict[str, Annotated[str, Field(max_length=20000)]] = Field(min_length=1, max_length=20)
    prompt: str = Field(min_length=1, max_length=4000)
    verify: tuple[Verify, ...] = Field(min_length=1, max_length=4)
    # Steps for the mock adapter, one list per turn. Real providers ignore it.
    mock_script: tuple[tuple[dict[str, JsonValue], ...], ...] = Field(default=(), max_length=1)

    @field_validator("files")
    @classmethod
    def safe_paths(cls, value: dict[str, str]) -> dict[str, str]:
        for path in value:
            if not REL.fullmatch(path) or path.startswith(".git") or any(p == ".git" for p in path.split("/")):
                raise ValueError("fixture paths must be plain relative paths")
        return value

    @model_validator(mode="after")
    def scripts_exist(self) -> "Task":
        if any(v.args[0] not in self.files for v in self.verify):
            raise ValueError("a verification script is not in the task's files")
        if len({v.name for v in self.verify}) != len(self.verify):
            raise ValueError("verification names must be unique")
        return self


class Suite(Strict):
    name: Key
    tasks: tuple[Task, ...] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique(self) -> "Suite":
        if len({t.key for t in self.tasks}) != len(self.tasks):
            raise ValueError("task keys must be unique")
        return self

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(mode="json"), sort_keys=True,
                                         separators=(",", ":")).encode()).hexdigest()


def load_suite(path: Path | str) -> Suite:
    data = Path(path).read_bytes()
    if len(data) > 400_000:
        raise Refused("suite file is too large")
    try:
        return Suite.model_validate_json(data)
    except ValueError as exc:
        raise Refused(f"invalid suite: {type(exc).__name__}") from None


# ------------------------------------------------------------------ one attempt

PREFIX = "bench-"


def safe_remove(root: Path, base: Path) -> None:
    """Delete `root` only when it is a direct child of `base` created by make_repo."""
    resolved, parent = root.resolve(), base.resolve()
    if resolved.parent != parent or not resolved.name.startswith(PREFIX):
        raise PermissionError("refusing to delete a folder this runner did not create")
    _remove(resolved)


def make_repo(base: Path, task: Task) -> Path:
    """A fresh Git repository holding exactly the task's files, in its own folder under `base`."""
    base.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=PREFIX, dir=base))
    try:
        for rel, text in task.files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        git(["init", "-q", "--template=", "-b", "main"], cwd=root)
        git(["add", "-A"], cwd=root)
        git([*IDENT, "commit", "-q", "-m", "benchmark fixture"], cwd=root)
    except BaseException:
        safe_remove(root, base)
        raise
    return root


def spec_for(root: Path, provider: str) -> ProjectSpec:
    """Operator-owned policy of a benchmark project: auto mode, edits only under src/."""
    return ProjectSpec(
        name="Benchmark", root=root, marker=None, profiles=(ROLE,),
        permissions=dict(conversation=True, planning=True, agent_execution=True, providers=[provider]),
        execution=dict(roles=[ROLE], mode_ceiling="auto", max_turns=1, mode="local",
                       path_classes={SOURCE_CLASS: dict(globs=["src/**"], protection="writable")},
                       role_write={ROLE: [SOURCE_CLASS]}))


def profile_for(task: Task) -> ValidationProfile:
    python = str(Path(sys.executable).resolve())
    return ValidationProfile(checks=tuple(
        Check(name=v.name, kind="test", program=python, args=v.args, timeout=v.timeout) for v in task.verify))


def checks_summary(runs, findings: int, files: int) -> dict:
    failing = [f"{run.name}: {test}"[:120] if test else run.name
               for run in runs if not run.ok for test in (run.parsed.failed or (None,))]
    return dict(passed=sum(run.ok for run in runs), failed=sum(not run.ok for run in runs),
                failing=failing[:MAX_FAILING], findings=findings, files_changed=files)


def reported(usage: dict | None, provider: str) -> dict:
    """Only what the provider reported; nothing is estimated."""
    values = normalize(provider, usage)
    return {k: v for k, v in values.items() if k != "unavailable" and v is not None}


class Attempt(Strict):
    outcome: str
    checks: dict[str, JsonValue]
    seconds: float
    usage: dict[str, JsonValue]
    session_id: str | None = None
    stop: bool = False
    findings: list[str] = []  # exit-gate findings (capped), supervised comparison only
    branch: str | None = None  # kept session branch (only when the caller supplied the repository)
    revision: str | None = None


def attempt(engine: Engine, manager: SessionManager, workdir: Path, task: Task, provider: str, model: str | None,
            timeout: int, clock: Callable[[], float], holder: dict, *, repo: Path | None = None) -> Attempt:
    """One attempt. With `repo` (the supervised comparison) the caller owns an existing repository: it is
    used as is, and neither it nor the session branch is deleted, so the result can be inspected."""
    started, sid, root, project_id, kept_branch, kept_revision = clock(), None, None, None, None, None
    finding_texts: list[str] = []

    def done(outcome, checks, usage=None, stop=False):
        return Attempt(outcome=outcome, checks=checks, seconds=round(max(0.0, clock() - started), 3),
                       usage=usage or {}, session_id=sid, stop=stop, branch=kept_branch, revision=kept_revision,
                       findings=finding_texts)

    try:
        root = repo if repo is not None else make_repo(workdir, task)
        spec = spec_for(root, provider)
        with Session(engine) as s, s.begin():
            project = db.Project(name=f"benchmark {task.key}", path=str(root))
            s.add(project)
            s.flush()
            project_id = project.id
        holder["script"] = task.mock_script
        try:
            sid = manager.start(spec=spec, project_id=project_id, provider=provider, model=model, mode="auto",
                                driver="human", timeout=timeout, attended=False)
        except SessionError as exc:
            return done("error", dict(error=exc.code), stop=exc.code == "budget")
        try:
            turn = manager.send(sid, task.prompt)
        except SessionError as exc:
            return done("error", dict(error=exc.code), stop=exc.code == "budget")
        if turn != "completed":
            if sid in manager.live:
                manager.end(sid, "discard", error=turn)
            return done("error", dict(error=f"turn_{turn}"), reported(manager.row(sid).usage, provider))
        result = manager.end(sid, "propose")
        row = manager.row(sid)
        usage = reported(row.usage, provider)
        files = len(result["manifest"]["files"]) if result else 0
        found = result["findings"] if result and "findings" in result else result["violations"] if result else []
        findings = len(found)
        finding_texts = [json.dumps(f, default=str, sort_keys=True)[:200] for f in found[:MAX_FAILING]]
        if result is None or row.outcome not in KEPT:
            return done("failed", dict(passed=0, failed=len(task.verify), failing=["no_change"], findings=findings,
                                       files_changed=files), usage)
        revision = branch_tip(root, result["branch"]) or head(root)
        if repo is not None:
            kept_branch, kept_revision = result["branch"], revision
        runs = execute(root, revision, profile_for(task))
        summary = checks_summary(runs, findings, files)
        ok = summary["failed"] == 0 and findings == 0
        return done("verified" if ok else "failed", summary, usage)
    except (SessionError, GitError, OSError, PermissionError, ValueError) as exc:
        return done("error", dict(error=type(exc).__name__))
    finally:
        try:
            if sid is not None and sid in manager.live:
                manager.end(sid, "discard", error="benchmark")
            if sid is not None and project_id is not None and repo is None:
                try:
                    manager.discard_branch(sid, project_id)
                except SessionError:
                    pass  # nothing was kept
        finally:
            if root is not None and repo is None and root.exists():
                safe_remove(root, workdir)


# ------------------------------------------------------------------ supervised single attempt

POLICY = "benchmark-policy"


class _AutoDecide(dict):
    """`live.pending` of a supervised session: a request is answered the moment it is registered, so the
    waiting loop in SessionManager._decide returns at once. `verdict` is set by _decide just before."""
    verdict: str | None = None

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if self.verdict is not None:
            waiter, box = value
            box.append((self.verdict, POLICY))
            waiter.set()


class SupervisedSessionManager(SessionManager):
    """Deny-immediately decision for the supervised native-vs-Foundry comparison only (sessions.py is
    unchanged). Edit requests are allowed (the adapter already limits them to the worktree) and every other
    request (command, network, MCP, mode change, ...) is denied immediately, recorded as `benchmark-policy`.
    Push is denied by SessionManager before this applies."""

    def start(self, **kwargs) -> str:
        sid = super().start(**kwargs)
        self.live[sid].pending = _AutoDecide()
        return sid

    def _decide(self, sid, kind, details) -> str:
        pending = self.live[sid].pending
        if isinstance(pending, _AutoDecide):
            pending.verdict = "allow" if kind == "file_change" else "deny"
        return super()._decide(sid, kind, details)


def run_supervised(engine: Engine, repo: Path, task: Task, *, provider: str, model: str | None,
                   max_model_calls: int, timeout: int, allow_real: bool,
                   adapters: dict[str, AdapterFactory] | None = None,
                   clock: Callable[[], float] = time.monotonic, resolver=None) -> tuple[Attempt, int]:
    """ONE session, ONE attempt, no retry, in the caller's existing repository `repo`, with the same budget
    rule as run_suite and a deny-immediately decision. Returns the attempt and the model calls it took."""
    env = real_gate(provider, allow_real)
    if max_model_calls < 0 or not 1 <= timeout <= 86400:
        raise Refused("max-model-calls must be 0 or more and timeout 1-86400 seconds")
    factories = dict(adapters if adapters is not None else ADAPTERS)
    if provider not in factories:
        raise Refused("provider has no adapter")
    holder: dict = {"script": task.mock_script}
    real = factories[provider](()).real
    budget = Budget(min(max_model_calls, env) if real else 0)
    initial = budget.remaining
    worker = LocalWorker() if resolver is None else LocalWorker(resolver=resolver)
    manager = SupervisedSessionManager(engine, worker, {provider: lambda: factories[provider](holder["script"])},
                                       budget, local=worker)
    result = attempt(engine, manager, repo.parent, task, provider, model, timeout, clock, holder, repo=repo)
    return result, initial - budget.remaining


# ------------------------------------------------------------------ run

def real_gate(provider: str, allow_real: bool) -> int:
    """Calls the environment allows. A non-mock provider needs the flag and a positive budget."""
    if provider not in PROVIDERS:
        raise Refused("unknown provider")
    env = max(0, int(os.environ.get("VF_MODEL_CALL_BUDGET", "0") or 0))
    if provider != "mock" and not (allow_real and env > 0):
        raise Refused("a real provider needs --allow-real and a positive VF_MODEL_CALL_BUDGET; "
                      "no model was called")
    return env


def run_suite(engine: Engine, suite: Suite, *, provider: str, model: str | None, repetitions: int,
              max_model_calls: int, max_seconds: int, strategy: str = "single-agent", allow_real: bool = False,
              note: str = "", workdir: Path | None = None, adapters: dict[str, AdapterFactory] | None = None,
              clock: Callable[[], float] = time.monotonic, profile_revision: str | None = None) -> str:
    """Run every task `repetitions` times and return the run id. Stops with state "stopped" and
    stop_reason "budget" as soon as the model-call or time budget is used up."""
    env = real_gate(provider, allow_real)
    if not 1 <= repetitions <= 10 or max_model_calls < 0 or not 1 <= max_seconds <= 86400:
        raise Refused("repetitions must be 1-10, max-model-calls 0 or more and max-seconds 1-86400")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", model or "m") or not re.fullmatch(r"[\w .-]{1,60}", strategy):
        raise Refused("invalid model or strategy label")
    factories = dict(adapters if adapters is not None else ADAPTERS)
    if provider not in factories:
        raise Refused("provider has no adapter")
    holder: dict = {"script": ()}
    real = factories[provider](()).real
    budget = Budget(min(max_model_calls, env) if real else 0)
    initial = budget.remaining
    worker = LocalWorker()
    manager = SessionManager(engine, worker, {provider: lambda: factories[provider](holder["script"])}, budget,
                             local=worker)
    base = workdir or WORKSPACES / "benchmarks"
    version = policy_hash(spec_for(base, provider))  # permissions and execution only, not the root
    configuration = dict(provider=provider, model=model, profile_revision=profile_revision, profile_injected=False,
                         configuration_version=version, strategy=strategy)
    with Session(engine) as s, s.begin():
        run = db.EvaluationRun(suite=suite.name, suite_hash=suite.digest(), state="running",
                               budget=dict(max_model_calls=max_model_calls, max_seconds=max_seconds,
                                           repetitions=repetitions),
                               used=dict(model_calls=0, seconds=0.0), configuration=configuration,
                               note_length=len(note))
        s.add(run)
        s.flush()
        run_id = run.id
    started = clock()
    stop: str | None = None
    state = "completed"

    def used() -> dict:
        return dict(model_calls=initial - budget.remaining, seconds=round(max(0.0, clock() - started), 3))

    attempts = [(task, rep) for task in suite.tasks for rep in range(1, repetitions + 1)]
    try:
        for index, (task, rep) in enumerate(attempts):
            elapsed = clock() - started
            if real and budget.remaining <= 0:
                stop = "model_calls"
            elif elapsed >= max_seconds:
                stop = "seconds"
            if stop is not None:
                state = "stopped"
                with Session(engine) as s, s.begin():
                    for later_task, later_rep in attempts[index:]:
                        s.add(db.BenchmarkResult(run_id=run_id, task_key=later_task.key, repetition=later_rep,
                                                 outcome="skipped", checks=dict(reason="budget"), seconds=0.0,
                                                 usage={}))
                break
            timeout = max(1, min(int(max_seconds - elapsed), 3600))
            result = attempt(engine, manager, base, task, provider, model, timeout, clock, holder)
            with Session(engine) as s, s.begin():
                s.add(db.BenchmarkResult(run_id=run_id, task_key=task.key, repetition=rep, outcome=result.outcome,
                                         checks=result.checks, seconds=result.seconds, usage=result.usage,
                                         session_id=result.session_id))
                s.get(db.EvaluationRun, run_id).used = used()
            if result.stop:
                stop, state = "model_calls", "stopped"
                with Session(engine) as s, s.begin():
                    for later_task, later_rep in attempts[index + 1:]:
                        s.add(db.BenchmarkResult(run_id=run_id, task_key=later_task.key, repetition=later_rep,
                                                 outcome="skipped", checks=dict(reason="budget"), seconds=0.0,
                                                 usage={}))
                break
    except BaseException:
        state = "failed"
        raise
    finally:
        with Session(engine) as s, s.begin():
            run = s.get(db.EvaluationRun, run_id)
            final = used()
            if stop is not None:
                final["stopped_by"] = stop
            run.used, run.state, run.finished_at = final, state, db.now()
            run.stop_reason = "budget" if stop is not None else ("error" if state == "failed" else None)
    return run_id


# ------------------------------------------------------------------ reading results

def _usage_totals(rows) -> dict:
    totals: dict[str, int | float] = {}
    reporting: dict[str, int] = {}
    for row in rows:
        for key, value in (row.usage or {}).items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                totals[key] = totals.get(key, 0) + value
                reporting[key] = reporting.get(key, 0) + 1
    return dict(totals=totals, reported_by=reporting)


def summary(engine: Engine, run_id: str) -> dict | None:
    """Verified-task rate over attempts that ran, median seconds, and usage totals where reported
    (a field nobody reported is absent, never zero)."""
    with Session(engine) as s:
        run = s.get(db.EvaluationRun, run_id)
        if run is None:
            return None
        rows = s.scalars(select(db.BenchmarkResult).filter_by(run_id=run_id)
                         .order_by(db.BenchmarkResult.created_at, db.BenchmarkResult.id).limit(5000)).all()
        ran = [r for r in rows if r.outcome != "skipped"]
        counts = {o: sum(r.outcome == o for r in rows) for o in OUTCOMES}
        return dict(
            id=run.id, created_at=run.created_at, finished_at=run.finished_at, suite=run.suite,
            suite_hash=run.suite_hash, state=run.state, stop_reason=run.stop_reason, budget=run.budget,
            used=run.used, configuration=run.configuration, note_length=run.note_length, counts=counts,
            attempts=len(ran),
            verified_rate=round(counts["verified"] / len(ran), 4) if ran else None,
            median_seconds=round(statistics.median(r.seconds for r in ran), 3) if ran else None,
            usage=_usage_totals(ran))


def results(engine: Engine, run_id: str, limit: int = 500) -> list[dict]:
    with Session(engine) as s:
        rows = s.scalars(select(db.BenchmarkResult).filter_by(run_id=run_id)
                         .order_by(db.BenchmarkResult.created_at, db.BenchmarkResult.id).limit(limit)).all()
        return [dict(id=r.id, task_key=r.task_key, repetition=r.repetition, outcome=r.outcome, checks=r.checks,
                     seconds=r.seconds, usage=r.usage, session_id=r.session_id) for r in rows]


# ------------------------------------------------------------------ read-only routes

def router(engine: Engine) -> APIRouter:
    from .chat import guard

    api = APIRouter(prefix="/api/evaluation", dependencies=[Depends(guard)])

    @api.get("/runs")
    def runs(limit: Annotated[int, Query(ge=1, le=100)] = 25,
             offset: Annotated[int, Query(ge=0, le=100000)] = 0) -> dict:
        with Session(engine) as s:
            ids = s.scalars(select(db.EvaluationRun.id).order_by(db.EvaluationRun.created_at.desc(),
                                                                 db.EvaluationRun.id).limit(limit).offset(offset)).all()
            total = s.scalar(select(func.count()).select_from(db.EvaluationRun))
        return dict(total=total, runs=[summary(engine, run_id) for run_id in ids])

    @api.get("/runs/{run_id}")
    def run(run_id: Annotated[str, Field(max_length=64)],
            limit: Annotated[int, Query(ge=1, le=500)] = 200) -> dict:
        found = summary(engine, run_id) if len(run_id) <= 64 else None
        if found is None:
            raise HTTPException(404)
        return dict(found, results=results(engine, run_id, limit))

    return api


# ------------------------------------------------------------------ operator command

def _line(info: dict) -> str:
    cfg, used = info["configuration"], info["used"]
    rate = "n/a" if info["verified_rate"] is None else f"{info['verified_rate']:.0%}"
    median = "n/a" if info["median_seconds"] is None else f"{info['median_seconds']}s"
    return (f"run {info['id']} suite={info['suite']} {cfg['provider']}/{cfg['model']} {cfg['strategy']} "
            f"state={info['state']}{' (' + info['stop_reason'] + ')' if info['stop_reason'] else ''} "
            f"attempts={info['attempts']} verified={info['counts']['verified']} rate={rate} median={median} "
            f"model_calls={used['model_calls']} seconds={used['seconds']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.app.evaluation",
                                     description="Operator-only benchmark runner (never started by an agent).")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("run")
    start.add_argument("--suite", required=True)
    start.add_argument("--provider", required=True, choices=PROVIDERS)
    start.add_argument("--model", required=True)
    start.add_argument("--repetitions", type=int, default=1)
    start.add_argument("--max-model-calls", type=int, required=True)
    start.add_argument("--max-seconds", type=int, required=True)
    start.add_argument("--strategy", default="single-agent")
    start.add_argument("--allow-real", action="store_true")
    start.add_argument("--note", default="")
    show = sub.add_parser("show")
    show.add_argument("run_id")
    for command in (start, show):
        command.add_argument("--database", help="SQLite file to use (default: the app's database)")
    args = parser.parse_args(argv)
    if args.database is not None and not Path(args.database).is_file():
        print(f"refused: database at {args.database} does not exist")
        return 2
    engine = db.database(Path(args.database) if args.database else None)
    try:
        print(f"database: {engine.url.database}")
        if not {"evaluation_runs", "benchmark_results"} <= set(inspect(engine).get_table_names()):
            raise Refused(f"database at {engine.url.database} is not migrated to s650; "
                          "run alembic upgrade head")
        if args.command == "show":
            info = summary(engine, args.run_id)
            if info is None:
                print("no such run")
                return 1
            print(_line(info))
            for row in results(engine, args.run_id, 200):
                print(f"  {row['task_key']} #{row['repetition']} {row['outcome']} {row['seconds']}s "
                      f"failing={row['checks'].get('failing', [])}")
            return 0
        suite = load_suite(args.suite)
        revision = None
        try:
            from .profiles import profiles
            revision = profiles().get(ROLE).version
        except (OSError, ValueError, AttributeError):
            pass
        run_id = run_suite(engine, suite, provider=args.provider, model=args.model, repetitions=args.repetitions,
                           max_model_calls=args.max_model_calls, max_seconds=args.max_seconds,
                           strategy=args.strategy, allow_real=args.allow_real, note=args.note,
                           profile_revision=revision)
        print(_line(summary(engine, run_id)))
        return 0
    except Refused as exc:
        print(f"refused: {exc}")
        return 2
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
