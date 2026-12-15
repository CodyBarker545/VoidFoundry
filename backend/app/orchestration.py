"""Conversational orchestration for Main Chat.

Deterministic routing answers known application operations and explicit agent
selections without a model. Everything else goes to the project's orchestrator,
served by a provider CLI in a fresh, empty, tool-less disposable repository. Model
text is untrusted: plan blocks are validated by plans.py and never dispatched.
"""
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .plans import PlanBody, PlanTask
from .policy import WORKSPACES, approve_scratch, checked
from .providers import Event

BLOCK = re.compile(r"```(vf-plan(?:-patch)?)[ \t]*\n(.*?)\n?```", re.S)
MARKER = "```vf-plan"
ERRORS = {
    "auth": "The provider CLI is not signed in or its credentials were rejected. Sign in from a terminal, then retry.",
    "unavailable": "The provider CLI is not installed at its expected location.",
    "denied": "Void Foundry policy refused this provider run.",
    "protocol": "The provider returned output Void Foundry could not interpret.",
    "provider": "The provider reported an execution error. Retry, or choose another provider.",
    "timed_out": "The provider did not finish before the deadline.",
    "cancelled": "Stopped.",
    "budget": "No approved real-model calls remain for this server session. The operator must approve more.",
    "internal": "Void Foundry could not complete this request.",
    "interrupted": "The server restarted before this response finished.",
    "secret": "The outgoing prompt appeared to contain a credential, so it was not sent.",
}
HELP = """**Void Foundry commands** (answered locally, no model call)

- `/help` — this list
- `/agents` — the specialists registered for this project
- `/plan` — the current plan and approval state
- `/concept <text>` — save or replace the approved concept locally. Use Projects to review it.
- `/search <terms>` — search approved project Markdown
- `@role_id <task>` — assign a task directly to a registered specialist (adds it to the plan)

Anything else goes to the project orchestrator."""


def split_response(text: str):
    """Visible Markdown and the last plan block, if any."""
    blocks = list(BLOCK.finditer(text))
    if not blocks:
        cut = text.find(MARKER)
        return (text[:cut] if cut >= 0 else text).strip(), None
    last = blocks[-1]
    visible = (text[:blocks[0].start()] + text[last.end():]).strip()
    return visible, (last.group(1), last.group(2))


def visible_prefix(text: str) -> str:
    """Streamable portion: hide plan blocks, including a partially received fence."""
    cut = text.find(MARKER)
    if cut >= 0:
        return text[:cut]
    for n in range(len(MARKER) - 1, 0, -1):
        if text.endswith(MARKER[:n]):
            return text[:-n]
    return text


def auto_title(text: str) -> str:
    line = re.sub(r"\s+", " ", re.sub(r"^[/@]\S*\s*", "", text.strip()) or text.strip())
    line = re.sub(r"[`*_#>\[\]]", "", line).strip() or "Conversation"
    if len(line) <= 60:
        return line
    cut = line[:60].rsplit(" ", 1)[0]
    return (cut if len(cut) > 20 else line[:57]) + "…"


def slug(text: str, taken) -> str:
    base = "_".join(re.findall(r"[a-z0-9]+", text.lower())[:4])[:40] or "task"
    base = base if base[0].isalpha() else "t_" + base
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key


@dataclass
class Route:
    kind: str  # system | direct | orchestrator
    command: str | None = None
    role: str | None = None
    text: str = ""


def route(text: str, team: dict, explicit_role: str | None) -> Route:
    stripped = text.strip()
    if explicit_role:
        if explicit_role not in team or explicit_role == "orchestrator":
            raise ValueError("unknown or unassignable role")
        return Route("direct", role=explicit_role, text=stripped)
    if match := re.fullmatch(r"@([a-z][a-z0-9_]{0,63})\s+(.+)", stripped, re.S):
        if match[1] not in team or match[1] == "orchestrator":
            raise ValueError("unknown or unassignable role")
        return Route("direct", role=match[1], text=match[2].strip())
    if match := re.fullmatch(r"/(concept|analyze|roadmap|revise)(?:\s+(.*))?", stripped, re.S):
        return Route("intelligence", command=match[1], text=(match[2] or "").strip())
    if match := re.fullmatch(r"/(help|agents|plan|search)(?:\s+(.*))?", stripped, re.S):
        return Route("system", command=match[1], text=(match[2] or "").strip())
    return Route("orchestrator", text=stripped)


