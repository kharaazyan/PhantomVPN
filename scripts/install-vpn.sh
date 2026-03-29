#!/usr/bin/env bash
set -euo pipefail

# Install Xray VLESS on a dedicated GCP VPN node.
# This server accepts direct traffic or relay-forwarded traffic on the VPN port.

XRAY_DIR="/usr/local/etc/xray"
XRAY_BIN="/usr/local/bin/xray"
XRAY_CONF="${XRAY_DIR}/config.json"
SERVER_ENV="${XRAY_DIR}/server.env"
CLIENT_DIR="${XRAY_DIR}/clients"
BOT_DIR="/opt/phantom-vpn"
TLS_CERT="${XRAY_DIR}/server.crt"
TLS_KEY="${XRAY_DIR}/server.key"

REQ_XRAY_PORT="${XRAY_PORT:-}"

R='\033[0;31m'; G='\033[0;32m'; Y='\033[1;33m'; C='\033[0;36m'; N='\033[0m'
info()  { printf "${G}[+]${N} %s\n" "$*"; }
warn()  { printf "${Y}[!]${N} %s\n" "$*"; }
err()   { printf "${R}[x]${N} %s\n" "$*" >&2; }
step()  { printf "\n${C}=== %s ===${N}\n" "$*"; }

# ───────────────────────────────────────────────
# Root check
# ───────────────────────────────────────────────
[[ "${EUID:-$(id -u)}" -ne 0 ]] && { err "Run as root: sudo bash $0"; exit 1; }

printf "${C}"
cat << 'BANNER'
  +============================================+
  |  Phantom VPN -- VPN Server Setup           |
  |      XRay VLESS (GCP endpoint)             |
  +============================================+
BANNER
printf "${N}\n"

# ───────────────────────────────────────────────
# Helper functions
# ───────────────────────────────────────────────
wait_for_apt() {
  local waited=0
  while fuser /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock /var/lib/apt/lists/lock >/dev/null 2>&1; do
    [[ $waited -ge 300 ]] && { err "apt lock timeout"; exit 1; }
    warn "Waiting for apt lock..."
    sleep 5
    waited=$((waited + 5))
  done
}

apt_retry() {
  local tries=0 max_tries=5 delay=8
  until "$@"; do
    local rc=$?
    tries=$((tries + 1))
    [[ $tries -ge $max_tries ]] && return "$rc"
    warn "Command failed (rc=$rc), retry ${tries}/${max_tries}: $*"
    sleep "$delay"
    wait_for_apt
  done
}

get_external_ip() {
  curl -sf -m 2 -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip" \
    2>/dev/null \
  || curl -sf -m 5 ifconfig.me \
  || curl -sf -m 5 icanhazip.com \
  || return 1
}

# ───────────────────────────────────────────────
# 1. System dependencies
# ───────────────────────────────────────────────
step "System Dependencies"

export DEBIAN_FRONTEND=noninteractive
wait_for_apt
apt_retry apt-get update
if ! apt_retry apt-get install -y jq curl openssl ca-certificates fail2ban ufw unattended-upgrades; then
  warn "apt install failed, attempting dpkg repair..."
  dpkg --configure -a || true
  apt-get -f install -y || true
  wait_for_apt
  apt_retry apt-get install -y jq curl openssl ca-certificates fail2ban ufw unattended-upgrades || {
    err "System package installation failed after retries"
    exit 100
  }
fi
info "System packages installed"

# ───────────────────────────────────────────────
# 2. XRay Core
# ───────────────────────────────────────────────
step "XRay Core"

if [[ -x "$XRAY_BIN" ]]; then
  info "XRay already installed: $($XRAY_BIN version 2>/dev/null | head -1 || echo 'unknown')"
