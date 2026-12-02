from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import uuid
from pathlib import Path
from typing import Any

from app import config
from app.database import get_db, utc_now
from app.models import InstanceCreate, InstanceUpdate, PortMapping
from app.services import network
from app.services.cloud_init import create_seed_iso
from app.services.qmp import QMPError, send_qmp_command


def _is_pid_running(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        # Check /proc/<pid>/stat for zombie state
        stat_path = Path(f"/proc/{pid}/stat")
        if stat_path.exists():
            content = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = content.rfind(")")
            if rparen != -1:
                state_char = content[rparen + 2 : rparen + 3]
                if state_char == "Z":
                    return False
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _get_used_host_ports(exclude_instance_id: str | None = None) -> set[int]:
    used: set[int] = set()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, port_mappings_json FROM instances WHERE state != 'terminated'"
        ).fetchall()
    for r in rows:
        if exclude_instance_id and r["id"] == exclude_instance_id:
            continue
        try:
            mappings = json.loads(r["port_mappings_json"] or "[]")
            for m in mappings:
                hp = m.get("host_port")
                if isinstance(hp, int):
                    used.add(hp)
        except json.JSONDecodeError:
            pass
    return used


def _allocate_host_port(reserved: set[int], preferred: int | None = None) -> int:
    if preferred is not None:
        if preferred in reserved:
            raise ValueError(f"Host port {preferred} is already assigned to another instance")
        if not config.is_port_free(preferred):
            raise ValueError(f"Host port {preferred} is already in use on the host")
        reserved.add(preferred)
        return preferred

    for port in range(config.PORT_RANGE_START, config.PORT_RANGE_END + 1):
        if port not in reserved and config.is_port_free(port):
            reserved.add(port)
            return port
    raise RuntimeError("No free host ports available in configured port range")


def _resolve_port_mappings(
    security_group_id: str | None,
    extra_ports: list[PortMapping],
    exclude_instance_id: str | None = None,
) -> list[dict[str, Any]]:
    raw_rules: list[dict[str, Any]] = []
    if security_group_id:
        with get_db() as conn:
            sg_rules = conn.execute(
                """
                SELECT protocol, guest_port, host_port, description
                FROM security_group_rules
                WHERE security_group_id = ?
                ORDER BY id ASC
                """,
                (security_group_id,),
            ).fetchall()
        for r in sg_rules:
            raw_rules.append(dict(r))

    for p in extra_ports:
        raw_rules.append(p.model_dump())

    reserved = _get_used_host_ports(exclude_instance_id=exclude_instance_id)
    resolved: list[dict[str, Any]] = []
    seen_guest: set[tuple[str, int]] = set()

    for rule in raw_rules:
        key = (rule["protocol"], int(rule["guest_port"]))
        if key in seen_guest:
            continue
        seen_guest.add(key)
        host_port = _allocate_host_port(reserved, rule.get("host_port"))
        resolved.append(
            {
                "protocol": rule["protocol"],
                "guest_port": int(rule["guest_port"]),
                "host_port": host_port,
                "description": rule.get("description") or "",
            }
        )
    return resolved


