"""Supervised native vs Foundry comparison (operator command, never an HTTP route).

One small synthetic task, one exact model, one starting commit, two disposable copies: Claude Code run
natively in copy `native`, then the same task through Foundry's single-agent path in copy `foundry`.

    python -m backend.app.compare prepare --task backend/benchmarks/compare-task.json --model ID
        --max-model-calls N --timeout-seconds S [--database PATH]
    python -m backend.app.compare launch --plan PLAN.json --confirm HASH --allow-real
    python -m backend.app.compare clean --plan PLAN.json

`prepare` calls no model: it builds the repository once (fixed identity and dates, so the commit sha is
reproducible), clones it twice, resolves the exact Claude Code executable and version Foundry's worker
uses and writes a plan whose hash the human confirms. `launch` refuses unless the confirmed hash, the
flag, the call budget and both copies match, runs each side ONCE (no automatic retry; a failure is the
result) and writes `report.json` and `report.md` next to the plan. Nothing is estimated: a number a side
did not report stays absent.

Same rule on both sides. Native: `--permission-mode acceptEdits` and NO permission prompt tool, so edits
inside the copy are accepted and every other request is denied at once (headless Claude Code has nobody to
ask). Foundry: auto mode (also `acceptEdits`) with the approval tool, and SupervisedSessionManager
(evaluation.py) allows edit requests and denies every other request at once.

Tests only: `--test-fake` (on prepare and launch) lets `--cli-path` be a fake `.py` CLI and runs the Foundry
side on the mock adapter. Without it a fake CLI is refused and the Foundry side is the real Claude adapter.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import inspect

from . import database as db
from .adapters.claude import PUSH_DENY, ClaudeAdapter
from .evaluation import IDENT, Refused, checks_summary, load_suite, profile_for, reported, run_supervised
from .gitsafe import GitError, git, git_env, safe_args
from .local import _remove, local_env, resolve_cli
from .policy import WORKSPACES
from .validation import execute

PROVIDER = "claude"
ROLE = "gameplay_engineer"
BASE = WORKSPACES / "benchmarks"
FOLDER_PREFIX = "compare-"
MARKER = ".vf-compare"
NATIVE, FOUNDRY, SOURCE = "native", "foundry", "source"
PLAN_FILE, REPORT_JSON, REPORT_MD, STREAM = "plan.json", "report.json", "report.md", "native-stream.jsonl"
MAX_DIFF = 60_000
MAX_CALLS, MAX_SECONDS = 100, 3600
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,63}")
VERSION = re.compile(r"(\d+\.\d+\.\d+)")
AUTHOR_DATE = "2026-01-01T00:00:00+0000"
FIXED = ("Void Foundry Compare", "compare@example.invalid")
TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


# ------------------------------------------------------------------ helpers

def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def plan_hash(plan: dict) -> str:
    return digest({k: v for k, v in plan.items() if k != "plan_hash"})


def _commit_env() -> dict:
    env = git_env()
    env.update(GIT_AUTHOR_NAME=FIXED[0], GIT_AUTHOR_EMAIL=FIXED[1], GIT_COMMITTER_NAME=FIXED[0],
               GIT_COMMITTER_EMAIL=FIXED[1], GIT_AUTHOR_DATE=AUTHOR_DATE, GIT_COMMITTER_DATE=AUTHOR_DATE)
    return env


def _commit_fixed(root: Path) -> str:
    """Commit with a fixed identity and date: the same files always give the same sha."""
    git(["add", "-A"], cwd=root)
    proc = subprocess.run(["git", *safe_args(), "-c", "commit.gpgsign=false", "commit", "-q", "-m",
                           "compare fixture"], cwd=root, env=_commit_env(), capture_output=True, timeout=30,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode != 0:
        raise GitError("git commit failed")
    return git(["rev-parse", "--verify", "HEAD"], cwd=root).strip()


def fingerprint(root: Path) -> str:
    """Head, working tree state and refs of a copy: any change after prepare changes it."""
    parts = [git(["rev-parse", "--verify", "HEAD"], cwd=root), git(["status", "--porcelain=v1", "-uall", "--ignored"], cwd=root),
             git(["for-each-ref", "--format=%(refname) %(objectname)"], cwd=root)]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def guard_folder(folder: Path) -> Path:
    """The only folder `clean` may delete: a real (not linked) `compare-*` folder under the workspaces
    folder that holds this tool's marker. Anything else is refused."""
    folder = Path(folder)
    resolved = folder.resolve()
    if (os.path.normcase(str(resolved)) != os.path.normcase(str(folder.absolute()))
            or not resolved.is_relative_to(WORKSPACES.resolve()) or resolved == WORKSPACES.resolve()
            or not resolved.name.startswith(FOLDER_PREFIX) or not (resolved / MARKER).is_file()
            or (resolved / MARKER).read_text(encoding="utf-8").strip() != resolved.name):
        raise PermissionError("refusing to delete a folder this tool did not create")
    return resolved


