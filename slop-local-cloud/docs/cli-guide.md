# LocalCloud CLI Guide & Tutorials

`localcloud` is a command-line interface (similar to `aws ec2`) that exposes the full LocalCloud EC2 API from your terminal, with both human-readable tables and `--json` output for scripting.

---

## Installation & Invocation

Make sure the LocalCloud API server is running (`nix run .#server` or `uv run uvicorn app.main:app --host 127.0.0.1 --port 8000`).

You can invoke `localcloud` in any of three ways:

```bash
# 1. Inside `nix develop` (after `uv sync`):
localcloud --help

# 2. Via `uv run` from the project root:
uv run localcloud --help

# 3. Directly via the Nix flake app:
nix run .#cli -- --help
```

### Global Options

Place global options **before** the subcommand:

| Option | Env Var | Default | Description |
| :--- | :--- | :--- | :--- |
| `-e, --endpoint URL` | `LOCAL_CLOUD_ENDPOINT` | `http://127.0.0.1:8000` | Base URL of the LocalCloud API server. |
| `-j, --json` | — | `false` | Emit raw JSON output for scripting and `jq`. |

Example:
```bash
localcloud --json instances list | jq '.[] | {id, name, private_ip}'
```

---

## Command Reference

### `localcloud system`
| Command | Description |
| :--- | :--- |
| `localcloud system info` | Show QEMU version, KVM status, host CPU/RAM/disk, active bridges (`virbr0`), running allocations, and EC2 instance types. |

### `localcloud images`
| Command | Description |
| :--- | :--- |
| `localcloud images list` | List all built-in and custom AMIs with download status & size. |
| `localcloud images show <image_id>` | Show detailed AMI metadata. |
| `localcloud images download <image_id> [--wait/--no-wait]` | Download an AMI with live progress display. |
| `localcloud images add-url --name ... --url ... [--format qcow2] [--user ubuntu] [--download]` | Register a new downloadable cloud image URL. |
| `localcloud images add-local --name ... --path /path/to.qcow2 [--format qcow2] [--user ubuntu]` | Register an existing local `.qcow2`, `.raw`, or `.iso` image. |
| `localcloud images delete <image_id>` | Delete a custom image (or clear the downloaded file for a built-in catalog AMI). |

### `localcloud keys`
| Command | Description |
| :--- | :--- |
| `localcloud keys list` | List SSH key pairs and SHA256 fingerprints. |
| `localcloud keys create <name> [-o path/to/key.pem]` | Generate an Ed25519 key pair (auto-`chmod 0400` when `-o` is specified). |
| `localcloud keys import <name> (--file ~/.ssh/id_ed25519.pub \| --public-key "...")` | Import an existing OpenSSH public key. |
| `localcloud keys delete <id-or-name>` | Delete a key pair by ID or name. |

### `localcloud sg` (Security Groups)
| Command | Description |
| :--- | :--- |
| `localcloud sg list` | List security groups and their port rules. |
| `localcloud sg show <id-or-name>` | Show full details for a security group. |
| `localcloud sg create <name> [--description ...] [--rule proto:guest_port[:host_port][:desc]]` | Create a security group (repeatable `--rule`). |
| `localcloud sg update <id-or-name> [--name ...] [--description ...] [--rule ...]` | Update metadata or replace rules. |
| `localcloud sg delete <id-or-name>` | Delete a security group. |

### `localcloud instances`
| Command | Description |
| :--- | :--- |
| `localcloud instances list [--all]` | List active VMs (or include terminated with `--all`). |
| `localcloud instances show <id>` | Show full specs, networking, tags, and SSH command. |
| `localcloud instances launch --name ... --image ... [options]` | Launch a new VM (`--type`, `--vcpus`, `--memory`, `--disk`, `--key`, `--sg`, `--network`, `--bridge`, `--static-ip`, `--password`, `--user-data`, `--user-data-file`, `--tag`, `--no-start`, `--wait-ip`). |
| `localcloud instances update <id> [options]` | Update name/tags live, or resize/reconfigure specs (`--auto-stop-start` handles stop/patch/start automatically). |
| `localcloud instances start <id> [--wait-ip]` | Start a stopped VM. |
| `localcloud instances stop <id> [--force]` | Graceful ACPI shutdown via QMP (or immediate stop with `--force`). |
| `localcloud instances reboot <id>` | Reboot a running VM via QMP `system_reset`. |
| `localcloud instances terminate <id> [--purge] [-y]` | Stop VM and permanently delete its disk, ISO, and logs. |
| `localcloud instances logs <id> [--max-bytes 65536]` | Print serial console boot logs. |
| `localcloud instances ssh <id> [-i key.pem] [--dry-run] [-- <cmd>]` | SSH directly into a running VM (or run a remote command). |

