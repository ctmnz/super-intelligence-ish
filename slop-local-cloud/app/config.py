from __future__ import annotations

import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("LOCAL_CLOUD_DATA_DIR", BASE_DIR / "data")).resolve()
DB_PATH = DATA_DIR / "local_cloud.db"
IMAGES_DIR = DATA_DIR / "images"
INSTANCES_DIR = DATA_DIR / "instances"

PORT_RANGE_START = int(os.environ.get("LOCAL_CLOUD_PORT_START", "22000"))
PORT_RANGE_END = int(os.environ.get("LOCAL_CLOUD_PORT_END", "29999"))

INSTANCE_TYPES: dict[str, dict[str, Any]] = {
    "t3.nano": {
        "name": "t3.nano",
        "vcpus": 1,
        "memory_mb": 512,
        "default_disk_gb": 5,
        "description": "Lightweight test instance (1 vCPU, 512 MiB RAM)",
    },
    "t3.micro": {
        "name": "t3.micro",
        "vcpus": 1,
        "memory_mb": 1024,
        "default_disk_gb": 8,
        "description": "General purpose micro (1 vCPU, 1 GiB RAM)",
    },
    "t3.small": {
        "name": "t3.small",
        "vcpus": 2,
        "memory_mb": 2048,
        "default_disk_gb": 10,
        "description": "General purpose small (2 vCPU, 2 GiB RAM)",
    },
    "t3.medium": {
        "name": "t3.medium",
        "vcpus": 2,
        "memory_mb": 4096,
        "default_disk_gb": 20,
        "description": "Balanced workloads (2 vCPU, 4 GiB RAM)",
    },
    "t3.large": {
        "name": "t3.large",
        "vcpus": 4,
        "memory_mb": 8192,
        "default_disk_gb": 30,
        "description": "Compute & memory heavy (4 vCPU, 8 GiB RAM)",
    },
}


def ensure_directories() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    INSTANCES_DIR.mkdir(parents=True, exist_ok=True)


def get_qemu_binary() -> str | None:
    return shutil.which("qemu-system-x86_64")


def get_qemu_img_binary() -> str | None:
    return shutil.which("qemu-img")


def has_kvm() -> bool:
    return os.path.exists("/dev/kvm") and os.access("/dev/kvm", os.R_OK | os.W_OK)


def get_qemu_version() -> str:
    binary = get_qemu_binary()
    if not binary:
        return "not installed"
    try:
        out = subprocess.check_output([binary, "--version"], text=True, timeout=5)
        return out.splitlines()[0].strip()
    except Exception:
        return "unknown"


def get_host_memory_mb() -> tuple[int, int]:
    """Return (total_mb, available_mb) from /proc/meminfo."""
    total_kb = 0
    avail_kb = 0
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
    except Exception:
        pass
    return total_kb // 1024, avail_kb // 1024


def get_disk_free_gb() -> float:
    ensure_directories()
    usage = shutil.disk_usage(DATA_DIR)
    return round(usage.free / (1024**3), 2)


def is_port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def get_host_capabilities() -> dict[str, Any]:
    from app.services import network

    total_mb, avail_mb = get_host_memory_mb()
    bridges = network.get_available_bridges()
    default_bridge = network.get_default_bridge()
    return {
        "qemu_binary": get_qemu_binary(),
        "qemu_img_binary": get_qemu_img_binary(),
        "qemu_version": get_qemu_version(),
        "kvm_available": has_kvm(),
        "cpu_count": os.cpu_count() or 1,
        "memory_total_mb": total_mb,
        "memory_available_mb": avail_mb,
        "disk_free_gb": get_disk_free_gb(),
        "data_dir": str(DATA_DIR),
        "bridge_helper": network.find_bridge_helper(),
        "bridges": bridges,
        "default_bridge": default_bridge["name"] if default_bridge else None,
        "default_network_mode": "bridge" if default_bridge else "user",
    }
