"""Platform validation (Milestone D, docs/milestones/MILESTONE_D.md).

An agent's own test runs are not evidence. This module runs operator-owned checks on a fresh,
detached checkout of a task's commit, apart from the agent's worktree, and classifies every
failure with deterministic rules (docs/agent-design/SELF_CORRECTION.md §3):

  * the executable and its arguments come only from the operator's profile, never from project
    files or model output; the program must be an absolute path to a native executable outside
    the project and the Void Foundry workspaces, and runs without a shell;
  * each check runs in a kill-on-close job object with a timeout, a scrubbed environment (no
    billing keys, no VF_ settings) and bounded output, with secrets redacted from the evidence;
  * failures are compared with the same profile on the base revision (cached per revision and
    profile): failing on base too is `pre_existing`, never a correction; a human-approved flake
    signature earns exactly one rerun (GP-TEST-5); a missing tool is `environment`, which goes to
    the operator, never to the agent.

Only one validation runs at a time (renders and GPU jobs are not shared).
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .gitsafe import git
from .planning import Strict
from .policy import WORKSPACES
from .secretscan import SECRET_VALUE

VALIDATIONS = WORKSPACES / "validation"
BASE_CACHE = WORKSPACES / "validation-cache"
REV = re.compile(r"[0-9a-f]{40}")
NAME = r"[a-z][a-z0-9_-]{0,39}"
MAX_TAIL = 64 * 1024
SHIMS = {".cmd", ".bat", ".ps1", ".vbs", ".js", ".sh"}
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
RUN_LOCK = threading.Lock()

Kind = Literal["build", "test", "lint"]
Parser = Literal["exit_code", "pytest", "dotnet"]
FailureClass = Literal["build", "test", "lint", "environment", "flake", "timeout", "policy"]
Detail = Literal["failed", "run_failed", "test_regression", "new_test_failure", "pre_existing",
                 "known_flake", "flake_recurred", "missing_program", "timed_out", "test_integrity"]
Route = Literal["agent", "operator", "none"]


# ------------------------------------------------------------------ operator profile

class Check(Strict):
    """One operator-configured command. `args` are fixed: no placeholders, no shell."""
    name: str = Field(pattern=NAME)
    kind: Kind
    program: str = Field(min_length=3, max_length=400)
    args: tuple[str, ...] = Field(default=(), max_length=64)
    parser: Parser = "exit_code"
    timeout: int = Field(default=300, ge=1, le=3600)

    @field_validator("program")
    @classmethod
    def native(cls, value: str) -> str:
        path = Path(value)
        if not path.is_absolute() or str(path).startswith("\\\\"):
            raise ValueError("program must be an absolute local path")
        if path.suffix.lower() in SHIMS:
            raise ValueError("program must be a native executable, not a script needing a shell")
        return value

    @field_validator("args")
    @classmethod
    def plain(cls, value):
        for arg in value:
            if len(arg) > 1000 or "\0" in arg or "\n" in arg:
                raise ValueError("argument too long or not a single line")
        return value


class FlakeSignature(Strict):
    """A human-approved known flake: one check's test, matched exactly (GP-TEST-5)."""
    check: str = Field(pattern=NAME)
    test: str = Field(min_length=1, max_length=400)


class ValidationProfile(Strict):
    name: str = Field(default="default", pattern=NAME, exclude_if=lambda value: value == "default")
    checks: tuple[Check, ...] = Field(min_length=1, max_length=16)
    flakes: tuple[FlakeSignature, ...] = Field(default=(), max_length=64)

    @model_validator(mode="after")
    def unique(self):
        names = [c.name for c in self.checks]
        if len(set(names)) != len(names):
            raise ValueError("check names must be unique")
        if any(f.check not in names for f in self.flakes):
            raise ValueError("flake signature names an unknown check")
        return self

    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


# ------------------------------------------------------------------ results

class Parsed(Strict):
    """What a parser could read from a check's output. None: the parser cannot tell."""
    passed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    skipped: int = 0
    total: int | None = None