def _qemu_img_info(image_path: Path) -> dict[str, Any]:
    qemu_img = config.get_qemu_img_binary()
    if not qemu_img:
        raise RuntimeError("qemu-img binary not found")
    proc = subprocess.run(
        [qemu_img, "info", "--output=json", str(image_path)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"qemu-img info failed: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def _create_instance_disk(base_image: dict, disk_path: Path, disk_gb: int) -> None:
    qemu_img = config.get_qemu_img_binary()
    if not qemu_img:
        raise RuntimeError("qemu-img binary not found")

    disk_path.parent.mkdir(parents=True, exist_ok=True)
    if base_image["format"] == "iso":
        # Blank root disk for ISO installer images
        cmd = [qemu_img, "create", "-f", "qcow2", str(disk_path), f"{disk_gb}G"]
    else:
        base_path = Path(base_image["local_path"]).resolve()
        info = _qemu_img_info(base_path)
        actual_format = info.get("format", base_image["format"])
        virtual_size = int(info.get("virtual-size", 0))
        requested_bytes = disk_gb * 1024 * 1024 * 1024
        size_arg = f"{disk_gb}G" if requested_bytes >= virtual_size else str(virtual_size)
        cmd = [
            qemu_img,
            "create",
            "-f",
            "qcow2",
            "-b",
            str(base_path),
            "-F",
            actual_format,
            str(disk_path),
            size_arg,
        ]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to create instance disk: {proc.stderr.strip()}")


def _resize_instance_disk(disk_path: Path, new_disk_gb: int) -> None:
    qemu_img = config.get_qemu_img_binary()
    if not qemu_img:
        raise RuntimeError("qemu-img binary not found")
    proc = subprocess.run(
        [qemu_img, "resize", str(disk_path), f"{new_disk_gb}G"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to resize instance disk: {proc.stderr.strip()}")


def _get_used_macs(exclude_instance_id: str | None = None) -> set[str]:
    used: set[str] = set()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, mac_address FROM instances WHERE state != 'terminated' AND mac_address IS NOT NULL"
        ).fetchall()
    for r in rows:
        if exclude_instance_id and r["id"] == exclude_instance_id:
            continue
        used.add(str(r["mac_address"]).lower())
    return used


def _get_used_static_ips(exclude_instance_id: str | None = None) -> set[str]:
    used: set[str] = set()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, static_ip FROM instances WHERE state != 'terminated' AND static_ip IS NOT NULL"
        ).fetchall()
    for r in rows:
        if exclude_instance_id and r["id"] == exclude_instance_id:
            continue
        used.add(str(r["static_ip"]).strip())
    return used


def _resolve_network_config(
    requested_mode: str,
    requested_bridge: str | None,
    requested_static_ip: str | None,
    exclude_instance_id: str | None = None,
) -> tuple[str, str | None, str | None, int | None, str | None]:
    """Resolve (network_mode, bridge_name, static_ip, prefixlen, gateway)."""
    bridges = network.get_available_bridges()
    default_bridge = network.get_default_bridge()

    mode = requested_mode
    if mode == "auto":
        mode = "bridge" if default_bridge else "user"

    if mode == "bridge":
        if not network.find_bridge_helper():
            raise ValueError(
                "Bridge networking requires qemu-bridge-helper, which was not found on this host."
            )
        bridge_name = requested_bridge or (default_bridge["name"] if default_bridge else None)
        if not bridge_name:
            raise ValueError(
                "No allowed QEMU bridge found in /etc/qemu/bridge.conf. Switch to 'user' mode or allow a bridge (e.g. 'allow virbr0')."
            )
        allowed_names = {b["name"] for b in bridges}
        if bridge_name not in allowed_names:
            raise ValueError(
                f"Bridge '{bridge_name}' is not available or not allowed in /etc/qemu/bridge.conf (available: {sorted(allowed_names)})."
            )

        clean_static_ip = (requested_static_ip or "").strip() or None
        prefixlen = None
        gateway = None
        if clean_static_ip:
            clean_static_ip, prefixlen, gateway = network.validate_static_ip_for_bridge(
                clean_static_ip, bridge_name
            )
            if clean_static_ip in _get_used_static_ips(exclude_instance_id=exclude_instance_id):
                raise ValueError(f"Static IP {clean_static_ip} is already assigned to another instance")
        return "bridge", bridge_name, clean_static_ip, prefixlen, gateway

    # user (SLIRP) mode
    return "user", None, None, None, None


def _row_to_instance(row) -> dict[str, Any]:
    d = dict(row)
    tags = json.loads(d.pop("tags_json", "{}") or "{}")
    ports = json.loads(d.pop("port_mappings_json", "[]") or "[]")
    has_pw = bool(d.pop("default_password", ""))

    network_mode = d.get("network_mode") or "user"
    private_ip = d.get("private_ip") or d.get("static_ip")
    user = d.get("default_user") or "ubuntu"
    key_name = d.get("key_pair_name")

    # Build convenient SSH command:
    # - In bridge mode, connect directly to the VM's internal IP on port 22 (no localhost forwarding!)
    # - In user (SLIRP) mode, connect via localhost forwarded port
    ssh_cmd = None
    if network_mode == "bridge":
        if private_ip:
            if key_name:
                ssh_cmd = f"ssh -i {key_name}.pem {user}@{private_ip}"
            else:
                ssh_cmd = f"ssh {user}@{private_ip}"
    else:
        ssh_port = next(
            (p["host_port"] for p in ports if p.get("protocol") == "tcp" and p.get("guest_port") == 22),
            None,
        )
        if ssh_port:
            if key_name:
                ssh_cmd = f"ssh -i {key_name}.pem -p {ssh_port} {user}@127.0.0.1"
            else:
                ssh_cmd = f"ssh -p {ssh_port} {user}@127.0.0.1"

    return {
        "id": d["id"],
        "name": d["name"],
        "state": d["state"],
        "image_id": d["image_id"],
        "image_name": d.get("image_name"),
        "default_user": d.get("default_user"),
        "instance_type": d["instance_type"],
        "vcpus": d["vcpus"],
        "memory_mb": d["memory_mb"],
        "disk_gb": d["disk_gb"],
        "key_pair_id": d["key_pair_id"],
        "key_pair_name": d.get("key_pair_name"),
        "security_group_id": d["security_group_id"],
        "security_group_name": d.get("security_group_name"),
        "network_mode": network_mode,
        "bridge_name": d.get("bridge_name"),
        "mac_address": d.get("mac_address"),
        "private_ip": private_ip,
        "static_ip": d.get("static_ip"),
        "user_data": d["user_data"],
        "has_password": has_pw,
        "tags": tags,
        "port_mappings": ports,
        "ssh_command": ssh_cmd,
        "pid": d["pid"],
        "error_message": d["error_message"],
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
        "launched_at": d["launched_at"],
    }


INSTANCE_SELECT_SQL = """
SELECT
    i.*,
    img.name AS image_name,
    img.default_user AS default_user,
    kp.name AS key_pair_name,
    sg.name AS security_group_name
FROM instances i
LEFT JOIN images img ON img.id = i.image_id
LEFT JOIN key_pairs kp ON kp.id = i.key_pair_id
LEFT JOIN security_groups sg ON sg.id = i.security_group_id
"""


def list_instances(include_terminated: bool = False) -> list[dict[str, Any]]:
    reconcile_instances()
    with get_db() as conn:
        if include_terminated:
            rows = conn.execute(INSTANCE_SELECT_SQL + " ORDER BY i.created_at DESC").fetchall()
        else:
            rows = conn.execute(
                INSTANCE_SELECT_SQL + " WHERE i.state != 'terminated' ORDER BY i.created_at DESC"
            ).fetchall()
    return [_row_to_instance(r) for r in rows]


def get_instance(instance_id: str) -> dict[str, Any] | None:
    reconcile_instance(instance_id)
    with get_db() as conn:
        row = conn.execute(INSTANCE_SELECT_SQL + " WHERE i.id = ?", (instance_id,)).fetchone()
    return _row_to_instance(row) if row else None


def _get_instance_raw(instance_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM instances WHERE id = ?", (instance_id,)).fetchone()
    return dict(row) if row else None


def _refresh_row_state_and_ip(conn, row, now: str) -> None:
    if row["state"] in ("running", "pending", "stopping"):
        if not _is_pid_running(row["pid"]):
            new_ip = row["static_ip"] if row["network_mode"] == "bridge" else row["private_ip"]
            conn.execute(
                """
                UPDATE instances
                SET state = 'stopped', pid = NULL, private_ip = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_ip, now, row["id"]),
            )
            return

        if row["network_mode"] == "bridge":
            discovered = network.discover_ip_for_mac(row["mac_address"], row["bridge_name"])
            resolved_ip = discovered or row["static_ip"]
            if resolved_ip and resolved_ip != row["private_ip"]:
                conn.execute(
                    "UPDATE instances SET private_ip = ? WHERE id = ?",
                    (resolved_ip, row["id"]),
                )


def reconcile_instance(instance_id: str) -> None:
    """Verify a single instance's recorded state and live IP against the host."""
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT id, state, pid, network_mode, bridge_name, mac_address, private_ip, static_ip
            FROM instances WHERE id = ?
            """,
            (instance_id,),
        ).fetchone()
        if not row:
            return
        _refresh_row_state_and_ip(conn, row, utc_now())


def reconcile_instances() -> None:
    """Verify all active instances against actual running OS processes and bridge IPs."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, state, pid, network_mode, bridge_name, mac_address, private_ip, static_ip
            FROM instances WHERE state IN ('running', 'pending', 'stopping')
            """
        ).fetchall()
        now = utc_now()
        for row in rows:
            _refresh_row_state_and_ip(conn, row, now)


def _regenerate_seed_iso(raw: dict[str, Any]) -> None:
    with get_db() as conn:
        img = conn.execute("SELECT * FROM images WHERE id = ?", (raw["image_id"],)).fetchone()
        kp = (
            conn.execute("SELECT public_key FROM key_pairs WHERE id = ?", (raw["key_pair_id"],)).fetchone()
            if raw.get("key_pair_id")
            else None
        )
    if not img or img["format"] == "iso":
        return

    static_ip = raw.get("static_ip")
    prefixlen = None
    gateway = None
    if raw.get("network_mode") == "bridge" and static_ip and raw.get("bridge_name"):
        details = network.get_bridge_details(raw["bridge_name"])
        if details:
            prefixlen = details.get("prefixlen")
            gateway = details.get("gateway")

    create_seed_iso(
        output_path=Path(raw["seed_iso_path"]),
        instance_id=raw["id"],
        name=raw["name"],
        default_user=img["default_user"] or "ubuntu",
        public_key=kp["public_key"] if kp else None,
        default_password=raw.get("default_password") or "",
        raw_user_data=raw.get("user_data") or "",
        mac_address=raw.get("mac_address"),
        static_ip=static_ip,
        prefixlen=prefixlen,
        gateway=gateway,
    )


async def create_instance(payload: InstanceCreate) -> dict[str, Any]:
    config.ensure_directories()

    with get_db() as conn:
        img_row = conn.execute("SELECT * FROM images WHERE id = ?", (payload.image_id,)).fetchone()
        if not img_row:
            raise KeyError(f"Image '{payload.image_id}' not found")
        img = dict(img_row)
        if img["status"] != "available" or not img.get("local_path") or not Path(img["local_path"]).is_file():
            raise ValueError(
                f"Image '{img['name']}' is not downloaded/available yet. Download it first from the AMIs tab."
            )

        kp = None
        if payload.key_pair_id:
            kp = conn.execute("SELECT * FROM key_pairs WHERE id = ?", (payload.key_pair_id,)).fetchone()
            if not kp:
                raise KeyError(f"Key pair '{payload.key_pair_id}' not found")

        if payload.security_group_id:
            sg = conn.execute(
                "SELECT * FROM security_groups WHERE id = ?", (payload.security_group_id,)
            ).fetchone()
            if not sg:
                raise KeyError(f"Security group '{payload.security_group_id}' not found")

    preset = config.INSTANCE_TYPES.get(payload.instance_type, config.INSTANCE_TYPES["t3.micro"])
    vcpus = payload.vcpus or preset["vcpus"]
    memory_mb = payload.memory_mb or preset["memory_mb"]
    disk_gb = payload.disk_gb or preset["default_disk_gb"]

    instance_id = f"i-{uuid.uuid4().hex[:8]}"
    inst_dir = config.INSTANCES_DIR / instance_id
    inst_dir.mkdir(parents=True, exist_ok=True)

    disk_path = inst_dir / "disk.qcow2"
    seed_iso_path = inst_dir / "seed.iso"
    qmp_socket_path = inst_dir / "qmp.sock"
    serial_socket_path = inst_dir / "serial.sock"
    serial_log_path = inst_dir / "serial.log"

    network_mode, bridge_name, static_ip, prefixlen, gateway = _resolve_network_config(
        requested_mode=payload.network_mode,
        requested_bridge=payload.bridge_name,
        requested_static_ip=payload.static_ip,
    )
    mac_address = network.generate_mac_address(_get_used_macs())

    if network_mode == "bridge":
        port_mappings: list[dict[str, Any]] = []
        initial_private_ip = static_ip
    else:
        port_mappings = _resolve_port_mappings(
            security_group_id=payload.security_group_id,
            extra_ports=payload.extra_ports,
        )
        initial_private_ip = "10.0.2.15"

    try:
        # 1. Create copy-on-write instance disk
        _create_instance_disk(img, disk_path, disk_gb)

        # 2. Generate cloud-init NoCloud seed ISO (for non-ISO cloud images)
        if img["format"] != "iso":
            create_seed_iso(
                output_path=seed_iso_path,
                instance_id=instance_id,
                name=payload.name,
                default_user=img["default_user"] or "ubuntu",
                public_key=kp["public_key"] if kp else None,
                default_password=payload.default_password,
                raw_user_data=payload.user_data,
                mac_address=mac_address,
                static_ip=static_ip,
                prefixlen=prefixlen,
                gateway=gateway,
            )

        now = utc_now()
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO instances (
                    id, name, state, image_id, instance_type, vcpus, memory_mb, disk_gb,
                    key_pair_id, security_group_id, user_data, default_password,
                    tags_json, port_mappings_json, network_mode, bridge_name, mac_address,
                    private_ip, static_ip, disk_path, seed_iso_path,
                    qmp_socket_path, serial_socket_path, serial_log_path,
                    pid, error_message, created_at, updated_at, launched_at
                ) VALUES (
                    ?, ?, 'stopped', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, NULL, NULL, ?, ?, NULL
                )
                """,
                (
                    instance_id,
                    payload.name,
                    payload.image_id,
                    payload.instance_type,
                    vcpus,
                    memory_mb,
                    disk_gb,
                    payload.key_pair_id,
                    payload.security_group_id,
                    payload.user_data,
                    payload.default_password,
                    json.dumps(payload.tags),
                    json.dumps(port_mappings),
                    network_mode,
                    bridge_name,
                    mac_address,
                    initial_private_ip,
                    static_ip,
                    str(disk_path),
                    str(seed_iso_path),
                    str(qmp_socket_path),
                    str(serial_socket_path),
                    str(serial_log_path),
                    now,
                    now,
                ),
            )
    except Exception:
        shutil.rmtree(inst_dir, ignore_errors=True)
        raise

    if payload.auto_start:
        return await start_instance(instance_id)
    return get_instance(instance_id)  # type: ignore[return-value]


def _build_qemu_command(raw: dict[str, Any], img: dict[str, Any]) -> list[str]:
    qemu_bin = config.get_qemu_binary()
    if not qemu_bin:
        raise RuntimeError("qemu-system-x86_64 binary not found on host")

    cmd: list[str] = [
        qemu_bin,
        "-name",
        f"guest={raw['id']},debug-threads=on",
        "-machine",
        "pc",
        "-smp",
        str(raw["vcpus"]),
        "-m",
        str(raw["memory_mb"]),
    ]

    if config.has_kvm():
        cmd += ["-enable-kvm", "-cpu", "host"]
    else:
        cmd += ["-accel", "tcg", "-cpu", "max"]

    # Root disk (virtio-blk)
    cmd += [
        "-drive",
        f"file={raw['disk_path']},format=qcow2,if=virtio,cache=writeback",
    ]

    # Attach installer ISO or cloud-init NoCloud seed ISO
    if img["format"] == "iso":
        cmd += ["-cdrom", img["local_path"], "-boot", "order=dc"]
    elif raw.get("seed_iso_path") and Path(raw["seed_iso_path"]).is_file():
        cmd += [
            "-drive",
            f"file={raw['seed_iso_path']},format=raw,media=cdrom,readonly=on",
        ]

    # Networking: either virtual bridge (real host-routable internal IP) or user-mode SLIRP NAT
    mac = raw.get("mac_address")
    nic_device = f"virtio-net-pci,netdev=net0,mac={mac}" if mac else "virtio-net-pci,netdev=net0"
    network_mode = raw.get("network_mode") or "user"

    if network_mode == "bridge":
        helper = network.find_bridge_helper()
        if not helper:
            raise RuntimeError("qemu-bridge-helper not found on host")
        bridge = raw.get("bridge_name") or (network.get_default_bridge() or {}).get("name")
        if not bridge:
            raise RuntimeError("No allowed bridge configured for bridge networking")
        cmd += [
            "-netdev",
            f"bridge,id=net0,br={bridge},helper={helper}",
            "-device",
            nic_device,
        ]
    else:
        mappings = json.loads(raw.get("port_mappings_json") or "[]")
        netdev = "user,id=net0"
        for m in mappings:
            proto = m.get("protocol", "tcp")
            hp = int(m["host_port"])
            gp = int(m["guest_port"])
            netdev += f",hostfwd={proto}:127.0.0.1:{hp}-:{gp}"
        cmd += [
            "-netdev",
            netdev,
            "-device",
            nic_device,
        ]

    # QMP control socket
    cmd += ["-qmp", f"unix:{raw['qmp_socket_path']},server=on,wait=off"]

    # Interactive serial socket + persistent serial log
    cmd += [
        "-chardev",
        (
            f"socket,id=serial0,path={raw['serial_socket_path']},"
            f"server=on,wait=off,logfile={raw['serial_log_path']},logappend=on"
        ),
        "-serial",
        "chardev:serial0",
        "-display",
        "none",
        "-rtc",
        "base=utc",
    ]
    return cmd


async def start_instance(instance_id: str) -> dict[str, Any]:
    reconcile_instance(instance_id)
    raw = _get_instance_raw(instance_id)
    if not raw:
        raise KeyError(f"Instance '{instance_id}' not found")
    if raw["state"] == "terminated":
        raise ValueError("Cannot start a terminated instance")
    if raw["state"] == "running" and _is_pid_running(raw["pid"]):
        return get_instance(instance_id)  # type: ignore[return-value]

    with get_db() as conn:
        img = dict(conn.execute("SELECT * FROM images WHERE id = ?", (raw["image_id"],)).fetchone())

    # Remove stale Unix sockets before launch
    for sock_key in ("qmp_socket_path", "serial_socket_path"):
        sp = raw.get(sock_key)
        if sp and Path(sp).exists():
            try:
                Path(sp).unlink()
            except OSError:
                pass

    # Verify host ports are actually free before starting QEMU (only needed for user-mode port forwarding)
    if (raw.get("network_mode") or "user") == "user":
        mappings = json.loads(raw.get("port_mappings_json") or "[]")
        for m in mappings:
            hp = int(m["host_port"])
            if not config.is_port_free(hp):
                raise ValueError(
                    f"Configured host port {hp} (for guest port {m['guest_port']}) is currently in use on the host"
                )

    cmd = _build_qemu_command(raw, img)
    stderr_log_path = Path(raw["disk_path"]).parent / "qemu-stderr.log"

    with open(stderr_log_path, "wb") as err_fh:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err_fh,
            start_new_session=True,
        )

    # Give QEMU a short window to fail fast if options/KVM/ports are invalid
    await asyncio.sleep(0.35)
    rc = proc.poll()
    if rc is not None:
        err_text = stderr_log_path.read_text(encoding="utf-8", errors="ignore").strip()
        with get_db() as conn:
            conn.execute(
                """
                UPDATE instances
                SET state = 'error', pid = NULL, error_message = ?, updated_at = ?
                WHERE id = ?
                """,
                (err_text or f"QEMU exited immediately with code {rc}", utc_now(), instance_id),
            )
        raise RuntimeError(f"QEMU failed to start (exit {rc}): {err_text}")

    now = utc_now()
    with get_db() as conn:
        conn.execute(
            """
            UPDATE instances
            SET state = 'running', pid = ?, error_message = NULL,
                updated_at = ?, launched_at = ?
            WHERE id = ?
            """,
            (proc.pid, now, now, instance_id),
        )

    return get_instance(instance_id)  # type: ignore[return-value]


async def stop_instance(instance_id: str, force: bool = False, timeout: float = 12.0) -> dict[str, Any]:
    reconcile_instance(instance_id)
    raw = _get_instance_raw(instance_id)
    if not raw:
        raise KeyError(f"Instance '{instance_id}' not found")
    if raw["state"] == "terminated":
        raise ValueError("Cannot stop a terminated instance")

    pid = raw.get("pid")
    if not pid or not _is_pid_running(pid):
        with get_db() as conn:
            conn.execute(
                "UPDATE instances SET state = 'stopped', pid = NULL, updated_at = ? WHERE id = ?",
                (utc_now(), instance_id),
            )
        return get_instance(instance_id)  # type: ignore[return-value]

    with get_db() as conn:
        conn.execute(
            "UPDATE instances SET state = 'stopping', updated_at = ? WHERE id = ?",
            (utc_now(), instance_id),
        )

    qmp_path = raw.get("qmp_socket_path")
    if not force and qmp_path and Path(qmp_path).exists():
        # Try graceful ACPI powerdown first
        try:
            await send_qmp_command(qmp_path, "system_powerdown", timeout=3.0)
        except QMPError:
            pass

        # Wait for guest to power off gracefully
        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            if not _is_pid_running(pid):
                break
            await asyncio.sleep(0.3)

    # If still running (or force=True), ask QEMU to quit via QMP then SIGTERM/SIGKILL
    if _is_pid_running(pid):
        if qmp_path and Path(qmp_path).exists():
            try:
                await send_qmp_command(qmp_path, "quit", timeout=2.0)
                await asyncio.sleep(0.4)
            except QMPError:
                pass

    if _is_pid_running(pid):
        try:
            os.kill(pid, signal.SIGTERM)
            for _ in range(10):
                if not _is_pid_running(pid):
                    break
                await asyncio.sleep(0.2)
        except ProcessLookupError:
            pass

    if _is_pid_running(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    with get_db() as conn:
        conn.execute(
            "UPDATE instances SET state = 'stopped', pid = NULL, updated_at = ? WHERE id = ?",
            (utc_now(), instance_id),
        )
    return get_instance(instance_id)  # type: ignore[return-value]


async def reboot_instance(instance_id: str) -> dict[str, Any]:
    reconcile_instance(instance_id)
    raw = _get_instance_raw(instance_id)
    if not raw:
        raise KeyError(f"Instance '{instance_id}' not found")
    if raw["state"] != "running" or not _is_pid_running(raw["pid"]):
        raise ValueError("Instance must be running to reboot")

    qmp_path = raw.get("qmp_socket_path")
    if qmp_path and Path(qmp_path).exists():
        await send_qmp_command(qmp_path, "system_reset", timeout=5.0)
        with get_db() as conn:
            conn.execute(
                "UPDATE instances SET updated_at = ? WHERE id = ?",
                (utc_now(), instance_id),
            )
        return get_instance(instance_id)  # type: ignore[return-value]

    await stop_instance(instance_id, force=False)
    return await start_instance(instance_id)


def update_instance(instance_id: str, payload: InstanceUpdate) -> dict[str, Any]:
    reconcile_instance(instance_id)
    raw = _get_instance_raw(instance_id)
    if not raw:
        raise KeyError(f"Instance '{instance_id}' not found")
    if raw["state"] == "terminated":
        raise ValueError("Cannot update a terminated instance")

    # Hardware/network/cloud-init changes require the instance to be stopped (just like AWS EC2)
    hardware_fields_touched = any(
        [
            payload.instance_type is not None,
            payload.vcpus is not None,
            payload.memory_mb is not None,
            payload.disk_gb is not None,
            payload.security_group_id is not None,
            payload.network_mode is not None,
            payload.bridge_name is not None,
            payload.static_ip is not None,
            payload.port_mappings is not None,
            payload.user_data is not None,
            payload.default_password is not None,
        ]
    )
    if hardware_fields_touched and raw["state"] != "stopped":
        raise ValueError(
            "Stop the instance before modifying CPU, memory, disk size, network mode, IP, ports, security group, or user data."
        )

    new_name = payload.name if payload.name is not None else raw["name"]
    new_tags = payload.tags if payload.tags is not None else json.loads(raw["tags_json"] or "{}")

    new_instance_type = raw["instance_type"]
    new_vcpus = raw["vcpus"]
    new_memory_mb = raw["memory_mb"]
    new_disk_gb = raw["disk_gb"]
    new_sg_id = raw["security_group_id"]
    new_network_mode = raw.get("network_mode") or "user"
    new_bridge_name = raw.get("bridge_name")
    new_mac = raw.get("mac_address") or network.generate_mac_address(_get_used_macs(exclude_instance_id=instance_id))
    new_static_ip = raw.get("static_ip")
    new_private_ip = raw.get("private_ip")
    new_ports = json.loads(raw["port_mappings_json"] or "[]")
    new_user_data = raw["user_data"]
    new_password = raw["default_password"]
    seed_needs_regen = False

    if payload.instance_type is not None:
        new_instance_type = payload.instance_type
        if payload.instance_type in config.INSTANCE_TYPES:
            preset = config.INSTANCE_TYPES[payload.instance_type]
            if payload.vcpus is None:
                new_vcpus = preset["vcpus"]
            if payload.memory_mb is None:
                new_memory_mb = preset["memory_mb"]

    if payload.vcpus is not None:
        new_vcpus = payload.vcpus
    if payload.memory_mb is not None:
        new_memory_mb = payload.memory_mb

    if payload.disk_gb is not None and payload.disk_gb != raw["disk_gb"]:
        if payload.disk_gb < raw["disk_gb"]:
            raise ValueError(
                f"Shrinking root disk from {raw['disk_gb']} GB to {payload.disk_gb} GB is not supported"
            )
        _resize_instance_disk(Path(raw["disk_path"]), payload.disk_gb)
        new_disk_gb = payload.disk_gb

    network_changed = (
        payload.network_mode is not None
        or payload.bridge_name is not None
        or payload.static_ip is not None
    )
    if network_changed:
        req_mode = payload.network_mode or new_network_mode
        req_bridge = payload.bridge_name if payload.bridge_name is not None else new_bridge_name
        req_static = payload.static_ip if payload.static_ip is not None else new_static_ip
        new_network_mode, new_bridge_name, new_static_ip, _, _ = _resolve_network_config(
            requested_mode=req_mode,
            requested_bridge=req_bridge,
            requested_static_ip=req_static,
            exclude_instance_id=instance_id,
        )
        if new_network_mode == "bridge":
            new_ports = []
            new_private_ip = new_static_ip
        else:
            new_private_ip = "10.0.2.15"
            if not new_ports:
                new_ports = _resolve_port_mappings(
                    security_group_id=new_sg_id,
                    extra_ports=[],
                    exclude_instance_id=instance_id,
                )
        seed_needs_regen = True

    if payload.port_mappings is not None and new_network_mode == "user":
        new_ports = _resolve_port_mappings(
            security_group_id=None,
            extra_ports=payload.port_mappings,
            exclude_instance_id=instance_id,
        )
    elif payload.security_group_id is not None and payload.security_group_id != raw["security_group_id"]:
        with get_db() as conn:
            sg = conn.execute(
                "SELECT id FROM security_groups WHERE id = ?", (payload.security_group_id,)
            ).fetchone()
            if not sg:
                raise KeyError(f"Security group '{payload.security_group_id}' not found")
        new_sg_id = payload.security_group_id
        if new_network_mode == "user":
            new_ports = _resolve_port_mappings(
                security_group_id=new_sg_id,
                extra_ports=[],
                exclude_instance_id=instance_id,
            )

    if payload.user_data is not None:
        new_user_data = payload.user_data
        seed_needs_regen = True
    if payload.default_password is not None:
        new_password = payload.default_password
        seed_needs_regen = True
    if payload.name is not None and raw["state"] == "stopped":
        seed_needs_regen = True

    with get_db() as conn:
        conn.execute(
            """
            UPDATE instances
            SET name = ?, instance_type = ?, vcpus = ?, memory_mb = ?, disk_gb = ?,
                security_group_id = ?, network_mode = ?, bridge_name = ?, mac_address = ?,
                private_ip = ?, static_ip = ?, port_mappings_json = ?, user_data = ?,
                default_password = ?, tags_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_name,
                new_instance_type,
                new_vcpus,
                new_memory_mb,
                new_disk_gb,
                new_sg_id,
                new_network_mode,
                new_bridge_name,
                new_mac,
                new_private_ip,
                new_static_ip,
                json.dumps(new_ports),
                new_user_data,
                new_password,
                json.dumps(new_tags),
                utc_now(),
                instance_id,
            ),
        )

    if seed_needs_regen:
        updated_raw = _get_instance_raw(instance_id)
        if updated_raw:
            _regenerate_seed_iso(updated_raw)

    return get_instance(instance_id)  # type: ignore[return-value]


async def terminate_instance(instance_id: str, purge: bool = False) -> dict[str, Any] | None:
    raw = _get_instance_raw(instance_id)
    if not raw:
        raise KeyError(f"Instance '{instance_id}' not found")

    if raw["state"] != "terminated":
        await stop_instance(instance_id, force=True)

    # Remove disk, cloud-init ISO, sockets, and logs
    inst_dir = config.INSTANCES_DIR / instance_id
    if inst_dir.exists():
        shutil.rmtree(inst_dir, ignore_errors=True)

    with get_db() as conn:
        if purge:
            conn.execute("DELETE FROM instances WHERE id = ?", (instance_id,))
            return None
        conn.execute(
            """
            UPDATE instances
            SET state = 'terminated', pid = NULL, port_mappings_json = '[]',
                updated_at = ?
            WHERE id = ?
            """,
            (utc_now(), instance_id),
        )
    return get_instance(instance_id)


def get_serial_logs(instance_id: str, max_bytes: int = 65536) -> str:
    raw = _get_instance_raw(instance_id)
    if not raw:
        raise KeyError(f"Instance '{instance_id}' not found")
    log_path = raw.get("serial_log_path")
    if not log_path or not Path(log_path).is_file():
        return ""
    p = Path(log_path)
    size = p.stat().st_size
    with open(p, "rb") as fh:
        if size > max_bytes:
            fh.seek(size - max_bytes)
        data = fh.read()
    return data.decode("utf-8", errors="replace")


def get_serial_socket_path(instance_id: str) -> Path | None:
    raw = _get_instance_raw(instance_id)
    if not raw:
        raise KeyError(f"Instance '{instance_id}' not found")
    sp = raw.get("serial_socket_path")
    if not sp:
        return None
    p = Path(sp)
    return p if p.exists() else None
