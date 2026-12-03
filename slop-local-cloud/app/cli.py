from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import click
import httpx


DEFAULT_ENDPOINT = "http://127.0.0.1:8000"


class ApiClient:
    """Thin HTTP client for the LocalCloud EC2 FastAPI API."""

    def __init__(self, endpoint: str, http_client: httpx.Client | None = None) -> None:
        self.endpoint = endpoint.rstrip("/")
        self._external_client = http_client is not None
        self._client = http_client or httpx.Client(
            base_url=self.endpoint,
            timeout=httpx.Timeout(60.0, connect=10.0),
        )

    def close(self) -> None:
        if not self._external_client:
            self._client.close()

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            resp = self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise click.ClickException(
                f"Failed to connect to LocalCloud API at {self.endpoint}: {exc}"
            ) from exc

        if resp.status_code >= 400:
            detail: Any = resp.text.strip()
            try:
                body = resp.json()
                if isinstance(body, dict) and "detail" in body:
                    detail = body["detail"]
            except Exception:
                pass
            raise click.ClickException(f"API error ({resp.status_code}): {detail}")

        if not resp.content:
            return None
        return resp.json()


class CliContext:
    def __init__(self, endpoint: str, as_json: bool, http_client: httpx.Client | None = None) -> None:
        self.endpoint = endpoint
        self.as_json = as_json
        self.api = ApiClient(endpoint, http_client=http_client)


pass_ctx = click.make_pass_decorator(CliContext)


def _echo_json(data: Any) -> None:
    click.echo(json.dumps(data, indent=2))


def _format_bytes(num: int) -> str:
    if not num:
        return "--"
    val = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{num} B"


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    if not rows:
        click.echo("(none)")
        return
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    click.echo(fmt.format(*headers))
    click.echo(fmt.format(*["-" * w for w in widths]))
    for row in rows:
        click.echo(fmt.format(*row))


def _parse_tags(tag_items: tuple[str, ...]) -> dict[str, str]:
    tags: dict[str, str] = {}
    for item in tag_items:
        if "=" not in item:
            raise click.BadParameter(f"Tag '{item}' must be in KEY=VALUE format")
        k, v = item.split("=", 1)
        k = k.strip()
        if not k:
            raise click.BadParameter(f"Tag key cannot be empty in '{item}'")
        tags[k] = v.strip()
    return tags


def _parse_rule(spec: str) -> dict[str, Any]:
    """Parse a security group rule string:
    - 'tcp:22'
    - 'tcp:22:SSH'
    - 'tcp:8080:18080:App HTTP'
    """
    parts = spec.split(":", 3)
    if len(parts) < 2:
        raise click.BadParameter(
            f"Invalid rule '{spec}'. Expected proto:guest_port[:description] or proto:guest_port:host_port[:description]"
        )
    proto = parts[0].strip().lower()
    if proto not in ("tcp", "udp"):
        raise click.BadParameter(f"Invalid protocol '{proto}' in rule '{spec}' (must be tcp or udp)")
    try:
        guest_port = int(parts[1])
    except ValueError as exc:
        raise click.BadParameter(f"Invalid guest_port '{parts[1]}' in rule '{spec}'") from exc

    host_port: int | None = None
    description = ""
    if len(parts) == 3:
        if parts[2].isdigit():
            host_port = int(parts[2])
        else:
            description = parts[2].strip()
    elif len(parts) == 4:
        if parts[2].strip():
            try:
                host_port = int(parts[2])
            except ValueError as exc:
                raise click.BadParameter(f"Invalid host_port '{parts[2]}' in rule '{spec}'") from exc
        description = parts[3].strip()

    return {
        "protocol": proto,
        "guest_port": guest_port,
        "host_port": host_port,
        "description": description,
    }


def _resolve_key_pair_id(api: ApiClient, key_ref: str | None) -> str | None:
    if not key_ref:
        return None
    if key_ref.startswith("key-"):
        return key_ref
    keys = api.request("GET", "/api/key-pairs")
    for k in keys:
        if k["name"] == key_ref or k["id"] == key_ref:
            return k["id"]
    raise click.ClickException(f"Key pair '{key_ref}' not found")


def _resolve_sg_id(api: ApiClient, sg_ref: str | None) -> str | None:
    if not sg_ref:
        return None
    if sg_ref.startswith("sg-"):
        return sg_ref
    sgs = api.request("GET", "/api/security-groups")
    for s in sgs:
        if s["name"] == sg_ref or s["id"] == sg_ref:
            return s["id"]
    raise click.ClickException(f"Security group '{sg_ref}' not found")


