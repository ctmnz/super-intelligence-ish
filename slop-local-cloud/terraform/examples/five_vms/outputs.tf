output "image" {
  description = "Resolved AMI used for the 5 VMs."
  value = {
    id           = data.localcloud_image.base.id
    name         = data.localcloud_image.base.name
    default_user = data.localcloud_image.base.default_user
    status       = data.localcloud_image.base.status
  }
}

output "key_pair_name" {
  description = "Name of the generated SSH key pair."
  value       = localcloud_key_pair.cluster.name
}

output "ssh_private_key" {
  description = "Generated Ed25519 private key PEM. Save via: terraform output -raw ssh_private_key > demo-tf-key.pem && chmod 400 demo-tf-key.pem"
  value       = localcloud_key_pair.cluster.private_key
  sensitive   = true
}

output "vms" {
  description = "Summary of all 5 provisioned virtual machines."
  value = {
    for k, vm in module.vms : k => {
      id           = vm.id
      name         = vm.name
      state        = vm.state
      network_mode = vm.network_mode
      bridge_name  = vm.bridge_name
      private_ip   = vm.private_ip
      mac_address  = vm.mac_address
      ssh_command  = vm.ssh_command
      specs        = vm.specs
      tags         = vm.tags
    }
  }
}

output "ssh_commands" {
  description = "Quick map of SSH commands for all 5 VMs."
  value = {
    for k, vm in module.vms : k => vm.ssh_command
  }
}
