# Network layout: one shared VPC plus per-region subnets.

resource "google_compute_network" "main" {
  name                    = "${local.full_prefix}-vpc"
  auto_create_subnetworks = false
}

# ───────────────────────────────────────────────
# VPN subnets — one per VPN region
# ───────────────────────────────────────────────

resource "google_compute_subnetwork" "vpn" {
  for_each = local.vpn_regions

  name                     = "${local.full_prefix}-vpn-${each.key}"
  ip_cidr_range            = each.value.subnet_cidr
  region                   = each.key
  network                  = google_compute_network.main.id
  private_ip_google_access = true
}

# ───────────────────────────────────────────────
# Bot subnet
# ───────────────────────────────────────────────

resource "google_compute_subnetwork" "bot" {
  name                     = "${local.full_prefix}-bot"
  ip_cidr_range            = local.bot_subnet_cidr
  region                   = var.bot_region
  network                  = google_compute_network.main.id
  private_ip_google_access = true
}
