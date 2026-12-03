# LocalCloud Ansible Example Playbooks

Ready-to-use Ansible playbooks for provisioning common infrastructure stacks on your **LocalCloud EC2** virtual machines (targeted at **Ubuntu 24.04 LTS** / **Debian 12** cloud images connected to `virbr0` `192.168.122.0/24`).

## Included Playbooks

| Playbook | Target Group | Nodes | What It Builds |
| :--- | :--- | :---: | :--- |
| [playbooks/redis-cluster.yml](playbooks/redis-cluster.yml) | `[redis_cluster]` | 3 | 3-node Redis Cluster (ports `6379` + cluster bus `16379`), AOF persistence, password auth, idempotent `--cluster create`, and cluster health check. |
| [playbooks/rabbitmq-cluster.yml](playbooks/rabbitmq-cluster.yml) | `[rabbitmq_cluster]` | 3 | 3-node RabbitMQ Cluster with shared Erlang cookie, `/etc/hosts` peer mesh, `pause_minority` partition handling, Management UI (`:15672`), idempotent cluster join, and admin user setup. |
| [playbooks/jenkins.yml](playbooks/jenkins.yml) | `[jenkins]` | 1 | Jenkins LTS server with OpenJDK 21, official Jenkins APT repository, configurable systemd HTTP port (`:8080`), and prints the initial admin password on fresh installs. |
| [playbooks/vault.yml](playbooks/vault.yml) | `[vault]` | 1 | HashiCorp Vault server from the official HashiCorp APT repo with integrated Raft storage (`/opt/vault/data`), Web UI (`:8200`), and health verification. |
| [playbooks/site.yml](playbooks/site.yml) | All groups | 8 | Master playbook importing all four stacks (supports `--tags redis`, `rabbitmq`, `jenkins`, `vault`). |

## Quickstart

### 1. Provision Target VMs in LocalCloud EC2
Launch Ubuntu 24.04 (`ami-ubuntu2404`) or Debian 12 (`ami-debian12`) VMs in **Bridge (`virbr0`)** mode via the LocalCloud web UI or Terraform so each VM has a direct `192.168.122.x` IP and can communicate with its peers.

### 2. Create Your Inventory
```bash
cd ansible
cp inventory/hosts.ini.example inventory/hosts.ini
```
Edit `inventory/hosts.ini` with your VMs' `192.168.122.x` Private IPs, `ansible_user` (`ubuntu` or `debian`), and path to your `.pem` private key.

Optionally adjust passwords, ports, or Erlang cookie in [inventory/group_vars/all.yml](inventory/group_vars/all.yml).

### 3. Test SSH Connectivity
```bash
ansible all -m ping
```

### 4. Run Individual Playbooks (or All Stacks)

```bash
# 3-node Redis Cluster
ansible-playbook playbooks/redis-cluster.yml

# 3-node RabbitMQ Cluster
ansible-playbook playbooks/rabbitmq-cluster.yml

# Jenkins LTS Server
ansible-playbook playbooks/jenkins.yml

# HashiCorp Vault Server
ansible-playbook playbooks/vault.yml

# Or run everything together (or pick tags)
ansible-playbook playbooks/site.yml
ansible-playbook playbooks/site.yml --tags redis,vault
```

## Post-Install Verification

- **Redis Cluster**:
  ```bash
  redis-cli -c -h 192.168.122.101 -p 6379 -a localcloud-redis-pass cluster info
  redis-cli -c -h 192.168.122.101 -p 6379 -a localcloud-redis-pass set hello localcloud
  ```
- **RabbitMQ Cluster**:
  - Open `http://192.168.122.111:15672` (login: `admin` / `localcloud-rmq-pass`) and confirm all 3 nodes (`rabbit@rmq-1`, `rabbit@rmq-2`, `rabbit@rmq-3`) are green.
- **Jenkins**:
  - Open `http://192.168.122.121:8080` and paste the `Initial Admin Password` printed by the playbook.
- **HashiCorp Vault**:
  - Open `http://192.168.122.131:8200` to initialize and unseal via the UI, or run:
    ```bash
    ssh -i ~/.ssh/local-cloud-key.pem ubuntu@192.168.122.131 \
      'VAULT_ADDR=http://127.0.0.1:8200 vault operator init'
    ```
