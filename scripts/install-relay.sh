#!/usr/bin/env bash
set -euo pipefail

# Install the optional Yandex Cloud relay with Xray VLESS+Reality.
# The relay forwards client traffic to the configured GCP VPN servers.

XRAY_DIR="/usr/local/etc/xray"
XRAY_BIN="/usr/local/bin/xray"
XRAY_CONF="${XRAY_DIR}/config.json"
REALITY_ENV="${XRAY_DIR}/reality.env"
SERVER_ENV="${XRAY_DIR}/server.env"
BOT_DIR="/opt/phantom-vpn"

RELAY_SNI="${RELAY_SNI:-ya.ru}"
VPN_SERVERS="${VPN_SERVERS:-}"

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
  |  Phantom VPN -- Relay Server Setup         |
  |      XRay VLESS+Reality (Russian IP)       |
  +============================================+
BANNER
printf "${N}\n"

[[ -z "$VPN_SERVERS" ]] && { err "VPN_SERVERS env required (JSON: region->{ip,port})"; exit 1; }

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
  curl -sf -m 5 ifconfig.me \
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

mkdir -p "$XRAY_DIR" "$BOT_DIR"

# ───────────────────────────────────────────────
# 3. Reality keypair
# ───────────────────────────────────────────────
step "Reality Keypair"

if [[ -f "$REALITY_ENV" ]]; then
  info "reality.env exists -- keeping current keys"
  # shellcheck source=/dev/null
  source "$REALITY_ENV"
else
  info "Generating Reality x25519 keypair..."
  KEYPAIR=$("$XRAY_BIN" x25519 2>&1) || { err "xray x25519 failed"; exit 1; }
  REALITY_PRIVATE_KEY=$(echo "$KEYPAIR" | awk 'NR==1{print $NF}')
  REALITY_PUBLIC_KEY=$(echo "$KEYPAIR" | awk 'NR==2{print $NF}')
  REALITY_SHORT_ID=$(openssl rand -hex 4)

  [[ -z "$REALITY_PRIVATE_KEY" || -z "$REALITY_PUBLIC_KEY" ]] && {
    err "Failed to parse Reality keys"; exit 1;
  }

  cat > "$REALITY_ENV" <<EOF_REALITY
REALITY_PRIVATE_KEY=${REALITY_PRIVATE_KEY}
REALITY_PUBLIC_KEY=${REALITY_PUBLIC_KEY}
REALITY_SHORT_ID=${REALITY_SHORT_ID}
EOF_REALITY
  chmod 600 "$REALITY_ENV"
  info "Reality keypair generated (pk: ${REALITY_PUBLIC_KEY:0:12}...)"
fi

# ───────────────────────────────────────────────
# 4. Server environment
# ───────────────────────────────────────────────
step "Server Environment"

RELAY_ENDPOINT="${RELAY_ENDPOINT:-$(get_external_ip || true)}"
[[ -z "$RELAY_ENDPOINT" ]] && { err "Cannot detect external IP"; exit 1; }

cat > "$SERVER_ENV" <<EOF_ENV
RELAY_ENDPOINT=${RELAY_ENDPOINT}
RELAY_SNI=${RELAY_SNI}
XRAY_CONFIG=${XRAY_CONF}
EOF_ENV
chmod 600 "$SERVER_ENV"
info "server.env written (IP: ${RELAY_ENDPOINT}, SNI: ${RELAY_SNI})"

# ───────────────────────────────────────────────
# 5. XRay config with outbounds per GCP region
# ───────────────────────────────────────────────
step "XRay Configuration"

# shellcheck source=/dev/null
source "$REALITY_ENV"

# Build outbounds array from VPN_SERVERS JSON
OUTBOUNDS="[]"
REGIONS=$(echo "$VPN_SERVERS" | jq -r 'keys[]')

for region in $REGIONS; do
  VPN_IP=$(echo "$VPN_SERVERS" | jq -r --arg r "$region" '.[$r].ip')
  VPN_PORT=$(echo "$VPN_SERVERS" | jq -r --arg r "$region" '.[$r].port')
  REGION_TAG="gcp-${region}"

  OUTBOUND=$(cat <<EOF_OB
{
  "tag": "${REGION_TAG}",
  "protocol": "vless",
  "settings": {
    "vnext": [{
      "address": "${VPN_IP}",
      "port": ${VPN_PORT},
      "users": [{
        "id": "00000000-0000-0000-0000-000000000000",
        "encryption": "none"
      }]
    }]
  },
  "streamSettings": {
    "network": "tcp",
    "security": "tls",
    "tlsSettings": {
      "allowInsecure": true,
      "fingerprint": "chrome"
    }
  }
}
EOF_OB
  )
  OUTBOUNDS=$(echo "$OUTBOUNDS" | jq --argjson ob "$OUTBOUND" '. + [$ob]')
