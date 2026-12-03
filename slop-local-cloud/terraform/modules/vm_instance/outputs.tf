output "id" {
  description = "EC2-style instance ID."
  value       = localcloud_instance.this.id
}

output "name" {
  description = "Instance name."
  value       = localcloud_instance.this.name
}

output "state" {
  description = "Current instance state."
  value       = localcloud_instance.this.state
}

output "private_ip" {
  description = "Private IPv4 address of the instance."
  value       = localcloud_instance.this.private_ip
}

output "mac_address" {
  description = "MAC address assigned to the VM."
  value       = localcloud_instance.this.mac_address
}

output "network_mode" {
  description = "Resolved network mode (bridge or user)."
  value       = localcloud_instance.this.network_mode
}

output "bridge_name" {
  description = "Linux bridge attached to the VM (when in bridge mode)."
  value       = localcloud_instance.this.bridge_name
}

output "ssh_command" {
  description = "Ready-to-use SSH command for connecting to the instance."
  value       = localcloud_instance.this.ssh_command
}

output "specs" {
  description = "Effective compute and storage specs."
  value = {
    instance_type = localcloud_instance.this.instance_type
    vcpus         = localcloud_instance.this.vcpus
    memory_mb     = localcloud_instance.this.memory_mb
    disk_gb       = localcloud_instance.this.disk_gb
  }
}

output "tags" {
  description = "All tags attached to the instance."
  value       = localcloud_instance.this.tags
}
