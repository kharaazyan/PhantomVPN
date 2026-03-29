# Provisioning steps for VPN nodes.

resource "null_resource" "provision_vpn" {
  for_each = local.auto_provision ? var.vpn_regions : {}

  triggers = {
    instance = google_compute_instance.vpn[each.key].id
  }

  connection {
    type        = "ssh"
    user        = var.ssh_user
    host        = google_compute_address.vpn[each.key].address
    private_key = file(pathexpand(var.ssh_private_key_path))
    timeout     = "5m"
    script_path = "/home/${var.ssh_user}/terraform_%RAND%.sh"
  }

  provisioner "remote-exec" {
    inline = [
      "mkdir -p /home/${var.ssh_user}/phantom-setup",
    ]
  }

  provisioner "file" {
    source      = "${path.module}/../scripts/install-vpn.sh"
    destination = "/home/${var.ssh_user}/phantom-setup/install-vpn.sh"
  }

  provisioner "file" {
    source      = "${path.module}/../xray-client-api.sh"
    destination = "/home/${var.ssh_user}/phantom-setup/xray-client-api.sh"
  }

  provisioner "remote-exec" {
    inline = [
      "sudo bash /home/${var.ssh_user}/phantom-setup/install-vpn.sh",
      "rm -rf /home/${var.ssh_user}/phantom-setup",
    ]
  }
}
