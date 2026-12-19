import asyncio
import json
import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from . import database as db
from . import chat, tasks
from .execution import Executor
from .adapters.claude import ClaudeAdapter
from .adapters.codex import CodexAdapter
from .adapters.mock import MockAdapter
from .sessions import SessionManager
from .worker import WslWorker
from .worker_agents import load_registry
from .local import LocalWorker
from . import baselines, branches, candidates, integration, readiness, resources, validation_requirements
from .profiles import profiles
from . import intelligence, onboarding
from .registry import seed_profiles
from .agents import registry
from .policy import ROOT
from .projects import GLOBAL_PROFILES, catalog, register
from .providers import PROVIDERS
from .orchestration import Budget, ChatMock, Runs


def frontend_dist():
    """The built frontend, only when VF_SERVE_FRONTEND=1 (production start) and it has been built."""
    dist = ROOT / "frontend/dist"
    return dist if os.environ.get("VF_SERVE_FRONTEND") == "1" and (dist / "index.html").is_file() else None


def seed(engine, specs=None):
    agents = registry(json.loads((ROOT / "backend/agents.json").read_text()))
    with Session(engine) as s, s.begin():
        register(s, catalog() if specs is None else specs)
        for role, config in agents.items():
            agent = s.scalar(select(db.Agent).filter_by(role=role))
            if agent is None:
                agent = db.Agent(role=role)
                s.add(agent)
                s.flush()
            settings = config.model_dump(mode="json")
            last = s.scalar(
                select(db.Config)
                .filter_by(agent_id=agent.id)
                .order_by(db.Config.created_at.desc())
            )
            if last is None or settings != last.settings:
                s.add(db.Config(agent_id=agent.id, settings=settings))
    return agents


