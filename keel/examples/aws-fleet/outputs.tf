output "nodes" {
  description = "Fleet nodes keyed by name, in the shape keel ssh and future Ansible inventory read."
  value = {
    "builder-1" = {
      instance_id      = module.builder_1.instance_id
      public_ip        = module.builder_1.public_ip
      private_ip       = module.builder_1.private_ip
      admin_user       = module.builder_1.admin_user
      exec_user        = module.builder_1.exec_user
      data_device_name = module.builder_1.data_device_name
    }
  }
}
