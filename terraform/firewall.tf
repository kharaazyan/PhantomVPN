# Firewall rules for bot access, VPN traffic, diagnostics, and egress.

# ───────────────────────────────────────────────
# VPN traffic — XRay VLESS from relay (or direct)
# ───────────────────────────────────────────────

resource "google_compute_firewall" "vpn_traffic" {
  name      = "${local.full_prefix}-vpn-traffic"
  network   = google_compute_network.main.name
  direction = "INGRESS"
  priority  = 1000

  source_ranges = var.relay_enabled ? ["${local.relay_ip}/32"] : ["0.0.0.0/0"]
  target_tags   = ["vpn-server"]

  allow {
    protocol = "tcp"
    ports    = [tostring(var.vpn_port)]
  }

  description = var.relay_enabled ? "Allow XRay VLESS traffic from relay only" : "Allow XRay VLESS traffic (direct)"
}

# ───────────────────────────────────────────────
# SSH to VPN servers — ONLY from bot server IP + admin CIDRs
# ───────────────────────────────────────────────

resource "google_compute_firewall" "vpn_ssh" {
  name      = "${local.full_prefix}-vpn-ssh"
  network   = google_compute_network.main.name
  direction = "INGRESS"
  priority  = 900

  source_ranges = concat(
    [google_compute_address.bot.address],
    var.allowed_ssh_cidrs,
  )
  target_tags = ["vpn-server"]

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }

  description = "SSH to VPN servers from bot + admin IPs only"
}

# ───────────────────────────────────────────────
# SSH to bot server — admin CIDRs only
# ───────────────────────────────────────────────

resource "google_compute_firewall" "bot_ssh" {
  count = length(var.allowed_ssh_cidrs) > 0 ? 1 : 0

  name      = "${local.full_prefix}-bot-ssh"
  network   = google_compute_network.main.name
  direction = "INGRESS"
  priority  = 900

  source_ranges = var.allowed_ssh_cidrs
  target_tags   = ["bot-server"]

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }

  description = "SSH to bot server from admin IPs only"
}

# ───────────────────────────────────────────────
# ICMP — diagnostics for all servers
# ───────────────────────────────────────────────

resource "google_compute_firewall" "icmp" {
  name      = "${local.full_prefix}-icmp"
  network   = google_compute_network.main.name
  direction = "INGRESS"
  priority  = 1100

  source_ranges = ["0.0.0.0/0"]
  target_tags   = ["vpn-server", "bot-server"]

  allow {
    protocol = "icmp"
  }

  description = "Allow ICMP for diagnostics"
}

# ───────────────────────────────────────────────
# Egress — all outbound traffic
# ───────────────────────────────────────────────

resource "google_compute_firewall" "egress" {
  name      = "${local.full_prefix}-egress"
  network   = google_compute_network.main.name
  direction = "EGRESS"
  priority  = 1000

  destination_ranges = ["0.0.0.0/0"]
  target_tags        = ["vpn-server", "bot-server"]

  allow {
    protocol = "all"
  }

  description = "Allow all egress traffic"
}
