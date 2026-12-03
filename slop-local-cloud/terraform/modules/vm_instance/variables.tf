variable "name" {
  description = "Instance name and cloud-init hostname."
  type        = string
}

variable "image_id" {
  description = "AMI / image ID to launch (must already be downloaded in LocalCloud)."
  type        = string
}

variable "instance_type" {
  description = "EC2-style instance type preset (t3.nano, t3.micro, t3.small, t3.medium, t3.large)."
  type        = string
  default     = "t3.micro"
}

variable "vcpus" {
  description = "Optional vCPU count override (defaults to instance_type preset)."
  type        = number
  default     = null

  validation {
    condition     = var.vcpus == null || (var.vcpus >= 1 && var.vcpus <= 64)
    error_message = "vcpus must be between 1 and 64."
  }
}

variable "memory_mb" {
  description = "Optional memory override in MiB (defaults to instance_type preset)."
  type        = number
  default     = null

  validation {
    condition     = var.memory_mb == null || (var.memory_mb >= 128 && var.memory_mb <= 131072)
    error_message = "memory_mb must be between 128 and 131072."
  }
}

variable "disk_gb" {
  description = "Optional root volume size in GB (defaults to instance_type preset; grow-only on update)."
  type        = number
  default     = null

  validation {
    condition     = var.disk_gb == null || (var.disk_gb >= 1 && var.disk_gb <= 2000)
    error_message = "disk_gb must be between 1 and 2000."
  }
}

variable "state" {
  description = "Desired power state of the VM ('running' or 'stopped')."
  type        = string
  default     = "running"

  validation {
    condition     = contains(["running", "stopped"], var.state)
    error_message = "state must be either 'running' or 'stopped'."
  }
}

variable "key_pair_id" {
  description = "Optional SSH key pair ID injected via cloud-init."
  type        = string
  default     = null
}

variable "security_group_id" {
  description = "Security group ID attached to the VM."
  type        = string
  default     = "sg-default"
}

variable "network_mode" {
  description = "Network mode: 'bridge' (direct internal IP on virbr0) or 'user' (SLIRP NAT). Leave null to auto-detect."
  type        = string
  default     = null

  validation {
    condition     = var.network_mode == null || contains(["bridge", "user"], var.network_mode)
    error_message = "network_mode must be 'bridge', 'user', or null."
  }
}

variable "bridge_name" {
  description = "Optional host Linux bridge name (e.g. 'virbr0') when using bridge networking."
  type        = string
  default     = null
}

variable "static_ip" {
  description = "Optional static IPv4 on the bridge subnet (e.g. '192.168.122.50'). Leave null for DHCP."
  type        = string
  default     = null
}

variable "user_data" {
  description = "Cloud-init user-data script or #cloud-config YAML."
  type        = string
  default     = ""
}

variable "default_password" {
  description = "Optional console/SSH password configured via cloud-init."
  type        = string
  default     = null
  sensitive   = true
}

variable "tags" {
  description = "Additional key-value tags merged with module default tags."
  type        = map(string)
  default     = {}
}

variable "environment" {
  description = "Environment tag applied to the instance (e.g. dev, staging, prod)."
  type        = string
  default     = "local"
}

variable "role" {
  description = "Logical workload role tag (e.g. web, app, db)."
  type        = string
  default     = "general"
}

variable "wait_for_ip" {
  description = "Whether Terraform should wait for the guest's DHCP private_ip before finishing apply."
  type        = bool
  default     = true
}

variable "wait_for_ip_timeout" {
  description = "Timeout in seconds when wait_for_ip is enabled."
  type        = number
  default     = 25
}
