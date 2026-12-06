terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = ">= 0.125.1, < 0.126"
    }
  }
}

locals {
  fedora_image = "Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2"
  # Give each node its own import volume so independent states and modules
  # cannot delete one another's source image.
  image_prefix = substr(sha256("${var.name_prefix}/${var.name}"), 0, 16)
  data_serial  = "keel-data"
  cloud_init = "#cloud-config\n${yamlencode({
    disable_root = false
    ssh_pwauth   = false
    users = [
      {
        name                = "root"
        ssh_authorized_keys = [var.ssh_root_key]
      },
      {
        groups              = ["wheel"]
        name                = var.execution_user
        shell               = "/bin/bash"
        ssh_authorized_keys = [var.ssh_execution_key]
        sudo                = "ALL=(ALL) NOPASSWD:ALL"
      },
    ]
    packages = ["qemu-guest-agent"]
    runcmd   = [["systemctl", "enable", "--now", "qemu-guest-agent.service"]]
  })}"
}

resource "proxmox_download_file" "fedora" {
  node_name           = var.node
  datastore_id        = var.image_storage
  content_type        = "import"
  file_name           = "${local.image_prefix}-${local.fedora_image}"
  url                 = "https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/${local.fedora_image}"
  checksum_algorithm  = "sha256"
  checksum            = "50bdc5e70f6a24f540932d15411c1c6ae9fcfa40fb990d876d83c5cc823b2ad0"
  overwrite_unmanaged = false
}

resource "proxmox_virtual_environment_vm" "node" {
  name            = var.name
  node_name       = var.node
  vm_id           = var.vm_id
  boot_order      = ["virtio0"]
  started         = false
  stop_on_destroy = true

  cpu {
    cores = var.cores
  }

  memory {
    dedicated = var.memory_mb
  }

  disk {
    datastore_id = var.storage
    import_from  = proxmox_download_file.fedora.id
    interface    = "virtio0"
    size         = var.root_gb
  }

  disk {
    datastore_id = var.storage
    interface    = "virtio1"
    serial       = local.data_serial
    size         = var.data_gb
  }

  cdrom {
    interface = "ide0"
    file_id   = "none"
  }

  network_device {
    bridge = var.bridge
  }

  agent {
    enabled = true

    # The bootstrap resource starts the VM and waits for a LAN address.
    wait_for_ip {
      disabled = true
    }
  }

  lifecycle {
    ignore_changes = [started]
  }
}

resource "proxmox_cloudinit_bootstrap" "node" {
  vm_id        = proxmox_virtual_environment_vm.node.vm_id
  datastore_id = var.image_storage
  interface    = "ide0"
  user_data    = local.cloud_init

  lifecycle {
    replace_triggered_by = [proxmox_virtual_environment_vm.node.id]
  }
}
