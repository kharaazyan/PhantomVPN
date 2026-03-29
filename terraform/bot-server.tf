# GCP bot server instance for the Telegram bot and PostgreSQL.

# ───────────────────────────────────────────────
# Static IP
# ───────────────────────────────────────────────

resource "google_compute_address" "bot" {
  name   = "${local.full_prefix}-bot-ip"
  region = var.bot_region
}

# ───────────────────────────────────────────────
# Compute Instance
# ───────────────────────────────────────────────

resource "google_compute_instance" "bot" {
  name                      = "${local.full_prefix}-bot"
  machine_type              = var.bot_machine_type
  zone                      = var.bot_zone
  tags                      = ["bot-server"]
  labels                    = merge(local.common_labels, { role = "bot" })
  allow_stopping_for_update = true

  boot_disk {
    initialize_params {
      image = var.boot_image
      size  = var.bot_disk_size_gb
      type  = var.boot_disk_type
    }
    auto_delete = true
  }

  network_interface {
    subnetwork = google_compute_subnetwork.bot.id
    access_config {
      nat_ip = google_compute_address.bot.address
    }
  }

  metadata = {
    "ssh-keys" = local.admin_ssh_key
  }

  scheduling {
    automatic_restart   = true
    on_host_maintenance = "MIGRATE"
    preemptible         = false
  }

  service_account {
    scopes = ["logging-write", "monitoring-write"]
  }

  depends_on = [google_compute_address.bot]
}
