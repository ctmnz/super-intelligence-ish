from __future__ import annotations

import subprocess
from pathlib import Path

import pycdlib
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LOCAL_CLOUD_DATA_DIR", str(tmp_path / "data"))

    # Reload config module paths so each test uses an isolated temp directory
    from app import config

    monkeypatch.setattr(config, "DATA_DIR", (tmp_path / "data").resolve())
    monkeypatch.setattr(config, "DB_PATH", (tmp_path / "data" / "local_cloud.db").resolve())
    monkeypatch.setattr(config, "IMAGES_DIR", (tmp_path / "data" / "images").resolve())
    monkeypatch.setattr(config, "INSTANCES_DIR", (tmp_path / "data" / "instances").resolve())

    from app.main import app

    with TestClient(app) as tc:
        yield tc


def test_system_info_and_defaults(client: TestClient):
    res = client.get("/api/system/info")
    assert res.status_code == 200
    data = res.json()
    assert data["host"]["qemu_binary"] is not None
    assert data["host"]["qemu_img_binary"] is not None
    assert len(data["instance_types"]) >= 4

    # Default builtin images and default security group seeded
    imgs = client.get("/api/images").json()
    assert any(i["id"] == "ami-cirros063" for i in imgs)

    sgs = client.get("/api/security-groups").json()
    assert any(s["id"] == "sg-default" for s in sgs)


def test_cloud_init_iso_creation(tmp_path: Path):
    from app.services.cloud_init import create_seed_iso

    iso_path = tmp_path / "seed.iso"
    create_seed_iso(
        output_path=iso_path,
        instance_id="i-deadbeef",
        name="Web Server 01",
        default_user="ubuntu",
        public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKeyForCloudInit test@local",
        default_password="secret",
        raw_user_data="#!/bin/sh\necho hi\n",
        mac_address="52:54:00:12:34:56",
        static_ip="192.168.122.50",
        prefixlen=24,
        gateway="192.168.122.1",
    )
    assert iso_path.is_file()
    assert iso_path.stat().st_size > 0

    iso = pycdlib.PyCdlib()
    iso.open(str(iso_path))
    try:
        entries = list(iso.list_children(rr_path="/"))
        names = [e.rock_ridge.name().decode("utf-8") for e in entries if e.rock_ridge is not None]
        assert "meta-data" in names
        assert "user-data" in names
        assert "network-config" in names
    finally:
        iso.close()


def test_key_pairs_and_security_groups_crud(client: TestClient):
    # Create key pair
    kp_res = client.post("/api/key-pairs", json={"name": "test-dev-key"})
    assert kp_res.status_code == 201
    kp = kp_res.json()
    assert kp["private_key"].startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert kp["fingerprint"].startswith("SHA256:")

    # Duplicate name returns 409
    dup = client.post("/api/key-pairs", json={"name": "test-dev-key"})
    assert dup.status_code == 409

    # Create security group
    sg_res = client.post(
        "/api/security-groups",
        json={
            "name": "web-tier",
            "description": "Web + SSH",
            "rules": [
                {"protocol": "tcp", "guest_port": 22, "description": "SSH"},
                {"protocol": "tcp", "guest_port": 8080, "description": "App"},
            ],
        },
    )
    assert sg_res.status_code == 201
    sg = sg_res.json()
    assert len(sg["rules"]) == 2

    # Update security group
    upd = client.patch(
        f"/api/security-groups/{sg['id']}",
        json={"description": "Updated web tier"},
    )
    assert upd.status_code == 200
    assert upd.json()["description"] == "Updated web tier"

    # Delete both
    assert client.delete(f"/api/key-pairs/{kp['id']}").status_code == 200
    assert client.delete(f"/api/security-groups/{sg['id']}").status_code == 200