def _wait_for_instance_ip(api: ApiClient, instance_id: str, timeout: int, quiet: bool = False) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    inst = api.request("GET", f"/api/instances/{instance_id}")
    while time.monotonic() < deadline:
        if inst.get("private_ip"):
            return inst
        if not quiet:
            click.echo(".", nl=False, err=True)
        time.sleep(1.0)
        inst = api.request("GET", f"/api/instances/{instance_id}")
    if not quiet:
        click.echo("", err=True)
        click.echo(
            f"Warning: timed out after {timeout}s waiting for DHCP IP on {instance_id}",
            err=True,
        )
    return inst


# ---------------- Root CLI Group ----------------


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "-e",
    "--endpoint",
    envvar="LOCAL_CLOUD_ENDPOINT",
    default=DEFAULT_ENDPOINT,
    show_default=True,
    help="Base URL of the LocalCloud EC2 API.",
)
@click.option(
    "-j",
    "--json",
    "as_json",
    is_flag=True,
    default=False,
    help="Output raw JSON for scripting and jq pipelines.",
)
@click.pass_context
def cli(ctx: click.Context, endpoint: str, as_json: bool) -> None:
    """LocalCloud EC2 CLI — manage local QEMU/KVM VMs, AMIs, keys, and security groups."""
    # Allow tests to inject an existing httpx.Client via ctx.obj
    injected_client = ctx.obj if isinstance(ctx.obj, httpx.Client) else None
    cli_ctx = CliContext(endpoint=endpoint, as_json=as_json, http_client=injected_client)
    ctx.obj = cli_ctx
    ctx.call_on_close(cli_ctx.api.close)


# ---------------- System Group ----------------


@cli.group()
def system() -> None:
    """Inspect host virtualization capabilities and cluster stats."""


@system.command("info")
@pass_ctx
def system_info(ctx: CliContext) -> None:
    """Show host CPU, RAM, disk, KVM, bridge networking, and resource counts."""
    data = ctx.api.request("GET", "/api/system/info")
    if ctx.as_json:
        _echo_json(data)
        return

    host = data["host"]
    counts = data["counts"]
    alloc = data["running_allocation"]

    click.echo("Host Capabilities:")
    click.echo(f"  QEMU         : {host.get('qemu_version')}")
    click.echo(f"  KVM          : {'enabled (/dev/kvm)' if host.get('kvm_available') else 'disabled (TCG fallback)'}")
    click.echo(f"  CPUs / RAM   : {host.get('cpu_count')} cores / {host.get('memory_total_mb')} MiB total ({host.get('memory_available_mb')} MiB avail)")
    click.echo(f"  Disk Free    : {host.get('disk_free_gb')} GB ({host.get('data_dir')})")
    bridges = host.get("bridges") or []
    br_str = ", ".join(f"{b['name']} ({b.get('cidr') or 'no IPv4'})" for b in bridges) or "none (user NAT)"
    click.echo(f"  Bridges      : {br_str}")
    click.echo(f"  Default Net  : {host.get('default_network_mode')}")
    click.echo("")
    click.echo("Resources:")
    click.echo(
        f"  Instances    : {counts['running']} running, {counts['stopped']} stopped ({counts['total_active']} active)"
    )
    click.echo(f"  Allocated    : {alloc['vcpus']} vCPU, {alloc['memory_mb']} MiB RAM (running)")
    click.echo(f"  Images       : {counts['images_available']} available")
    click.echo(f"  Key Pairs    : {counts['key_pairs']}")
    click.echo(f"  Sec. Groups  : {counts['security_groups']}")
    click.echo("")
    click.echo("Instance Types:")
    rows = [
        [t["name"], str(t["vcpus"]), f"{t['memory_mb']} MiB", f"{t['default_disk_gb']} GB", t["description"]]
        for t in data.get("instance_types", [])
    ]
    _print_table(["TYPE", "VCPUS", "RAM", "DISK", "DESCRIPTION"], rows)


# ---------------- Images / AMIs Group ----------------


@cli.group(name="images")
def images() -> None:
    """Manage AMIs / cloud base images."""


@images.command("list")
@pass_ctx
def images_list(ctx: CliContext) -> None:
    """List all registered and built-in AMIs."""
    items = ctx.api.request("GET", "/api/images")
    if ctx.as_json:
        _echo_json(items)
        return
    rows = []
    for img in items:
        status = img["status"]
        if status == "downloading":
            status = f"downloading ({img['download_progress']}%)"
        rows.append(
            [
                img["id"],
                img["name"],
                img["format"],
                img["default_user"],
                _format_bytes(img["size_bytes"]),
                status,
            ]
        )
    _print_table(["IMAGE ID", "NAME", "FORMAT", "USER", "SIZE", "STATUS"], rows)


