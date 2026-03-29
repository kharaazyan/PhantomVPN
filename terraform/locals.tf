# Derived values shared across the Terraform stack.

locals {
  # Full prefix with environment — used in ALL resource names
  # Change var.environment to get unique names across deployments
  full_prefix = "${var.name_prefix}-${var.environment}"

  common_labels = {
    project     = "phantom"
    environment = var.environment
    managed_by  = "terraform"
  }

  admin_ssh_key = "${var.ssh_user}:${file(pathexpand(var.ssh_pub_key_path))}"

  auto_provision = nonsensitive(var.telegram_bot_token != "" && var.telegram_owner_id != "")

  # Assign default subnet CIDRs if not specified
  vpn_regions = {
    for k, v in var.vpn_regions : k => merge(v, {
      subnet_cidr = v.subnet_cidr != "" ? v.subnet_cidr : cidrsubnet("10.0.0.0/16", 8, index(keys(var.vpn_regions), k) + 1)
    })
  }

  bot_subnet_cidr = "10.0.250.0/24"

  # Server registry JSON for bot config (list of objects with region key)
  servers_json = jsonencode([
    for k, v in var.vpn_regions : {
      region         = k
      ip             = google_compute_address.vpn[k].address
      country_code   = v.country_code
      display_name   = v.display_name
      zone           = v.zone
      ssh_user       = var.ssh_user
      relay_ip       = var.relay_enabled ? module.relay[0].relay_ip : ""
      relay_ssh_user = var.relay_enabled ? var.relay_ssh_user : ""
    }
  ])

  # VPN server map for relay provisioning (region → {ip, port})
  vpn_servers_for_relay = jsonencode({
    for k, v in var.vpn_regions : k => {
      ip   = google_compute_address.vpn[k].address
      port = var.vpn_port
    }
  })

  relay_ip = var.relay_enabled ? module.relay[0].relay_ip : ""
}
