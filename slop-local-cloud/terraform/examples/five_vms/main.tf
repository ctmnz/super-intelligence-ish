# Look up the requested AMI in LocalCloud EC2
data "localcloud_image" "base" {
  id = var.image_id
}

# Generate a dedicated Ed25519 SSH key pair for this 5-VM cluster
resource "localcloud_key_pair" "cluster" {
  name = "${var.cluster_name}-tf-key"
}

# Create a reusable security group for the cluster
resource "localcloud_security_group" "cluster" {
  name        = "${var.cluster_name}-tf-sg"
  description = "Managed by Terraform for ${var.cluster_name} 5-VM cluster"

  rules = [
    {
      protocol    = "tcp"
      guest_port  = 22
      description = "SSH access"
    },
    {
      protocol    = "tcp"
      guest_port  = 80
      description = "HTTP traffic"
    },
    {
      protocol    = "tcp"
      guest_port  = 8080
      description = "Application HTTP API"
    },
  ]
}

# Provision all 5 VMs using the reusable vm_instance Terraform module
module "vms" {
  source   = "../../modules/vm_instance"
  for_each = var.vms

  name              = "${var.cluster_name}-${each.key}"
  #image_id          = data.localcloud_image.base.id
  image_id          = "ami-4fc35eb7"
  instance_type     = each.value.instance_type
  vcpus             = each.value.vcpus
  memory_mb         = each.value.memory_mb
  disk_gb           = each.value.disk_gb
  key_pair_id       = localcloud_key_pair.cluster.id
  security_group_id = localcloud_security_group.cluster.id
  network_mode      = var.network_mode
  static_ip         = each.value.static_ip
  environment       = var.environment
  role              = each.value.role
  wait_for_ip       = var.wait_for_ip

  user_data = <<-EOT
    #!/bin/sh
    cat <<EOF > /etc/motd
    ==================================================
     LocalCloud VM : ${var.cluster_name}-${each.key}
     Role          : ${each.value.role} (${each.value.tier})
     Environment   : ${var.environment}
     Provisioned   : Terraform (vm_instance module)
    ==================================================
    EOF
    echo "${var.cluster_name}-${each.key}:${each.value.role}" > /tmp/node-info.txt
  EOT

  tags = {
    cluster = var.cluster_name
    tier    = each.value.tier
    node    = each.key
  }
}
