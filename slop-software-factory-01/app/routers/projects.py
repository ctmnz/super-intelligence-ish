"""Project (Git Repository) management API routes."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.models import GitStatusInfo, ProjectCreate, ProjectOut, ProjectUpdate
from app.services import git_service

router = APIRouter(prefix="/api/projects", tags=["projects"])


async def _enrich_project(proj: dict) -> dict:
    proj["git_status"] = (await git_service.get_git_status(Path(proj["repo_path"]))).model_dump()
    return proj


@router.get("", response_model=list[ProjectOut])
async def list_projects(request: Request) -> list[dict]:
    database = request.app.state.db
    projects = await database.list_projects()
    return [await _enrich_project(p) for p in projects]


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(payload: ProjectCreate, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus

    repo_path = git_service.resolve_workspace_path(payload.name, payload.repo_path)
    try:
        git_status = await git_service.ensure_project_repo(
            repo_path=repo_path,
            repo_url=payload.repo_url,
            default_branch=payload.default_branch,
            project_name=payload.name,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    project = await database.create_project(payload, resolved_repo_path=str(repo_path))
    project["git_status"] = git_status.model_dump()
    await bus.publish("project_created", project)
    return project


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project_id: str, request: Request) -> dict:
    database = request.app.state.db
    project = await database.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    return await _enrich_project(project)


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(project_id: str, payload: ProjectUpdate, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator
    existing = await database.get_project(project_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Project not found.")
    project = await database.update_project(project_id, payload)
    assert project is not None
    enriched = await _enrich_project(project)
    await bus.publish("project_updated", enriched)
    # Broadcast updated project_active flag on this project's tasks
    if payload.active is not None and payload.active != existing["active"]:
        project_tasks = await database.list_tasks(project_id=project_id)
        for task in project_tasks:
            await bus.publish("task_updated", task)
        if payload.active:
            orch.notify()
        await orch.broadcast_status()
    return enriched


@router.post("/{project_id}/toggle", response_model=ProjectOut)
async def toggle_project_active(project_id: str, request: Request) -> dict:
    """Put a project on the bench (deactivate) or reactivate it for agent pickup."""
    database = request.app.state.db
    bus = request.app.state.bus
    orch = request.app.state.orchestrator

    existing = await database.get_project(project_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Project not found.")

    next_active = not bool(existing["active"])
    project = await database.update_project(project_id, ProjectUpdate(active=next_active))
    assert project is not None
    enriched = await _enrich_project(project)
    await bus.publish("project_updated", enriched)

    project_tasks = await database.list_tasks(project_id=project_id)
    for task in project_tasks:
        await bus.publish("task_updated", task)

    if next_active:
        orch.notify()
    await orch.broadcast_status()
    return enriched


@router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: str, request: Request) -> None:
    database = request.app.state.db
    bus = request.app.state.bus
    deleted = await database.delete_project(project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Project not found.")
    await bus.publish("project_deleted", {"id": project_id})


@router.get("/{project_id}/git-status", response_model=GitStatusInfo)
async def get_project_git_status(project_id: str, request: Request) -> GitStatusInfo:
    database = request.app.state.db
    project = await database.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    return await git_service.get_git_status(Path(project["repo_path"]))


@router.post("/{project_id}/init-repo", response_model=ProjectOut)
async def reinit_project_repo(project_id: str, request: Request) -> dict:
    database = request.app.state.db
    bus = request.app.state.bus
    project = await database.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        git_status = await git_service.ensure_project_repo(
            repo_path=Path(project["repo_path"]),
            repo_url=project.get("repo_url", ""),
            default_branch=project.get("default_branch", "main"),
            project_name=project["name"],
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    project["git_status"] = git_status.model_dump()
    await bus.publish("project_updated", project)
    return project