---

## Tutorials

### Tutorial 1: Launch & SSH Into Your First VM in 60 Seconds

1. **Check host readiness (KVM + `virbr0`):**
   ```bash
   localcloud system info
   ```

2. **Download the fast Alpine Linux 3.21 cloud image (~70 MB):**
   ```bash
   localcloud images list
   localcloud images download ami-alpine321
   ```

3. **Create an SSH key pair and save the `.pem` automatically with `0400` permissions:**
   ```bash
   localcloud keys create dev-key -o ./dev-key.pem
   ```

4. **Launch a VM and wait for its `virbr0` Private IP:**
   ```bash
   localcloud instances launch \
     --name hello-vm \
     --image ami-alpine321 \
     --type t3.nano \
     --key dev-key \
     --tag env=dev \
     --wait-ip
   ```

5. **Inspect boot logs & connect via SSH (using the printed instance ID, e.g. `i-a1b2c3d4`):**
   ```bash
   localcloud instances logs i-a1b2c3d4 | tail -n 20
   localcloud instances ssh i-a1b2c3d4 -i ./dev-key.pem
   ```
   Or run a single remote command without opening an interactive shell:
   ```bash
   localcloud instances ssh i-a1b2c3d4 -i ./dev-key.pem -- uname -a
   ```

6. **Clean up when done:**
   ```bash
   localcloud instances terminate i-a1b2c3d4 --purge -y
   ```

---

### Tutorial 2: Provision an Automated Web Server with `--user-data-file`

1. **Create a cloud-init startup script `web-init.sh`:**
   ```bash
   cat <<'EOF' > /tmp/web-init.sh
   #!/bin/sh
   apk add --no-cache python3
   mkdir -p /srv/www
   echo "<h1>Hello from $(hostname) on LocalCloud EC2!</h1>" > /srv/www/index.html
   nohup python3 -m http.server 8080 --directory /srv/www >/var/log/http.log 2>&1 &
   EOF
   ```

2. **Launch the VM with a static IP and user-data script:**
   ```bash
   localcloud instances launch \
     --name web-demo \
     --image ami-alpine321 \
     --type t3.micro \
     --key dev-key \
     --static-ip 192.168.122.150 \
     --user-data-file /tmp/web-init.sh \
     --tag role=web
   ```

3. **Wait ~15 seconds for cloud-init to finish, then curl the VM directly on its internal IP:**
   ```bash
   curl http://192.168.122.150:8080
   ```

---

### Tutorial 3: Live Rename, Hardware Resize & Network Reconfiguration

- **Online metadata updates** (name and tags) work without downtime while the VM is running:
  ```bash
  localcloud instances update i-a1b2c3d4 --name web-prod --tag env=prod --tag role=web
  ```

- **Hardware and network updates** (vCPU, RAM, grow root disk, static IP, security group) require the VM to be stopped. Either stop/update/start manually or pass `--auto-stop-start`:
  ```bash
  localcloud instances update i-a1b2c3d4 \
    --vcpus 2 \
    --memory 2048 \
    --disk 15 \
    --auto-stop-start
  ```

- **Switch a VM between Bridge (`virbr0`) and User NAT (`localhost` port-forward):**
  ```bash
  localcloud instances update i-a1b2c3d4 --network user --auto-stop-start
  localcloud instances show i-a1b2c3d4
  ```

---

### Tutorial 4: Scripting with `--json` + `jq` (Batch-Launch 3 VMs & Generate an Ansible Inventory)

Combine `--json` with `jq` to spin up a 3-node Redis cluster fleet and generate `ansible/inventory/hosts.ini` automatically:

```bash
# 1. Launch 3 Ubuntu 24.04 VMs tagged role=redis
for idx in 1 2 3; do
  localcloud --json instances launch \
    --name "redis-${idx}" \
    --image ami-ubuntu2404 \
    --type t3.micro \
    --key dev-key \
    --tag role=redis \
    --wait-ip | jq -r '"Created \(.name) (\(.id)) -> \(.private_ip)"'
done

# 2. Generate an Ansible inventory block directly from live LocalCloud state
{
  echo "[redis_cluster]"
  localcloud --json instances list \
    | jq -r '.[] | select(.tags.role == "redis" and .state == "running") | "\(.name) ansible_host=\(.private_ip)"'
  echo ""
  echo "[all:vars]"
  echo "ansible_user=ubuntu"
  echo "ansible_ssh_private_key_file=$(pwd)/dev-key.pem"
} > ansible/inventory/hosts.ini

cat ansible/inventory/hosts.ini

# 3. Provision the Redis Cluster immediately with Ansible!
(cd ansible && ansible-playbook playbooks/redis-cluster.yml)
```
