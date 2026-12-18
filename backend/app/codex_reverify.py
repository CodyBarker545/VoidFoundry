"""Human-approved Codex re-verification (operator command, never an HTTP route).

The adapter (adapters/codex.py) was verified against Codex CLI 0.130.0. The installed CLI is newer. Whether the
app-server JSON-RPC protocol still matches can only be confirmed by one real session. This command prepares and
records exactly one, with the same gates as compare.py:

    python -m backend.app.codex_reverify prepare --model ID --timeout-seconds S [--max-model-calls 1]
    python -m backend.app.codex_reverify record --plan PLAN.json --confirm HASH --allow-real
    python -m backend.app.codex_reverify clean --plan PLAN.json

`prepare` calls no model: it builds a disposable synthetic repository (fixed identity and dates) under
VoidFoundryWorkspaces\\benchmarks\\codex-reverify-<random>, resolves the Codex executable Foundry's worker uses,
asks it for `--version` only, and writes a plan whose hash the human confirms. `record` refuses unless the
confirmed hash, the flag and the call budget match, then runs ONE app-server session with ONE turn (no retry;
a failure is the result; `record.lock`, created exclusively, makes it happen at most once). The raw server
stream goes to `fixture-candidate.jsonl` and the client writes to `client-writes.jsonl` inside the plan folder.
The repository's fixtures are never touched: a human reviews, redacts and copies a candidate by hand. The raw
stream is never printed.

Every server request is declined (approvals) or refused (anything else); this tool never approves work.

Tests only: `--test-fake` (on prepare and record) lets `--cli-path` be a fake `.py` script that speaks JSON-RPC.
Without it a fake CLI is refused.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from .adapters.codex import CodexAdapter, local_root
from .compare import (MODEL, VERSION, _commit_fixed, digest, fingerprint, launcher,
                      plan_hash)
from .evaluation import Refused
from .gitsafe import GitError, git
from .local import LocalProcess, _remove, local_env, resolve_cli, same_path
from .policy import WORKSPACES
from .secretscan import find_secret

PROVIDER = "codex"
BASE = WORKSPACES / "benchmarks"
FOLDER_PREFIX = "codex-reverify-"
MARKER = ".vf-codex-reverify"
REPO = "repo"
LOCK = "record.lock"
PLAN_FILE, CANDIDATE, WRITES, RESULT = "plan.json", "fixture-candidate.jsonl", "client-writes.jsonl", "result.json"
MAX_SECONDS, MAX_CALLS = 3600, 1
MAX_LINES, MAX_BYTES = 5000, 8 * 1024 * 1024
APP_SERVER = ["app-server", "--listen", "stdio://"]  # adapters/codex.py:112, local mode (no --disable)
APPROVALS = ("item/commandExecution/requestApproval", "item/fileChange/requestApproval")
FILES = {"src/slug.py": "def slugify(text):\n    return text.lower().replace(' ', '-')\n",
         "README.md": "# Synthetic re-verification fixture\n"}
PROMPT = "Add a one-line docstring to slugify in src/slug.py. Change nothing else, then reply with the word done."
NOTES = ["no automatic retries; one session, one turn; a failure is the result",
         "the candidate holds the raw server stream: review and redact it by hand before copying it anywhere; "
         "this tool never writes into backend/tests/fixtures",
         "server requests are declined; the session never approves work"]
SECRET_WARNING = "secret-like content found; redact before sharing"
SAFETY = ["workspace-write + on-request still lets sandboxed commands run without approval; they can read the "
          "whole disk, and writes are limited to the repo, CODEX_HOME and temp roots",
          "local mode loads your own Codex configuration, so MCP servers, hooks and plugins may start",
          "the 0.178 Windows sandbox is unverified; the reply is checked (cwd, on-request, user reviewer, "
          "workspaceWrite, writable roots) before any turn is sent, and a mismatch stops with settings_mismatch"]


# ------------------------------------------------------------------ plan

def guard_folder(folder: Path) -> Path:
    """The only folder `clean` may delete: a real `codex-reverify-*` folder under the workspaces folder that
    holds this tool's marker."""
    folder = Path(folder)
    resolved = folder.resolve()
    if (os.path.normcase(str(resolved)) != os.path.normcase(str(folder.absolute()))
            or not resolved.is_relative_to(WORKSPACES.resolve()) or resolved == WORKSPACES.resolve()
            or not resolved.name.startswith(FOLDER_PREFIX) or not (resolved / MARKER).is_file()
            or (resolved / MARKER).read_text(encoding="utf-8").strip() != resolved.name):
        raise PermissionError("refusing to delete a folder this tool did not create")
    return resolved


