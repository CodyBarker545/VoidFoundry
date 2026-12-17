"""Main Chat API: project conversations with the project orchestrator.

Permissions are evaluated per request from the operator catalog. Conversation and
planning are independent switches. Agent execution and applying changes have no
enabled state, and nothing here dispatches work or touches a managed repository.
"""
import asyncio
import json
import logging
import os
import re
import threading
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, StrictBool
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from . import audit, context as ctx
from .configuration import references, carry_traces
from . import database as db
from . import orchestration as orch
from .planning import Key, Label, Strict
from .plans import (MANDATORY_APPROVALS, PlanBody, PlanPatch, PlanRejected, apply_patch,
                    approval_state, diff, fingerprints, parse_proposal, store_version)
from .projects import Preference
from .providers import Request as ProviderRequest
from .secretscan import find_secret
from .execution import OPERATOR, allowed_providers, current_bindings, select_assignment, valid_approvals

logger = logging.getLogger("void_foundry.chat")
DEFAULT_TITLE = "New conversation"
CHAT_TIMEOUT = 150


class Title(Strict):
    title: Label


class Create(Strict):
    title: Label | None = None


class Edit(Strict):
    revision: int
    title: Label | None = None
    archived: StrictBool | None = None


class Send(Strict):
    revision: int
    text: str = Field(min_length=1, max_length=8000)
    intent: Literal["auto", "ask", "plan"] = "auto"
    provider: Literal["codex", "claude", "mock"] | None = None
    agent: Key | None = None


class Assignment(Strict):
    """The operator's agent and model for one task (T-RT-1). Checked against the permitted
    providers and any catalog binding; it never changes scope, mode or permissions."""
    provider: str = Field(min_length=1, max_length=40)
    model: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


class Approve(Strict):
    version: int
    target: Key
    assignment: Assignment | None = None


class ApproveAll(Strict):
    """One action for the plan, every task and optionally the run (C18)."""
    version: int
    run: bool = False
    assignments: dict[Key, Assignment] | None = None


def summary(row):
    return dict(id=row.id, title=row.title, archived=row.archived,
                revision=row.revision, updated_at=row.updated_at)


def message(m):
    if m.role == "user" and m.route not in ("orchestrator", "direct", "system") and m.request.get("mode"):
        # Pre-orchestration history: keep its stored routing note.
        meta = dict(legacy=True, route=m.route, mode=m.request.get("mode"))
    else:
        meta = m.meta or {}
    return dict(id=m.id, role=m.role, content=m.content or m.request.get("text", ""),
                status=m.status, meta=meta, created_at=m.created_at)


def origins():
    ports = {"5173", os.environ.get("VF_UI_PORT", "5173")}
    return {None} | {f"http://{h}:{p}" for h in ("127.0.0.1", "localhost") for p in ports}


def guard(request: Request):
    if request.headers.get("origin") not in origins() or request.headers.get("x-void-foundry") != "local":
        raise HTTPException(403)
    if request.method != "GET" and not request.headers.get("origin"):
        raise HTTPException(403)