@images.command("show")
@click.argument("image_id")
@pass_ctx
def images_show(ctx: CliContext, image_id: str) -> None:
    """Show detailed metadata for an AMI."""
    img = ctx.api.request("GET", f"/api/images/{image_id}")
    if ctx.as_json:
        _echo_json(img)
        return
    for key in (
        "id",
        "name",
        "description",
        "os_type",
        "default_user",
        "format",
        "status",
        "download_progress",
        "size_bytes",
        "source_url",
        "local_path",
        "error_message",
        "created_at",
    ):
        val = img.get(key)
        if key == "size_bytes":
            val = f"{val} ({_format_bytes(val)})"
        click.echo(f"{key:18}: {val}")


@images.command("download")
@click.argument("image_id")
@click.option("--wait/--no-wait", default=True, show_default=True, help="Wait and show progress until download finishes.")
@pass_ctx
def images_download(ctx: CliContext, image_id: str, wait: bool) -> None:
    """Download a catalog or URL-registered AMI."""
    img = ctx.api.request("POST", f"/api/images/{image_id}/download")
    if wait:
        last_pct = -1
        while img["status"] == "downloading":
            pct = img.get("download_progress", 0)
            if not ctx.as_json and pct != last_pct:
                last_pct = pct
                click.echo(
                    f"\rDownloading {image_id}: {pct}% ({_format_bytes(img.get('size_bytes', 0))})   ",
                    nl=False,
                    err=True,
                )
            time.sleep(0.5)
            img = ctx.api.request("GET", f"/api/images/{image_id}")
        if not ctx.as_json and last_pct != -1:
            click.echo("", err=True)
        if img["status"] == "error":
            raise click.ClickException(f"Download failed: {img.get('error_message')}")

    if ctx.as_json:
        _echo_json(img)
    else:
        click.echo(f"Image {img['id']} ({img['name']}): {img['status']} ({_format_bytes(img['size_bytes'])})")


@images.command("add-url")
@click.option("--name", required=True, help="Display name for the image.")
@click.option("--url", "source_url", required=True, help="Direct download URL (.qcow2, .img, .iso).")
@click.option("--format", "fmt", type=click.Choice(["qcow2", "raw", "iso"]), default="qcow2", show_default=True)
@click.option("--user", "default_user", default="ubuntu", show_default=True, help="Default SSH username.")
@click.option("--os-type", default="linux", show_default=True)
@click.option("--description", default="")
@click.option("--download", is_flag=True, default=False, help="Start downloading immediately.")
@click.option("--wait/--no-wait", default=True, show_default=True, help="Wait if --download is set.")
@pass_ctx
def images_add_url(
    ctx: CliContext,
    name: str,
    source_url: str,
    fmt: str,
    default_user: str,
    os_type: str,
    description: str,
    download: bool,
    wait: bool,
) -> None:
    """Register a downloadable cloud image URL."""
    img = ctx.api.request(
        "POST",
        "/api/images/url",
        json={
            "name": name,
            "source_url": source_url,
            "format": fmt,
            "default_user": default_user,
            "os_type": os_type,
            "description": description,
        },
    )
    if download:
        ctx_click = click.get_current_context()
        ctx_click.invoke(images_download, image_id=img["id"], wait=wait)
        return
    if ctx.as_json:
        _echo_json(img)
    else:
        click.echo(f"Registered URL image {img['id']} ({img['name']}). Run: localcloud images download {img['id']}")


@images.command("add-local")
@click.option("--name", required=True, help="Display name for the image.")
@click.option("--path", "local_path", required=True, type=click.Path(exists=True, dir_okay=False, resolve_path=True))
@click.option("--format", "fmt", type=click.Choice(["qcow2", "raw", "iso"]), default="qcow2", show_default=True)
@click.option("--user", "default_user", default="ubuntu", show_default=True)
@click.option("--os-type", default="linux", show_default=True)
@click.option("--description", default="")
@pass_ctx
def images_add_local(
    ctx: CliContext,
    name: str,
    local_path: str,
    fmt: str,
    default_user: str,
    os_type: str,
    description: str,
) -> None:
    """Register an existing local .qcow2, .raw, or .iso file as an AMI."""
    img = ctx.api.request(
        "POST",
        "/api/images/local",
        json={
            "name": name,
            "local_path": local_path,
            "format": fmt,
            "default_user": default_user,
            "os_type": os_type,
            "description": description,
        },
    )
    if ctx.as_json:
        _echo_json(img)
    else:
        click.echo(f"Registered local image {img['id']} ({img['name']}) -> {img['local_path']}")


@images.command("delete")
@click.argument("image_id")
@pass_ctx
def images_delete(ctx: CliContext, image_id: str) -> None:
    """Delete an image (or remove downloaded file for built-in catalog AMIs)."""
    res = ctx.api.request("DELETE", f"/api/images/{image_id}")
    if ctx.as_json:
        _echo_json(res)
    else:
        click.echo(f"Deleted image {image_id}")


# ---------------- Key Pairs Group ----------------


@cli.group(name="keys")
def keys() -> None:
    """Manage SSH key pairs."""


