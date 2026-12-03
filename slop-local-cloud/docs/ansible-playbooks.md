# Ansible Playbooks Guide

This guide documents the Ansible playbooks included in [`ansible/`](../ansible/) for provisioning common infrastructure stacks on **LocalCloud EC2** virtual machines:

- **Redis Cluster** (3 master nodes)
- **RabbitMQ Cluster** (3 nodes with Management UI)
- **Jenkins LTS Server**
- **HashiCorp Vault Server** (integrated Raft storage + Web UI)

> **Target OS**: The playbooks are designed for **Ubuntu 24.04 LTS** (`ami-ubuntu2404`) or **Debian 12** (`ami-debian12`) cloud images attached to the **`virbr0`** bridge network (`192.168.122.0/24`) so all nodes can communicate directly by Private IP.

---

## Directory Structure

```text
ansible/
├── ansible.cfg                         # Default inventory, sudo privilege escalation, SSH pipelining
├── inventory/
│   ├── hosts.ini.example               # Example inventory with all 4 host groups
│   └── group_vars/
│       └── all.yml                     # Shared ports, credentials, Erlang cookie, Vault settings
├── playbooks/
│   ├── site.yml                        # Master playbook importing all 4 stacks (tagged)
│   ├── redis-cluster.yml               # 3-node Redis Cluster
│   ├── rabbitmq-cluster.yml            # 3-node RabbitMQ Cluster
│   ├── jenkins.yml                     # Jenkins LTS server
│   └── vault.yml                       # HashiCorp Vault server
└── templates/
    ├── redis.conf.j2                   # Redis Cluster configuration template
    ├── rabbitmq.conf.j2                # RabbitMQ cluster & classic peer discovery template
    └── vault.hcl.j2                    # Vault Raft storage & listener configuration template
```

---

## Prerequisites

1. **LocalCloud EC2 running** (`uv run uvicorn app.main:app --host 127.0.0.1 --port 8000`).
2. **Ubuntu 24.04 or Debian 12 AMI downloaded** in the **AMIs / Images** tab.
3. **Target VMs launched in Bridge (`virbr0`) mode** (via the LocalCloud web UI or Terraform) with an SSH key pair attached:
   - 3 VMs for Redis Cluster (recommended: `t3.nano` or `t3.micro`)
   - 3 VMs for RabbitMQ Cluster (recommended: `t3.micro`)
   - 1 VM for Jenkins (recommended: `t3.small`, 2 vCPU / 2 GiB RAM)
   - 1 VM for HashiCorp Vault (recommended: `t3.micro`)
4. **Ansible installed locally** (`ansible-playbook --version`).

---

## Step 1: Configure Inventory & Variables

Copy the example inventory and replace the IP addresses with your VMs' `192.168.122.x` Private IPs:

```bash
cd ansible
cp inventory/hosts.ini.example inventory/hosts.ini
```

Example `ansible/inventory/hosts.ini`:

```ini
[redis_cluster]
redis-1 ansible_host=192.168.122.101
redis-2 ansible_host=192.168.122.102
redis-3 ansible_host=192.168.122.103

[rabbitmq_cluster]
rmq-1 ansible_host=192.168.122.111
rmq-2 ansible_host=192.168.122.112
rmq-3 ansible_host=192.168.122.113

[jenkins]
jenkins-1 ansible_host=192.168.122.121

[vault]
vault-1 ansible_host=192.168.122.131

[all:vars]
ansible_user=ubuntu
ansible_ssh_private_key_file=~/.ssh/local-cloud-key.pem
```

> Make sure your private key has strict permissions: `chmod 400 ~/.ssh/local-cloud-key.pem`.

### Configurable Variables (`ansible/inventory/group_vars/all.yml`)

| Variable | Default | Used By |
| :--- | :--- | :--- |
| `redis_port` | `6379` | Redis client port |
| `redis_cluster_bus_port` | `16379` | Redis cluster gossip bus port |
| `redis_password` | `localcloud-redis-pass` | Redis `requirepass` & `masterauth` |
| `redis_cluster_node_timeout` | `5000` | Cluster node failure timeout (ms) |
| `rabbitmq_erlang_cookie` | `LOCALCLOUD_RABBITMQ_SHARED_COOKIE_CHANGE_ME` | Shared Erlang distribution cookie across all 3 nodes |
| `rabbitmq_amqp_port` | `5672` | RabbitMQ AMQP port |
| `rabbitmq_management_port` | `15672` | RabbitMQ HTTP Management UI port |
| `rabbitmq_admin_user` | `admin` | RabbitMQ admin username |
| `rabbitmq_admin_password` | `localcloud-rmq-pass` | RabbitMQ admin password |
| `jenkins_http_port` | `8080` | Jenkins Web UI port |
| `jenkins_java_package` | `openjdk-21-jre` | Java runtime package for Jenkins |
| `vault_port` | `8200` | Vault HTTP API & Web UI port |
| `vault_cluster_port` | `8201` | Vault Raft cluster port |
| `vault_data_dir` | `/opt/vault/data` | Vault integrated Raft storage directory |
| `vault_tls_disable` | `true` | Disables TLS for local lab convenience |
| `vault_ui_enabled` | `true` | Enables Vault Web UI |