# ------------------------------------------------------------------ the CLI that Foundry's worker uses

def launcher(cli: str) -> list[str]:
    """Program prefix for a CLI path: a fake `.py` (tests) runs under this interpreter."""
    return [sys.executable, "-I", cli] if cli.lower().endswith(".py") else [cli]


def resolve_claude(cli_path: str | None, test_fake: bool) -> tuple[str, str]:
    """(executable path, version). Foundry's worker resolves the executable with local.resolve_cli (the
    VF_CLAUDE_EXE override, else the tools/node_modules install, providers.py CLI); the version comes from
    `--version`, which calls no model. A different version than the adapter's verified one is refused."""
    if cli_path is not None:
        if not test_fake:
            raise Refused("--cli-path is only for tests (--test-fake); the real run uses Foundry's own executable")
        exe = str(Path(cli_path).resolve(strict=True))
    else:
        try:
            exe = resolve_cli(PROVIDER)[0]
        except (OSError, PermissionError):
            raise Refused("the Claude Code executable Foundry uses was not found") from None
    try:
        proc = subprocess.run([*launcher(exe), "--version"], capture_output=True, timeout=30, env=local_env(),
                              creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise Refused("the Claude Code executable did not report a version") from None
    match = VERSION.search(proc.stdout.decode("utf-8", errors="replace"))
    if proc.returncode != 0 or not match:
        raise Refused("the Claude Code executable did not report a version")
    if match[1] != ClaudeAdapter.version:
        raise Refused(f"Claude Code {match[1]} is not the adapter's verified version {ClaudeAdapter.version}")
    return exe, match[1]


def native_command(exe: str, model: str, max_calls: int) -> list[str]:
    """The exact native command line (the task prompt is written to its standard input)."""
    settings = json.dumps({"permissions": {"deny": PUSH_DENY}}, separators=(",", ":"))
    return [*launcher(exe), "-p", "--output-format", "stream-json", "--verbose", "--model", model,
            "--permission-mode", "acceptEdits", "--max-turns", str(max_calls), "--settings", settings]


# ------------------------------------------------------------------ prepare

def prepare(task_path: Path, *, model: str, max_calls: int, timeout: int, database: str | None = None,
            cli_path: str | None = None, test_fake: bool = False, workdir: Path | None = None) -> tuple[Path, dict]:
    if not MODEL.fullmatch(model):
        raise Refused("invalid model id")
    if not 1 <= max_calls <= MAX_CALLS or not 1 <= timeout <= MAX_SECONDS:
        raise Refused(f"max-model-calls must be 1-{MAX_CALLS} and timeout-seconds 1-{MAX_SECONDS}")
    suite = load_suite(task_path)
    if len(suite.tasks) != 1:
        raise Refused("a comparison task file holds exactly one task")
    task = suite.tasks[0]
    base = (workdir or BASE).resolve()
    if not base.is_relative_to(WORKSPACES.resolve()):
        raise Refused("the work folder must be inside the Void Foundry workspaces folder")
    if database is not None:
        _migrated(Path(database))
    exe, version = resolve_claude(cli_path, test_fake)
    base.mkdir(parents=True, exist_ok=True)
    folder = base / f"{FOLDER_PREFIX}{secrets.token_hex(4)}"
    folder.mkdir()
    try:
        (folder / MARKER).write_text(folder.name, encoding="utf-8")
        source = folder / SOURCE
        source.mkdir()
        for rel, text in task.files.items():
            target = source / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        git(["init", "-q", "--template=", "-b", "main"], cwd=source)
        sha = _commit_fixed(source)
        for name in (NATIVE, FOUNDRY):
            git(["clone", "-q", "--no-hardlinks", "--template=", str(source), str(folder / name)], cwd=folder, timeout=120)
            git(["remote", "remove", "origin"], cwd=folder / name)  # no remote: nothing can be pushed
        plan = dict(
            version=1, folder=str(folder), source=str(source), task_file=str(Path(task_path).resolve()),
            task_key=task.key, task_hash=suite.digest(), commit=sha, provider=PROVIDER, model=model,
            max_model_calls=max_calls, timeout_seconds=timeout, cli_path=exe, cli_version=version,
            test_fake=test_fake, database=database,
            copies={NATIVE: dict(path=str(folder / NATIVE), fingerprint=fingerprint(folder / NATIVE)),
                    FOUNDRY: dict(path=str(folder / FOUNDRY), fingerprint=fingerprint(folder / FOUNDRY))},
            native_command=native_command(exe, model, max_calls), native_prompt="standard input",
            native_permissions=("acceptEdits and no permission prompt tool: edits inside the copy are accepted, "
                                "every other request is denied immediately (headless, nobody to ask); git push denied"),
            foundry=dict(path="SessionManager single-agent session via evaluation.run_supervised",
                         adapter="mock" if test_fake else "claude", driver="human", mode="auto", role=ROLE,
                         session_turns=1, call_budget_units=max_calls,
                         budget="one unit per turn sent (this run sends exactly one); capped by VF_MODEL_CALL_BUDGET",
                         timeout_seconds=timeout, write_scope="src/**",
                         permissions=("auto mode (acceptEdits) with the approval tool: edit requests allowed, every "
                                      "other request denied immediately (benchmark-policy); git push denied"),
                         adapter_flags="--permission-prompt-tool stdio, --include-partial-messages, push deny rule"),
            notes=["Native --max-turns limits model requests; Foundry's budget counts turns sent. Foundry's CLI is not "
                   "given --max-turns (the adapter does not pass it), so only its timeout bounds the requests inside "
                   "its one turn.",
                   "Foundry also applies its exit gate (edits outside src/** are findings); native has no such gate."])
        plan["plan_hash"] = plan_hash(plan)
        (folder / PLAN_FILE).write_text(json.dumps(plan, indent=2), encoding="utf-8")
        return folder / PLAN_FILE, plan
    except BaseException:
        _remove(guard_folder(folder))
        raise


def summary_text(plan_file: Path, plan: dict) -> str:
    lines = ["Supervised comparison, nothing has been launched and no model was called.",
             f"  provider/model : {plan['provider']} / {plan['model']}",
             f"  call limit     : {plan['max_model_calls']} (native --max-turns; Foundry budget units)",
             f"  timeout        : {plan['timeout_seconds']} s per side",
             f"  Claude Code    : {plan['cli_path']} (version {plan['cli_version']}, adapter-verified)",
             f"  task           : {plan['task_key']} (hash {plan['task_hash'][:16]})",
             f"  start commit   : {plan['commit']}",
             f"  copy A native  : {plan['copies'][NATIVE]['path']}",
             f"  copy B foundry : {plan['copies'][FOUNDRY]['path']}",
             f"  native command : {' '.join(plan['native_command'])}  (prompt on standard input)",
             f"  permissions    : {plan['native_permissions']}",
             f"  Foundry side   : {plan['foundry']['permissions']}",
             "  no automatic retries; failures are recorded as the result",
             f"  plan file      : {plan_file}",
             "Launch (needs VF_MODEL_CALL_BUDGET at least the call limit):",
             f"  python -m backend.app.compare launch --plan \"{plan_file}\" --confirm {plan['plan_hash']} --allow-real",
             f"plan hash: {plan['plan_hash']}"]
    return "\n".join(lines)


def _migrated(path: Path) -> None:
    if not path.is_file():
        raise Refused(f"database at {path} does not exist")
    engine = db.database(path)
    try:
        if not {"evaluation_runs", "benchmark_results"} <= set(inspect(engine).get_table_names()):
            raise Refused(f"database at {path} is not migrated; run alembic upgrade head")
    finally:
        engine.dispose()


# ------------------------------------------------------------------ launch

def load_plan(path: Path) -> dict:
    try:
        plan = json.loads(Path(path).read_text(encoding="utf-8"))
        return plan if isinstance(plan, dict) else {}
    except (OSError, ValueError):
        raise Refused("the plan file cannot be read") from None


def check_launch(plan_file: Path, confirm: str, allow_real: bool, test_fake: bool) -> dict:
    """Every refusal, before anything runs."""
    plan = load_plan(plan_file)
    if plan.get("plan_hash") != plan_hash(plan):
        raise Refused("the plan file does not match its hash (edited after prepare)")
    if confirm != plan["plan_hash"]:
        raise Refused("--confirm does not match the plan hash")
    if not allow_real:
        raise Refused("--allow-real is required")
    if bool(plan["test_fake"]) != test_fake:
        raise Refused("--test-fake must be given exactly when the plan was prepared with it")
    budget = max(0, int(os.environ.get("VF_MODEL_CALL_BUDGET", "0") or 0))
    if budget < plan["max_model_calls"]:
        raise Refused(f"VF_MODEL_CALL_BUDGET ({budget}) is below the plan's call limit ({plan['max_model_calls']})")
    folder = guard_folder(Path(plan["folder"]))
    if Path(plan_file).resolve() != folder / PLAN_FILE or (folder / REPORT_JSON).exists():
        raise Refused("the plan is not in its folder, or it was already launched (no re-launch; prepare a new plan)")
    for name in (NATIVE, FOUNDRY):
        copy = plan["copies"][name]
        if Path(copy["path"]).resolve() != folder / name or fingerprint(folder / name) != copy["fingerprint"]:
            raise Refused(f"the {name} copy changed since prepare")
    task = load_suite(plan["task_file"])
    if task.digest() != plan["task_hash"]:
        raise Refused("the task file changed since prepare")
    exe, _ = resolve_claude(plan["cli_path"] if test_fake else None, test_fake)
    if exe != plan["cli_path"]:
        raise Refused("the Claude Code executable changed since prepare")
    return plan


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=30,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    proc.kill()


def _result_line(stream: Path) -> dict | None:
    last = None
    try:
        with stream.open("rb") as handle:
            for raw in handle:
                if b'"result"' in raw:
                    try:
                        value = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(value, dict) and value.get("type") == "result":
                        last = value
    except OSError:
        return None
    return last


def _native_usage(result: dict | None) -> dict:
    """Only what the CLI's final result message reported."""
    if not result or not isinstance(result.get("usage"), dict):
        return {}
    usage = {k: result["usage"][k] for k in TOKEN_KEYS if type(result["usage"].get(k)) is int}
    cost = result.get("total_cost_usd")
    if type(cost) in (int, float) and 0 <= cost < 10_000:
        usage["cli_cost_usd_by_turn"] = [float(cost)]
    return reported(usage, PROVIDER)


def run_native(plan: dict, task, folder: Path) -> dict:
    root = folder / NATIVE
    stream = folder / STREAM
    started = time.monotonic()
    stop, code = None, None
    try:
        with stream.open("wb") as out:
            proc = subprocess.Popen(plan["native_command"], cwd=root, stdin=subprocess.PIPE, stdout=out,
                                    stderr=subprocess.DEVNULL, env=local_env(),
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                proc.communicate(task.prompt.encode("utf-8"), timeout=plan["timeout_seconds"])
                code = proc.returncode
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                proc.wait(timeout=30)
                stop = "timeout"
    except OSError:
        stop = "launch_failed"
    agent_seconds = round(time.monotonic() - started, 3)
    result = _result_line(stream)
    if stop is None:
        if code != 0:
            stop = f"exit_code_{code}"
        elif result is None:
            stop = "no_result_message"
        elif result.get("is_error") or result.get("subtype") != "success":
            stop = str(result.get("subtype") or "error")[:60]
        else:
            stop = "completed"
    turns = result.get("num_turns") if result else None
    side = dict(side=NATIVE, stop_reason=stop, agent_seconds=agent_seconds, usage=_native_usage(result),
                calls=dict(kind="cli_num_turns", value=turns if type(turns) is int else None))
    try:
        changed = git(["status", "--porcelain=v1", "-uall"], cwd=root).strip() != ""
        if changed:
            git(["checkout", "-q", "-b", "vf-native-result"], cwd=root)
            git(["add", "-A"], cwd=root)
            git([*IDENT, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "native result"], cwd=root)
        revision = git(["rev-parse", "--verify", "HEAD"], cwd=root).strip()
        if changed:
            runs = execute(root, revision, profile_for(task))
            checks = checks_summary(runs, 0, len(git(["diff", "--name-only", plan["commit"], revision], cwd=root).split()))
        else:
            checks = dict(passed=0, failed=len(task.verify), failing=["no_change"], findings=0, files_changed=0)
        side.update(revision=revision, branch="vf-native-result" if changed else None, checks=checks,
                    outcome="verified" if checks["failed"] == 0 else "failed")
    except (GitError, OSError, ValueError, subprocess.SubprocessError) as exc:
        side.update(revision=None, branch=None, checks=dict(error=type(exc).__name__), outcome="error")
    side["total_seconds"] = round(time.monotonic() - started, 3)
    return side


def run_foundry(plan: dict, task, folder: Path, engine) -> dict:
    root = folder / FOUNDRY
    test = plan["test_fake"]
    result, calls = run_supervised(engine, root, task, provider="mock" if test else PROVIDER, model=plan["model"],
                                   max_model_calls=plan["max_model_calls"], timeout=plan["timeout_seconds"],
                                   allow_real=True)
    side = dict(side=FOUNDRY, outcome=result.outcome, checks=result.checks, usage=result.usage,
                total_seconds=result.seconds, agent_seconds=None, revision=result.revision, branch=result.branch,
                stop_reason=result.checks.get("error", "completed") if result.outcome == "error" else "completed",
                calls=dict(kind="foundry_budget_units", value=calls), session_id=result.session_id)
    return side


def side_diff(plan: dict, root: Path, side: dict) -> dict:
    """The side's change against the starting commit (git diff text, capped); absent when nothing was kept."""
    if not side.get("revision") or side["revision"] == plan["commit"]:
        return dict(text=None, truncated=False, files=[], reason="no change was kept")
    try:
        text = git(["diff", "--no-color", "--no-ext-diff", "--no-textconv", plan["commit"], side["revision"]], cwd=root)
        files = git(["diff", "--name-only", plan["commit"], side["revision"]], cwd=root).split()
    except GitError:
        return dict(text=None, truncated=False, files=[], reason="diff unavailable")
    return dict(text=text[:MAX_DIFF], truncated=len(text) > MAX_DIFF, files=files, bytes=len(text.encode()))


def finish(side: dict, diff: dict) -> dict:
    verified = side["outcome"] == "verified"
    return dict(side, diff=diff, verified=verified,
                seconds_to_verified=side["total_seconds"] if verified else None,
                verification="verified" if verified else "not verified")


def markdown(report: dict) -> str:
    lines = [f"# Native vs Foundry comparison ({report['plan']['task_key']})", "",
             f"Model `{report['plan']['model']}`, call limit {report['plan']['max_model_calls']}, "
             f"timeout {report['plan']['timeout_seconds']} s, start commit `{report['plan']['commit'][:12]}`, "
             f"plan hash `{report['plan_hash'][:16]}`.", "",
             "| | Native | Foundry |", "|---|---|---|"]
    n, f = report[NATIVE], report[FOUNDRY]

    def row(label, get):
        lines.append(f"| {label} | {get(n)} | {get(f)} |")

    row("Result", lambda s: s["verification"])
    row("Seconds to a verified result", lambda s: "not verified" if s["seconds_to_verified"] is None else s["seconds_to_verified"])
    row("Total seconds", lambda s: s["total_seconds"])
    row("Stop reason", lambda s: s["stop_reason"])
    row("Calls", lambda s: f"{s['calls']['kind']}={'not reported' if s['calls']['value'] is None else s['calls']['value']}")
    row("Files changed", lambda s: len(s["diff"]["files"]))
    for key in ("uncached_input", "cache_write", "cache_read", "output", "requests", "cli_cost_usd"):
        row(key, lambda s, k=key: s["usage"].get(k, "not reported"))
    lines += ["", f"Diffs identical: {report['diffs_identical']}. Faster to a verified result: {report['faster']}.",
              "Usage and calls are only what each side reported; nothing is estimated. Full diffs are in report.json.", ""]
    return "\n".join(lines)


def launch(plan_file: Path, confirm: str, allow_real: bool, test_fake: bool = False) -> dict:
    plan = check_launch(plan_file, confirm, allow_real, test_fake)
    folder = Path(plan["folder"]).resolve()
    task = load_suite(plan["task_file"]).tasks[0]
    if plan["database"] is not None:
        _migrated(Path(plan["database"]))
    engine = db.database(Path(plan["database"]) if plan["database"] else None)
    try:
        native = run_native(plan, task, folder)  # exactly once, no retry
        foundry = run_foundry(plan, task, folder, engine)  # exactly once, no retry
    finally:
        engine.dispose()
    native = finish(native, side_diff(plan, folder / NATIVE, native))
    foundry = finish(foundry, side_diff(plan, folder / FOUNDRY, foundry))
    both = native["verified"] and foundry["verified"]
    faster = ((NATIVE if native["seconds_to_verified"] < foundry["seconds_to_verified"] else FOUNDRY)
              if both and native["seconds_to_verified"] != foundry["seconds_to_verified"] else None)
    report = dict(plan_hash=plan["plan_hash"], plan={k: plan[k] for k in (
        "task_key", "task_hash", "commit", "provider", "model", "max_model_calls", "timeout_seconds",
        "cli_path", "cli_version", "native_command", "test_fake")},
        native=native, foundry=foundry, faster=faster,
        diffs_identical=bool(native["diff"]["text"]) and native["diff"]["text"] == foundry["diff"]["text"])
    (folder / REPORT_JSON).write_text(json.dumps(report, indent=2), encoding="utf-8")
    (folder / REPORT_MD).write_text(markdown(report), encoding="utf-8")
    return report


# ------------------------------------------------------------------ clean

def clean(plan_file: Path) -> Path:
    """Delete this plan's folder (both copies, the source, the stream, plan and report), nothing else."""
    plan = load_plan(plan_file)
    if plan.get("plan_hash") != plan_hash(plan):
        raise Refused("the plan file does not match its hash")
    folder = guard_folder(Path(plan["folder"]))
    if (Path(plan_file).resolve() != folder / PLAN_FILE
            or any(Path(plan[k]).resolve() != folder / name for k, name in (("source", SOURCE),))
            or any(Path(plan["copies"][n]["path"]).resolve() != folder / n for n in (NATIVE, FOUNDRY))):
        raise Refused("the plan's paths are not inside its own folder")
    _remove(folder)
    return folder


# ------------------------------------------------------------------ command

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.app.compare",
                                     description="Operator-only supervised native vs Foundry comparison.")
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--task", required=True)
    prep.add_argument("--model", required=True)
    prep.add_argument("--max-model-calls", type=int, required=True)
    prep.add_argument("--timeout-seconds", type=int, required=True)
    prep.add_argument("--database")
    prep.add_argument("--cli-path", help="tests only, with --test-fake")
    prep.add_argument("--workdir", help="tests only: work folder inside the workspaces folder")
    run = sub.add_parser("launch")
    run.add_argument("--plan", required=True)
    run.add_argument("--confirm", required=True)
    run.add_argument("--allow-real", action="store_true")
    cleaning = sub.add_parser("clean")
    cleaning.add_argument("--plan", required=True)
    for command in (prep, run):
        command.add_argument("--test-fake", action="store_true", help="tests only: fake CLI, mock Foundry adapter")
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            plan_file, plan = prepare(Path(args.task), model=args.model, max_calls=args.max_model_calls,
                                      timeout=args.timeout_seconds, database=args.database, cli_path=args.cli_path,
                                      test_fake=args.test_fake, workdir=Path(args.workdir) if args.workdir else None)
            print(summary_text(plan_file, plan))
        elif args.command == "launch":
            report = launch(Path(args.plan), args.confirm, args.allow_real, args.test_fake)
            folder = Path(load_plan(Path(args.plan))["folder"])
            for name in (NATIVE, FOUNDRY):
                side = report[name]
                print(f"{name}: {side['verification']} total={side['total_seconds']}s stop={side['stop_reason']} "
                      f"files={len(side['diff']['files'])}")
            print(f"report: {folder / REPORT_MD}")
            print("copies kept for inspection. To delete them and the plan folder:")
            print(f"  python -m backend.app.compare clean --plan \"{args.plan}\"")
        else:
            print(f"deleted {clean(Path(args.plan))}")
        return 0
    except (Refused, PermissionError, GitError) as exc:
        print(f"refused: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
