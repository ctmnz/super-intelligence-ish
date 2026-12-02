from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.database import init_db
from app.routers import images, instances, key_pairs, security_groups, system
from app.services import image_manager, qemu_manager

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    image_manager.reconcile_images()
    qemu_manager.reconcile_instances()
    yield


app = FastAPI(
    title="Local Cloud EC2",
    description="Local AWS EC2-inspired virtual machine service powered by QEMU, FastAPI, and SQLite.",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(system.router)
app.include_router(instances.router)
app.include_router(images.router)
app.include_router(key_pairs.router)
app.include_router(security_groups.router)

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index():
    return FileResponse(str(STATIC_DIR / "index.html"))
