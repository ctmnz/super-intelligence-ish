from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect

from app.models import InstanceCreate, InstanceOut, InstanceUpdate
from app.services import qemu_manager

router = APIRouter(prefix="/api/instances", tags=["instances"])


@router.get("", response_model=list[InstanceOut])
def list_instances(include_terminated: bool = Query(default=False)):
    return qemu_manager.list_instances(include_terminated=include_terminated)


@router.get("/{instance_id}", response_model=InstanceOut)
def get_instance(instance_id: str):
    inst = qemu_manager.get_instance(instance_id)
    if not inst:
        raise HTTPException(status_code=404, detail="Instance not found")
    return inst


@router.post("", response_model=InstanceOut, status_code=201)
async def create_instance(payload: InstanceCreate):
    try:
        return await qemu_manager.create_instance(payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.patch("/{instance_id}", response_model=InstanceOut)
def update_instance(instance_id: str, payload: InstanceUpdate):
    try:
        return qemu_manager.update_instance(instance_id, payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/{instance_id}/start", response_model=InstanceOut)
async def start_instance(instance_id: str):
    try:
        return await qemu_manager.start_instance(instance_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/{instance_id}/stop", response_model=InstanceOut)
async def stop_instance(instance_id: str, force: bool = Query(default=False)):
    try:
        return await qemu_manager.stop_instance(instance_id, force=force)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{instance_id}/reboot", response_model=InstanceOut)
async def reboot_instance(instance_id: str):
    try:
        return await qemu_manager.reboot_instance(instance_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete("/{instance_id}")
async def terminate_instance(instance_id: str, purge: bool = Query(default=False)):
    try:
        result = await qemu_manager.terminate_instance(instance_id, purge=purge)
        return {"terminated": True, "id": instance_id, "instance": result}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{instance_id}/logs")
def get_instance_logs(instance_id: str, max_bytes: int = Query(default=65536, ge=1024, le=1048576)):
    try:
        logs = qemu_manager.get_serial_logs(instance_id, max_bytes=max_bytes)
        return {"instance_id": instance_id, "logs": logs}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.websocket("/{instance_id}/console")
async def instance_serial_console(websocket: WebSocket, instance_id: str):
    """Bidirectional WebSocket bridge to the VM's QEMU serial Unix socket."""
    await websocket.accept()
    try:
        sock_path = qemu_manager.get_serial_socket_path(instance_id)
    except KeyError:
        await websocket.send_text("\r\n[local-cloud] Instance not found.\r\n")
        await websocket.close()
        return

    if not sock_path:
        await websocket.send_text("\r\n[local-cloud] Instance is not running (no active serial socket).\r\n")
        await websocket.close()
        return

    # Send recent boot log history first so the user sees current prompt/output
    history = qemu_manager.get_serial_logs(instance_id, max_bytes=16384)
    if history:
        await websocket.send_text(history)

    try:
        reader, writer = await asyncio.open_unix_connection(str(sock_path))
    except Exception as exc:
        await websocket.send_text(f"\r\n[local-cloud] Failed to attach to serial console: {exc}\r\n")
        await websocket.close()
        return

    async def qemu_to_ws():
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                await websocket.send_text(data.decode("utf-8", errors="replace"))
        except Exception:
            pass

    async def ws_to_qemu():
        try:
            while True:
                text = await websocket.receive_text()
                writer.write(text.encode("utf-8"))
                await writer.drain()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass

    t1 = asyncio.create_task(qemu_to_ws())
    t2 = asyncio.create_task(ws_to_qemu())
    done, pending = await asyncio.wait([t1, t2], return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()

    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    try:
        await websocket.close()
    except Exception:
        pass