def direct_task(role: str, text: str, team: dict, taken) -> PlanTask:
    title = auto_title(text)
    return PlanTask(
        key=slug(title, taken), role=role, title=title[:120], description=text[:4000],
        deliverables=(f"{team[role]['name']} deliverable for: {title}"[:400],),
        acceptance=("Operator confirms the deliverable satisfies the request",),
        validation=("Independent review before any change is applied",),
    )


# ---------------------------------------------------------------- runs

@dataclass
class Run:
    message_id: str
    conversation_id: str
    cancel: threading.Event = field(default_factory=threading.Event)
    events: list = field(default_factory=list)
    done: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def push(self, **event):
        with self.lock:
            self.events.append(event)

    def since(self, index: int):
        with self.lock:
            return self.events[index:], self.done


class Runs:
    """In-memory registry of active runs. One active run per conversation."""

    def __init__(self):
        self.lock = threading.Lock()
        self.by_message: dict[str, Run] = {}
        self.by_conversation: dict[str, Run] = {}

    def start(self, conversation_id: str, message_id: str) -> Run:
        with self.lock:
            if conversation_id in self.by_conversation:
                raise RuntimeError("busy")
            run = Run(message_id, conversation_id)
            self.by_message[message_id] = run
            self.by_conversation[conversation_id] = run
            return run

    def busy(self, conversation_id: str) -> bool:
        return self.active(conversation_id) is not None

    def active(self, conversation_id: str) -> "Run | None":
        with self.lock:
            return self.by_conversation.get(conversation_id)

    def finish(self, run: Run, **final):
        # Release the conversation before the final event so a client reacting to it
        # never sees the run as still active.
        with self.lock:
            self.by_conversation.pop(run.conversation_id, None)
        with run.lock:
            run.events.append(final)
            run.done = True

        def forget():  # keep briefly so a reconnecting client can read the tail
            time.sleep(30)
            with self.lock:
                self.by_message.pop(run.message_id, None)

        threading.Thread(target=forget, daemon=True).start()

    def get(self, message_id: str) -> Run | None:
        with self.lock:
            return self.by_message.get(message_id)


class Budget:
    """Operator-approved number of real model calls for this server process."""

    def __init__(self, calls: int):
        self.remaining = max(0, calls)
        self.lock = threading.Lock()

    def take(self) -> bool:
        with self.lock:
            if self.remaining <= 0:
                return False
            self.remaining -= 1
            return True


def scratch() -> Path:
    """Fresh empty Git repository under VoidFoundryWorkspaces/scratch."""
    base = WORKSPACES / "scratch"
    base.mkdir(parents=True, exist_ok=True)
    checked(base)
    path = Path(tempfile.mkdtemp(prefix="run-", dir=base))
    # No templates (they can carry hooks) and no system or global configuration.
    from .gitsafe import git
    git(["init", "-q", "--template="], cwd=path, timeout=8)
    approve_scratch(path)
    return path


def discard(path: Path):
    if path.parent == WORKSPACES / "scratch" and path.name.startswith("run-"):
        shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------- mock

