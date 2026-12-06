# OpenTofu allows only one required_providers block per module, so the
# Proxmox requirement rides in as an override: it merges into the AWS root's
# block (or stands alone in a Proxmox-only root).
terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "0.125.1"
    }
  }
}
