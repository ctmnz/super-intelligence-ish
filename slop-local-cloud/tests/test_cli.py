from __future__ import annotations

import json
import stat
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from app.cli import cli


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LOCAL_CLOUD_DATA_DIR", str(tmp_path / "data"))

    from app import config

    monkeypatch.setattr(config, "DATA_DIR", (tmp_path / "data").resolve())
    monkeypatch.setattr(config, "DB_PATH", (tmp_path / "data" / "local_cloud.db").resolve())
    monkeypatch.setattr(config, "IMAGES_DIR", (tmp_path / "data" / "images").resolve())
    monkeypatch.setattr(config, "INSTANCES_DIR", (tmp_path / "data" / "instances").resolve())

    from app.main import app

    with TestClient(app) as tc:
        yield tc


def _invoke(api_client: TestClient, args: list[str]):
    runner = CliRunner()
    return runner.invoke(cli, args, obj=api_client, catch_exceptions=False)


def test_cli_system_and_images_and_keys_and_sg(api_client: TestClient, tmp_path: Path):
    # System info (human & JSON)
    res = _invoke(api_client, ["system", "info"])
    assert res.exit_code == 0
    assert "Host Capabilities:" in res.output

    res_json = _invoke(api_client, ["--json", "system", "info"])
    assert res_json.exit_code == 0
    sys_data = json.loads(res_json.output)
    assert sys_data["host"]["qemu_binary"] is not None

    # Images list + add-url + delete
    res_imgs = _invoke(api_client, ["images", "list"])
    assert res_imgs.exit_code == 0
    assert "ami-alpine321" in res_imgs.output

    res_add = _invoke(
        api_client,
        [
            "--json",
            "images",
            "add-url",
            "--name",
            "Custom Distro",
            "--url",
            "https://example.com/custom.qcow2",
            "--user",
            "admin",
        ],
    )
    assert res_add.exit_code == 0
    custom_img_id = json.loads(res_add.output)["id"]

    res_show = _invoke(api_client, ["images", "show", custom_img_id])
    assert res_show.exit_code == 0
    assert "Custom Distro" in res_show.output

    assert _invoke(api_client, ["images", "delete", custom_img_id]).exit_code == 0

    # Key pair create with --output .pem (verifies mode 0400)
    pem_path = tmp_path / "cli-key.pem"
    res_key = _invoke(api_client, ["keys", "create", "cli-dev-key", "--output", str(pem_path)])
    assert res_key.exit_code == 0
    assert pem_path.is_file()
    assert stat.S_IMODE(pem_path.stat().st_mode) == 0o400
    assert "BEGIN OPENSSH PRIVATE KEY" in pem_path.read_text(encoding="utf-8")

    assert "cli-dev-key" in _invoke(api_client, ["keys", "list"]).output

    # Security group create, show, update, delete
    res_sg = _invoke(
        api_client,
        [
            "--json",
            "sg",
            "create",
            "cli-web-sg",
            "--description",
            "CLI Web SG",
            "--rule",
            "tcp:22:SSH",
            "--rule",
            "tcp:8080:App",
        ],
    )
    assert res_sg.exit_code == 0
    sg_id = json.loads(res_sg.output)["id"]
    assert "cli-web-sg" in _invoke(api_client, ["sg", "show", "cli-web-sg"]).output
    assert _invoke(api_client, ["sg", "update", sg_id, "--description", "Updated SG"]).exit_code == 0
    assert _invoke(api_client, ["sg", "delete", sg_id]).exit_code == 0
    assert _invoke(api_client, ["keys", "delete", "cli-dev-key"]).exit_code == 0


def test_cli_full_vm_lifecycle(api_client: TestClient, tmp_path: Path):
    base_img = tmp_path / "cli-base.qcow2"
    subprocess.run(["qemu-img", "create", "-f", "qcow2", str(base_img), "1G"], check=True, capture_output=True)

    img_res = _invoke(
        api_client,
        [
            "--json",
            "images",
            "add-local",
            "--name",
            "CLI Test Disk",
            "--path",
            str(base_img),
            "--user",
            "alpine",
        ],
    )
    assert img_res.exit_code == 0
    image_id = json.loads(img_res.output)["id"]

    # Key pair
    pem_path = tmp_path / "vm-cli.pem"
    assert _invoke(api_client, ["keys", "create", "vm-cli-key", "-o", str(pem_path)]).exit_code == 0

    # User-data script file
    ud_file = tmp_path / "init.sh"
    ud_file.write_text("#!/bin/sh\necho hello-cli > /tmp/hi\n", encoding="utf-8")

    # Launch real QEMU VM via CLI
    launch = _invoke(
        api_client,
        [
            "--json",
            "instances",
            "launch",
            "--name",
            "cli-vm-1",
            "--image",
            image_id,
            "--type",
            "t3.nano",
            "--vcpus",
            "1",
            "--memory",
            "256",
            "--disk",
            "2",
            "--key",
            "vm-cli-key",
            "--sg",
            "default",
            "--static-ip",
            "192.168.122.249",
            "--user-data-file",
            str(ud_file),
            "--tag",
            "env=cli-test",
            "--tag",
            "role=demo",
        ],
    )
    assert launch.exit_code == 0, launch.output
    inst = json.loads(launch.output)
    inst_id = inst["id"]
    assert inst["state"] == "running"
    assert inst["private_ip"] == "192.168.122.249"
    assert inst["tags"] == {"env": "cli-test", "role": "demo"}

    try:
        # List & show
        assert inst_id in _invoke(api_client, ["instances", "list"]).output
        assert "192.168.122.249" in _invoke(api_client, ["instances", "show", inst_id]).output

        # SSH --dry-run
        ssh_dry = _invoke(
            api_client,
            ["instances", "ssh", inst_id, "-i", str(pem_path), "--dry-run", "--", "uname", "-a"],
        )
        assert ssh_dry.exit_code == 0
        assert f"alpine@192.168.122.249 uname -a" in ssh_dry.output

        # Logs
        assert _invoke(api_client, ["instances", "logs", inst_id]).exit_code == 0

        # Online rename
        upd_live = _invoke(api_client, ["instances", "update", inst_id, "--name", "cli-vm-renamed"])
        assert upd_live.exit_code == 0
        assert "cli-vm-renamed" in upd_live.output

        # Reboot
        assert _invoke(api_client, ["instances", "reboot", inst_id]).exit_code == 0

        # Force stop -> resize -> start
        assert _invoke(api_client, ["instances", "stop", inst_id, "--force"]).exit_code == 0
        resize = _invoke(
            api_client,
            ["--json", "instances", "update", inst_id, "--vcpus", "2", "--memory", "512", "--disk", "3"],
        )
        assert resize.exit_code == 0
        resized = json.loads(resize.output)
        assert resized["vcpus"] == 2
        assert resized["memory_mb"] == 512
        assert resized["disk_gb"] == 3

        assert _invoke(api_client, ["instances", "start", inst_id]).exit_code == 0
    finally:
        term = _invoke(api_client, ["instances", "terminate", inst_id, "--purge", "--yes"])
        assert term.exit_code == 0