class ChatMock:
    """Deterministic provider for automated tests and offline UI checks.

    Its replies are labelled as mock output and derived mechanically from the
    prompt envelope; it is never presented as a model answer."""

    name = "mock"

    def stream(self, request, cancel, *, approved=False):
        if request.prompt.startswith("PROJECT ANALYSIS\n"):
            from .mock_analysis import respond
            body = respond(json.loads(request.prompt.splitlines()[-1]))
            yield Event(kind="completed", text=body, usage={
                "input_tokens": len(request.prompt) // 4, "output_tokens": len(body) // 4})
            return
        if re.search(r"(?m)^<vf:scope>", request.prompt):
            yield from self.specialist(request, cancel)
            return
        yield Event(kind="started")
        yield Event(kind="session", model="mock-orchestrator")
        prompt = request.prompt
        text = section(prompt, "request")
        intent = re.search(r'(?m)^<vf:request intent="(\w+)">', prompt)
        intent = intent[1] if intent else "auto"
        team = json.loads(section(prompt, "team") or "[]")
        plans = section(prompt, "plans") or ""
        cites = re.findall(r'<vf:(?:source|instructions) id="(S\d+)"', prompt)
        reply = ["**Mock provider output — not a model response.**",
                 f"Received {len(cites)} source(s)" + (": " + ", ".join(f"[{c}]" for c in cites) if cites else ".")]
        planning = "PLAN PROTOCOL" in prompt
        try:
            hint = json.loads(unesc(section(prompt, "project") or "{}")).get("executable_roles_write_globs") or {}
        except ValueError:
            hint = {}
        current = None
        if (m := re.search(r"current: (\{.*\})", plans)):
            current = json.loads(m[1])["current"]
        wants_plan = planning and (intent == "plan" or (intent == "auto" and (
            current is not None or re.search(r"\b(implement|plan|build|add|create|fix)\b", text, re.I))))
        for chunk in reply:
            if cancel.is_set():
                yield Event(kind="cancelled")
                return
            yield Event(kind="delta", text=chunk + "\n\n")
        body = "\n\n".join(reply)
        if wants_plan and team:
            words = set(re.findall(r"[a-z]{4,}", text.lower()))

            def score(member):
                return len(words & set(re.findall(r"[a-z]{4,}", (member["role"] + " " + member["mission"]).lower())))

            if current:
                target = max(current["tasks"], key=lambda t: len(words & set(
                    re.findall(r"[a-z]{4,}", json.dumps(t).lower()))))
                target = {**target, "acceptance": [*target["acceptance"][:11], text[:400]]}
                block = "vf-plan-patch\n" + json.dumps({"upsert": [target]})
            else:
                ranked = sorted(team, key=lambda m: (m["role"] in hint, score(m)), reverse=True)[:2]
                tasks = []
                for i, member in enumerate(ranked):
                    extra = dict(write_scope=hint[member["role"]][:12]) if hint.get(member["role"]) else {}
                    tasks.append(dict(key=f"task_{i + 1}", role=member["role"], title=f"{member['name']} work",
                                      description=text[:4000], dependencies=[t["key"] for t in tasks][:1],
                                      deliverables=["Mock deliverable"], acceptance=["Mock acceptance"],
                                      validation=["Mock validation"], **extra))
                block = "vf-plan\n" + json.dumps(dict(objective=text[:2000], tasks=tasks,
                                                      unresolved_decisions=["Mock decision"]))
            body += "\n\n```" + block + "\n```"
        yield Event(kind="message", text=body)
        yield Event(kind="completed", text=body, usage={"input_tokens": len(prompt) // 4, "output_tokens": len(body) // 4})

    def specialist(self, request, cancel):
        """Mechanical stand-in for an execution specialist: appends one labelled line to
        the first writable file supplied. Exercises the whole pipeline without a model."""
        yield Event(kind="started")
        yield Event(kind="session", model="mock-specialist")
        prompt = request.prompt
        task = json.loads(unesc(section(prompt, "task") or "{}"))
        files = re.findall(r'(?ms)^<vf:file path="([^"]+)" writable="true">\n(.*?)\n</vf:file>', prompt)
        if cancel.is_set():
            yield Event(kind="cancelled")
            return
        note = f"Mock specialist edit for task {task.get('task_key', '?')}: not produced by a model."
        if files:
            path, body = files[0]
            body = unesc(body)
            edits = [dict(path=unesc(path), action="write", content=body.rstrip("\n") + f"\n\n<!-- {note} -->\n")]
            result = dict(status="implemented", summary=note, edits=edits, claimed_files=[edits[0]["path"]])
        else:
            result = dict(status="no_change_needed", summary=note + " No writable file was supplied.")
        body = "**Mock provider output — not a model response.**\n\n```vf-edits\n" + json.dumps(result) + "\n```"
        yield Event(kind="delta", text=body)
        yield Event(kind="completed", text=body, usage={"input_tokens": len(prompt) // 4, "output_tokens": len(body) // 4})

    def status(self):
        from .providers import Status
        return Status(name="mock", available=True, auth="not required", capabilities=["stream"])


def unesc(text: str) -> str:
    return text.replace("<vf\u200b:", "<vf:").replace("</vf\u200b:", "</vf:")


def section(prompt: str, name: str) -> str | None:
    # Envelope tags open at the start of a line; protocol prose mentions them inline.
    match = re.search(rf"(?m)^<vf:{name}[^>]*>\n?(.*?)\n?</vf:{name}>", prompt, re.S)
    return match[1] if match else None


def as_plan(data) -> PlanBody | None:
    return PlanBody.model_validate(data) if data else None
