from __future__ import annotations

from fastapi import APIRouter

from app import config
from app.database import get_db
from app.services import qemu_manager

router = APIRouter(prefix="/api/system", tags=["system"])


@router.get("/info")
def get_system_info():
    qemu_manager.reconcile_instances()
    caps = config.get_host_capabilities()

    with get_db() as conn:
        counts = {
            "running": conn.execute(
                "SELECT COUNT(*) FROM instances WHERE state = 'running'"
            ).fetchone()[0],
            "stopped": conn.execute(
                "SELECT COUNT(*) FROM instances WHERE state = 'stopped'"
            ).fetchone()[0],
            "total_active": conn.execute(
                "SELECT COUNT(*) FROM instances WHERE state != 'terminated'"
            ).fetchone()[0],
            "images_available": conn.execute(
                "SELECT COUNT(*) FROM images WHERE status = 'available'"
            ).fetchone()[0],
            "key_pairs": conn.execute("SELECT COUNT(*) FROM key_pairs").fetchone()[0],
            "security_groups": conn.execute("SELECT COUNT(*) FROM security_groups").fetchone()[0],
        }
        allocated = conn.execute(
            """
            SELECT
                COALESCE(SUM(vcpus), 0) AS vcpus,
                COALESCE(SUM(memory_mb), 0) AS memory_mb
            FROM instances
            WHERE state = 'running'
            """
        ).fetchone()

    return {
        "host": caps,
        "counts": counts,
        "running_allocation": {
            "vcpus": allocated["vcpus"],
            "memory_mb": allocated["memory_mb"],
        },
        "instance_types": list(config.INSTANCE_TYPES.values()),
    }