done

# Add freedom and blackhole outbounds
OUTBOUNDS=$(echo "$OUTBOUNDS" | jq '. + [{"protocol":"freedom","tag":"direct"},{"protocol":"blackhole","tag":"block"}]')

# Write full config
cat > "$XRAY_CONF" <<EOF_CONF
{
  "log": {
    "loglevel": "warning"
  },
  "inbounds": [
    {
      "tag": "vless-reality-in",
      "port": 443,
      "protocol": "vless",
      "settings": {
        "clients": [],
        "decryption": "none"
      },
      "streamSettings": {
        "network": "tcp",
        "security": "reality",
        "realitySettings": {
          "show": false,
          "dest": "${RELAY_SNI}:443",
          "xver": 0,
          "serverNames": ["${RELAY_SNI}"],
          "privateKey": "${REALITY_PRIVATE_KEY}",
          "shortIds": ["${REALITY_SHORT_ID}"]
        }
      },
      "sniffing": {
        "enabled": true,
        "destOverride": ["http", "tls"]
      }
    }
  ],
  "outbounds": ${OUTBOUNDS},
  "routing": {
    "domainStrategy": "AsIs",
    "rules": []
  }
}
EOF_CONF

chmod 644 "$XRAY_CONF"
info "XRay config written with $(echo "$REGIONS" | wc -w | tr -d ' ') GCP region outbounds"

# ───────────────────────────────────────────────
# 6. Copy relay-client-api.sh
# ───────────────────────────────────────────────
step "Client API Script"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for search_dir in "${SCRIPT_DIR}" "${SCRIPT_DIR}/.." "$(pwd)"; do
  if [[ -f "${search_dir}/relay-client-api.sh" ]]; then
    cp -f "${search_dir}/relay-client-api.sh" "${BOT_DIR}/relay-client-api.sh"
    chmod +x "${BOT_DIR}/relay-client-api.sh"
    info "relay-client-api.sh copied to ${BOT_DIR}/"
    break
  fi
done

[[ ! -f "${BOT_DIR}/relay-client-api.sh" ]] && \
  warn "relay-client-api.sh not found -- copy manually to ${BOT_DIR}/"

# ───────────────────────────────────────────────
# 7. Sudoers
# ───────────────────────────────────────────────
step "Sudoers"

cat > /etc/sudoers.d/phantom-vpn <<EOF_SUDO
ALL ALL=(root) NOPASSWD: /usr/bin/bash ${BOT_DIR}/relay-client-api.sh *
ALL ALL=(root) NOPASSWD: /usr/bin/systemctl restart xray
ALL ALL=(root) NOPASSWD: /usr/bin/systemctl is-active xray
EOF_SUDO
chmod 440 /etc/sudoers.d/phantom-vpn
info "sudoers configured"

# ───────────────────────────────────────────────
# 8. Start XRay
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
# 9. Security hardening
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
ufw allow 443/tcp >/dev/null 2>&1
ufw allow 22/tcp >/dev/null 2>&1
yes | ufw enable >/dev/null 2>&1 || true
if ufw status | grep -q "Status: active"; then
  info "UFW: active (allow 22/tcp, 443/tcp)"
else
  warn "UFW: failed to enable (non-fatal)"
fi

if dpkg-reconfigure -f noninteractive unattended-upgrades >/dev/null 2>&1; then
  info "unattended-upgrades: enabled"
else
  warn "unattended-upgrades: configuration failed (non-fatal)"
fi

# ───────────────────────────────────────────────
# 10. Verification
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
  |  Phantom VPN Relay installed!              |
  |  XRay VLESS+Reality (Russian IP)           |
  +============================================+
DONE
printf "${N}\n"

echo "  Server IP:     ${RELAY_ENDPOINT}"
echo "  Port:          443/tcp"
echo "  SNI:           ${RELAY_SNI}"
echo "  Reality PubKey: ${REALITY_PUBLIC_KEY:0:16}..."
echo "  Short ID:      ${REALITY_SHORT_ID}"
echo "  Config:        ${XRAY_CONF}"
echo ""
echo "  Service management:"
echo "    systemctl status xray"
echo "    systemctl restart xray"
echo "    journalctl -u xray -f"
echo ""
