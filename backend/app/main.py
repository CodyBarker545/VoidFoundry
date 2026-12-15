import asyncio
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import database as db
from . import chat
from .profiles import profiles
from .knowledge import Index
from .agents import registry
from .policy import ROOT
from .projects import GLOBAL_PROFILES, catalog, register
from .providers import PROVIDERS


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


def create(engine, providers):
    @asynccontextmanager
    async def lifespan(app):
        app.state.projects = catalog()
        app.state.agents = seed(engine, app.state.projects)
        app.state.profiles = profiles()
        with Session(engine) as s:
            ids = {p.path: p.id for p in s.scalars(select(db.Project))}
            app.state.active = {ids[str(p.root)]: p for p in app.state.projects}
        app.state.indexes = {pid: Index(spec) for pid, spec in app.state.active.items()}
        try:
            yield
        finally:
            for index in app.state.indexes.values():
                index.conn.close()
            engine.dispose()

    api = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    api.include_router(chat.router(engine))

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
                        mode="json", exclude={"root", "marker", "sections", "knowledge"}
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
        if socket.headers.get("origin") not in {
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        }:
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

    return api


app = create(db.database(), PROVIDERS)