@keys.command("list")
@pass_ctx
def keys_list(ctx: CliContext) -> None:
    """List SSH key pairs."""
    items = ctx.api.request("GET", "/api/key-pairs")
    if ctx.as_json:
        _echo_json(items)
        return
    rows = [[k["id"], k["name"], k["fingerprint"], k["created_at"]] for k in items]
    _print_table(["KEY ID", "NAME", "FINGERPRINT", "CREATED"], rows)


@keys.command("create")
@click.argument("name")
@click.option(
    "-o",
    "--output",
    type=click.Path(dir_okay=False, writable=True),
    default=None,
    help="Save generated private key to this .pem path (auto-chmods to 0400).",
)
@pass_ctx
def keys_create(ctx: CliContext, name: str, output: str | None) -> None:
    """Generate a new Ed25519 SSH key pair."""
    kp = ctx.api.request("POST", "/api/key-pairs", json={"name": name})
    if output:
        out_path = Path(output).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(kp["private_key"], encoding="utf-8")
        os.chmod(out_path, 0o400)

    if ctx.as_json:
        _echo_json(kp)
        return

    click.echo(f"Created key pair {kp['id']} ({kp['name']}) [{kp['fingerprint']}]")
    if output:
        click.echo(f"Private key saved to {output} (mode 0400)")
    else:
        click.echo("\nSave this private key now (shown once):\n")
        click.echo(kp["private_key"])


@keys.command("import")
@click.argument("name")
@click.option("--public-key", default=None, help="OpenSSH public key string.")
@click.option("--file", "key_file", type=click.Path(exists=True, dir_okay=False), default=None, help="Path to .pub file.")
@pass_ctx
def keys_import(ctx: CliContext, name: str, public_key: str | None, key_file: str | None) -> None:
    """Import an existing SSH public key."""
    if not public_key and not key_file:
        raise click.UsageError("Provide either --public-key or --file")
    pub = Path(key_file).read_text(encoding="utf-8").strip() if key_file else (public_key or "").strip()
    kp = ctx.api.request("POST", "/api/key-pairs/import", json={"name": name, "public_key": pub})
    if ctx.as_json:
        _echo_json(kp)
    else:
        click.echo(f"Imported key pair {kp['id']} ({kp['name']}) [{kp['fingerprint']}]")


@keys.command("delete")
@click.argument("key_ref")
@pass_ctx
def keys_delete(ctx: CliContext, key_ref: str) -> None:
    """Delete a key pair by ID or name."""
    key_id = _resolve_key_pair_id(ctx.api, key_ref)
    res = ctx.api.request("DELETE", f"/api/key-pairs/{key_id}")
    if ctx.as_json:
        _echo_json(res)
    else:
        click.echo(f"Deleted key pair {key_id}")


# ---------------- Security Groups Group ----------------


@cli.group(name="sg")
def sg() -> None:
    """Manage security groups (port forwarding rule profiles)."""


@sg.command("list")
@pass_ctx
def sg_list(ctx: CliContext) -> None:
    """List security groups."""
    items = ctx.api.request("GET", "/api/security-groups")
    if ctx.as_json:
        _echo_json(items)
        return
    rows = []
    for s in items:
        rules_str = ", ".join(
            f"{r['protocol']}/{r['guest_port']}" + (f"<-{r['host_port']}" if r.get("host_port") else "")
            for r in s.get("rules", [])
        ) or "(none)"
        rows.append([s["id"], s["name"], rules_str, s.get("description", "")])
    _print_table(["SG ID", "NAME", "RULES", "DESCRIPTION"], rows)


@sg.command("show")
@click.argument("sg_ref")
@pass_ctx
def sg_show(ctx: CliContext, sg_ref: str) -> None:
    """Show details and rules for a security group."""
    sg_id = _resolve_sg_id(ctx.api, sg_ref)
    s = ctx.api.request("GET", f"/api/security-groups/{sg_id}")
    if ctx.as_json:
        _echo_json(s)
        return
    click.echo(f"ID          : {s['id']}")
    click.echo(f"Name        : {s['name']}")
    click.echo(f"Description : {s['description']}")
    click.echo("Rules:")
    rows = [
        [r["protocol"].upper(), str(r["guest_port"]), str(r.get("host_port") or "auto"), r.get("description", "")]
        for r in s.get("rules", [])
    ]
    _print_table(["PROTO", "GUEST PORT", "HOST PORT", "DESCRIPTION"], rows)


@sg.command("create")
@click.argument("name")
@click.option("--description", default="")
@click.option(
    "--rule",
    "rules",
    multiple=True,
    help="Rule as proto:guest_port[:description] or proto:guest_port:host_port[:description]. Repeatable.",
)
@pass_ctx
def sg_create(ctx: CliContext, name: str, description: str, rules: tuple[str, ...]) -> None:
    """Create a security group."""
    parsed_rules = [_parse_rule(r) for r in rules]
    created = ctx.api.request(
        "POST",
        "/api/security-groups",
        json={"name": name, "description": description, "rules": parsed_rules},
    )
    if ctx.as_json:
        _echo_json(created)
    else:
        click.echo(f"Created security group {created['id']} ({created['name']}) with {len(created['rules'])} rule(s)")


