from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import pycdlib
import yaml


def _sanitize_hostname(name: str, fallback: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9-]+", "-", name.strip().lower()).strip("-")
    if not cleaned:
        return fallback
    return cleaned[:63]


def build_meta_data(
    instance_id: str,
    name: str,
    public_key: str | None = None,
) -> str:
    hostname = _sanitize_hostname(name, instance_id)
    meta: dict[str, Any] = {
        "instance-id": instance_id,
        "local-hostname": hostname,
    }
    if public_key and public_key.strip():
        # CirrOS & EC2-style NoCloud consumers inspect public-keys in meta-data
        meta["public-keys"] = [public_key.strip()]
    return yaml.safe_dump(meta, sort_keys=False)


def build_user_data(
    name: str,
    default_user: str = "ubuntu",
    public_key: str | None = None,
    default_password: str = "",
    raw_user_data: str = "",
) -> str:
    """Build a NoCloud user-data payload merging SSH key, optional password, and custom user-data."""
    raw = (raw_user_data or "").strip()

    # If the user passed a full #cloud-config document, merge our access settings carefully
    if raw.startswith("#cloud-config"):
        try:
            parsed = yaml.safe_load(raw) or {}
            if not isinstance(parsed, dict):
                parsed = {}
        except yaml.YAMLError:
            return raw + "\n"
        cfg: dict[str, Any] = parsed
    else:
        cfg = {}

    if public_key and public_key.strip():
        key = public_key.strip()
        existing_keys = list(cfg.get("ssh_authorized_keys") or [])
        if key not in existing_keys:
            existing_keys.append(key)
        cfg["ssh_authorized_keys"] = existing_keys

        # Ensure the default cloud user also gets the SSH key
        if "users" not in cfg:
            cfg["users"] = [
                "default",
                {
                    "name": default_user,
                    "sudo": "ALL=(ALL) NOPASSWD:ALL",
                    "groups": "sudo,wheel,adm",
                    "shell": "/bin/sh",
                    "ssh_authorized_keys": [key],
                },
            ]

    if default_password:
        cfg["ssh_pwauth"] = True
        chpasswd = dict(cfg.get("chpasswd") or {})
        chpasswd["expire"] = False
        pw_list = list(chpasswd.get("list") or [])
        entry = f"{default_user}:{default_password}"
        if entry not in pw_list:
            pw_list.append(entry)
        chpasswd["list"] = pw_list
        cfg["chpasswd"] = chpasswd

    # If the user supplied a shell script (non-#cloud-config), run it via write_files + runcmd
    if raw and not raw.startswith("#cloud-config"):
        script_content = raw if raw.startswith("#!") else f"#!/bin/sh\n{raw}\n"
        write_files = list(cfg.get("write_files") or [])
        write_files.append(
            {
                "path": "/var/lib/cloud/scripts/local-cloud-userdata.sh",
                "permissions": "0755",
                "content": script_content,
            }
        )
        cfg["write_files"] = write_files
        runcmd = list(cfg.get("runcmd") or [])
        runcmd.append(["/var/lib/cloud/scripts/local-cloud-userdata.sh"])
        cfg["runcmd"] = runcmd

    # Always make sure hostname is set cleanly
    cfg.setdefault("hostname", _sanitize_hostname(name, "local-ec2"))
    cfg.setdefault("manage_etc_hosts", True)

    return "#cloud-config\n" + yaml.safe_dump(cfg, sort_keys=False)


def build_network_config(
    mac_address: str,
    static_ip: str,
    prefixlen: int,
    gateway: str,
) -> str:
    """Build cloud-init NoCloud network-config v2 for a static IP on the bridge subnet."""
    net_cfg = {
        "version": 2,
        "ethernets": {
            "eth0": {
                "match": {"macaddress": mac_address.lower()},
                "dhcp4": False,
                "addresses": [f"{static_ip}/{prefixlen}"],
                "gateway4": gateway,
                "routes": [{"to": "default", "via": gateway}],
                "nameservers": {"addresses": [gateway, "1.1.1.1"]},
            }
        },
    }
    return yaml.safe_dump(net_cfg, sort_keys=False)


def create_seed_iso(
    output_path: Path,
    instance_id: str,
    name: str,
    default_user: str = "ubuntu",
    public_key: str | None = None,
    default_password: str = "",
    raw_user_data: str = "",
    mac_address: str | None = None,
    static_ip: str | None = None,
    prefixlen: int | None = None,
    gateway: str | None = None,
) -> Path:
    """Create a NoCloud cloud-init seed ISO (volume label 'cidata')."""
    meta_bytes = build_meta_data(instance_id, name, public_key).encode("utf-8")
    user_bytes = build_user_data(
        name=name,
        default_user=default_user,
        public_key=public_key,
        default_password=default_password,
        raw_user_data=raw_user_data,
    ).encode("utf-8")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    iso = pycdlib.PyCdlib()
    # Cloud-init looks for volume label 'cidata' (or 'CIDATA')
    iso.new(
        interchange_level=3,
        joliet=3,
        rock_ridge="1.09",
        vol_ident="cidata",
    )
    iso.add_fp(
        io.BytesIO(meta_bytes),
        len(meta_bytes),
        "/METADATA.;1",
        joliet_path="/meta-data",
        rr_name="meta-data",
    )
    iso.add_fp(
        io.BytesIO(user_bytes),
        len(user_bytes),
        "/USERDATA.;1",
        joliet_path="/user-data",
        rr_name="user-data",
    )
    if static_ip and mac_address and prefixlen and gateway:
        net_bytes = build_network_config(mac_address, static_ip, prefixlen, gateway).encode("utf-8")
        iso.add_fp(
            io.BytesIO(net_bytes),
            len(net_bytes),
            "/NETCFG.;1",
            joliet_path="/network-config",
            rr_name="network-config",
        )
    iso.write(str(output_path))
    iso.close()
    return output_path
