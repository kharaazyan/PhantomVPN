# Useful Terraform outputs for operations and follow-up deploy steps.

output "bot_server_ip" {
  description = "Bot server external IP"
  value       = google_compute_address.bot.address
}

output "bot_instance_name" {
  description = "Bot server instance name"
  value       = google_compute_instance.bot.name
}

output "vpn_server_ips" {
  description = "VPN server IPs by region"
  value       = { for k, v in google_compute_address.vpn : k => v.address }
}

output "vpn_server_countries" {
  description = "VPN server country codes by region"
  value       = { for k, v in var.vpn_regions : k => v.country_code }
}

output "ssh_user" {
  description = "SSH username"
  value       = var.ssh_user
}

output "ssh_command_bot" {
  description = "SSH to bot server"
  value       = "ssh ${var.ssh_user}@${google_compute_address.bot.address}"
}

output "ssh_commands_vpn" {
  description = "SSH commands for each VPN server"
  value       = { for k, v in google_compute_address.vpn : k => "ssh ${var.ssh_user}@${v.address}" }
}

output "deploy_command" {
  description = "Command to update bot code"
  value       = "./deploy.sh bot ${google_compute_address.bot.address} ${var.ssh_user}"
}

# ── Yandex Cloud Relay ──────────────────────────

output "relay_server_ip" {
  description = "Relay server external IP (Yandex Cloud)"
  value       = var.relay_enabled ? local.relay_ip : ""
}

output "relay_ssh_user" {
  description = "Relay server SSH user"
  value       = var.relay_ssh_user
}

output "ssh_command_relay" {
  description = "SSH to relay server"
  value       = var.relay_enabled ? "ssh ${var.relay_ssh_user}@${local.relay_ip}" : ""
}

output "vpn_port" {
  description = "VPN server XRay port"
  value       = var.vpn_port
}

output "relay_sni" {
  description = "Relay SNI domain"
  value       = var.relay_sni
}
