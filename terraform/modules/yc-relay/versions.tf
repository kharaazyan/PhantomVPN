# Provider requirements for the Yandex Cloud relay module.

terraform {
  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "~> 0.135"
    }
  }
}
