# Provisioning steps for the bot server.
# Runs after VPN nodes so the server registry can be generated correctly.

resource "null_resource" "provision_bot" {
  count = local.auto_provision ? 1 : 0

  triggers = {
    bot_instance  = google_compute_instance.bot.id
    vpn_instances = join(",", [for k, v in google_compute_instance.vpn : v.id])
  }

  depends_on = [null_resource.provision_vpn, null_resource.provision_relay]

  connection {
    type        = "ssh"
    user        = var.ssh_user
    host        = google_compute_address.bot.address
    private_key = file(pathexpand(var.ssh_private_key_path))
    timeout     = "5m"
    script_path = "/home/${var.ssh_user}/terraform_%RAND%.sh"
  }

  # Create setup directory + credentials + servers.json + SSH key
  provisioner "remote-exec" {
    inline = [
      "mkdir -p /home/${var.ssh_user}/phantom-setup",

      # Credentials
      "cat > /home/${var.ssh_user}/phantom-setup/.credentials << 'CRED_EOF'\nBOT_TOKEN=${var.telegram_bot_token}\nOWNER_ID=${var.telegram_owner_id}\nSSH_USER=${var.ssh_user}\nCRED_EOF",
      "chmod 600 /home/${var.ssh_user}/phantom-setup/.credentials",

      # Server registry
      "cat > /home/${var.ssh_user}/phantom-setup/servers.json << 'SERVERS_EOF'\n${local.servers_json}\nSERVERS_EOF",

      # SSH private key for bot→VPN
      "cat > /home/${var.ssh_user}/phantom-setup/bot_vpn_key << 'KEY_EOF'\n${tls_private_key.bot_vpn.private_key_openssh}KEY_EOF",
      "chmod 600 /home/${var.ssh_user}/phantom-setup/bot_vpn_key",
    ]
  }

  # Copy install script
  provisioner "file" {
    source      = "${path.module}/../scripts/install-bot.sh"
    destination = "/home/${var.ssh_user}/phantom-setup/install-bot.sh"
  }

  # Copy bot code
  provisioner "file" {
    source      = "${path.module}/../bot/phantom_bot.py"
    destination = "/home/${var.ssh_user}/phantom-setup/phantom_bot.py"
  }

  # Copy xray-client-api.sh (for reference / local testing)
  provisioner "file" {
    source      = "${path.module}/../xray-client-api.sh"
    destination = "/home/${var.ssh_user}/phantom-setup/xray-client-api.sh"
  }

  # Copy relay-client-api.sh (for relay region management)
  provisioner "file" {
    source      = "${path.module}/../scripts/relay-client-api.sh"
    destination = "/home/${var.ssh_user}/phantom-setup/relay-client-api.sh"
  }

  # Copy requirements
  provisioner "file" {
    source      = "${path.module}/../bot/requirements.txt"
    destination = "/home/${var.ssh_user}/phantom-setup/requirements.txt"
  }

  # Run installer
  provisioner "remote-exec" {
    inline = [
      "sudo bash -c 'source /home/${var.ssh_user}/phantom-setup/.credentials && bash /home/${var.ssh_user}/phantom-setup/install-bot.sh' && rm -rf /home/${var.ssh_user}/phantom-setup",
    ]
  }
}
