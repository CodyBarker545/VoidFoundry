"""Token usage analytics per project (Milestone F). Read-only.

A call is one recorded model use that has a usage record. Sources, each counted once:
chat (assistant messages that were sent to a provider), analysis (analysis jobs), task (task
executions without a worker session), session (task and human agent sessions), review (automatic
review runs) and manual_review. Review sessions are not counted twice: their usage is stored on the
review run, so agent sessions with the review driver are skipped. Numbers are the provider's own,
normalized by telemetry.normalize; a metric nobody reported is None, never estimated.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import database as db
from .projects import ProjectSpec
from .telemetry import normalize

METRICS = ("uncached_input", "cache_write", "cache_read", "output", "reasoning_output", "cli_cost_usd")
MAX_ROWS = 500
GroupBy = Literal["provider", "model", "role", "task", "kind", "day"]
UNKNOWN = "unknown"


class Metrics(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calls: int
    uncached_input: int | None
    cache_write: int | None
    cache_read: int | None
    output: int | None
    reasoning_output: int | None
    cli_cost_usd: float | None
    unavailable: list[str]


class Row(Metrics):
    key: str


class Usage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_by: GroupBy
    since: str | None
    until: str | None
    rows: list[Row]
    totals: Metrics


@dataclass(frozen=True)
class Call:
    kind: str
    provider: str
    model: str | None
    role: str | None
    task: str | None
    at: datetime
    usage: dict


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def bound(text: str | None, name: str, end: bool) -> datetime | None:
    """ISO date or datetime. A date-only `until` includes that whole day."""
    if not text:
        return None
    try:
        if len(text) == 10:
            day = datetime.combine(datetime.fromisoformat(text).date(), time.min, timezone.utc)
            return day + timedelta(days=1) if end else day
        return utc(datetime.fromisoformat(text))
    except ValueError:
        raise HTTPException(422, f"{name} must be an ISO date or datetime") from None


def collect(s: Session, project_id: str) -> list[Call]:
    calls: list[Call] = []
    contract_role = lambda ex: (ex.contract or {}).get("role") if ex else None  # noqa: E731
    task_key = lambda ex: ex.task_key if ex else None  # noqa: E731

    for m in s.scalars(select(db.Message).join(db.Conversation, db.Message.conversation_id == db.Conversation.id)
                       .filter(db.Conversation.project_id == project_id, db.Message.role == "assistant")):
        meta = m.meta or {}
        if meta.get("provider"):
            usage = meta.get("usage")
            calls.append(Call("chat", meta["provider"], meta.get("model"), "orchestrator", None, m.created_at,
                              usage if isinstance(usage, dict) else {}))
    for j in s.scalars(select(db.AnalysisJob).filter_by(project_id=project_id)):
        if isinstance(j.usage, dict):
            calls.append(Call("analysis", j.provider, None, "analysis", None, j.created_at, j.usage))
    sessions = {r.id: r for r in s.scalars(select(db.AgentSession).filter_by(project_id=project_id))}
    executions = {r.id: r for r in s.scalars(select(db.TaskExecution).filter_by(project_id=project_id))}
    with_session = {r.execution_id for r in sessions.values() if r.execution_id and r.driver != "review"}
    for ex in executions.values():
        if isinstance(ex.usage, dict) and ex.id not in with_session:
            calls.append(Call("task", ex.provider, ex.model, contract_role(ex), ex.task_key, ex.created_at, ex.usage))
    for r in sessions.values():
        if r.driver != "review" and isinstance(r.usage, dict):
            ex = executions.get(r.execution_id)
            calls.append(Call("session", r.provider, r.model, contract_role(ex), task_key(ex), r.created_at, r.usage))
    for r in s.scalars(select(db.ReviewRun).join(db.TaskExecution, db.ReviewRun.execution_id == db.TaskExecution.id)
                       .filter(db.TaskExecution.project_id == project_id)):
        if isinstance(r.usage, dict):
            calls.append(Call("review", r.provider, r.model, "reviewer", task_key(executions.get(r.execution_id)),
                              r.created_at, r.usage))
    for r in s.scalars(select(db.ManualReview).filter_by(project_id=project_id)):
        if isinstance(r.usage, dict) and r.provider:
            ex = executions.get(sessions[r.session_id].execution_id) if r.session_id in sessions else None
            calls.append(Call("manual_review", r.provider, r.model, "reviewer", task_key(ex), r.created_at, r.usage))
    return calls


def key_of(call: Call, group_by: str) -> str:
    if group_by == "day":
        return utc(call.at).date().isoformat()
    value = call.kind if group_by == "kind" else getattr(call, group_by)
    return value or UNKNOWN


def summarize(calls: list[Call]) -> dict:
    """The aggregation rule. Per metric, the sum of the numbers calls reported; None when no call
    reported it; listed in `unavailable` when at least one call did not."""
    seen = [normalize(c.provider, c.usage) for c in calls]
    out: dict = dict(calls=len(calls))
    missing = []
    for name in METRICS:
        values = [t[name] for t in seen if t[name] is not None]
        out[name] = sum(values) if values else None
        if len(values) < len(seen):
            missing.append(name)
    out["unavailable"] = missing
    return out


def build(calls: list[Call], group_by: str, since: str | None, until: str | None) -> Usage:
    groups: dict[str, list[Call]] = defaultdict(list)
    for call in calls:
        groups[key_of(call, group_by)].append(call)
    rows = sorted(((k, v) for k, v in groups.items()), key=lambda kv: (-len(kv[1]), kv[0]))[:MAX_ROWS]
    return Usage(group_by=group_by, since=since, until=until,
                 rows=[Row(key=k, **summarize(v)) for k, v in rows], totals=Metrics(**summarize(calls)))


def router(engine):
    from .chat import guard
    api = APIRouter(prefix="/api/projects/{project_id}/analytics", dependencies=[Depends(guard)])

    def project(request: Request, project_id: str):
        spec = request.app.state.active.get(project_id)
        if not spec:
            raise HTTPException(404)
        return spec

    @api.get("/usage")
    def usage(project_id: str, group_by: GroupBy = "provider", since: str | None = Query(None),
              until: str | None = Query(None), spec: ProjectSpec = Depends(project)) -> Usage:
        start, stop = bound(since, "since", False), bound(until, "until", True)
        with Session(engine) as s:
            calls = collect(s, project_id)
        calls = [c for c in calls if (start is None or utc(c.at) >= start) and (stop is None or utc(c.at) < stop)]
        return build(calls, group_by, since, until)

    return api
