"""Agent Teams CRUD, composition, pause/enable, and recovery routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.models import TeamCreate, TeamOut, TeamUpdate

router = APIRouter(prefix="/api/teams", tags=["teams"])


@router.get("", response_model=list[TeamOut])
async def list_teams(request: Request) -> list[dict]:
    database = request.app.state.db
    return await database.list_teams()


@router.post("", response_model=TeamOut, status_code=201)
async def create_team(payload: TeamCreate, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    # Validate referenced agents exist
    for member in payload.members:
        ag = await database.get_agent(member.agent_id)
        if not ag:
            raise HTTPException(
                status_code=404,
                detail=f"Referenced agent '{member.agent_id}' not found.",
            )

    team = await database.create_team(payload)
    await bus.publish("team_created", team)
    if team["is_ready"]:
        orch.notify()
    return team


@router.get("/{team_id}", response_model=TeamOut)
async def get_team(team_id: str, request: Request) -> dict:
    database = request.app.state.db
    team = await database.get_team(team_id)
    if not team:
        raise HTTPException(status_code=404, detail="Agent team not found.")
    return team


@router.patch("/{team_id}", response_model=TeamOut)
async def update_team(team_id: str, payload: TeamUpdate, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    if payload.members is not None:
        for member in payload.members:
            ag = await database.get_agent(member.agent_id)
            if not ag:
                raise HTTPException(
                    status_code=404,
                    detail=f"Referenced agent '{member.agent_id}' not found.",
                )

    team = await database.update_team(team_id, payload)
    if not team:
        raise HTTPException(status_code=404, detail="Agent team not found.")
    await bus.publish("team_updated", team)
    if team["is_ready"]:
        orch.notify()
    return team


@router.post("/{team_id}/toggle", response_model=TeamOut)
async def toggle_team(team_id: str, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    existing = await database.get_team(team_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Agent team not found.")

    team = await database.update_team(team_id, TeamUpdate(enabled=not existing["enabled"]))
    assert team is not None
    await bus.publish("team_updated", team)
    if team["is_ready"]:
        orch.notify()
    return team


@router.delete("/{team_id}", status_code=204)
async def delete_team(team_id: str, request: Request) -> None:
    database = request.app.state.db
    bus = request.app.state.bus
    existing = await database.get_team(team_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Agent team not found.")
    if existing["status"] == "working":
        raise HTTPException(
            status_code=409,
            detail="Cannot delete a team while it is actively working on a task.",
        )
    await database.delete_team(team_id)
    await bus.publish("team_deleted", {"id": team_id})