else
  info "Installing XRay..."
  bash <(curl -fsSL https://github.com/XTLS/Xray-install/raw/main/install-release.sh) install >/dev/null 2>&1
  [[ -x "$XRAY_BIN" ]] || { err "xray binary not found after install"; exit 1; }
  info "XRay installed: $($XRAY_BIN version 2>/dev/null | head -1 || echo 'unknown')"
fi

# Stop legacy Hysteria2 if running
if systemctl list-unit-files 2>/dev/null | awk '{print $1}' | grep -qx "hysteria-server.service"; then
  systemctl stop hysteria-server >/dev/null 2>&1 || true
  systemctl disable hysteria-server >/dev/null 2>&1 || true
  info "Legacy Hysteria2 service disabled"
fi

# ───────────────────────────────────────────────
# 3. Create directories
# ───────────────────────────────────────────────
step "Directories"

mkdir -p "$XRAY_DIR" "$CLIENT_DIR" "$BOT_DIR"
# Metadata file for tracking client names/UUIDs/timestamps
[[ -f "${CLIENT_DIR}/clients.json" ]] || echo '{"clients":{}}' > "${CLIENT_DIR}/clients.json"
chmod 644 "${CLIENT_DIR}/clients.json"
info "Directories created"

# ───────────────────────────────────────────────
# 4. Server environment
# ───────────────────────────────────────────────
step "Server Environment"

if [[ -f "$SERVER_ENV" ]]; then
  info "server.env exists -- keeping current values unless overridden"
  # shellcheck source=/dev/null
  source "$SERVER_ENV"
fi

XRAY_ENDPOINT="${XRAY_ENDPOINT:-$(get_external_ip || true)}"
XRAY_PORT="${REQ_XRAY_PORT:-${XRAY_PORT:-10443}}"

[[ -z "$XRAY_ENDPOINT" ]] && { err "Cannot detect external IP"; exit 1; }

cat > "$SERVER_ENV" <<EOF_ENV
XRAY_ENDPOINT=${XRAY_ENDPOINT}
XRAY_PORT=${XRAY_PORT}
XRAY_CONFIG=${XRAY_CONF}
CLIENT_DIR=${CLIENT_DIR}
EOF_ENV
chmod 600 "$SERVER_ENV"
info "server.env written (IP: ${XRAY_ENDPOINT}, Port: ${XRAY_PORT})"

# ───────────────────────────────────────────────
# 5. TLS certificate (self-signed for relay→GCP link)
# ───────────────────────────────────────────────
step "TLS Certificate"

if [[ ! -f "$TLS_CERT" || ! -f "$TLS_KEY" ]]; then
  info "Generating self-signed TLS certificate..."
  openssl req -x509 -nodes -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -days 3650 \
    -keyout "$TLS_KEY" \
    -out "$TLS_CERT" \
    -subj "/CN=phantom-vpn" >/dev/null 2>&1
  info "TLS certificate generated (ECDSA P-256, 10-year expiry)"
else
  info "TLS certificate already exists -- keeping"
fi

XRAY_SERVICE_USER="$(systemctl show -p User --value xray 2>/dev/null || true)"
XRAY_SERVICE_GROUP="$(systemctl show -p Group --value xray 2>/dev/null || true)"
[[ -z "$XRAY_SERVICE_USER" ]] && XRAY_SERVICE_USER="root"
if [[ -z "$XRAY_SERVICE_GROUP" ]]; then
  XRAY_SERVICE_GROUP="$(id -gn "$XRAY_SERVICE_USER" 2>/dev/null || echo "$XRAY_SERVICE_USER")"
fi

if id -u "$XRAY_SERVICE_USER" >/dev/null 2>&1 && getent group "$XRAY_SERVICE_GROUP" >/dev/null 2>&1; then
  chown "${XRAY_SERVICE_USER}:${XRAY_SERVICE_GROUP}" "$TLS_KEY"
  chmod 640 "$TLS_KEY"
  info "server.key ownership set to ${XRAY_SERVICE_USER}:${XRAY_SERVICE_GROUP} (640)"
else
  warn "Could not resolve xray service user/group, keeping root-only server.key permissions"
  chown root:root "$TLS_KEY"
  chmod 600 "$TLS_KEY"
fi
chmod 644 "$TLS_CERT"

# ───────────────────────────────────────────────
# 6. XRay config — VLESS+TLS inbound on internal port
# ───────────────────────────────────────────────
step "XRay Configuration"

# Relay tunnel UUID — must match the UUID in relay outbounds.
# Firewall restricts port ${XRAY_PORT} to relay IP only when relay is enabled.
RELAY_UUID="00000000-0000-0000-0000-000000000000"

cat > "$XRAY_CONF" <<EOF_CFG
{
  "log": {
    "loglevel": "warning"
  },
  "inbounds": [
    {
      "tag": "vless-in",
      "port": ${XRAY_PORT},
      "protocol": "vless",
      "settings": {
        "clients": [
          {"id": "${RELAY_UUID}", "email": "__relay__"}
        ],
        "decryption": "none"
      },
      "streamSettings": {
        "network": "tcp",
        "security": "tls",
        "tlsSettings": {
          "certificates": [
            {
              "certificateFile": "${XRAY_DIR}/server.crt",
              "keyFile": "${XRAY_DIR}/server.key"
            }
          ],
          "alpn": ["h2", "http/1.1"]
        }
      },
      "sniffing": {
        "enabled": true,
        "destOverride": ["http", "tls"]
      }
    }
  ],
  "outbounds": [
    { "protocol": "freedom", "tag": "direct" },
    { "protocol": "blackhole", "tag": "block" }
  ]
}
EOF_CFG
chmod 644 "$XRAY_CONF"
info "XRay config written (port: ${XRAY_PORT})"

# ───────────────────────────────────────────────
# 7. Copy xray-client-api.sh
# ───────────────────────────────────────────────
step "Client API Script"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for search_dir in "${SCRIPT_DIR}/.." "${SCRIPT_DIR}" "$(pwd)"; do
  if [[ -f "${search_dir}/xray-client-api.sh" ]]; then
    cp -f "${search_dir}/xray-client-api.sh" "${BOT_DIR}/xray-client-api.sh"
    chmod +x "${BOT_DIR}/xray-client-api.sh"
    info "xray-client-api.sh copied to ${BOT_DIR}/"
    break
  fi
done

if [[ ! -f "${BOT_DIR}/xray-client-api.sh" ]]; then
  warn "xray-client-api.sh not found in setup directory — skipping copy"
  warn "You can manually copy it later to ${BOT_DIR}/xray-client-api.sh"
fi

# ───────────────────────────────────────────────
# 8. Sudoers
# ───────────────────────────────────────────────
step "Sudoers"

cat > /etc/sudoers.d/phantom-vpn << EOF_SUDO
ALL ALL=(root) NOPASSWD: /usr/bin/bash ${BOT_DIR}/xray-client-api.sh *
ALL ALL=(root) NOPASSWD: /usr/bin/systemctl restart xray
ALL ALL=(root) NOPASSWD: /usr/bin/systemctl is-active xray
EOF_SUDO
chmod 440 /etc/sudoers.d/phantom-vpn
info "sudoers configured"

# ───────────────────────────────────────────────
# 9. Start XRay
# ───────────────────────────────────────────────
step "Start XRay"

systemctl daemon-reload
systemctl enable xray >/dev/null 2>&1
systemctl restart xray
sleep 1

if systemctl is-active --quiet xray; then
  info "XRay running"
else
  err "XRay failed to start"
  systemctl status xray --no-pager -l || true
  journalctl -u xray -n 80 --no-pager || true
  exit 1
fi

# ───────────────────────────────────────────────
# 10. Security hardening
# ───────────────────────────────────────────────
step "Security Hardening"

systemctl enable fail2ban >/dev/null 2>&1
systemctl start fail2ban >/dev/null 2>&1 || true
if systemctl is-active --quiet fail2ban; then
  info "fail2ban: active"
else
  warn "fail2ban: failed to start (non-fatal)"
fi

ufw default deny incoming >/dev/null 2>&1
ufw default allow outgoing >/dev/null 2>&1
ufw allow "${XRAY_PORT}/tcp" >/dev/null 2>&1
ufw allow 22/tcp >/dev/null 2>&1
yes | ufw enable >/dev/null 2>&1 || true
if ufw status | grep -q "Status: active"; then
  info "UFW: active (allow 22/tcp, ${XRAY_PORT}/tcp)"
else
  warn "UFW: failed to enable (non-fatal)"
fi

if dpkg-reconfigure -f noninteractive unattended-upgrades >/dev/null 2>&1; then
  info "unattended-upgrades: enabled"
else
  warn "unattended-upgrades: configuration failed (non-fatal)"
fi

# ───────────────────────────────────────────────
# 11. Verification
# ───────────────────────────────────────────────
step "Verification"

if systemctl is-active --quiet xray; then
  info "XRay: running"
else
  err "XRay: FAILED"; exit 1
fi

printf "\n${C}"
cat << 'DONE'
  +============================================+
  |  Phantom VPN installed successfully!       |
  |  (XRay VLESS -- VPN server)                |
  +============================================+
DONE
printf "${N}\n"

echo "  Server IP:  ${XRAY_ENDPOINT:-unknown}"
echo "  Port/TCP:   ${XRAY_PORT}"
echo "  Config:     ${XRAY_CONF}"
echo "  Clients:    ${CLIENT_DIR}/clients.json"
echo ""
echo "  Service management:"
echo "    systemctl status xray"
echo "    systemctl restart xray"
echo "    journalctl -u xray -f"
echo ""
echo "  Security:"
echo "    ufw status"
echo "    fail2ban-client status"
echo ""
