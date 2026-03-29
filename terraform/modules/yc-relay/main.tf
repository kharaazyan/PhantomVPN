# Yandex Cloud resources for the optional relay server.

# ───────────────────────────────────────────────
# Network
# ───────────────────────────────────────────────

resource "yandex_vpc_network" "relay" {
  name   = "${var.full_prefix}-relay-net"
  labels = var.labels
}

resource "yandex_vpc_subnet" "relay" {
  name           = "${var.full_prefix}-relay-subnet"
  zone           = var.zone
  network_id     = yandex_vpc_network.relay.id
  v4_cidr_blocks = ["10.1.0.0/24"]
  labels         = var.labels
}

# ───────────────────────────────────────────────
# Security Group
# ───────────────────────────────────────────────

resource "yandex_vpc_security_group" "relay" {
  name       = "${var.full_prefix}-relay-sg"
  network_id = yandex_vpc_network.relay.id

  # VLESS+Reality inbound (clients)
  ingress {
    protocol       = "TCP"
    port           = 443
    v4_cidr_blocks = ["0.0.0.0/0"]
    description    = "VLESS+Reality from clients"
  }

  # SSH from admin CIDRs
  dynamic "ingress" {
    for_each = length(var.allowed_ssh_cidrs) > 0 ? [1] : []
    content {
      protocol       = "TCP"
      port           = 22
      v4_cidr_blocks = var.allowed_ssh_cidrs
      description    = "SSH from admin IPs"
    }
  }

  # SSH from bot server
  ingress {
    protocol       = "TCP"
    port           = 22
    v4_cidr_blocks = ["${var.bot_server_ip}/32"]
    description    = "SSH from bot server"
  }

  # All egress
  egress {
    protocol       = "ANY"
    v4_cidr_blocks = ["0.0.0.0/0"]
    description    = "All outbound traffic"
  }

  labels = var.labels
}

# ───────────────────────────────────────────────
# Static IP
# ───────────────────────────────────────────────

resource "yandex_vpc_address" "relay" {
  name = "${var.full_prefix}-relay-ip"

  external_ipv4_address {
    zone_id = var.zone
  }

  labels = var.labels
}

# ───────────────────────────────────────────────
# Compute Instance
# ───────────────────────────────────────────────

data "yandex_compute_image" "ubuntu" {
  family = "ubuntu-2204-lts"
}

resource "yandex_compute_instance" "relay" {
  name                      = "${var.full_prefix}-relay"
  platform_id               = var.platform_id
  zone                      = var.zone
  allow_stopping_for_update = true

  resources {
    cores  = var.cores
    memory = var.memory
  }

  boot_disk {
    initialize_params {
      image_id = data.yandex_compute_image.ubuntu.id
      size     = var.disk_size
      type     = "network-ssd"
    }
  }

  network_interface {
    subnet_id          = yandex_vpc_subnet.relay.id
    nat                = true
    nat_ip_address     = yandex_vpc_address.relay.external_ipv4_address[0].address
    security_group_ids = [yandex_vpc_security_group.relay.id]
  }

  metadata = {
    ssh-keys = join("\n", [
      for key in var.ssh_pub_keys : "${var.ssh_user}:${trimspace(key)}"
    ])
    user-data = <<-CLOUDCFG
      #cloud-config
      users:
        - default
        - name: ${var.ssh_user}
          shell: /bin/bash
          groups: sudo
          sudo: "ALL=(ALL) NOPASSWD:ALL"
          lock_passwd: true
          ssh_authorized_keys:
${join("\n", [for key in var.ssh_pub_keys : "            - ${trimspace(key)}"])}
    CLOUDCFG
  }

  labels = var.labels
}