@sg.command("update")
@click.argument("sg_ref")
@click.option("--name", default=None)
@click.option("--description", default=None)
@click.option("--rule", "rules", multiple=True, help="Replace all rules (repeatable).")
@pass_ctx
def sg_update(
    ctx: CliContext,
    sg_ref: str,
    name: str | None,
    description: str | None,
    rules: tuple[str, ...],
) -> None:
    """Update a security group's metadata or rules."""
    sg_id = _resolve_sg_id(ctx.api, sg_ref)
    payload: dict[str, Any] = {}
    if name is not None:
        payload["name"] = name
    if description is not None:
        payload["description"] = description
    if rules:
        payload["rules"] = [_parse_rule(r) for r in rules]
    updated = ctx.api.request("PATCH", f"/api/security-groups/{sg_id}", json=payload)
    if ctx.as_json:
        _echo_json(updated)
    else:
        click.echo(f"Updated security group {updated['id']} ({updated['name']})")


@sg.command("delete")
@click.argument("sg_ref")
@pass_ctx
def sg_delete(ctx: CliContext, sg_ref: str) -> None:
    """Delete a security group by ID or name."""
    sg_id = _resolve_sg_id(ctx.api, sg_ref)
    res = ctx.api.request("DELETE", f"/api/security-groups/{sg_id}")
    if ctx.as_json:
        _echo_json(res)
    else:
        click.echo(f"Deleted security group {sg_id}")


# ---------------- Instances Group ----------------


@cli.group(name="instances")
def instances() -> None:
    """Launch, manage, inspect, and connect to EC2 VM instances."""


@instances.command("list")
@click.option("--all", "include_terminated", is_flag=True, default=False, help="Include terminated instances.")
@pass_ctx
def instances_list(ctx: CliContext, include_terminated: bool) -> None:
    """List virtual machine instances."""
    items = ctx.api.request(
        "GET",
        "/api/instances",
        params={"include_terminated": str(include_terminated).lower()},
    )
    if ctx.as_json:
        _echo_json(items)
        return
    rows = []
    for i in items:
        specs = f"{i['instance_type']} ({i['vcpus']}c/{i['memory_mb']}M/{i['disk_gb']}G)"
        if i.get("network_mode") == "bridge":
            net = f"{i.get('private_ip') or 'pending DHCP'} ({i.get('bridge_name') or 'bridge'})"
        else:
            ports = ",".join(f":{p['host_port']}->{p['guest_port']}" for p in i.get("port_mappings", []))
            net = f"user NAT [{ports or 'none'}]"
        rows.append([i["id"], i["name"], i["state"], specs, i.get("image_id", ""), net])
    _print_table(["INSTANCE ID", "NAME", "STATE", "SPECS", "AMI", "NETWORK / IP"], rows)


@instances.command("show")
@click.argument("instance_id")
@pass_ctx
def instances_show(ctx: CliContext, instance_id: str) -> None:
    """Show full details for an instance."""
    i = ctx.api.request("GET", f"/api/instances/{instance_id}")
    if ctx.as_json:
        _echo_json(i)
        return
    fields = [
        ("Instance ID", i["id"]),
        ("Name", i["name"]),
        ("State", i["state"]),
        ("AMI", f"{i['image_id']} ({i.get('image_name') or ''})"),
        ("Default User", i.get("default_user")),
        ("Instance Type", f"{i['instance_type']} ({i['vcpus']} vCPU, {i['memory_mb']} MiB, {i['disk_gb']} GB)"),
        ("Network Mode", f"{i.get('network_mode')} (bridge={i.get('bridge_name') or '--'})"),
        ("Private IP", i.get("private_ip") or "--"),
        ("Static IP", i.get("static_ip") or "--"),
        ("MAC Address", i.get("mac_address") or "--"),
        ("Key Pair", f"{i.get('key_pair_name') or '--'} ({i.get('key_pair_id') or '--'})"),
        ("Security Group", f"{i.get('security_group_name') or '--'} ({i.get('security_group_id') or '--'})"),
        ("SSH Command", i.get("ssh_command") or "--"),
        ("PID", i.get("pid") or "--"),
        ("Tags", json.dumps(i.get("tags") or {})),
        ("Created At", i.get("created_at")),
        ("Launched At", i.get("launched_at") or "--"),
    ]
    for label, val in fields:
        click.echo(f"{label:16}: {val}")
    if i.get("error_message"):
        click.echo(f"{'Error':16}: {i['error_message']}")