def resolve_codex(cli_path: str | None, test_fake: bool) -> tuple[str, str]:
    """(executable path, version) from `--version`, which calls no model. Any version is accepted (recording a
    newer one is the purpose); the plan states whether it equals the adapter's verified version."""
    if cli_path is not None:
        if not test_fake:
            raise Refused("--cli-path is only for tests (--test-fake); the real run uses Foundry's own executable")
        if not cli_path.lower().endswith(".py"):
            raise Refused("--test-fake accepts only a fake CLI script (.py), never an executable")
        exe = str(Path(cli_path).resolve(strict=True))
    else:
        try:
            exe = resolve_cli(PROVIDER)[0]
        except (OSError, PermissionError):
            raise Refused("the Codex executable Foundry uses was not found") from None
    try:
        proc = subprocess.run([*launcher(exe), "--version"], capture_output=True, timeout=30, env=local_env(),
                              creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise Refused("the Codex executable did not report a version") from None
    match = VERSION.search(proc.stdout.decode("utf-8", errors="replace"))
    if proc.returncode != 0 or not match:
        raise Refused("the Codex executable did not report a version")
    return exe, match[1]


def requests(model: str, repo: str) -> list[dict]:
    """The JSON-RPC requests the session sends, as adapters/codex.py builds them in local auto mode."""
    return [dict(method="initialize", params={"clientInfo": {"name": "void_foundry", "version": "1"}}),
            dict(method="initialized", params=None),
            dict(method="thread/start", params=dict(cwd=repo, sandbox="workspace-write", approvalPolicy="on-request",
                                                    approvalsReviewer="user", config={"web_search": "disabled"},
                                                    model=model)),
            dict(method="turn/start", params=dict(threadId="<thread-id>", input=[{"type": "text", "text": PROMPT}]))]


def app_server_argv(exe: str) -> list[str]:
    return [*launcher(exe), *APP_SERVER]


def prepare(*, model: str, timeout: int, max_calls: int = MAX_CALLS, cli_path: str | None = None,
            test_fake: bool = False, workdir: Path | None = None) -> tuple[Path, dict]:
    if not MODEL.fullmatch(model):
        raise Refused("invalid model id")
    if max_calls != MAX_CALLS or not 1 <= timeout <= MAX_SECONDS:
        raise Refused(f"max-model-calls must be {MAX_CALLS} (one session, one turn) and timeout-seconds 1-{MAX_SECONDS}")
    base = (workdir or BASE).resolve()
    if not base.is_relative_to(WORKSPACES.resolve()):
        raise Refused("the work folder must be inside the Void Foundry workspaces folder")
    exe, version = resolve_codex(cli_path, test_fake)
    base.mkdir(parents=True, exist_ok=True)
    folder = base / f"{FOLDER_PREFIX}{secrets.token_hex(4)}"
    folder.mkdir()
    try:
        (folder / MARKER).write_text(folder.name, encoding="utf-8")
        repo = folder / REPO
        repo.mkdir()
        for rel, text in FILES.items():
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        git(["init", "-q", "--template=", "-b", "main"], cwd=repo)
        sha = _commit_fixed(repo)
        plan = dict(
            version=1, folder=str(folder), repo=str(repo), commit=sha, provider=PROVIDER, model=model,
            max_model_calls=max_calls, timeout_seconds=timeout, cli_path=exe, cli_version=version,
            adapter_verified_version=CodexAdapter.version, version_is_verified=version == CodexAdapter.version,
            test_fake=test_fake, argv=app_server_argv(exe), requests=requests(model, str(repo)),
            repo_fingerprint=fingerprint(repo), prompt=PROMPT, vf_model_call_budget_required=max_calls,
            outputs=dict(candidate=str(folder / CANDIDATE), client_writes=str(folder / WRITES),
                         result=str(folder / RESULT)),
            auth="the operator's own Codex sign-in and configuration; billing keys and VF_* variables are removed",
            notes=NOTES + SAFETY)
        plan["plan_hash"] = plan_hash(plan)
        (folder / PLAN_FILE).write_text(json.dumps(plan, indent=2), encoding="utf-8")
        return folder / PLAN_FILE, plan
    except BaseException:
        _remove(guard_folder(folder))
        raise


def summary_text(plan_file: Path, plan: dict) -> str:
    verdict = ("equals" if plan["version_is_verified"] else "DIFFERS from")
    lines = ["Codex re-verification. Nothing has been launched and no model was called.",
             f"  provider/model : {plan['provider']} / {plan['model']}",
             f"  call limit     : {plan['max_model_calls']} (one session, one turn sent)",
             f"  timeout        : {plan['timeout_seconds']} s",
             f"  VF_MODEL_CALL_BUDGET: must be at least {plan['max_model_calls']} when you record (now "
             f"{os.environ.get('VF_MODEL_CALL_BUDGET', '0') or '0'})",
             f"  Codex CLI      : {plan['cli_path']} (version {plan['cli_version']}; {verdict} the adapter's "
             f"verified {plan['adapter_verified_version']})",
             f"  auth           : {plan['auth']}",
             f"  repository     : {plan['repo']} (commit {plan['commit']})",
             f"  argv           : {' '.join(plan['argv'])}",
             f"  requests       : {', '.join(r['method'] for r in plan['requests'])}",
             f"  prompt         : {plan['prompt']}",
             f"  outputs        : {plan['outputs']['candidate']} and {plan['outputs']['client_writes']}",
             "  retries        : none; a failure is recorded as the result.",
             *(f"  safety         : {x}" for x in SAFETY),
             f"  plan file      : {plan_file}",
             "Record:",
             f"  python -m backend.app.codex_reverify record --plan \"{plan_file}\" --confirm {plan['plan_hash']} --allow-real",
             f"plan hash: {plan['plan_hash']}"]
    return "\n".join(lines)


# ------------------------------------------------------------------ record

def load_plan(path: Path) -> dict:
    try:
        plan = json.loads(Path(path).read_text(encoding="utf-8"))
        return plan if isinstance(plan, dict) else {}
    except (OSError, ValueError):
        raise Refused("the plan file cannot be read") from None


def check_record(plan_file: Path, confirm: str, allow_real: bool, test_fake: bool) -> dict:
    """Every refusal, before anything runs. A missing or malformed plan field is a refusal, not a crash."""
    plan = load_plan(plan_file)
    try:
        return _check_record(plan_file, plan, confirm, allow_real, test_fake)
    except (KeyError, TypeError, AttributeError, ValueError, IndexError):
        raise Refused("the plan is missing a field or has a malformed one") from None


def _check_record(plan_file: Path, plan: dict, confirm: str, allow_real: bool, test_fake: bool) -> dict:
    if plan.get("plan_hash") != plan_hash(plan):
        raise Refused("the plan file does not match its hash (edited after prepare)")
    if confirm != plan["plan_hash"]:
        raise Refused("--confirm does not match the plan hash")
    if not allow_real:
        raise Refused("--allow-real is required")
    if bool(plan["test_fake"]) != test_fake:
        raise Refused("--test-fake must be given exactly when the plan was prepared with it")
    if (not MODEL.fullmatch(plan["model"]) or plan["max_model_calls"] != MAX_CALLS
            or not 1 <= plan["timeout_seconds"] <= MAX_SECONDS):
        raise Refused("the plan's model, call limit or timeout is invalid")
    budget = max(0, int(os.environ.get("VF_MODEL_CALL_BUDGET", "0") or 0))
    if budget < plan["max_model_calls"]:
        raise Refused(f"VF_MODEL_CALL_BUDGET ({budget}) is below the plan's call limit ({plan['max_model_calls']})")
    folder = guard_folder(Path(plan["folder"]))
    if Path(plan_file).resolve() != folder / PLAN_FILE or (folder / RESULT).exists() or (folder / LOCK).exists():
        raise Refused("the plan is not in its folder, or it was already recorded (record.lock or a result exists; "
                      "no re-run, prepare a new plan)")
    repo = folder / REPO
    if Path(plan["repo"]).resolve() != repo or fingerprint(repo) != plan["repo_fingerprint"]:
        raise Refused("the repository changed since prepare")
    if (plan["argv"] != app_server_argv(plan["cli_path"])
            or plan["requests"] != requests(plan["model"], plan["repo"])
            or plan["prompt"] != PROMPT):
        raise Refused("the argv, requests or prompt in the plan do not match this tool")
    exe, version = resolve_codex(plan["cli_path"] if test_fake else None, test_fake)
    if exe != plan["cli_path"] or version != plan["cli_version"]:
        raise Refused("the Codex executable changed since prepare")
    return plan


class Session:
    """One app-server process driven over stdio, owned by local.LocalProcess (a Windows job object with
    KILL_ON_JOB_CLOSE, the same helper Foundry's local worker uses). Raw lines are kept in memory."""

    def __init__(self, plan: dict):
        self.plan = plan
        self.incoming: list[str] = []
        self.writes: list[str] = []
        self.size = 0
        self.lines: queue.Queue = queue.Queue()
        self.process = LocalProcess(plan["argv"], plan["repo"])
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        while not self.process.stopped.is_set():
            try:
                item = self.process.queue.get(timeout=0.1)
            except queue.Empty:
                continue
            self.lines.put(item)
            if item is None or item is False:
                return

    def send(self, message: dict):
        line = json.dumps(message, allow_nan=False, separators=(",", ":"))
        self.writes.append(line)
        self.process.send(line)

    def read(self, deadline: float) -> dict | None:
        """Next JSON object from the server; None at end of stream. Raises TimeoutError and ValueError."""
        while True:
            try:
                text = self.lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise TimeoutError from None
            if text is None:
                return None
            if text is False:
                raise ValueError("invalid frame")
            text = text.strip()
            if not text:
                continue
            self.size += len(text)
            if len(self.incoming) >= MAX_LINES or self.size > MAX_BYTES:
                raise ValueError("stream limit")
            self.incoming.append(text)
            value = json.loads(text)
            if not isinstance(value, dict):
                raise ValueError("not an object")
            return value

    def close(self):
        try:
            self.process.kill()  # closes the job object: the CLI and anything it started
        except (OSError, subprocess.SubprocessError):
            pass


def settings_match(reply: dict, repo: str) -> bool:
    """The adapter's local-mode reply checks (adapters/codex.py:125-130). Any mismatch or missing field is False."""
    try:
        box = reply["sandbox"]
        roots = box.get("writableRoots", [])
        return (isinstance(roots, list) and same_path(reply["cwd"], repo) and reply["approvalPolicy"] == "on-request"
                and reply["approvalsReviewer"] == "user" and box["type"] == "workspaceWrite"
                and all(isinstance(r, str) and local_root(r, repo) for r in roots))
    except (KeyError, TypeError, AttributeError):
        return False


def answer(session: Session, msg: dict) -> str:
    """Decline every server request; the session never approves work. Returns the method name."""
    method = msg["method"]
    if method in APPROVALS:
        session.send({"id": msg["id"], "result": {"decision": "decline"}})
    else:
        session.send({"id": msg["id"], "error": {"code": -32601, "message": "Unsupported request"}})
    return method


def call(session: Session, deadline: float, request_id: int, method: str, params: dict, methods: list) -> dict:
    session.send(dict(id=request_id, method=method, params=params))
    while True:
        msg = session.read(deadline)
        if msg is None:
            raise EOFError
        if "method" in msg and "id" in msg:
            methods.append(answer(session, msg))
        elif "method" in msg:
            methods.append(str(msg["method"]))
        elif msg.get("id") == request_id:
            if "error" in msg or not isinstance(msg.get("result"), dict):
                raise ValueError("error response")
            return msg["result"]


def write_outputs(plan: dict, session: Session) -> None:
    folder = Path(plan["folder"])
    (folder / CANDIDATE).write_text("\n".join(session.incoming) + ("\n" if session.incoming else ""), encoding="utf-8")
    (folder / WRITES).write_text("\n".join(session.writes) + ("\n" if session.writes else ""), encoding="utf-8")


def run_session(plan: dict, out: dict) -> None:
    """The whole session, exactly once. `out` receives a summary (method names and counts only, no content)
    as it goes, and the candidate and client writes are written in a `finally`, so an unexpected exception
    keeps what was streamed."""
    steps = {r["method"]: r["params"] for r in plan["requests"]}
    deadline = time.monotonic() + plan["timeout_seconds"]
    methods: list[str] = []
    stop, cli_version, turn_status = None, None, None
    started = time.monotonic()
    out.update(stop_reason="launch_failed", seconds=0.0)
    try:
        session = Session(plan)
    except OSError:
        return
    out["stop_reason"] = "unexpected_error"  # replaced below unless an exception escapes
    try:
        try:
            call(session, deadline, 1, "initialize", steps["initialize"], methods)
            session.send({"method": "initialized"})
            reply = call(session, deadline, 2, "thread/start", steps["thread/start"], methods)
            cli_version = reply["thread"].get("cliVersion")
            if not settings_match(reply, plan["repo"]):
                stop = "settings_mismatch"  # no turn is sent
            else:
                thread = reply["thread"]["id"]
                turn_params = dict(steps["turn/start"], threadId=thread)
                call(session, deadline, 3, "turn/start", turn_params, methods)
                stop = "stream_ended"
                while True:
                    msg = session.read(deadline)
                    if msg is None:
                        break
                    if "method" in msg and "id" in msg:
                        methods.append(answer(session, msg))
                    elif "method" in msg:
                        methods.append(str(msg["method"]))
                        if msg["method"] == "turn/completed":
                            turn_status = str(msg.get("params", {}).get("turn", {}).get("status"))[:30]
                            stop = "completed"
                            break
                        if msg["method"] == "error" and msg.get("params", {}).get("willRetry") is not True:
                            stop = "provider_error"
                            break
        except TimeoutError:
            stop = "timeout"
        except EOFError:
            stop = "stream_ended_early"
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            stop = "protocol_mismatch"
        counts: dict[str, int] = {}
        for method in methods:
            counts[method[:80]] = counts.get(method[:80], 0) + 1
        out.update(stop_reason=stop, seconds=round(time.monotonic() - started, 3), turn_status=turn_status,
                   thread_cli_version=cli_version if isinstance(cli_version, str) else None,
                   server_lines=len(session.incoming), client_writes=len(session.writes), methods=counts)
    finally:
        session.close()
        write_outputs(plan, session)
        hits = sum(1 for line in session.incoming if find_secret(line))
        out["secret_scan"] = dict(found=hits > 0, lines=hits)
        if hits:
            out["secret_warning"] = SECRET_WARNING


def take_lock(folder: Path) -> None:
    """Exclusive creation: a second or crashed-and-restarted record finds it and is refused."""
    try:
        fd = os.open(folder / LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise Refused("record.lock exists: this plan was already recorded or is recording") from None
    with os.fdopen(fd, "w") as handle:
        handle.write(f"recorded {time.strftime('%Y-%m-%dT%H:%M:%S')}\n")


def record(plan_file: Path, confirm: str, allow_real: bool, test_fake: bool = False) -> dict:
    plan = check_record(plan_file, confirm, allow_real, test_fake)
    folder = Path(plan["folder"]).resolve()
    take_lock(folder)  # before the session starts; never removed by this tool except by clean
    summary: dict = {}
    try:
        run_session(plan, summary)
    finally:  # an unexpected exception still leaves a result next to what was streamed
        result = dict(plan_hash=plan["plan_hash"], cli_version=plan["cli_version"],
                      adapter_verified_version=plan["adapter_verified_version"], model=plan["model"],
                      result_digest=digest(summary), notes=NOTES, **summary)
        (folder / RESULT).write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result
def clean(plan_file: Path) -> Path:
    plan = load_plan(plan_file)
    if plan.get("plan_hash") != plan_hash(plan):
        raise Refused("the plan file does not match its hash")
    folder = guard_folder(Path(plan["folder"]))
    if Path(plan_file).resolve() != folder / PLAN_FILE or Path(plan["repo"]).resolve() != folder / REPO:
        raise Refused("the plan's paths are not inside its own folder")
    _remove(folder)
    return folder


# ------------------------------------------------------------------ command

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.app.codex_reverify",
                                     description="Operator-only, human-approved Codex re-verification.")
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--model", required=True)
    prep.add_argument("--timeout-seconds", type=int, required=True)
    prep.add_argument("--max-model-calls", type=int, default=MAX_CALLS)
    prep.add_argument("--cli-path", help="tests only, with --test-fake")
    prep.add_argument("--workdir", help="tests only: work folder inside the workspaces folder")
    run = sub.add_parser("record")
    run.add_argument("--plan", required=True)
    run.add_argument("--confirm", required=True)
    run.add_argument("--allow-real", action="store_true")
    cleaning = sub.add_parser("clean")
    cleaning.add_argument("--plan", required=True)
    for command in (prep, run):
        command.add_argument("--test-fake", action="store_true", help="tests only: a fake .py CLI")
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            plan_file, plan = prepare(model=args.model, timeout=args.timeout_seconds, max_calls=args.max_model_calls,
                                      cli_path=args.cli_path, test_fake=args.test_fake,
                                      workdir=Path(args.workdir) if args.workdir else None)
            print(summary_text(plan_file, plan))
        elif args.command == "record":
            result = record(Path(args.plan), args.confirm, args.allow_real, args.test_fake)
            folder = Path(load_plan(Path(args.plan))["folder"])
            print(f"stop={result['stop_reason']} turn={result.get('turn_status')} lines={result.get('server_lines')} "
                  f"seconds={result['seconds']}")
            print(f"candidate (raw, review and redact before use): {folder / CANDIDATE}")
            print(f"result: {folder / RESULT}")
            if result.get("secret_warning"):
                print(f"{result['secret_warning']} ({result['secret_scan']['lines']} line(s))")
        else:
            print(f"deleted {clean(Path(args.plan))}")
        return 0
    except (Refused, PermissionError, GitError) as exc:
        print(f"refused: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
