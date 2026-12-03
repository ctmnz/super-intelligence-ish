locals {
  default_tags = {
    managed_by  = "terraform"
    module      = "vm_instance"
    environment = var.environment
    role        = var.role
  }

  merged_tags = merge(local.default_tags, var.tags)
}

resource "localcloud_instance" "this" {
  name                = var.name
  image_id            = var.image_id
  instance_type       = var.instance_type
  vcpus               = var.vcpus
  memory_mb           = var.memory_mb
  disk_gb             = var.disk_gb
  state               = var.state
  key_pair_id         = var.key_pair_id
  security_group_id   = var.security_group_id
  network_mode        = var.network_mode
  bridge_name         = var.bridge_name
  static_ip           = var.static_ip
  user_data           = var.user_data
  default_password    = var.default_password
  tags                = local.merged_tags
  wait_for_ip         = var.wait_for_ip
  wait_for_ip_timeout = var.wait_for_ip_timeout
}