def test_image_download_endpoint_runs_in_event_loop(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    from app.services import image_manager

    called: list[str] = []

    async def fake_worker(image_id: str, url: str, fmt: str) -> None:
        called.append(image_id)

    monkeypatch.setattr(image_manager, "_download_worker", fake_worker)

    res = client.post("/api/images/ami-alpine321/download")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "downloading"
    assert called == ["ami-alpine321"]


def test_full_real_qemu_instance_lifecycle(client: TestClient, tmp_path: Path):
    # Create a tiny valid qcow2 base disk for testing real QEMU boot/stop/resize/terminate
    base_img = tmp_path / "dummy-base.qcow2"
    subprocess.run(
        ["qemu-img", "create", "-f", "qcow2", str(base_img), "1G"],
        check=True,
        capture_output=True,
    )

    img_res = client.post(
        "/api/images/local",
        json={
            "name": "Test Blank Disk",
            "local_path": str(base_img),
            "format": "qcow2",
            "default_user": "ubuntu",
        },
    )
    assert img_res.status_code == 201
    image_id = img_res.json()["id"]

    # Create SSH key
    kp_id = client.post("/api/key-pairs", json={"name": "vm-key"}).json()["id"]

    # Launch real QEMU VM (defaults to bridge networking on virbr0 when available)
    launch = client.post(
        "/api/instances",
        json={
            "name": "e2e-test-vm",
            "image_id": image_id,
            "instance_type": "t3.nano",
            "vcpus": 1,
            "memory_mb": 256,
            "disk_gb": 2,
            "key_pair_id": kp_id,
            "security_group_id": "sg-default",
            "static_ip": "192.168.122.250",
            "tags": {"env": "test"},
            "auto_start": True,
        },
    )
    assert launch.status_code == 201, launch.text
    inst = launch.json()
    inst_id = inst["id"]
    assert inst["state"] == "running"
    assert inst["pid"] is not None
    assert inst["network_mode"] == "bridge"
    assert inst["bridge_name"] == "virbr0"
    assert inst["mac_address"] is not None
    assert inst["private_ip"] == "192.168.122.250"
    assert inst["ssh_command"] == "ssh -i vm-key.pem ubuntu@192.168.122.250"

    try:
        # Online rename & tags update works while running
        upd_live = client.patch(
            f"/api/instances/{inst_id}",
            json={"name": "e2e-test-vm-renamed", "tags": {"env": "staging"}},
        )
        assert upd_live.status_code == 200
        assert upd_live.json()["name"] == "e2e-test-vm-renamed"

        # Hardware change while running is rejected (400)
        bad_hw = client.patch(f"/api/instances/{inst_id}", json={"vcpus": 2})
        assert bad_hw.status_code == 400

        # Reboot via QMP system_reset
        reb = client.post(f"/api/instances/{inst_id}/reboot")
        assert reb.status_code == 200
        assert reb.json()["state"] == "running"

        # Stop VM (force=true since blank disk has no ACPI guest OS)
        stop = client.post(f"/api/instances/{inst_id}/stop?force=true")
        assert stop.status_code == 200
        assert stop.json()["state"] == "stopped"
        assert stop.json()["pid"] is None

        # Reconfigure stopped VM (CPU, RAM, disk grow, user_data)
        reconf = client.patch(
            f"/api/instances/{inst_id}",
            json={
                "vcpus": 2,
                "memory_mb": 512,
                "disk_gb": 4,
                "user_data": "#!/bin/sh\necho reconfigured\n",
            },
        )
        assert reconf.status_code == 200, reconf.text
        reconf_data = reconf.json()
        assert reconf_data["vcpus"] == 2
        assert reconf_data["memory_mb"] == 512
        assert reconf_data["disk_gb"] == 4

        # Start again with new specs
        start = client.post(f"/api/instances/{inst_id}/start")
        assert start.status_code == 200
        assert start.json()["state"] == "running"
    finally:
        # Always terminate so no orphan QEMU process remains
        term = client.delete(f"/api/instances/{inst_id}")
        assert term.status_code == 200
        assert term.json()["instance"]["state"] == "terminated"
