# Dedicated SSH key pair used by the bot to access VPN and relay servers.

resource "tls_private_key" "bot_vpn" {
  algorithm = "ED25519"
}