class CheckRun(Strict):
    name: str
    kind: Kind
    exit_code: int | None
    timed_out: bool = False
    missing: bool = False
    seconds: float
    parsed: Parsed = Parsed()
    output: str = ""  # bounded tail, ANSI stripped, secrets redacted

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.missing and not self.parsed.failed


class Failure(Strict):
    check: str
    cls: FailureClass
    detail: Detail
    test: str | None = None
    route: Route

    @property
    def signature(self) -> str:
        """Normalized identity for repeated-failure detection (SELF_CORRECTION.md §4.1)."""
        return f"{self.cls}|{self.check}|{self.test or ''}|{self.detail}"


class Report(Strict):
    revision: str
    base_revision: str | None
    profile: str
    checks: tuple[CheckRun, ...]
    failures: tuple[Failure, ...]
    reruns: tuple[str, ...] = ()
    seconds: float

    @property
    def passed(self) -> bool:
        return not any(f.route != "none" for f in self.failures)

    @property
    def for_agent(self) -> tuple[Failure, ...]:
        return tuple(f for f in self.failures if f.route == "agent")

    @property
    def for_operator(self) -> tuple[Failure, ...]:
        return tuple(f for f in self.failures if f.route == "operator")

    def test_count(self) -> int | None:
        counts = [c.parsed.total for c in self.checks if c.kind == "test"]
        return None if not counts or None in counts else sum(counts)


# ------------------------------------------------------------------ parsers

PYTEST_LINE = re.compile(r"^(PASSED|FAILED|ERROR|XPASS|XFAIL|SKIPPED)\s+(\S+)", re.M)
PYTEST_SUMMARY = re.compile(r"^(?:=+ )?(\d+ \w+(?:, \d+ \w+)*) in [\d.]+s(?: \([^)]*\))?(?: =+)?\s*$", re.M)
DOTNET_LINE = re.compile(r"^\s*(Passed|Failed|Skipped)\s+(\S+)\s+\[", re.M)
DOTNET_SUMMARY = re.compile(r"(?:Failed|Passed)!\s+-\s+Failed:\s+(\d+),\s+Passed:\s+(\d+),"
                            r"\s+Skipped:\s+(\d+),\s+Total:\s+(\d+)")


def parse_pytest(text: str) -> Parsed:
    """pytest run with `-rA` (short summary of every outcome)."""
    passed, failed, skipped = [], [], 0
    for outcome, test in PYTEST_LINE.findall(text):
        if outcome in ("PASSED", "XFAIL"):
            passed.append(test)
        elif outcome in ("FAILED", "ERROR", "XPASS"):
            failed.append(test)
        else:
            skipped += 1
    total = None
    summary = PYTEST_SUMMARY.findall(text)
    if summary:
        counts = {k: int(n) for n, k in re.findall(r"(\d+) (\w+)", summary[-1])}
        total = sum(v for k, v in counts.items() if k not in ("warning", "warnings", "deselected"))
        skipped = max(skipped, counts.get("skipped", 0))
    return Parsed(passed=tuple(dict.fromkeys(passed)), failed=tuple(dict.fromkeys(failed)),
                  skipped=skipped, total=total)


def parse_dotnet(text: str) -> Parsed:
    """`dotnet test --logger "console;verbosity=normal"`."""
    passed, failed, skipped = [], [], 0
    for outcome, test in DOTNET_LINE.findall(text):
        if outcome == "Passed":
            passed.append(test)
        elif outcome == "Failed":
            failed.append(test)
        else:
            skipped += 1
    total = None
    summaries = DOTNET_SUMMARY.findall(text)
    if summaries:
        total = sum(int(s[3]) for s in summaries)
        skipped = max(skipped, sum(int(s[2]) for s in summaries))
    return Parsed(passed=tuple(dict.fromkeys(passed)), failed=tuple(dict.fromkeys(failed)),
                  skipped=skipped, total=total)


PARSERS = {"exit_code": lambda _: Parsed(), "pytest": parse_pytest, "dotnet": parse_dotnet}


