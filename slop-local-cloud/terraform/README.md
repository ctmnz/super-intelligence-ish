# LocalCloud Terraform Integration

Provision and manage LocalCloud EC2 virtual machines declaratively with Terraform using our custom Go provider (`local.cloud/localcloud/localcloud`), reusable `vm_instance` module, and 5-VM example manifest.

## Directory Layout

- `provider/` — Custom Terraform provider built with HashiCorp's `terraform-plugin-framework`:
  - **Resources**:
    - `localcloud_instance`: Full Create/Read/Update/Delete + `terraform import`, automatic stop/start on hardware/network changes, and optional DHCP IP waiting (`wait_for_ip`).
    - `localcloud_key_pair`: Generates Ed25519 SSH key pairs (returns sensitive `private_key`) or imports an existing `public_key`.
    - `localcloud_security_group`: Manages reusable port-forwarding rule profiles.
  - **Data Sources**:
    - `localcloud_image`: Looks up an AMI by `id` or `name`.
- `modules/vm_instance/` — Reusable Terraform module wrapping `localcloud_instance` with input validation, standardized default tags (`managed_by = "terraform"`, `environment`, `role`), and structured outputs.
- `examples/five_vms/` — Complete Terraform manifest that provisions a 5-VM cluster (`web-01`, `web-02`, `app-01`, `app-02`, `db-01`) with a generated SSH key pair, security group, and cloud-init MOTD/user-data.
- `scripts/install-provider.sh` — Compiles the Go provider binary and installs it into Terraform's local plugin directory (`~/.terraform.d/plugins/local.cloud/localcloud/localcloud/0.1.0/<os>_<arch>/`).

## Quickstart

### 1. Build & Install the Custom Provider

```bash
./terraform/scripts/install-provider.sh
```

### 2. Ensure LocalCloud EC2 Is Running & Has an AMI Downloaded

In one terminal:

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Make sure `ami-alpine321` (or whichever `image_id` you pass) is downloaded in the **AMIs / Images** tab.

### 3. Deploy the 5 VMs

```bash
cd terraform/examples/five_vms
terraform init
terraform plan
terraform apply
```

### 4. Save the Generated SSH Key & Connect

```bash
terraform output -raw ssh_private_key > demo-tf-key.pem
chmod 400 demo-tf-key.pem
terraform output ssh_commands
```

Then run any of the printed commands, e.g.:

```bash
ssh -i demo-tf-key.pem alpine@192.168.122.42
```

### 5. Destroy All 5 VMs Cleanly

```bash
terraform destroy
```
