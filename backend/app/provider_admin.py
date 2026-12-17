"""Read-only provider status, session history and approved-call budget."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import BaseModel
from sqlalchemy import Engine, distinct, func, select
from sqlalchemy.orm import Session

from . import database as db
from .adapters.claude import ClaudeAdapter
from .adapters.codex import CodexAdapter
from .chat import guard
from .providers import Status, _FAILURE_MESSAGES, provider_failure_message


Category = Literal["usage_limited", "auth", "context_limit", "other"]
FIXTURE_VERSIONS = {"claude": ClaudeAdapter.version, "codex": CodexAdapter.version}
REFERENCE_REASONS: dict[str, Category] = {
    "usagelimitexceeded": "usage_limited",
    "auth": "auth",
    "contextlengthexceeded": "context_limit",
}
REASON_CATEGORIES: dict[str, Category] = {
    reason: category
    for reference, category in REFERENCE_REASONS.items()
    for reasons, _ in _FAILURE_MESSAGES if reference in reasons
    for reason in reasons
}


class Failure(BaseModel):
    at: datetime
    category: Category
    message: str | None


class Recent(BaseModel):
    sessions: int = 0
    failed: int = 0
    usage_limited: int = 0
    since: datetime


class ProviderOverview(BaseModel):
    name: str
    available: bool
    cli_version: str | None
    verified_fixture_version: str | None
    verified: bool
    default_model: str | None
    projects_allowing: list[str]
    last_failure: Failure | None
    recent: Recent


class BudgetOverview(BaseModel):
    limit: int | None
    used: int
    remaining: int | None


class Overview(BaseModel):
    providers: list[ProviderOverview]
    budget: BudgetOverview
    measured_at: datetime


def history(
    engine: Engine, names: list[str], since: datetime, measured_at: datetime,
) -> tuple[dict[str, Recent], dict[str, Failure]]:
    recent = {name: Recent(since=since) for name in names}
    latest: dict[str, Failure] = {}
    event, agent = db.SessionEvent, db.AgentSession
    # Count distinct sessions with recorded activity, including sessions started before the window.
    window = (event.created_at.between(since, measured_at), agent.provider.in_(names))
    with Session(engine) as session:
        counts = (select(agent.provider, func.count(distinct(event.session_id))).select_from(event)
                  .join(agent).where(*window).group_by(agent.provider))
        for name, count in session.execute(counts):
            recent[name].sessions = count

        # Select only the reason code, never the provider's text or the full event payload.
        failures = (select(agent.provider, event.created_at, event.data["reason"].as_string())
                    .select_from(event).join(agent).where(*window, event.kind == "turn.failed",
                                                         event.data["error"].as_string() == "provider")
                    .order_by(event.created_at.desc(), event.sequence.desc(), event.id.desc()))
        for name, at, reason in session.execute(failures):
            recent[name].failed += 1
            if not isinstance(reason, str) or not reason:
                continue
            message = provider_failure_message(name, reason)
            category: Category = "other"
            if message:
                code = reason.lower().replace("_", "").replace("-", "")
                category = REASON_CATEGORIES.get(code, "other")
            if category == "usage_limited":
                recent[name].usage_limited += 1
            if name not in latest:
                latest[name] = Failure(at=at.replace(tzinfo=UTC), category=category, message=message)
    return recent, latest


def router(engine: Engine, status_snapshot: Callable[[], Awaitable[list[Status]]]) -> APIRouter:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Budget stores the live remaining count. Capture its configured ceiling at startup.
        app.state.provider_budget_limit = max(0, int(os.environ.get("VF_MODEL_CALL_BUDGET", "0") or 0))
        yield

    api = APIRouter(prefix="/api/providers", dependencies=[Depends(guard)], lifespan=lifespan)

    @api.get("/overview")
    async def overview(request: Request) -> Overview:
        # Use the existing status handler so both routes share its probes and lock.
        statuses = await status_snapshot()
        state = request.app.state
        measured_at = db.now()
        since = measured_at - timedelta(days=7)
        recent, latest = await asyncio.to_thread(history, engine, [s.name for s in statuses], since, measured_at)
        providers = []
        for status in statuses:
            name = status.name
            fixture = FIXTURE_VERSIONS.get(name)
            # The registry may specify a model per role. Report a provider default only if they agree.
            models = {agent.model for agent in state.agents.values() if agent.enabled and agent.provider == name}
            providers.append(ProviderOverview(
                name=name, available=status.available, cli_version=status.version,
                verified_fixture_version=fixture, verified=fixture is not None and status.version == fixture,
                default_model=next(iter(models)) if len(models) == 1 else None,
                projects_allowing=sorted(spec.name for spec in state.active.values() if name in spec.permissions.providers),
                last_failure=latest.get(name), recent=recent[name],
            ))
        limit = state.provider_budget_limit
        with state.budget.lock:
            remaining = state.budget.remaining
        return Overview(providers=providers, measured_at=measured_at,
                        budget=BudgetOverview(limit=limit, used=limit - remaining, remaining=remaining))

    return api
