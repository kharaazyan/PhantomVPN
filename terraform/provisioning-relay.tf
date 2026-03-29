# Provisioning steps for the optional relay server.

resource "null_resource" "provision_relay" {
  count = local.auto_provision && var.relay_enabled ? 1 : 0

  triggers = {
    instance = module.relay[0].instance_id
  }

  depends_on = [null_resource.provision_vpn, module.relay, google_compute_instance.bot]

  connection {
    type        = "ssh"
    user        = var.relay_ssh_user
    host        = local.relay_ip
    agent       = false
    private_key = file(pathexpand(var.ssh_private_key_path))
    timeout     = "10m"
    script_path = "/home/${var.relay_ssh_user}/terraform_%RAND%.sh"

    # Route relay provisioning through bot VM to avoid local network issues
    # reaching Yandex Cloud SSH directly.
    bastion_host        = google_compute_address.bot.address
    bastion_user        = var.ssh_user
    bastion_private_key = file(pathexpand(var.ssh_private_key_path))
  }

  provisioner "remote-exec" {
    inline = [
      "mkdir -p /home/${var.relay_ssh_user}/phantom-setup",
    ]
  }

  provisioner "file" {
    source      = "${path.module}/../scripts/install-relay.sh"
    destination = "/home/${var.relay_ssh_user}/phantom-setup/install-relay.sh"
  }

  provisioner "file" {
    source      = "${path.module}/../scripts/relay-client-api.sh"
    destination = "/home/${var.relay_ssh_user}/phantom-setup/relay-client-api.sh"
  }

  provisioner "remote-exec" {
    inline = [
      "sudo VPN_SERVERS='${local.vpn_servers_for_relay}' RELAY_SNI='${var.relay_sni}' bash /home/${var.relay_ssh_user}/phantom-setup/install-relay.sh",
      "rm -rf /home/${var.relay_ssh_user}/phantom-setup",
    ]
  }
}
