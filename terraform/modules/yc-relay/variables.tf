# Input variables for the Yandex Cloud relay module.

# Provider "yandex" is inherited from root — no credential variables here.

# ── Naming & labels ──────────────────────────────

variable "full_prefix" {
  type        = string
  description = "Full resource name prefix (e.g. phantom-vpn-dev)"
}

variable "labels" {
  type        = map(string)
  default     = {}
  description = "Common labels for all resources"
}

# ── Instance configuration ───────────────────────

variable "zone" {
  type        = string
  default     = "ru-central1-a"
  description = "Yandex Cloud zone"
}

variable "platform_id" {
  type        = string
  default     = "standard-v3"
  description = "Compute platform ID"
}

variable "cores" {
  type        = number
  default     = 3
  description = "CPU cores"
}

variable "memory" {
  type        = number
  default     = 4
  description = "RAM in GB"
}

variable "disk_size" {
  type        = number
  default     = 25
  description = "Boot disk size in GB"
}

# ── SSH & network ────────────────────────────────

variable "ssh_user" {
  type        = string
  default     = "phantom"
  description = "SSH user for relay server"
}

variable "ssh_pub_keys" {
  type        = list(string)
  description = "List of SSH public keys (admin + bot)"
}

variable "allowed_ssh_cidrs" {
  type        = list(string)
  default     = []
  description = "CIDR ranges allowed for SSH access"
}

variable "bot_server_ip" {
  type        = string
  description = "Bot server IP (for SSH security group rule)"
}