def router(engine):
    api = APIRouter(prefix="/api/projects/{project_id}/chat", dependencies=[Depends(guard)])
    status_cache: dict[str, tuple[float, object]] = {}
    status_lock = threading.Lock()

    def project(request: Request, project_id: str):
        spec = request.app.state.active.get(project_id)
        if not spec:
            raise HTTPException(404)
        team = {}
        for role in spec.team:
            default = "claude" if role.endswith("_reviewer") else "codex"
            pref = spec.preferences.get(role) or Preference(provider=default)
            profile = request.app.state.profiles[role]
            team[role] = dict(name=profile.name, mission=profile.mission,
                              version=profile.version, preferred_provider=pref.provider,
                              execution_enabled=False)
        return spec, team

    def providers_for(request, spec):
        pref = spec.preferences.get("orchestrator")
        allowed = [p for p in spec.permissions.providers if p in request.app.state.providers]
        default = pref.provider if pref and pref.provider in allowed else (allowed[0] if allowed else None)
        return [dict(name=p, real=p != "mock", default=p == default,
                     model=(pref.model if pref and pref.provider == p else None)) for p in allowed]

    def thread(s, pid, cid, revision=None):
        row = s.scalar(select(db.Conversation).filter_by(project_id=pid, id=cid))
        if row is None:
            raise HTTPException(404)
        if revision is not None and row.revision != revision:
            raise HTTPException(409, "Conversation changed")
        return row

    def save(s, row):
        try:
            s.commit()
        except (StaleDataError, IntegrityError):
            raise HTTPException(409, "Conversation changed") from None
        return summary(row)

    def next_revision(s, cid):
        return (s.scalar(select(func.max(db.Message.revision)).filter_by(conversation_id=cid)) or 0) + 1

    def add_message(s, cid, role, content, *, status="complete", route="", request=None, meta=None):
        row = db.Message(conversation_id=cid, revision=next_revision(s, cid), role=role,
                         content=content, status=status, route=route or role,
                         request=request or {}, meta=meta)
        s.add(row)
        s.flush()
        return row

    def plan_row(s, cid):
        return s.scalar(select(db.Plan).filter_by(conversation_id=cid))

    def current_plan(s, cid):
        plan = plan_row(s, cid)
        if plan is None:
            return None, None
        version = s.scalar(select(db.PlanVersion).filter_by(plan_id=plan.id, version=plan.current_version))
        return plan, PlanBody.model_validate(version.body)

    def approvals_of(s, plan):
        return s.scalars(select(db.PlanApproval).filter_by(plan_id=plan.id)).all() if plan else []

    def store_plan(s, pid, cid, body, message_id):
        plan, before = current_plan(s, cid)
        if before == body:
            return None
        if plan is None:
            plan = db.Plan(project_id=pid, conversation_id=cid, current_version=0)
            s.add(plan)
            s.flush()
        changes = diff(before, body)
        prior = approvals_of(s, plan)
        if before is not None:
            old_state = approval_state(before, prior)
            new_state = approval_state(body, prior)
            changes["invalidated_approvals"] = [k for k, v in old_state.items()
                                                if v == "approved" and new_state.get(k) != "approved"]
        else:
            changes["invalidated_approvals"] = []
        version = store_version(s, db.PlanVersion, plan, body, changes, plan_id=plan.id, message_id=message_id)
        carry_traces(s, pid, version)
        return dict(version=plan.current_version, changes=changes)

    def plan_view(s, cid, request, spec):
        plan, body = current_plan(s, cid)
        if plan is None:
            return None
        versions = s.scalars(select(db.PlanVersion).filter_by(plan_id=plan.id)
                             .order_by(db.PlanVersion.version.desc()).limit(20)).all()
        approvals = approvals_of(s, plan)
        bindings = current_bindings(spec, request.app.state.profiles, body, approvals)
        available = request.app.state.executor.available()
        assignments = {t.key: select_assignment(spec, t.role, available, bindings[t.key].get("assignment"))
                       for t in body.tasks}
        return dict(id=plan.id, current_version=plan.current_version,
                    allowed_providers=allowed_providers(spec, available),
                    approvals=valid_approvals(body, approvals, bindings),
                    base_revision=bindings["plan"]["base_revision"],
                    mandatory_approvals=list(orch_mandatory()),
                    execution_enabled=spec.permissions.agent_execution,
                    executable_roles=list(spec.execution.roles) if spec.permissions.agent_execution else [],
                    versions=[dict(version=v.version, body=with_assignments(v.body, assignments)
                                   if v.version == plan.current_version else v.body, changes=v.changes,
                                   message_id=v.message_id, created_at=v.created_at)
                              for v in reversed(versions)])

    def with_assignments(stored, assignments):
        return {**stored, "tasks": [{**t, "assignment": assignments[t["key"]]} if t.get("key") in assignments else t
                                    for t in stored.get("tasks", [])]}

    def checked_assignment(request, spec, body, target, data):
        """Validate an operator's choice for a task; returns the binding fragment to store or None."""
        task = next((t for t in body.tasks if t.key == target), None)
        if task is None:
            raise HTTPException(422, "Assignment needs a task target")
        if data.provider not in allowed_providers(spec, request.app.state.executor.available()):
            raise HTTPException(422, "Provider not allowed")
        fixed = spec.execution.agent_bindings.get(task.role)
        if fixed is not None:
            if (data.provider, data.model) != (fixed.agent, fixed.model):
                raise HTTPException(409, "Assignment fixed by operator binding")
            return None  # equals the binding: nothing to store
        return dict(provider=data.provider, model=data.model)

    def orch_mandatory():
        return MANDATORY_APPROVALS

    def provider_status(app, name):
        with status_lock:
            cached = status_cache.get(name)
            if cached and time.monotonic() - cached[0] < 300 and cached[1].auth == "signed in":
                return cached[1]
        status = app.state.providers[name].status()
        with status_lock:
            status_cache[name] = (time.monotonic(), status)
        return status

    # ------------------------------------------------------------ listing

    @api.get("")
    def listing(request: Request, project_id: str, scope=Depends(project)):
        spec, team = scope
        perms = spec.permissions
        with Session(engine) as s:
            rows = s.scalars(select(db.Conversation).filter_by(project_id=project_id)
                             .order_by(db.Conversation.updated_at.desc()))
            return dict(team=team, conversations=[summary(row) for row in rows],
                        permissions=dict(conversation=perms.conversation, planning=perms.planning,
                                         agent_execution=perms.agent_execution, apply_changes=False),
                        execution_roles=list(spec.execution.roles) if perms.agent_execution else [],
                        providers=providers_for(request, spec),
                        budget=request.app.state.budget.remaining)

    @api.post("")
    def create(project_id: str, data: Create, scope=Depends(project)):
        with Session(engine) as s:
            row = db.Conversation(project_id=project_id, title=data.title or DEFAULT_TITLE)
            s.add(row)
            return save(s, row)

    @api.post("/knowledge/search")
    def search(request: Request, project_id: str, data: Title, scope=Depends(project)):
        try:
            return request.app.state.indexes[project_id].search(data.title)
        except OSError:
            raise HTTPException(409, "Project unavailable") from None

    @api.get("/{cid}")
    def read(request: Request, project_id: str, cid: str, scope=Depends(project)):
        with Session(engine) as s:
            row = thread(s, project_id, cid)
            messages = s.scalars(select(db.Message).filter_by(conversation_id=cid)
                                 .order_by(db.Message.revision))
            run = request.app.state.runs.active(cid)
            return dict(**summary(row), messages=[message(m) for m in messages],
                        plan=plan_view(s, cid, request, scope[0]), active=run.message_id if run else None)

    @api.patch("/{cid}")
    def edit(project_id: str, cid: str, data: Edit, scope=Depends(project)):
        with Session(engine) as s:
            row = thread(s, project_id, cid, data.revision)
            if data.title is not None:
                row.title = data.title
            if data.archived is not None:
                row.archived = data.archived
            return save(s, row)

    # ------------------------------------------------------------ messages

    @api.post("/{cid}/messages")
    def send(request: Request, project_id: str, cid: str, data: Send, scope=Depends(project)):
        spec, team = scope
        perms = spec.permissions
        runs = request.app.state.runs
        if find_secret(data.text):
            # Messages are stored in plain text and may be sent to a provider service.
            raise HTTPException(422, "This message appears to contain a credential. Remove it and resend")
        try:
            decision = orch.route(data.text, team, data.agent)
        except ValueError:
            raise HTTPException(422, "Unknown or unassignable agent") from None
        if decision.kind == "direct" and not perms.planning:
            raise HTTPException(403, "Development planning is disabled for this project")
        if decision.kind == "orchestrator":
            if not perms.conversation:
                raise HTTPException(403, "AI conversation is disabled for this project")
            if data.intent == "plan" and not perms.planning:
                raise HTTPException(403, "Development planning is disabled for this project")
            options = {p["name"]: p for p in providers_for(request, spec)}
            name = data.provider or next((p for p, o in options.items() if o["default"]), None)
            if name not in options:
                raise HTTPException(403, "Provider not permitted for this project")
        if runs.busy(cid):
            raise HTTPException(409, "A response is still streaming")
        if decision.kind == "intelligence":
            from . import analysis, intelligence, onboarding
            state = request.app.state
            with intelligence.operation(state), Session(engine) as s:
                row = thread(s, project_id, cid, data.revision)
                if row.archived:
                    raise HTTPException(409, "Conversation archived")
                if decision.command == "concept":
                    document = onboarding.Document(kind="concept", text=decision.text, approved=True)
                    source = onboarding.store_document(s, project_id, state.indexes[project_id], document)
                    reply = "Saved the approved concept locally. Run /analyze to extract requirements."
                else:
                    if decision.text:
                        raise HTTPException(422, "Use /concept <text> to revise the brief first")
                    selected = data.provider or next((p["name"] for p in providers_for(request, spec)
                                                       if p["default"]), None)
                    if not selected:
                        raise HTTPException(403, "No analysis provider enabled")
                    job = analysis.Job(kind=decision.command, provider=selected)
                    result = analysis.run(engine, state, project_id, job)
                    reply = f"Project job {result['state']}. Review proposals in Projects."
                row.updated_at = db.now()
                add_message(s, cid, "user", data.text, route="intelligence", meta={"route": "intelligence"})
                add_message(s, cid, "system", reply, meta={"command": decision.command})
                saved = save(s, row)
                if decision.command == "concept":
                    state.indexes[project_id].approve(source, document.text)
                return dict(saved, active=None)
        with Session(engine) as s:
            row = thread(s, project_id, cid, data.revision)
            if row.archived:
                raise HTTPException(409, "Conversation archived")
            history = [message(m) for m in s.scalars(
                select(db.Message).filter_by(conversation_id=cid).order_by(db.Message.revision))]
            first = not any(m["role"] == "user" for m in history)
            if first and row.title == DEFAULT_TITLE:
                row.title = orch.auto_title(data.text)
            row.updated_at = db.now()
            user = add_message(s, cid, "user", data.text, route=decision.kind,
                               request=dict(intent=data.intent, agent=data.agent, provider=data.provider),
                               meta=dict(intent=data.intent, route=decision.kind))

            if decision.kind == "system":
                content, meta = system_reply(request, s, spec, team, project_id, cid, decision)
                add_message(s, cid, "system", content, meta=meta)
                return dict(save(s, row), active=None)

            if decision.kind == "direct":
                plan, body = current_plan(s, cid)
                taken = {t.key for t in body.tasks} if body else set()
                task = orch.direct_task(decision.role, decision.text, team, taken)
                if body:
                    new = apply_patch(body, PlanPatch(upsert=(task,)))
                else:
                    new = PlanBody(objective=decision.text[:2000], tasks=(task,))
                reply = add_message(s, cid, "system", "", meta=dict(route="direct", role=decision.role))
                saved = store_plan(s, project_id, cid, new, reply.id)
                reply.content = (f"Assigned **{team[decision.role]['name']}** to task `{task.key}` "
                                 "by explicit selection. No model call was made. The task awaits approval; "
                                 "agent execution is disabled.")
                reply.meta = dict(route="direct", role=decision.role, plan=saved)
                return dict(save(s, row), active=None)

            # Orchestrator turn: build bounded context before persisting the placeholder.
            plan, body = current_plan(s, cid)
            others = [f"{p.objective}" for p in other_plans(s, project_id, cid)]
            try:
                context = ctx.build(
                    spec=spec, index=request.app.state.indexes[project_id],
                    profiles=request.app.state.profiles, team=team, history=history,
                    plan=body, approvals=approval_state(body, approvals_of(s, plan)) if body else None,
                    other_plans=others, text=data.text, intent=data.intent, planning=perms.planning,
                    execution=execution_hint(spec),
                    references=references(s, project_id),
                    **citations(history, body))
            except (OSError, ValueError):
                raise HTTPException(409, "Project context unavailable") from None
            option = options[name]
            assistant = add_message(s, cid, "assistant", "", status="streaming", meta=dict(
                provider=name, model=option["model"], intent=data.intent, sources=context.sources,
                context=context.stats))
            summary_ = save(s, row)
            assistant_id = assistant.id
        try:
            run = runs.start(cid, assistant_id)
        except RuntimeError:
            raise HTTPException(409, "A response is still streaming") from None
        threading.Thread(target=execute, daemon=True, args=(
            request.app, run, project_id, cid, name, option["model"], context, data.intent,
            perms.planning, team)).start()
        return dict(summary_, active=assistant_id)

    def other_plans(s, project_id, cid):
        rows = s.execute(select(db.PlanVersion.body).join(db.Plan, db.Plan.id == db.PlanVersion.plan_id)
                         .where(db.Plan.project_id == project_id, db.Plan.conversation_id != cid,
                                db.PlanVersion.version == db.Plan.current_version)
                         .order_by(db.Plan.updated_at.desc()).limit(5)).scalars()
        return [PlanBody.model_validate(b) for b in rows]

    def system_reply(request, s, spec, team, project_id, cid, decision):
        meta = dict(route="system", command=decision.command)
        if decision.command == "help":
            return orch.HELP, meta
        if decision.command == "agents":
            lines = [f"- **{v['name']}** (`{k}`) — {v['mission']}" for k, v in team.items()]
            return (f"**{len(team)} registered specialists** · execution disabled for all\n\n"
                    + "\n".join(lines)), meta
        if decision.command == "plan":
            plan, body = current_plan(s, cid)
            if body is None:
                return "No development plan in this conversation yet.", meta
            meta["plan"] = dict(version=plan.current_version, changes=None)
            return f"Current plan is version {plan.current_version}.", meta
        if not decision.text:
            return "Usage: `/search <terms>`", meta
        try:
            found = request.app.state.indexes[project_id].search(decision.text)
        except OSError:
            return "Project knowledge is unavailable.", meta
        meta["sources"] = [dict(id=f"S{i + 1}", kind="document", source=h["source"], heading=h["heading"],
                                digest=h["digest"], authority=h["authority"], labels=h["labels"])
                           for i, h in enumerate(found["results"])]
        if not found["results"]:
            return ("No matches in approved project Markdown." if found["configured"]
                    else "No approved Markdown sources are configured for this project."), meta
        lines = [f"- [S{i + 1}] **{h['heading'].lstrip('# ')}** — `{h['source']}`\n  > {h['excerpt']}"
                 for i, h in enumerate(found["results"])]
        return "**Knowledge search** (no model call)\n\n" + "\n".join(lines), meta

    def execute(app, run, project_id, cid, name, model, context, intent, planning, team):
        provider = app.state.providers[name]
        meta_extra, status, error, final, usage, seen_model = {}, "failed", None, "", None, model
        workdir = None
        text = ""
        sent = 0

        def publish(full):
            nonlocal sent
            visible = orch.visible_prefix(full)
            if len(visible) >= sent and visible.startswith(visible[:sent]):
                if len(visible) > sent:
                    run.push(type="delta", text=visible[sent:])
            else:
                run.push(type="replace", text=visible)
            sent = len(visible)

        try:
            run.push(type="status", status="queued")
            real = name != "mock"
            if real:
                state = provider_status(app, name)
                if not state.available:
                    raise Failure("unavailable")
                if state.auth != "signed in":
                    raise Failure("auth")
                if run.cancel.is_set():
                    raise Failure("cancelled")
                if not app.state.budget.take():
                    raise Failure("budget")
            if find_secret(context.prompt):
                raise Failure("secret")
            workdir = orch.scratch()
            req = ProviderRequest(prompt=context.prompt, cwd=workdir, timeout=CHAT_TIMEOUT,
                                  ephemeral=True, chat=True, model=model)
            run.push(type="status", status="streaming", provider=name, model=model)
            for event in provider.stream(req, run.cancel, approved=True):
                if event.kind == "session" and event.model:
                    seen_model = event.model
                    run.push(type="status", status="streaming", provider=name, model=seen_model)
                elif event.kind == "delta":
                    text += event.text or ""
                    publish(text)
                elif event.kind == "message":
                    # Authoritative text for the turn so far (Codex sends whole messages).
                    text = event.text or text
                    publish(text)
                elif event.kind == "completed":
                    final, usage, status = event.text or text, event.usage, "complete"
                elif event.kind in ("failed", "cancelled", "timed_out"):
                    error = event.error if event.kind == "failed" else event.kind
                    status = "cancelled" if event.kind == "cancelled" else "failed"
        except Failure as exc:
            error = exc.code
            status = "cancelled" if exc.code == "cancelled" else "failed"
        except Exception:  # noqa: BLE001 - never leave a placeholder streaming
            logger.exception("chat run failed")
            error = "internal"
        finally:
            if workdir is not None:
                orch.discard(workdir)
        visible, block = orch.split_response(final if status == "complete" else text)
        plan_saved = None
        with Session(engine) as s:
            row = s.get(db.Message, run.message_id)
            if status == "complete" and block is not None:
                if not planning or intent == "ask":
                    meta_extra["plan_ignored"] = "Plan output is not permitted for this request"
                else:
                    try:
                        _, body = current_plan(s, cid)
                        proposed = parse_proposal(block[0], block[1], body, team)
                        plan_saved = store_plan(s, project_id, cid, proposed, row.id)
                        meta_extra["plan"] = plan_saved or dict(version=plan_row(s, cid).current_version,
                                                                changes=None, unchanged=True)
                    except PlanRejected as exc:
                        meta_extra["plan_error"] = str(exc)
            row.content = visible
            row.status = status
            row.meta = {**(row.meta or {}), "model": seen_model, "usage": usage,
                        "error": error, "error_message": orch.ERRORS.get(error) if error else None,
                        **meta_extra}
            conversation = s.get(db.Conversation, cid)
            conversation.updated_at = db.now()
            try:
                s.commit()
            except (StaleDataError, IntegrityError):
                s.rollback()
            final_message = message(s.get(db.Message, run.message_id))
        app.state.runs.finish(run, type="done", message=json.loads(json.dumps(final_message, default=str)))

    @api.get("/{cid}/messages/{mid}/stream")
    async def stream(request: Request, project_id: str, cid: str, mid: str, scope=Depends(project)):
        with Session(engine) as s:
            thread(s, project_id, cid)
            row = s.scalar(select(db.Message).filter_by(conversation_id=cid, id=mid))
            if row is None:
                raise HTTPException(404)
            snapshot = json.loads(json.dumps(message(row), default=str))
        run = request.app.state.runs.get(mid)

        async def events():
            if run is None:
                yield json.dumps(dict(type="done", message=snapshot)) + "\n"
                return
            index = 0
            while True:
                batch, done = run.since(index)
                index += len(batch)
                for event in batch:
                    yield json.dumps(event) + "\n"
                if done:
                    return
                await asyncio.sleep(0.05)

        return StreamingResponse(events(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store"})

    @api.post("/{cid}/messages/{mid}/cancel")
    def cancel(request: Request, project_id: str, cid: str, mid: str, scope=Depends(project)):
        with Session(engine) as s:
            thread(s, project_id, cid)
        run = request.app.state.runs.get(mid)
        if run is None or run.conversation_id != cid:
            raise HTTPException(404)
        run.cancel.set()
        return dict(cancelling=True)

    # ------------------------------------------------------------ plans

    @api.post("/{cid}/plan/approve")
    def approve(request: Request, project_id: str, cid: str, data: Approve, scope=Depends(project)):
        spec, _ = scope
        if not spec.permissions.planning:
            raise HTTPException(403, "Development planning is disabled for this project")
        with Session(engine) as s:
            thread(s, project_id, cid)
            plan, body = current_plan(s, cid)
            if plan is None:
                raise HTTPException(404)
            if data.version != plan.current_version:
                raise HTTPException(409, "Plan changed")
            prints = fingerprints(body)
            if data.target not in prints:
                raise HTTPException(422, "Unknown approval target")
            # Bound to content and to the base revision, execution policy and role profile
            # version now; any later change makes the approval stale for execution.
            binding = current_bindings(spec, request.app.state.profiles, body)[data.target]
            if data.assignment is not None:
                chosen = checked_assignment(request, spec, body, data.target, data.assignment)
                if chosen is not None:
                    binding = dict(binding, assignment=chosen)
            s.add(db.PlanApproval(plan_id=plan.id, version=plan.current_version, target=data.target,
                                  fingerprint=prints[data.target], binding=binding, decided_by=OPERATOR))
            audit.record(s, action="plan.approve", actor=OPERATOR, project_id=project_id,
                         subject_type="plan", subject_id=plan.id,
                         data=dict(version=plan.current_version, target=data.target, fingerprint=prints[data.target]))
            s.commit()
            return plan_view(s, cid, request, spec)

    @api.post("/{cid}/plan/approve-all")
    def approve_all(request: Request, project_id: str, cid: str, data: ApproveAll, scope=Depends(project)):
        spec, _ = scope
        if not spec.permissions.planning:
            raise HTTPException(403, "Development planning is disabled for this project")
        if data.run and not spec.permissions.agent_execution:
            raise HTTPException(403, "Agent execution is disabled for this project")
        with Session(engine) as s:
            thread(s, project_id, cid)
            plan, body = current_plan(s, cid)
            if plan is None:
                raise HTTPException(404)
            if data.version != plan.current_version:
                raise HTTPException(409, "Plan changed")
            prints = fingerprints(body)
            existing = s.scalars(select(db.PlanApproval).filter_by(plan_id=plan.id)).all()
            bindings = current_bindings(spec, request.app.state.profiles, body, existing)
            state = valid_approvals(body, existing, bindings)
            chosen = {}
            for target, given in (data.assignments or {}).items():
                if target == "plan" or target not in prints:
                    raise HTTPException(422, "Unknown task")
                chosen[target] = checked_assignment(request, spec, body, target, given)
            # Each target is approved exactly as by a separate click: bound to its content,
            # base revision, policy and profile version. A task keeps its earlier choice unless
            # this request gives a new one.
            for target, fingerprint in prints.items():
                binding = {k: v for k, v in bindings[target].items() if k != "assignment"}
                wanted = chosen[target] if target in chosen else bindings[target].get("assignment")
                if wanted is not None:
                    binding["assignment"] = wanted
                if state.get(target) != "approved" or binding != bindings[target]:
                    s.add(db.PlanApproval(plan_id=plan.id, version=plan.current_version, target=target,
                                          fingerprint=fingerprint, binding=binding, decided_by=OPERATOR))
            audit.record(s, action="plan.approve_all", actor=OPERATOR, project_id=project_id,
                         subject_type="plan", subject_id=plan.id,
                         data=dict(version=plan.current_version, fingerprint=prints["plan"]))
            s.commit()
        run_id, problems = None, []
        if data.run:
            try:
                run_id = request.app.state.executor.create_run(project_id, cid, data.version, [])
            except ValueError as exc:
                problems = exc.args[0] if exc.args and isinstance(exc.args[0], list) else [str(exc)]
        with Session(engine) as s:
            return dict(plan=plan_view(s, cid, request, spec), run_id=run_id, problems=problems)

    return api


def execution_hint(spec):
    """Which roles may execute and which globs they may write, so plans can propose
    write scopes. Informational only: execution re-derives scope from policy."""
    if not spec.permissions.agent_execution:
        return None
    return {role: spec.execution.globs(role)[0] for role in spec.execution.roles}


def citations(history, body):
    """Stable source ids already used in this conversation, and the sections that the
    recent turns and the current plan cite, so later turns can keep citing them."""
    known, owner = {}, {}
    for m in history:
        for src in (m["meta"].get("sources") or []):
            key = ctx.source_key(src["source"], src["heading"])
            # Legacy per-turn numbering may reuse an id for another section: first use wins.
            if key not in known and src["id"] not in owner:
                known[key], owner[src["id"]] = src["id"], (src["source"], src["heading"])
    cited = set(re.findall(r"\bS\d+\b", json.dumps(body.model_dump(mode="json")))) if body else set()
    recent = [m for m in history if m["role"] in ("assistant", "system") and m["content"]][-2:]
    for m in recent:
        cited |= set(re.findall(r"\[(S\d+)\]", m["content"]))
    carry = [owner[i] for i in sorted(cited, key=lambda x: int(x[1:])) if i in owner]
    return dict(known=known, carry=carry)


class Failure(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code
