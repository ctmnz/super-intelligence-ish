# LocalCloud EC2

A lightweight local AWS EC2-inspired virtual machine service built with **QEMU/KVM**, **Python**, **FastAPI**, **SQLite**, and vanilla **HTML / CSS / JavaScript**.

## Features (MVP)

- **EC2 Instance Lifecycle**: Create, start, stop (graceful ACPI via QMP + force stop), reboot, reconfigure, and terminate real QEMU/KVM virtual machines.
- **Fast Copy-on-Write Disks**: Uses `qemu-img` backing files so launching new VMs takes under a second and uses minimal disk space. Supports growing root disks when stopped.
- **AMI / Image Catalog**: One-click download for official cloud images (**CirrOS 0.6.3**, **Alpine 3.21 Cloud**, **Debian 12 Cloud**, **Ubuntu 24.04 LTS Cloud**), plus registering custom local `.qcow2` / `.raw` / `.iso` files or custom URLs.
- **Cloud-Init Provisioning (Pure Python)**: Automatically generates NoCloud `cidata` seed ISOs (no external `genisoimage` / `cloud-localds` needed) to inject hostname, SSH keys, optional password, and custom user-data scripts (`#!/bin/sh` or `#cloud-config`).
- **SSH Key Pairs**: Generate Ed25519 key pairs (download `.pem` once, like AWS) or import existing public keys.
- **Security Groups (Port Forwarding)**: Reusable port-forwarding profiles mapped through QEMU user-mode networking (zero root privileges required) with automatic host port allocation.
- **Live Serial Console & Boot Logs**: Browser-based WebSocket serial terminal connected directly to QEMU's serial Unix socket, plus persistent boot logs and copy-paste SSH commands.
- **SQLite Persistence & Reconciliation**: All resources persist in `data/local_cloud.db`, and VM process states automatically reconcile against live OS PIDs.

## Quickstart

```bash
# 1. Install dependencies
uv sync

# 2. Run the local EC2 web console & API
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Then open **http://127.0.0.1:8000** in your browser (or explore the interactive API docs at **http://127.0.0.1:8000/docs**).

### First VM in 30 Seconds
1. Open the **AMIs / Images** tab and click **Download** on **CirrOS 0.6.3** (~16 MB) or **Alpine Linux 3.21 Cloud** (~70 MB).
2. (Optional) Open **Key Pairs** and create or import an SSH key.
3. Open **Instances** &rarr; **+ Launch Instance**, select your downloaded AMI, and click **Launch Instance**.
4. Click the instance row to inspect its forwarded SSH command or open the **Serial Console & Logs** tab and click **Connect Live Console**.

## Running Tests

```bash
uv run pytest -v
```

## Documentation

- [End-to-End Walkthrough (Using the Nix Flake)](docs/getting-started-flake.md) — Step-by-step guide from `nix develop` through Web UI, pytest, Terraform, and Ansible.
- [CLI Guide & Tutorials (`localcloud`)](docs/cli-guide.md) — Full CLI command reference and hands-on tutorials for VM lifecycle, cloud-init, resizing, and `--json` + `jq` scripting.
- [NixOS Flake Guide](docs/nixos-flake.md) — Reproducible `nix develop` shell, `nix run` apps, and NixOS host module for KVM + `virbr0`.
- [AMI / Cloud Image Sources](docs/ami-sources.md) — Verified official `qcow2` cloud image URLs and browse directories.
- [Terraform Provider, Module & 5-VM Example](terraform/README.md) — Declarative VM provisioning with our custom Go Terraform provider.
- [Ansible Playbooks Guide](docs/ansible-playbooks.md) — Detailed setup and usage instructions for 3-node Redis Cluster, 3-node RabbitMQ Cluster, Jenkins, and HashiCorp Vault (source in [ansible/](ansible/README.md)).