def create(engine, providers, chat_providers=None, *, worker=None, adapters=None, restricted_mode=False,
           local_worker=None):
    """chat_providers serve Main Chat. The mock is always the labelled ChatMock."""
    if chat_providers is None:
        chat_providers = {**{k: v for k, v in providers.items() if k != "mock"}, "mock": ChatMock()}

    @asynccontextmanager
    async def lifespan(app):
        runtime_agents = load_registry() if adapters is None else None
        app.state.projects = catalog()
        app.state.agents = seed(engine, app.state.projects)
        app.state.profiles = profiles()
        with Session(engine) as s:
            ids = {p.path: p.id for p in s.scalars(select(db.Project))}
            app.state.active = {ids[str(p.root)]: p for p in app.state.projects}
            validation_requirements.load_approved(s, app.state.active)
        app.state.review_lock = threading.Lock()
        with Session(engine) as s, s.begin():
            seed_profiles(s, app.state.profiles)
            s.execute(update(db.AnalysisJob).where(db.AnalysisJob.state == "running").values(state="interrupted"))
            app.state.indexes = {pid: onboarding.index_for(s, pid, spec)
                                 for pid, spec in app.state.active.items()}
        app.state.providers = chat_providers
        app.state.runs = Runs()
        app.state.budget = Budget(int(os.environ.get("VF_MODEL_CALL_BUDGET", "0") or 0))
        with Session(engine) as s, s.begin():
            # A restart cannot resume a provider stream.
            s.execute(update(db.Message).where(db.Message.status == "streaming").values(
                status="interrupted", meta=func.json_set(func.coalesce(db.Message.meta, "{}"),
                                                         "$.error", "interrupted")))
        native = {"claude": ClaudeAdapter, "codex": CodexAdapter}
        factories = {"mock": MockAdapter}
        if runtime_agents is not None:
            factories.update({agent.id: native[agent.adapter] for agent in runtime_agents.agents
                              if agent.enabled and agent.adapter in native})
        local = local_worker if local_worker is not None else LocalWorker(
            registered_commands=runtime_agents.local_commands() if runtime_agents else None,
            model_routes=runtime_agents.local_model_routes() if runtime_agents else None)
        local.roots.update({pid: spec.root for pid, spec in app.state.active.items()})
        app.state.sessions = SessionManager(engine, worker or WslWorker(),
                                            factories if adapters is None else adapters, app.state.budget,
                                            local=local, runtime_agents=runtime_agents, projects=app.state.active)
        app.state.integrations = integration.Integrations(engine, app.state.sessions)
        app.state.executor = Executor(engine, app, sessions=None if restricted_mode else app.state.sessions)
        app.state.executor.recover()
        if os.environ.get("VF_SCHEDULER", "1") != "0":
            app.state.executor.start()
        try:
            yield
        finally:
            app.state.executor.stop()
            app.state.integrations.join(timeout=600)  # post-integration validations in flight
            for index in app.state.indexes.values():
                index.conn.close()
            engine.dispose()

    api = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    api.include_router(chat.router(engine))
    api.include_router(__import__("backend.app.workflows", fromlist=("router",)).router(engine))
    api.include_router(__import__("backend.app.audit", fromlist=("router",)).router(engine))
    api.include_router(intelligence.router(engine))
    api.include_router(tasks.router(engine))
    api.include_router(branches.router(engine))
    api.include_router(integration.router(engine))
    api.include_router(readiness.router(engine))
    api.include_router(validation_requirements.router(engine))
    api.include_router(baselines.router(engine))
    api.include_router(candidates.router(engine))
    api.include_router(__import__("backend.app.analytics", fromlist=("router",)).router(engine))
    api.include_router(resources.router(engine))
    api.include_router(__import__("backend.app.evaluation", fromlist=("router",)).router(engine))
    api.include_router(__import__("backend.app.agent_admin", fromlist=("router",)).router(engine))
    api.include_router(__import__("backend.app.provider_admin", fromlist=("router",)).router(engine, lambda: status()))
    api.include_router(__import__("backend.app.workbench", fromlist=("router",)).router(engine))
    api.include_router(__import__("backend.app.assets", fromlist=("router",)).router(engine))
    api.include_router(__import__("backend.app.boards", fromlist=("router",)).router(engine))

    @api.get("/api/health")
    def health():
        with Session(engine) as s:
            project_id = s.execute(
                select(db.Project.id).filter_by(is_default=True)
            ).scalar_one()
            return {
                "status": "online",
                "database": "connected",
                "project_id": project_id,
            }

    @api.get("/api/workspace")
    def workspace():
        with Session(engine) as s:
            rows = {p.path: p for p in s.scalars(select(db.Project))}
            projects = [
                dict(
                    spec.model_dump(
                        mode="json", exclude={"root", "marker", "sections", "knowledge", "preferences"}
                    ),
                    id=rows[str(spec.root)].id,
                    path=str(spec.root),
                )
                for spec in api.state.projects
            ]
        return {
            "projects": projects,
            "chat_available": True,
            "agents": list(api.state.agents.values()),
            "global_profiles": GLOBAL_PROFILES,
        }

    @api.get("/api/providers")
    async def status():
        async with lock:
            return await asyncio.gather(
                *(asyncio.to_thread(p.status) for p in providers.values())
            )

    lock = asyncio.Lock()

    @api.websocket("/api/health/live")
    async def live(socket: WebSocket):
        if socket.headers.get("origin") not in chat.origins() - {None}:
            await socket.close(code=1008)
            return
        await socket.accept()
        from fastapi import WebSocketDisconnect

        try:
            while True:
                await socket.send_json(await asyncio.to_thread(health))
                await socket.receive_text()
        except WebSocketDisconnect:
            pass

    dist = frontend_dist()
    if dist is not None:
        # Same-origin pages from port 8000 send that Origin; chat.origins() already honours VF_UI_PORT.
        os.environ["VF_UI_PORT"] = "8000"
        # Last, so every /api route and websocket above keeps priority over the catch-all.
        api.mount("/", StaticFiles(directory=dist, html=True), name="frontend")

    return api


app = create(db.database(), PROVIDERS)