def evidence(raw: bytes) -> str:
    text = ANSI.sub("", raw[-MAX_TAIL:].decode("utf-8", errors="replace")).replace("\r\n", "\n")
    return SECRET_VALUE.sub("[redacted]", text)


# ------------------------------------------------------------------ running

def _allowed_program(check: Check, roots: list[Path]) -> Path | None:
    path = Path(check.program)
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    for root in roots:
        if resolved.is_relative_to(root.resolve()):
            raise PermissionError(f"{check.name}: program inside the project or a workspace")
    return resolved if resolved.is_file() else None


def _scrubbed_env() -> dict:
    from .local import local_env
    return local_env()


def _in_job(argv: list[str], cwd: Path, timeout: int, env: dict) -> tuple[int | None, bool, bytes]:
    """Run argv inside a kill-on-close job object; the whole process tree dies on timeout."""
    from .local import _GATE
    import win32api
    import win32job
    job = win32job.CreateJobObject(None, "")
    kind = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, kind)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, kind, limits)
    tail, timed_out = deque(maxlen=MAX_TAIL // 4096 + 1), False
    try:
        proc = subprocess.Popen([sys.executable, "-I", "-S", "-c", _GATE, *argv], cwd=cwd, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            handle = win32api.OpenProcess(0x0101, False, proc.pid)
            try:
                win32job.AssignProcessToJobObject(job, handle)
            finally:
                handle.Close()
        except Exception:
            proc.kill()
            raise
        proc.stdin.write(b"!")
        proc.stdin.close()  # the check reads end of input, never a prompt answer

        def read():
            for chunk in iter(lambda: proc.stdout.read(4096), b""):
                tail.append(chunk)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        job.Close()
        job = None
        proc.wait(timeout=30)
        reader.join(timeout=10)
        return (None if timed_out else proc.returncode), timed_out, b"".join(tail)
    finally:
        if job is not None:
            job.Close()


def run_check(check: Check, cwd: Path, roots: list[Path]) -> CheckRun:
    start = time.monotonic()
    program = _allowed_program(check, roots)
    if program is None:
        return CheckRun(name=check.name, kind=check.kind, exit_code=None, missing=True,
                        seconds=0.0, output="program not found")
    if program.suffix.lower() in SHIMS:
        raise PermissionError(f"{check.name}: program resolves to a script")
    code, timed_out, raw = _in_job([str(program), *check.args], cwd, check.timeout, _scrubbed_env())
    text = evidence(raw)
    return CheckRun(name=check.name, kind=check.kind, exit_code=code, timed_out=timed_out,
                    seconds=round(time.monotonic() - start, 2), parsed=PARSERS[check.parser](text), output=text)


def _checkout(root: Path, revision: str) -> Path:
    from .local import lgit
    path = VALIDATIONS / uuid.uuid4().hex
    if path.resolve().is_relative_to(root.resolve()):
        raise PermissionError("validation checkout inside project")
    path.parent.mkdir(parents=True, exist_ok=True)
    lgit(["worktree", "add", "-q", "--detach", str(path), revision], cwd=root, timeout=300)
    return path


def _drop(root: Path, path: Path):
    from .local import _remove, _unlink_links
    try:
        _unlink_links(path)
        git(["worktree", "remove", "--force", str(path)], cwd=root, timeout=120, check=False)
    finally:
        if path.exists():
            _remove(path)
        git(["worktree", "prune"], cwd=root, timeout=60, check=False)


def execute(root: Path, revision: str, profile: ValidationProfile, *, runner=run_check) -> tuple[CheckRun, ...]:
    """Every check of the profile on a fresh detached checkout of `revision`."""
    if not REV.fullmatch(revision):
        raise ValueError("invalid revision")
    root = Path(root).resolve()
    path = _checkout(root, revision)
    try:
        return tuple(runner(check, path, [root, WORKSPACES]) for check in profile.checks)
    finally:
        _drop(root, path)


def _cache_file(root: Path, revision: str, profile: ValidationProfile) -> Path:
    key = hashlib.sha256(f"{Path(root).resolve()}|{revision}|{profile.digest()}".encode()).hexdigest()
    return BASE_CACHE / f"{key}.json"


def base_runs(root: Path, revision: str, profile: ValidationProfile, *, runner=run_check) -> tuple[CheckRun, ...]:
    """The profile on the base revision, cached per (project, revision, profile)."""
    cache = _cache_file(root, revision, profile)
    if cache.is_file():
        try:
            return tuple(CheckRun.model_validate(c) for c in json.loads(cache.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            cache.unlink(missing_ok=True)
    runs = execute(root, revision, profile, runner=runner)
    if not any(r.missing or r.timed_out for r in runs):  # never cache an environment problem
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps([r.model_dump() for r in runs]), encoding="utf-8")
    return runs


# ------------------------------------------------------------------ classification

def classify(run: CheckRun, base: CheckRun | None, flakes: set[tuple[str, str]] = frozenset()) -> list[Failure]:
    """Deterministic failure classes for one check (SELF_CORRECTION.md §3)."""
    def failure(cls, detail, route, test=None):
        return Failure(check=run.name, cls=cls, detail=detail, route=route, test=test)

    if run.missing:
        return [failure("environment", "missing_program", "operator")]
    if run.timed_out:
        return [failure("timeout", "timed_out", "agent" if base is not None and not base.timed_out else "operator")]
    if run.ok:
        return []
    base_failed = set(base.parsed.failed) if base else set()
    base_seen = base_failed | set(base.parsed.passed) if base else set()
    if run.parsed.failed:
        result = []
        for test in run.parsed.failed:
            if test in base_failed:
                result.append(failure("test", "pre_existing", "none", test))
            elif (run.name, test) in flakes:
                result.append(failure("flake", "known_flake", "none", test))
            elif test in base_seen:
                result.append(failure("test", "test_regression", "agent", test))
            else:
                result.append(failure("test", "new_test_failure", "agent", test))
        return result
    # Non-zero exit without parsed test failures: a build or lint failure, or a test run that
    # could not report (collection or compile error). Failing the same way on base is pre-existing.
    if base is not None and base.exit_code == run.exit_code and not base.parsed.failed and not base.ok:
        return [failure(run.kind, "pre_existing", "none")]
    if run.kind == "test":
        return [failure("test", "run_failed", "agent")]
    return [failure(run.kind, "failed", "agent")]


def policy_failures(findings: list[dict]) -> list[Failure]:
    """Test-integrity findings (integrity.py) as `policy` failures. During a correction they
    escalate to the human at once (SELF_CORRECTION.md §4.4)."""
    return [Failure(check="integrity", cls="policy", detail="test_integrity", route="operator",
                    test=f.get("test") or f.get("path")) for f in findings]


def validate(root: Path, revision: str, profile: ValidationProfile, *, base_revision: str | None = None,
             runner=run_check) -> Report:
    """Validate a task commit: run, compare with base, rerun a known flake once (GP-TEST-5)."""
    start = time.monotonic()
    with RUN_LOCK:
        base = {r.name: r for r in base_runs(root, base_revision, profile, runner=runner)} if base_revision else {}
        runs = list(execute(root, revision, profile, runner=runner))
        flakes = {(f.check, f.test) for f in profile.flakes}
        failures, reruns = [], []
        for i, run in enumerate(runs):
            found = classify(run, base.get(run.name), flakes)
            flaky = [f for f in found if f.detail == "known_flake"]
            if flaky:
                check = next(c for c in profile.checks if c.name == run.name)
                again = execute(root, revision, ValidationProfile(checks=(check,)), runner=runner)[0]
                reruns.append(run.name)
                runs[i] = again
                still = set(again.parsed.failed) | ({f.test for f in flaky} if again.missing or again.timed_out else set())
                found = [f for f in found if f.detail != "known_flake"] + [
                    Failure(check=f.check, cls="test", detail="flake_recurred", route="agent", test=f.test)
                    for f in flaky if f.test in still]
            failures.extend(found)
    return Report(revision=revision, base_revision=base_revision, profile=profile.digest(), checks=tuple(runs),
                  failures=tuple(failures), reruns=tuple(reruns), seconds=round(time.monotonic() - start, 2))
