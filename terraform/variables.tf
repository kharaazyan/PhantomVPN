# Input variables for the Terraform stack.

# ───────────────────────────────────────────────
# Project
# ───────────────────────────────────────────────

variable "project_id" {
  type        = string
  description = "GCP Project ID"
}

variable "environment" {
  type        = string
  default     = "production"
  description = "Environment name (production, staging, dev)"

  validation {
    condition     = contains(["production", "staging", "dev"], var.environment)
    error_message = "Environment must be one of: production, staging, dev."
  }
}

variable "name_prefix" {
  type        = string
  default     = "phantom"
  description = "Prefix for all resource names"
}

# ───────────────────────────────────────────────
# SSH
# ───────────────────────────────────────────────

variable "ssh_user" {
  type        = string
  description = "SSH username for VM access"
}

variable "ssh_pub_key_path" {
  type        = string
  default     = "~/.ssh/id_rsa.pub"
  description = "Path to SSH public key file"
}

variable "ssh_private_key_path" {
  type        = string
  default     = "~/.ssh/id_rsa"
  description = "Path to SSH private key file (used by provisioner)"
}

variable "allowed_ssh_cidrs" {
  type        = list(string)
  default     = []
  description = "CIDR ranges allowed for SSH access (empty = SSH closed from internet)"
}

# ───────────────────────────────────────────────
# Bot Server
# ───────────────────────────────────────────────

variable "bot_region" {
  type        = string
  default     = "us-central1"
  description = "GCP region for bot + DB server"
}

variable "bot_zone" {
  type        = string
  default     = "us-central1-a"
  description = "GCP zone for bot server"
}

variable "bot_machine_type" {
  type        = string
  default     = "e2-small"
  description = "Machine type for bot server"
}

variable "bot_disk_size_gb" {
  type        = number
  default     = 20
  description = "Boot disk size for bot server (GB)"
}

# ───────────────────────────────────────────────
# VPN Servers (multi-region)
# ───────────────────────────────────────────────

variable "vpn_regions" {
  type = map(object({
    zone         = string
    country_code = string
    display_name = optional(string, "")
    machine_type = optional(string, "e2-small")
    disk_size_gb = optional(number, 20)
    subnet_cidr  = optional(string, "")
  }))
  description = "Map of VPN server regions. Key = GCP region, value = config. display_name = pretty name with flag for bot UI."

  validation {
    condition     = length(var.vpn_regions) > 0
    error_message = "At least one VPN region must be specified."
  }
}

variable "vpn_port" {
  type        = number
  default     = 10443
  description = "XRay VLESS internal VPN port (relay → GCP)"
}

# ───────────────────────────────────────────────
# Common VM settings
# ───────────────────────────────────────────────

variable "boot_image" {
  type        = string
  default     = "projects/ubuntu-os-cloud/global/images/family/ubuntu-2204-lts"
  description = "Boot disk image for all VMs"
}

variable "boot_disk_type" {
  type        = string
  default     = "pd-balanced"
  description = "Boot disk type (pd-standard, pd-balanced, pd-ssd)"

  validation {
    condition     = contains(["pd-standard", "pd-balanced", "pd-ssd"], var.boot_disk_type)
    error_message = "Disk type must be one of: pd-standard, pd-balanced, pd-ssd."
  }
}

# ───────────────────────────────────────────────
# Telegram Bot
# ───────────────────────────────────────────────

variable "telegram_bot_token" {
  type        = string
  sensitive   = true
  default     = ""
  description = "Telegram bot token — if set, provisioner auto-installs everything"
}

variable "telegram_owner_id" {
  type        = string
  default     = ""
  description = "Telegram owner ID"
}

# ───────────────────────────────────────────────
# Yandex Cloud (Relay Server)
# ───────────────────────────────────────────────

variable "relay_enabled" {
  type        = bool
  default     = false
  description = "Enable Yandex Cloud relay server for bypassing mobile blocks"
}

variable "yandex_cloud_id" {
  type        = string
  default     = ""
  description = "Yandex Cloud ID"
}

variable "yandex_folder_id" {
  type        = string
  default     = ""
  description = "Yandex Cloud Folder ID"
}

variable "yandex_sa_key_file" {
  type        = string
  default     = ""
  description = "Path to Yandex Cloud service account key JSON file"
}

variable "relay_zone" {
  type        = string
  default     = "ru-central1-a"
  description = "Yandex Cloud zone for relay server"
}

variable "relay_platform_id" {
  type        = string
  default     = "standard-v3"
  description = "Yandex Cloud platform ID for relay server"
}

variable "relay_cores" {
  type        = number
  default     = 2
  description = "Relay server CPU cores"
}

variable "relay_memory" {
  type        = number
  default     = 2
  description = "Relay server RAM in GB"
}

variable "relay_disk_size" {
  type        = number
  default     = 20
  description = "Relay server boot disk size in GB"
}

variable "relay_ssh_user" {
  type        = string
  default     = "phantom"
  description = "SSH user for relay server"
}

variable "relay_sni" {
  type        = string
  default     = "ya.ru"
  description = "SNI domain for Reality camouflage on relay"
}
