"""Kanban Task CRUD, lane transitions, retry, and execution logs routes."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

from app.models import TaskCreate, TaskLane, TaskLogOut, TaskOut, TaskUpdate, TeamMessageOut

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


@router.get("", response_model=list[TaskOut])
async def list_tasks(
    request: Request,
    project_id: Optional[str] = Query(default=None),
    lane: Optional[TaskLane] = Query(default=None),
) -> list[dict]:
    database = request.app.state.db
    return await database.list_tasks(
        project_id=project_id,
        lane=lane.value if lane else None,
    )


@router.post("", response_model=TaskOut, status_code=201)
async def create_task(payload: TaskCreate, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    project = await database.get_project(payload.project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")

    task = await database.create_task(payload)
    await bus.publish("task_created", task)
    if payload.lane == TaskLane.TODO:
        orch.notify()
    return task


@router.get("/{task_id}", response_model=TaskOut)
async def get_task(task_id: str, request: Request) -> dict:
    database = request.app.state.db
    task = await database.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


@router.patch("/{task_id}", response_model=TaskOut)
async def update_task(task_id: str, payload: TaskUpdate, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    task = await database.update_task(task_id, payload)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    await bus.publish("task_updated", task)
    if payload.lane == TaskLane.TODO:
        orch.notify()
    return task


@router.post("/{task_id}/retry", response_model=TaskOut)
async def retry_task(task_id: str, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    existing = await database.get_task(task_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Task not found.")
    if existing["lane"] in (TaskLane.PROCESSING.value, TaskLane.TESTING.value):
        raise HTTPException(status_code=409, detail="Task is currently being processed by an agent.")

    task = await database.update_task(task_id, TaskUpdate(lane=TaskLane.TODO))
    assert task is not None
    log = await database.add_task_log(task_id, None, "action", "Task requeued to 'todo' for agent pickup.")
    await bus.publish("task_updated", task)
    await bus.publish("task_log", log)
    orch.notify()
    return task


@router.post("/{task_id}/resume")
async def resume_task(task_id: str, request: Request) -> dict:
    orch = request.app.state.orchestrator
    try:
        return await orch.resume_or_restart_task(task_id, mode="resume")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{task_id}/restart")
async def restart_task(task_id: str, request: Request) -> dict:
    orch = request.app.state.orchestrator
    try:
        return await orch.resume_or_restart_task(task_id, mode="restart")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{task_id}", status_code=204)
async def delete_task(task_id: str, request: Request) -> None:
    database = request.app.state.db
    bus = request.app.state.bus
    deleted = await database.delete_task(task_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Task not found.")
    await bus.publish("task_deleted", {"id": task_id})


@router.get("/{task_id}/logs", response_model=list[TaskLogOut])
async def get_task_logs(task_id: str, request: Request) -> list[dict]:
    database = request.app.state.db
    existing = await database.get_task(task_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Task not found.")
    return await database.list_task_logs(task_id)


@router.get("/{task_id}/team-messages", response_model=list[TeamMessageOut])
async def get_task_team_messages(task_id: str, request: Request) -> list[dict]:
    database = request.app.state.db
    existing = await database.get_task(task_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Task not found.")
    return await database.list_team_messages(task_id)
