"""Agent pool configuration, local inference probing, and live telemetry routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.config import PROVIDER_DEFAULTS
from app.models import (
    AgentCreate,
    AgentOut,
    AgentUpdate,
    ProviderProbeRequest,
    ProviderProbeResponse,
)
from app.services.inference import probe_provider

router = APIRouter(prefix="/api/agents", tags=["agents"])


@router.get("/providers")
async def get_provider_defaults() -> dict:
    return PROVIDER_DEFAULTS


@router.post("/probe", response_model=ProviderProbeResponse)
async def probe_local_provider(payload: ProviderProbeRequest) -> ProviderProbeResponse:
    return await probe_provider(
        provider=payload.provider,
        base_url=payload.base_url,
        api_key=payload.api_key,
    )


@router.get("", response_model=list[AgentOut])
async def list_agents(request: Request) -> list[dict]:
    database = request.app.state.db
    return await database.list_agents()


@router.post("", response_model=AgentOut, status_code=201)
async def create_agent(payload: AgentCreate, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    agent = await database.create_agent(payload)
    await bus.publish("agent_created", agent)
    if agent["is_free"]:
        orch.notify()
    return agent


@router.get("/{agent_id}", response_model=AgentOut)
async def get_agent(agent_id: str, request: Request) -> dict:
    database = request.app.state.db
    agent = await database.get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found.")
    return agent


@router.patch("/{agent_id}", response_model=AgentOut)
async def update_agent(agent_id: str, payload: AgentUpdate, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    agent = await database.update_agent(agent_id, payload)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found.")
    await bus.publish("agent_updated", agent)
    if agent["is_free"]:
        orch.notify()
    return agent


@router.post("/{agent_id}/toggle", response_model=AgentOut)
async def toggle_agent(agent_id: str, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    existing = await database.get_agent(agent_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Agent not found.")

    agent = await database.update_agent(agent_id, AgentUpdate(enabled=not existing["enabled"]))
    assert agent is not None
    await bus.publish("agent_updated", agent)
    if agent["is_free"]:
        orch.notify()
    return agent


@router.post("/{agent_id}/resume")
async def resume_agent_work(agent_id: str, request: Request) -> dict:
    orch = request.app.state.orchestrator
    try:
        return await orch.resume_or_restart_agent(agent_id, mode="resume")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{agent_id}/restart")
async def restart_agent_work(agent_id: str, request: Request) -> dict:
    orch = request.app.state.orchestrator
    try:
        return await orch.resume_or_restart_agent(agent_id, mode="restart")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/{agent_id}", status_code=204)
async def delete_agent(agent_id: str, request: Request) -> None:
    database = request.app.state.db
    bus = request.app.state.bus
    existing = await database.get_agent(agent_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Agent not found.")
    if existing["status"] == "working":
        raise HTTPException(
            status_code=409,
            detail="Cannot delete an agent while it is actively working on a task.",
        )
    await database.delete_agent(agent_id)
    await bus.publish("agent_deleted", {"id": agent_id})
