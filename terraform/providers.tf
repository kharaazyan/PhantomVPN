# Terraform providers and remote state.
# Replace the GCS backend values below with your own bucket before running
# `terraform init`, or remove the backend block if you prefer local state.

terraform {
  required_version = ">= 1.5.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "~> 0.135"
    }
    null = {
      source  = "hashicorp/null"
      version = "~> 3.0"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
  }

  # Remote state in GCS. Replace with your own bucket name, or remove this
  # block entirely to use local state (terraform.tfstate on disk).
  backend "gcs" {
    bucket = "YOUR_GCS_BUCKET"
    prefix = "phantom-vpn-state"
  }
}

provider "google" {
  project = var.project_id
  region  = var.bot_region
}

provider "yandex" {
  cloud_id                 = var.yandex_cloud_id
  folder_id                = var.yandex_folder_id
  zone                     = var.relay_zone
  service_account_key_file = var.yandex_sa_key_file != "" ? pathexpand(var.yandex_sa_key_file) : null
}
