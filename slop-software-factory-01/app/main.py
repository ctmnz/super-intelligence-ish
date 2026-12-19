"""FastAPI application entrypoint for the Software Factory Kanban Board."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.agents.orchestrator import AgentOrchestrator, orchestrator as default_orchestrator
from app.agents.runner import ModelFactory
from app.database import Database, db as default_db
from app.events import EventBus, event_bus as default_bus
from app.routers import agents, projects, stream, tasks, teams

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
TEMPLATES_DIR = APP_DIR / "templates"


def create_app(
    *,
    database: Optional[Database] = None,
    bus: Optional[EventBus] = None,
    orchestrator_instance: Optional[AgentOrchestrator] = None,
    model_factory: Optional[ModelFactory] = None,
    start_orchestrator: bool = True,
) -> FastAPI:
    active_db = database or default_db
    active_bus = bus or default_bus
    if orchestrator_instance is not None:
        active_orch = orchestrator_instance
    elif database is not None or bus is not None or model_factory is not None:
        active_orch = AgentOrchestrator(
            database=active_db,
            bus=active_bus,
            model_factory=model_factory,
        )
    else:
        active_orch = default_orchestrator

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        await active_db.initialize()
        if start_orchestrator:
            await active_orch.start()
        try:
            yield
        finally:
            if start_orchestrator:
                await active_orch.stop()

    application = FastAPI(
        title="Kanban Agents Software Factory",
        version="0.1.0",
        description="Multi-Agent Software Factory Kanban Board powered by FastAPI, SQLite, LangChain, LangGraph, and Deep Agents.",
        lifespan=lifespan,
    )

    application.state.db = active_db
    application.state.bus = active_bus
    application.state.orchestrator = active_orch

    application.include_router(projects.router)
    application.include_router(tasks.router)
    application.include_router(agents.router)
    application.include_router(teams.router)
    application.include_router(stream.router)

    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(TEMPLATES_DIR / "index.html")

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return application


app = create_app()