@instances.command("launch")
@click.option("--name", required=True, help="Instance name and hostname.")
@click.option("--image", "image_id", required=True, help="AMI ID (must already be available).")
@click.option("--type", "instance_type", default="t3.micro", show_default=True, help="Instance type preset.")
@click.option("--vcpus", type=int, default=None, help="Override vCPU count.")
@click.option("--memory", "memory_mb", type=int, default=None, help="Override RAM in MiB.")
@click.option("--disk", "disk_gb", type=int, default=None, help="Override root disk in GB.")
@click.option("--key", "key_ref", default=None, help="SSH key pair ID or name.")
@click.option("--sg", "sg_ref", default="sg-default", show_default=True, help="Security group ID or name.")
@click.option(
    "--network",
    "network_mode",
    type=click.Choice(["auto", "bridge", "user"]),
    default="auto",
    show_default=True,
    help="Network mode.",
)
@click.option("--bridge", "bridge_name", default=None, help="Host bridge name (e.g. virbr0).")
@click.option("--static-ip", default=None, help="Optional static IPv4 on bridge subnet.")
@click.option("--port", "extra_ports", multiple=True, type=int, help="Extra guest TCP port to forward (user mode).")
@click.option("--password", "default_password", default="", help="Optional console/SSH password via cloud-init.")
@click.option("--user-data", default=None, help="Inline cloud-init user-data script or #cloud-config.")
@click.option(
    "--user-data-file",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Path to cloud-init user-data script or YAML file.",
)
@click.option("--tag", "tags", multiple=True, help="Tag as KEY=VALUE (repeatable).")
@click.option("--no-start", is_flag=True, default=False, help="Create instance in stopped state.")
@click.option("--wait-ip", is_flag=True, default=False, help="Wait for DHCP private_ip after launch (bridge mode).")
@click.option("--wait-ip-timeout", type=int, default=30, show_default=True, help="Seconds to wait for DHCP IP.")
@pass_ctx
def instances_launch(
    ctx: CliContext,
    name: str,
    image_id: str,
    instance_type: str,
    vcpus: int | None,
    memory_mb: int | None,
    disk_gb: int | None,
    key_ref: str | None,
    sg_ref: str | None,
    network_mode: str,
    bridge_name: str | None,
    static_ip: str | None,
    extra_ports: tuple[int, ...],
    default_password: str,
    user_data: str | None,
    user_data_file: str | None,
    tags: tuple[str, ...],
    no_start: bool,
    wait_ip: bool,
    wait_ip_timeout: int,
) -> None:
    """Create and launch a new virtual machine instance."""
    if user_data is not None and user_data_file is not None:
        raise click.UsageError("Specify either --user-data or --user-data-file, not both.")
    ud_text = Path(user_data_file).read_text(encoding="utf-8") if user_data_file else (user_data or "")

    key_pair_id = _resolve_key_pair_id(ctx.api, key_ref)
    sg_id = _resolve_sg_id(ctx.api, sg_ref) if sg_ref else None
    parsed_tags = _parse_tags(tags)

    payload: dict[str, Any] = {
        "name": name,
        "image_id": image_id,
        "instance_type": instance_type,
        "key_pair_id": key_pair_id,
        "security_group_id": sg_id,
        "network_mode": network_mode,
        "bridge_name": bridge_name,
        "static_ip": static_ip,
        "extra_ports": [
            {"protocol": "tcp", "guest_port": p, "host_port": None, "description": "CLI extra port"}
            for p in extra_ports
        ],
        "user_data": ud_text,
        "default_password": default_password,
        "tags": parsed_tags,
        "auto_start": not no_start,
    }
    if vcpus is not None:
        payload["vcpus"] = vcpus
    if memory_mb is not None:
        payload["memory_mb"] = memory_mb
    if disk_gb is not None:
        payload["disk_gb"] = disk_gb

    inst = ctx.api.request("POST", "/api/instances", json=payload)

    if wait_ip and inst["state"] == "running" and inst.get("network_mode") == "bridge" and not inst.get("private_ip"):
        if not ctx.as_json:
            click.echo(f"Waiting for DHCP IP on {inst['id']} ", nl=False, err=True)
        inst = _wait_for_instance_ip(ctx.api, inst["id"], wait_ip_timeout, quiet=ctx.as_json)
        if not ctx.as_json and inst.get("private_ip"):
            click.echo(" done!", err=True)

    if ctx.as_json:
        _echo_json(inst)
        return

    click.echo(f"Launched {inst['id']} ({inst['name']}) [{inst['state']}]")
    if inst.get("private_ip"):
        click.echo(f"  Private IP  : {inst['private_ip']} ({inst.get('bridge_name') or inst.get('network_mode')})")
    if inst.get("ssh_command"):
        click.echo(f"  SSH Command : {inst['ssh_command']}")