---

## Step 2: Verify SSH Connectivity

```bash
cd ansible
ansible all -m ping
```

All reachable VMs should respond with `"ping": "pong"`.

---

## Step 3: Run the Playbooks

### 1. Redis Cluster (3 Nodes)

```bash
ansible-playbook playbooks/redis-cluster.yml
```

**What it does:**
- Verifies at least 3 hosts are in `[redis_cluster]`.
- Installs `redis-server` and `redis-tools`.
- Renders `redis.conf` with `cluster-enabled yes`, `cluster-announce-ip` set to each VM's bridge IP, AOF persistence, and password auth.
- Waits for ports `6379` and `16379` on all 3 nodes.
- Idempotently runs `redis-cli --cluster create ... --cluster-replicas 0 --cluster-yes` if `cluster_state:ok` is not yet active, then prints `cluster nodes`.

**Verify:**
```bash
redis-cli -c -h 192.168.122.101 -p 6379 -a localcloud-redis-pass cluster info
redis-cli -c -h 192.168.122.101 -p 6379 -a localcloud-redis-pass set greeting "hello-localcloud"
redis-cli -c -h 192.168.122.102 -p 6379 -a localcloud-redis-pass get greeting
```

---

### 2. RabbitMQ Cluster (3 Nodes)

```bash
ansible-playbook playbooks/rabbitmq-cluster.yml
```

**What it does:**
- Verifies at least 3 hosts are in `[rabbitmq_cluster]`.
- Sets short hostnames (`rmq-1`, `rmq-2`, `rmq-3`) and adds all 3 peers to `/etc/hosts` so Erlang node discovery works without external DNS.
- Installs `rabbitmq-server`, synchronizes `/var/lib/rabbitmq/.erlang.cookie` (`0400`), deploys `rabbitmq.conf` with `pause_minority` partition handling and classic peer discovery, and enables `rabbitmq_management`.
- Idempotently joins secondary nodes (`rmq-2`, `rmq-3`) to `rabbit@rmq-1`.
- Creates the administrator user (`admin`) with full permissions on `/` and prints `rabbitmqctl cluster_status`.

**Verify:**
- Open **http://192.168.122.111:15672** in your browser and log in with `admin` / `localcloud-rmq-pass`.
- All 3 nodes (`rabbit@rmq-1`, `rabbit@rmq-2`, `rabbit@rmq-3`) should appear online in the Overview panel.

---

### 3. Jenkins LTS Server

```bash
ansible-playbook playbooks/jenkins.yml
```

**What it does:**
- Installs OpenJDK 21 (`openjdk-21-jre`), `git`, and prerequisites.
- Adds the official Jenkins LTS GPG key (`/etc/apt/keyrings/jenkins-keyring.asc`) and APT repository.
- Installs `jenkins`, configures the HTTP port via a systemd drop-in override (`/etc/systemd/system/jenkins.service.d/override.conf`), and enables/starts the service.
- Waits for port `8080` and prints the `Initial Admin Password` on fresh installations.

**Verify:**
- Open **http://192.168.122.121:8080** and enter the printed initial admin password to complete the setup wizard.

---

### 4. HashiCorp Vault Server

```bash
ansible-playbook playbooks/vault.yml
```

**What it does:**
- Adds the official HashiCorp GPG key (`/etc/apt/keyrings/hashicorp-archive-keyring.gpg`) and APT repository.
- Installs `vault`, creates `/opt/vault/data`, and renders `/etc/vault.d/vault.hcl` with integrated Raft storage and Web UI enabled.
- Sets `VAULT_ADDR` in `/etc/profile.d/vault.sh`, starts `vault`, checks `/v1/sys/health`, and prints initialization instructions.

**Verify & Initialize:**
- Open **http://192.168.122.131:8200** to initialize and unseal Vault through the Web UI, **or** run via SSH:
  ```bash
  ssh -i ~/.ssh/local-cloud-key.pem ubuntu@192.168.122.131 \
    'VAULT_ADDR=http://127.0.0.1:8200 vault operator init'
  ```
- Unseal with 3 of the 5 generated unseal keys (`vault operator unseal <key>`) and log in with the Initial Root Token.

---

### Running All Stacks Together (or Selective Tags)

Use the master playbook [`playbooks/site.yml`](../ansible/playbooks/site.yml):

```bash
# Provision all 4 stacks
ansible-playbook playbooks/site.yml

# Provision only selected stacks
ansible-playbook playbooks/site.yml --tags redis
ansible-playbook playbooks/site.yml --tags rabbitmq,vault
```

---

## Syntax Check & Dry Validation

Before running against live VMs, you can validate playbook syntax and inventory targeting:

```bash
cd ansible
ansible-playbook -i inventory/hosts.ini.example --syntax-check playbooks/site.yml
ansible-playbook -i inventory/hosts.ini.example --list-hosts playbooks/site.yml
```
