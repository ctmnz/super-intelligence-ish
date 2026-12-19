"""Real-time SSE event stream and orchestrator control endpoints."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.models import OrchestratorStatus

router = APIRouter(tags=["stream-and-orchestrator"])


@router.get("/api/orchestrator/status", response_model=OrchestratorStatus)
async def orchestrator_status(request: Request) -> OrchestratorStatus:
    return await request.app.state.orchestrator.get_status()


@router.post("/api/orchestrator/pause", response_model=OrchestratorStatus)
async def pause_orchestrator(request: Request) -> OrchestratorStatus:
    return await request.app.state.orchestrator.pause()


@router.post("/api/orchestrator/resume", response_model=OrchestratorStatus)
async def resume_orchestrator(request: Request) -> OrchestratorStatus:
    return await request.app.state.orchestrator.resume()


@router.post("/api/orchestrator/dispatch", response_model=OrchestratorStatus)
async def trigger_dispatch(request: Request) -> OrchestratorStatus:
    orch = request.app.state.orchestrator
    await orch.dispatch_once()
    return await orch.get_status()


@router.get("/api/stream")
async def sse_stream(request: Request) -> StreamingResponse:
    """Server-Sent Events stream pushing live board, agent, and log updates."""
    bus = request.app.state.bus

    async def event_generator():
        yield f"data: {json.dumps({'type': 'connected', 'data': {}})}\n\n"
        gen = bus.subscribe(heartbeat_seconds=15.0)
        try:
            async for msg in gen:
                if await request.is_disconnected():
                    break
                if msg is None:
                    yield ": keepalive\n\n"
                else:
                    yield f"data: {msg}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            await gen.aclose()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
