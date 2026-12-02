from __future__ import annotations

import ipaddress
import json
import os
import random
import shutil
import subprocess
from pathlib import Path
from typing import Any

HELPER_CANDIDATES = [
    "/run/wrappers/bin/qemu-bridge-helper",
    "/usr/lib/qemu/qemu-bridge-helper",
    "/usr/libexec/qemu-bridge-helper",
    "/usr/lib/x86_64-linux-gnu/qemu-bridge-helper",
]


def find_bridge_helper() -> str | None:
    for candidate in HELPER_CANDIDATES:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("qemu-bridge-helper")


def _parse_bridge_conf(path: Path, seen: set[Path] | None = None) -> list[str]:
    if seen is None:
        seen = set()
    try:
        resolved = path.resolve()
    except OSError:
        return []
    if resolved in seen or not resolved.is_file():
        return []
    seen.add(resolved)

    allowed: list[str] = []
    try:
        for raw_line in resolved.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "allow":
                allowed.append(parts[1])
            elif len(parts) >= 2 and parts[0] == "include":
                inc_path = Path(parts[1])
                if not inc_path.is_absolute():
                    inc_path = resolved.parent / inc_path
                allowed.extend(_parse_bridge_conf(inc_path, seen))
    except OSError:
        pass
    return allowed


def get_bridge_details(bridge_name: str) -> dict[str, Any] | None:
    """Inspect a Linux bridge interface using `ip -j -4 addr show dev <name>`."""
    ip_bin = shutil.which("ip")
    if not ip_bin:
        return None
    try:
        out = subprocess.check_output(
            [ip_bin, "-j", "-4", "addr", "show", "dev", bridge_name],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
        data = json.loads(out)
        if not data:
            return None
        iface = data[0]
        addr_info = iface.get("addr_info") or []
        ipv4 = next((a for a in addr_info if a.get("family") == "inet"), None)
        if not ipv4:
            return {
                "name": bridge_name,
                "gateway": None,
                "prefixlen": None,
                "cidr": None,
                "operstate": iface.get("operstate", "UNKNOWN"),
            }
        gw = ipv4["local"]
        prefix = int(ipv4["prefixlen"])
        net = ipaddress.IPv4Interface(f"{gw}/{prefix}").network
        return {
            "name": bridge_name,
            "gateway": gw,
            "prefixlen": prefix,
            "cidr": str(net),
            "operstate": iface.get("operstate", "UNKNOWN"),
        }
    except Exception:
        return None


def get_available_bridges() -> list[dict[str, Any]]:
    """Return bridges allowed by /etc/qemu/bridge.conf that exist on the host."""
    if not find_bridge_helper():
        return []

    allowed = _parse_bridge_conf(Path("/etc/qemu/bridge.conf"))
    if not allowed:
        return []

    bridge_names: list[str] = []
    if "all" in allowed:
        # Discover all Linux bridges via /sys/class/net/*/bridge
        net_root = Path("/sys/class/net")
        if net_root.is_dir():
            for entry in sorted(net_root.iterdir()):
                if (entry / "bridge").is_dir():
                    bridge_names.append(entry.name)
    else:
        for name in allowed:
            if name not in bridge_names:
                bridge_names.append(name)

    bridges: list[dict[str, Any]] = []
    for name in bridge_names:
        details = get_bridge_details(name)
        if details:
            bridges.append(details)
    return bridges


def get_default_bridge() -> dict[str, Any] | None:
    bridges = get_available_bridges()
    if not bridges:
        return None
    # Prefer virbr0 if available
    for br in bridges:
        if br["name"] == "virbr0":
            return br
    return bridges[0]


def generate_mac_address(existing_macs: set[str] | None = None) -> str:
    """Generate a valid locally-administered QEMU/KVM MAC address (52:54:00:xx:xx:xx)."""
    existing = {m.lower() for m in (existing_macs or set())}
    for _ in range(100):
        octets = [0x52, 0x54, 0x00, random.randint(0, 255), random.randint(0, 255), random.randint(0, 255)]
        mac = ":".join(f"{b:02x}" for b in octets)
        if mac not in existing:
            return mac
    raise RuntimeError("Failed to generate unique MAC address")


def validate_static_ip_for_bridge(static_ip: str, bridge_name: str) -> tuple[str, int, str]:
    """Validate that static_ip belongs to the bridge's subnet and is not the gateway/network/broadcast.

    Returns (clean_ip, prefixlen, gateway).
    """
    details = get_bridge_details(bridge_name)
    if not details or not details.get("cidr") or not details.get("gateway"):
        raise ValueError(f"Bridge '{bridge_name}' does not have an IPv4 subnet configured")

    try:
        ip_obj = ipaddress.IPv4Address(static_ip.strip())
    except ipaddress.AddressValueError as exc:
        raise ValueError(f"Invalid IPv4 address: '{static_ip}'") from exc

    net = ipaddress.IPv4Network(details["cidr"], strict=False)
    gw = ipaddress.IPv4Address(details["gateway"])

    if ip_obj not in net:
        raise ValueError(f"Static IP {ip_obj} is outside bridge '{bridge_name}' subnet {net}")
    if ip_obj in (net.network_address, net.broadcast_address, gw):
        raise ValueError(f"Static IP {ip_obj} is reserved (network, broadcast, or gateway {gw})")

    return str(ip_obj), int(details["prefixlen"]), str(gw)


def discover_ip_for_mac(mac_address: str | None, bridge_name: str | None = None) -> str | None:
    """Discover a guest VM's live IPv4 address from libvirt dnsmasq leases, ip neigh, or /proc/net/arp."""
    if not mac_address:
        return None
    target_mac = mac_address.strip().lower()

    # 1. Libvirt dnsmasq lease status file (fast & authoritative for virbr* DHCP)
    if bridge_name:
        lease_file = Path(f"/var/lib/libvirt/dnsmasq/{bridge_name}.status")
        if lease_file.is_file():
            try:
                leases = json.loads(lease_file.read_text(encoding="utf-8", errors="ignore") or "[]")
                # Prefer the latest matching lease
                matched = [
                    item
                    for item in leases
                    if str(item.get("mac-address", "")).lower() == target_mac and item.get("ip-address")
                ]
                if matched:
                    matched.sort(key=lambda x: x.get("expiry-time", 0), reverse=True)
                    return str(matched[0]["ip-address"])
            except Exception:
                pass

    # 2. Kernel neighbor table (`ip -j neigh show`)
    ip_bin = shutil.which("ip")
    if ip_bin:
        cmd = [ip_bin, "-j", "-4", "neigh", "show"]
        if bridge_name:
            cmd += ["dev", bridge_name]
        try:
            out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=2)
            entries = json.loads(out)
            for entry in entries:
                if str(entry.get("lladdr", "")).lower() == target_mac:
                    states = entry.get("state") or []
                    if "FAILED" not in states and entry.get("dst"):
                        return str(entry["dst"])
        except Exception:
            pass

    # 3. Fallback: /proc/net/arp
    arp_path = Path("/proc/net/arp")
    if arp_path.is_file():
        try:
            for line in arp_path.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 6:
                    ip_addr, _hw, flags, hw_addr, _mask, dev = parts[:6]
                    if hw_addr.lower() == target_mac and flags != "0x0":
                        if not bridge_name or dev == bridge_name:
                            return ip_addr
        except Exception:
            pass

    return None
