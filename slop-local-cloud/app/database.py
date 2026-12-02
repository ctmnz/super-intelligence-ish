from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app import config


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_db_path() -> Path:
    config.ensure_directories()
    return config.DB_PATH


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(get_db_path()), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS images (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    os_type TEXT NOT NULL DEFAULT 'linux',
    default_user TEXT NOT NULL DEFAULT 'ubuntu',
    source_url TEXT,
    local_path TEXT,
    format TEXT NOT NULL DEFAULT 'qcow2',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'not_downloaded',
    download_progress INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    is_builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS key_pairs (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    public_key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS security_groups (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS security_group_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    security_group_id TEXT NOT NULL REFERENCES security_groups(id) ON DELETE CASCADE,
    protocol TEXT NOT NULL DEFAULT 'tcp',
    guest_port INTEGER NOT NULL,
    host_port INTEGER,
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS instances (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'stopped',
    image_id TEXT NOT NULL REFERENCES images(id),
    instance_type TEXT NOT NULL DEFAULT 't3.micro',
    vcpus INTEGER NOT NULL DEFAULT 1,
    memory_mb INTEGER NOT NULL DEFAULT 1024,
    disk_gb INTEGER NOT NULL DEFAULT 8,
    key_pair_id TEXT REFERENCES key_pairs(id) ON DELETE SET NULL,
    security_group_id TEXT REFERENCES security_groups(id) ON DELETE SET NULL,
    user_data TEXT NOT NULL DEFAULT '',
    default_password TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '{}',
    port_mappings_json TEXT NOT NULL DEFAULT '[]',
    network_mode TEXT NOT NULL DEFAULT 'bridge',
    bridge_name TEXT,
    mac_address TEXT,
    private_ip TEXT,
    static_ip TEXT,
    disk_path TEXT,
    seed_iso_path TEXT,
    qmp_socket_path TEXT,
    serial_socket_path TEXT,
    serial_log_path TEXT,
    pid INTEGER,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    launched_at TEXT
);
"""

BUILTIN_IMAGES = [
    {
        "id": "ami-cirros063",
        "name": "CirrOS 0.6.3 (Tiny Cloud Test)",
        "description": "Ultra-lightweight (~16 MB) cloud test image. Boots in ~2 seconds. Default login: cirros / gocubsgo.",
        "os_type": "cirros",
        "default_user": "cirros",
        "source_url": "https://download.cirros-cloud.net/0.6.3/cirros-0.6.3-x86_64-disk.img",
        "format": "qcow2",
    },
    {
        "id": "ami-alpine321",
        "name": "Alpine Linux 3.21 Cloud",
        "description": "Minimal, fast Linux cloud image (~70 MB) with full cloud-init and OpenSSH support.",
        "os_type": "alpine",
        "default_user": "alpine",
        "source_url": "https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/cloud/nocloud_alpine-3.21.0-x86_64-bios-cloudinit-r0.qcow2",
        "format": "qcow2",
    },
    {
        "id": "ami-debian12",
        "name": "Debian 12 (Bookworm) Cloud",
        "description": "Official Debian 12 genericcloud amd64 image (~350 MB) with cloud-init.",
        "os_type": "debian",
        "default_user": "debian",
        "source_url": "https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2",
        "format": "qcow2",
    },
    {
        "id": "ami-ubuntu2404",
        "name": "Ubuntu 24.04 LTS (Noble) Cloud",
        "description": "Official Ubuntu 24.04 LTS Server cloud image (~600 MB) with cloud-init.",
        "os_type": "ubuntu",
        "default_user": "ubuntu",
        "source_url": "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img",
        "format": "qcow2",
    },
]


def _migrate_instances_columns(conn: sqlite3.Connection) -> None:
    existing_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(instances)").fetchall()
    }
    migrations = [
        ("network_mode", "TEXT NOT NULL DEFAULT 'user'"),
        ("bridge_name", "TEXT"),
        ("mac_address", "TEXT"),
        ("private_ip", "TEXT"),
        ("static_ip", "TEXT"),
    ]
    for col, col_def in migrations:
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE instances ADD COLUMN {col} {col_def}")


def init_db() -> None:
    now = utc_now()
    with get_db() as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate_instances_columns(conn)

        for img in BUILTIN_IMAGES:
            conn.execute(
                """
                INSERT OR IGNORE INTO images (
                    id, name, description, os_type, default_user, source_url,
                    format, status, download_progress, is_builtin, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'not_downloaded', 0, 1, ?)
                """,
                (
                    img["id"],
                    img["name"],
                    img["description"],
                    img["os_type"],
                    img["default_user"],
                    img["source_url"],
                    img["format"],
                    now,
                ),
            )

        # Ensure default security group exists
        existing_sg = conn.execute(
            "SELECT id FROM security_groups WHERE id = 'sg-default'"
        ).fetchone()
        if not existing_sg:
            conn.execute(
                """
                INSERT INTO security_groups (id, name, description, created_at)
                VALUES ('sg-default', 'default', 'Default security group (SSH + HTTP port forwarding)', ?)
                """,
                (now,),
            )
            conn.execute(
                """
                INSERT INTO security_group_rules (security_group_id, protocol, guest_port, host_port, description)
                VALUES
                    ('sg-default', 'tcp', 22, NULL, 'SSH access'),
                    ('sg-default', 'tcp', 80, NULL, 'HTTP web traffic')
                """
            )