@instances.command("update")
@click.argument("instance_id")
@click.option("--name", default=None)
@click.option("--type", "instance_type", default=None)
@click.option("--vcpus", type=int, default=None)
@click.option("--memory", "memory_mb", type=int, default=None)
@click.option("--disk", "disk_gb", type=int, default=None)
@click.option("--sg", "sg_ref", default=None)
@click.option("--network", "network_mode", type=click.Choice(["bridge", "user"]), default=None)
@click.option("--bridge", "bridge_name", default=None)
@click.option("--static-ip", default=None, help="Set static IP (pass empty string '' to clear back to DHCP).")
@click.option("--user-data", default=None)
@click.option("--user-data-file", type=click.Path(exists=True, dir_okay=False), default=None)
@click.option("--password", "default_password", default=None)
@click.option("--tag", "tags", multiple=True, help="Replace tags (KEY=VALUE, repeatable).")
@click.option(
    "--auto-stop-start",
    is_flag=True,
    default=False,
    help="Automatically stop before hardware changes and restart afterward.",
)
@pass_ctx
def instances_update(
    ctx: CliContext,
    instance_id: str,
    name: str | None,
    instance_type: str | None,
    vcpus: int | None,
    memory_mb: int | None,
    disk_gb: int | None,
    sg_ref: str | None,
    network_mode: str | None,
    bridge_name: str | None,
    static_ip: str | None,
    user_data: str | None,
    user_data_file: str | None,
    default_password: str | None,
    tags: tuple[str, ...],
    auto_stop_start: bool,
) -> None:
    """Update an instance's metadata, compute specs, network, or cloud-init user-data."""
    if user_data is not None and user_data_file is not None:
        raise click.UsageError("Specify either --user-data or --user-data-file, not both.")

    payload: dict[str, Any] = {}
    if name is not None:
        payload["name"] = name
    if instance_type is not None:
        payload["instance_type"] = instance_type
    if vcpus is not None:
        payload["vcpus"] = vcpus
    if memory_mb is not None:
        payload["memory_mb"] = memory_mb
    if disk_gb is not None:
        payload["disk_gb"] = disk_gb
    if sg_ref is not None:
        payload["security_group_id"] = _resolve_sg_id(ctx.api, sg_ref)
    if network_mode is not None:
        payload["network_mode"] = network_mode
    if bridge_name is not None:
        payload["bridge_name"] = bridge_name
    if static_ip is not None:
        payload["static_ip"] = static_ip
    if user_data_file is not None:
        payload["user_data"] = Path(user_data_file).read_text(encoding="utf-8")
    elif user_data is not None:
        payload["user_data"] = user_data
    if default_password is not None:
        payload["default_password"] = default_password
    if tags:
        payload["tags"] = _parse_tags(tags)

    if not payload:
        raise click.UsageError("No update options provided.")

    hardware_keys = {
        "instance_type",
        "vcpus",
        "memory_mb",
        "disk_gb",
        "security_group_id",
        "network_mode",
        "bridge_name",
        "static_ip",
        "user_data",
        "default_password",
    }
    was_running = False
    if auto_stop_start and (set(payload) & hardware_keys):
        cur = ctx.api.request("GET", f"/api/instances/{instance_id}")
        if cur["state"] == "running":
            was_running = True
            if not ctx.as_json:
                click.echo(f"Stopping {instance_id} for hardware update...", err=True)
            ctx.api.request("POST", f"/api/instances/{instance_id}/stop")

    updated = ctx.api.request("PATCH", f"/api/instances/{instance_id}", json=payload)

    if was_running:
        if not ctx.as_json:
            click.echo(f"Restarting {instance_id}...", err=True)
        updated = ctx.api.request("POST", f"/api/instances/{instance_id}/start")

    if ctx.as_json:
        _echo_json(updated)
    else:
        click.echo(
            f"Updated {updated['id']} ({updated['name']}) [{updated['state']}] "
            f"{updated['vcpus']} vCPU / {updated['memory_mb']} MiB / {updated['disk_gb']} GB"
        )


@instances.command("start")
@click.argument("instance_id")
@click.option("--wait-ip", is_flag=True, default=False, help="Wait for DHCP private_ip after start.")
@click.option("--wait-ip-timeout", type=int, default=30, show_default=True)
@pass_ctx
def instances_start(ctx: CliContext, instance_id: str, wait_ip: bool, wait_ip_timeout: int) -> None:
    """Start a stopped instance."""
    inst = ctx.api.request("POST", f"/api/instances/{instance_id}/start")
    if wait_ip and inst.get("network_mode") == "bridge" and not inst.get("private_ip"):
        inst = _wait_for_instance_ip(ctx.api, instance_id, wait_ip_timeout, quiet=ctx.as_json)
    if ctx.as_json:
        _echo_json(inst)
    else:
        click.echo(f"Started {inst['id']} ({inst['name']}) [pid={inst.get('pid')}]")
        if inst.get("ssh_command"):
            click.echo(f"  SSH Command : {inst['ssh_command']}")


