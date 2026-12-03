# End-to-End Walkthrough Using the NixOS Flake

This guide walks through using [`flake.nix`](../flake.nix) from initial setup to running every feature in **LocalCloud EC2**: the web console & API, automated tests, Terraform VM provisioning, and Ansible stack playbooks.

---

## 1. Prerequisites (Host Setup)

- Ensure Nix flakes are enabled (`experimental-features = nix-command flakes` in `/etc/nix/nix.conf` or `nix.settings.experimental-features` on NixOS).
- Keep `flake.nix` and `flake.lock` tracked in Git (`git add flake.nix flake.lock`) so Nix evaluates only tracked files and ignores runtime `data/` (`.qcow2` images and live QEMU `qmp.sock`/`serial.sock` Unix sockets).
- *(Optional, for NixOS hosts without KVM/`virbr0` yet)* Import `nixosModules.default` in your NixOS system flake (see [NixOS Flake Guide](nixos-flake.md)) and rebuild with `nixos-rebuild switch` to enable `/dev/kvm`, `virbr0`, and setuid `qemu-bridge-helper`.

---

## 2. Enter the Flake Environment

From the project root:

```bash
nix develop
```

*(If you use `direnv`, run `direnv allow` once—[`.envrc`](../.envrc) loads the flake automatically whenever you `cd` into the repository.)*

On entry, the shell displays installed versions of Python, `uv`, QEMU, Go, Terraform, Ansible, and live status checks for `/dev/kvm` and `/etc/qemu/bridge.conf`.

---

## 3. Run the LocalCloud EC2 Web Console & API

**Option A — One-command `nix run` (works outside or inside `nix develop`):**

```bash
nix run .#server
```

**Option B — Inside `nix develop`:**

```bash
uv sync
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open **http://127.0.0.1:8000** (or Swagger/OpenAPI docs at **http://127.0.0.1:8000/docs**):

1. Go to **AMIs / Images** → click **Download** on **Alpine Linux 3.21 Cloud** (`ami-alpine321`) or **Ubuntu 24.04 LTS** (`ami-ubuntu2404`). Additional verified URLs are listed in [AMI / Cloud Image Sources](ami-sources.md).
2. *(Optional)* Go to **Key Pairs** → **+ Create Key Pair** (downloads `<name>.pem`; run `chmod 400 <name>.pem`).
3. Go to **Instances** → **+ Launch Instance** → choose your downloaded AMI, key pair, and **Bridge (`virbr0`)** networking → click **Launch Instance**.
4. Click any instance row to copy its direct SSH command (`ssh -i <key>.pem alpine@192.168.122.x`), open the live **Serial Console**, or **Stop / Configure / Reboot / Terminate**.

---

## 4. Run the Automated Test Suite

```bash
# Outside or inside nix develop:
nix run .#test

# Or directly inside nix develop:
uv run pytest -v
```

This verifies the FastAPI endpoints, NoCloud `cidata` ISO creation, key pairs, security groups, image downloads, and a real KVM VM lifecycle on `virbr0`.

---

## 5. Provision 5 VMs with Terraform

Keep the LocalCloud EC2 server running in Terminal 1 (`nix run .#server`), then in Terminal 2:

### A. Build & Install the Custom Go Terraform Provider

```bash
nix run .#install-provider
# (or inside nix develop: ./terraform/scripts/install-provider.sh)
```

This compiles [`terraform/provider/`](../terraform/provider/) and installs `terraform-provider-localcloud_v0.1.0` into `~/.terraform.d/plugins/local.cloud/localcloud/localcloud/0.1.0/linux_amd64/`.

### B. Deploy the 5-VM Cluster

Inside `nix develop`:

```bash
cd terraform/examples/five_vms
terraform init
terraform plan
terraform apply
```

This creates a security group, generates an Ed25519 SSH key pair, and provisions 5 VMs (`demo-web-01`, `demo-web-02`, `demo-app-01`, `demo-app-02`, `demo-db-01`) via [`terraform/modules/vm_instance/`](../terraform/modules/vm_instance/).

### C. Save the Generated SSH Key & Connect

```bash
terraform output -raw ssh_private_key > demo-tf-key.pem
chmod 400 demo-tf-key.pem
terraform output ssh_commands

# Connect to any VM directly over virbr0:
ssh -i demo-tf-key.pem alpine@192.168.122.x
```

### D. Destroy All 5 VMs

```bash
terraform destroy
```

---

## 6. Configure Stacks with Ansible

Launch Ubuntu 24.04 (`ami-ubuntu2404`) or Debian 12 (`ami-debian12`) VMs in Bridge (`virbr0`) mode, then inside `nix develop`:

### A. Configure Inventory & Variables

```bash
cd ansible
cp inventory/hosts.ini.example inventory/hosts.ini
```

Edit `ansible/inventory/hosts.ini` with your VMs' `192.168.122.x` Private IPs, `ansible_user` (`ubuntu` or `debian`), and `ansible_ssh_private_key_file` path. Optionally customize ports, passwords, or the RabbitMQ Erlang cookie in [`ansible/inventory/group_vars/all.yml`](../ansible/inventory/group_vars/all.yml).

### B. Verify SSH Connectivity

```bash
ansible all -m ping
```

### C. Run Individual Playbooks or All Stacks

```bash
# 3-node Redis Cluster (ports 6379 + 16379)
ansible-playbook playbooks/redis-cluster.yml

# 3-node RabbitMQ Cluster (AMQP :5672, Management UI :15672)
ansible-playbook playbooks/rabbitmq-cluster.yml

# Jenkins LTS Server (Web UI :8080, prints initialAdminPassword)
ansible-playbook playbooks/jenkins.yml

# HashiCorp Vault Server (Raft storage + Web UI :8200)
ansible-playbook playbooks/vault.yml

# Or run all four stacks (or selected tags) via site.yml:
ansible-playbook playbooks/site.yml
ansible-playbook playbooks/site.yml --tags redis,vault
```

### D. Verify Deployed Services

All CLI verification tools (`redis-cli`, `curl`, `jq`, `ssh`) are already available inside `nix develop`:

```bash
# Redis Cluster
redis-cli -c -h 192.168.122.101 -p 6379 -a localcloud-redis-pass cluster info

# RabbitMQ Management UI -> http://192.168.122.111:15672
# Jenkins Web UI         -> http://192.168.122.121:8080
# HashiCorp Vault UI/API -> http://192.168.122.131:8200
```

---

## Related Documentation

- [NixOS Flake Reference](nixos-flake.md) — Included packages, `nix flake check` verification, and `nixosModules.default`.
- [AMI / Cloud Image Sources](ami-sources.md) — Official verified `qcow2` cloud image URLs.
- [Terraform Guide](../terraform/README.md) — Custom provider, `vm_instance` module, and 5-VM manifest details.
- [Ansible Playbooks Guide](ansible-playbooks.md) — Detailed playbook documentation and post-install steps.
