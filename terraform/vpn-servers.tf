# GCP VPN server instances created once per configured region.

# ───────────────────────────────────────────────
# Static IPs
# ───────────────────────────────────────────────

resource "google_compute_address" "vpn" {
  for_each = var.vpn_regions

  name   = "${local.full_prefix}-vpn-ip-${each.key}"
  region = each.key
}

# ───────────────────────────────────────────────
# Compute Instances
# ───────────────────────────────────────────────

resource "google_compute_instance" "vpn" {
  for_each = var.vpn_regions

  name         = "${local.full_prefix}-vpn-${lower(each.value.country_code)}"
  machine_type = each.value.machine_type
  zone         = each.value.zone
  tags         = ["vpn-server"]
  labels = merge(local.common_labels, {
    role    = "vpn"
    country = lower(each.value.country_code)
  })
  allow_stopping_for_update = true

  boot_disk {
    initialize_params {
      image = var.boot_image
      size  = each.value.disk_size_gb
      type  = var.boot_disk_type
    }
    auto_delete = true
  }

  network_interface {
    subnetwork = google_compute_subnetwork.vpn[each.key].id
    access_config {
      nat_ip = google_compute_address.vpn[each.key].address
    }
  }

  # Admin SSH key + bot-generated SSH key
  metadata = {
    "ssh-keys" = join("\n", [
      local.admin_ssh_key,
      "${var.ssh_user}:${tls_private_key.bot_vpn.public_key_openssh}",
    ])
  }

  scheduling {
    automatic_restart   = true
    on_host_maintenance = "MIGRATE"
    preemptible         = false
  }

  service_account {
    scopes = ["logging-write", "monitoring-write"]
  }

  depends_on = [google_compute_address.vpn]
}
