terraform {
  required_version = ">= 1.5.0"

  required_providers {
    localcloud = {
      source  = "local.cloud/localcloud/localcloud"
      version = "~> 0.1.0"
    }
  }
}
