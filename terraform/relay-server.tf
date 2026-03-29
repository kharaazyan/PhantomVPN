# Optional Yandex Cloud relay module.
# Resources are created only when relay_enabled is set to true.

module "relay" {
  count  = var.relay_enabled ? 1 : 0
  source = "./modules/yc-relay"

  # Naming
  full_prefix = local.full_prefix
  labels      = local.common_labels

  # Instance config
  zone        = var.relay_zone
  platform_id = var.relay_platform_id
  cores       = var.relay_cores
  memory      = var.relay_memory
  disk_size   = var.relay_disk_size

  # SSH & network
  ssh_user = var.relay_ssh_user
  ssh_pub_keys = [
    file(pathexpand(var.ssh_pub_key_path)),
    tls_private_key.bot_vpn.public_key_openssh,
  ]
  allowed_ssh_cidrs = var.allowed_ssh_cidrs
  bot_server_ip     = google_compute_address.bot.address
}
