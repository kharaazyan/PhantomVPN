# Outputs exposed by the Yandex Cloud relay module.

output "relay_ip" {
  description = "Relay server external IP address"
  value       = yandex_vpc_address.relay.external_ipv4_address[0].address
}

output "instance_id" {
  description = "Relay compute instance ID (for provisioning triggers)"
  value       = yandex_compute_instance.relay.id
}
