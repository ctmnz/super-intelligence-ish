variable "localcloud_endpoint" {
  description = "Base URL of the running LocalCloud EC2 FastAPI server."
  type        = string
  default     = "http://127.0.0.1:8000"
}

variable "image_id" {
  description = "AMI ID to launch for all 5 VMs (must already be downloaded in LocalCloud)."
  type        = string
  default     = "ami-alpine321"
}

variable "cluster_name" {
  description = "Logical cluster prefix used for naming resources and tags."
  type        = string
  default     = "demo"
}

variable "environment" {
  description = "Environment label applied via module tags."
  type        = string
  default     = "dev"
}

variable "network_mode" {
  description = "Network mode ('bridge', 'user', or null to auto-select bridge when available)."
  type        = string
  default     = null
}

variable "wait_for_ip" {
  description = "Wait for each bridged VM to acquire a DHCP IP before completing terraform apply."
  type        = bool
  default     = true
}

variable "vms" {
  description = "Map of 5 virtual machine specifications to provision via the vm_instance module."
  type = map(object({
    role          = string
    instance_type = string
    vcpus         = optional(number)
    memory_mb     = optional(number)
    disk_gb       = optional(number)
    static_ip     = optional(string)
    tier          = string
  }))

  default = {
    web-01 = {
      role          = "frontend"
      tier          = "web"
      instance_type = "t3.nano"
      vcpus         = 1
      memory_mb     = 512
      disk_gb       = 5
    }
    web-02 = {
      role          = "frontend"
      tier          = "web"
      instance_type = "t3.nano"
      vcpus         = 1
      memory_mb     = 512
      disk_gb       = 5
    }
    app-01 = {
      role          = "backend"
      tier          = "app"
      instance_type = "t3.nano"
      vcpus         = 1
      memory_mb     = 512
      disk_gb       = 5
    }
    app-02 = {
      role          = "backend"
      tier          = "app"
      instance_type = "t3.nano"
      vcpus         = 1
      memory_mb     = 512
      disk_gb       = 5
    }
    db-01 = {
      role          = "database"
      tier          = "data"
      instance_type = "t3.micro"
      vcpus         = 1
      memory_mb     = 1024
      disk_gb       = 8
    }
  }
}