@instances.command("stop")
@click.argument("instance_id")
@click.option("--force", is_flag=True, default=False, help="Force immediate QEMU shutdown without waiting for ACPI.")
@pass_ctx
def instances_stop(ctx: CliContext, instance_id: str, force: bool) -> None:
    """Stop a running instance (graceful ACPI shutdown by default)."""
    inst = ctx.api.request(
        "POST",
        f"/api/instances/{instance_id}/stop",
        params={"force": str(force).lower()},
    )
    if ctx.as_json:
        _echo_json(inst)
    else:
        click.echo(f"Stopped {inst['id']} ({inst['name']})")


@instances.command("reboot")
@click.argument("instance_id")
@pass_ctx
def instances_reboot(ctx: CliContext, instance_id: str) -> None:
    """Reboot a running instance via QMP system_reset."""
    inst = ctx.api.request("POST", f"/api/instances/{instance_id}/reboot")
    if ctx.as_json:
        _echo_json(inst)
    else:
        click.echo(f"Rebooted {inst['id']} ({inst['name']})")


@instances.command("terminate")
@click.argument("instance_id")
@click.option("--purge", is_flag=True, default=False, help="Also remove the terminated DB record.")
@click.option("-y", "--yes", is_flag=True, default=False, help="Skip confirmation prompt.")
@pass_ctx
def instances_terminate(ctx: CliContext, instance_id: str, purge: bool, yes: bool) -> None:
    """Terminate an instance and delete its root disk and seed ISO."""
    if not yes:
        click.confirm(f"Terminate instance {instance_id} and permanently delete its disk?", abort=True)
    res = ctx.api.request(
        "DELETE",
        f"/api/instances/{instance_id}",
        params={"purge": str(purge).lower()},
    )
    if ctx.as_json:
        _echo_json(res)
    else:
        click.echo(f"Terminated {instance_id}" + (" (purged)" if purge else ""))


@instances.command("logs")
@click.argument("instance_id")
@click.option("--max-bytes", type=int, default=65536, show_default=True)
@pass_ctx
def instances_logs(ctx: CliContext, instance_id: str, max_bytes: int) -> None:
    """Print serial console boot logs for an instance."""
    res = ctx.api.request("GET", f"/api/instances/{instance_id}/logs", params={"max_bytes": max_bytes})
    if ctx.as_json:
        _echo_json(res)
    else:
        click.echo(res.get("logs") or "")


@instances.command("ssh")
@click.argument("instance_id")
@click.option("-i", "--key-file", type=click.Path(exists=True, dir_okay=False), default=None, help="Path to SSH private key (.pem).")
@click.option("--user", default=None, help="Override SSH username.")
@click.option("--dry-run", is_flag=True, default=False, help="Print the ssh command without executing it.")
@click.argument("remote_args", nargs=-1, type=click.UNPROCESSED)
@pass_ctx
def instances_ssh(
    ctx: CliContext,
    instance_id: str,
    key_file: str | None,
    user: str | None,
    dry_run: bool,
    remote_args: tuple[str, ...],
) -> None:
    """SSH directly into a running instance (over virbr0 Private IP or localhost port-forward)."""
    inst = ctx.api.request("GET", f"/api/instances/{instance_id}")
    if inst["state"] != "running":
        raise click.ClickException(f"Instance {instance_id} is '{inst['state']}' (must be running)")

    ssh_bin = shutil.which("ssh") or "ssh"
    username = user or inst.get("default_user") or "ubuntu"
    cmd = [ssh_bin, "-o", "StrictHostKeyChecking=accept-new"]

    if key_file:
        cmd += ["-i", key_file]
    elif inst.get("key_pair_name"):
        candidate = Path(f"{inst['key_pair_name']}.pem")
        if candidate.is_file():
            cmd += ["-i", str(candidate)]

    if inst.get("network_mode") == "bridge":
        ip = inst.get("private_ip")
        if not ip:
            raise click.ClickException(
                f"Instance {instance_id} does not have a DHCP Private IP yet. Retry in a few seconds."
            )
        cmd.append(f"{username}@{ip}")
    else:
        ssh_port = next(
            (p["host_port"] for p in inst.get("port_mappings", []) if p["protocol"] == "tcp" and p["guest_port"] == 22),
            None,
        )
        if not ssh_port:
            raise click.ClickException(f"Instance {instance_id} has no forwarded SSH port (22)")
        cmd += ["-p", str(ssh_port), f"{username}@127.0.0.1"]

    cmd.extend(remote_args)

    if dry_run:
        if ctx.as_json:
            _echo_json({"command": cmd})
        else:
            click.echo(" ".join(cmd))
        return

    rc = subprocess.call(cmd)
    sys.exit(rc)


if __name__ == "__main__":
    cli()
