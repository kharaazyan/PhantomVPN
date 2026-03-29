#!/usr/bin/env bash
set -euo pipefail

# Deployment helper for the bot, VPN servers, and the optional relay.
# If IPs or users are omitted, the script reads them from Terraform outputs.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TF_DIR="${SCRIPT_DIR}/terraform"
BOT_DIR="${SCRIPT_DIR}/bot"
SCRIPTS_DIR="${SCRIPT_DIR}/scripts"

REMOTE_DIR="/opt/phantom-vpn"
BOT_FILES=("${BOT_DIR}/phantom_bot.py" "${SCRIPT_DIR}/xray-client-api.sh" "${SCRIPTS_DIR}/relay-client-api.sh" "${BOT_DIR}/requirements.txt")
VPN_FILES=("${SCRIPT_DIR}/xray-client-api.sh")
RELAY_FILES=("${SCRIPTS_DIR}/relay-client-api.sh")

R='\033[0;31m'; G='\033[0;32m'; Y='\033[1;33m'; C='\033[0;36m'; N='\033[0m'
info()  { printf "${G}[✓]${N} %s\n" "$*"; }
warn()  { printf "${Y}[!]${N} %s\n" "$*"; }
err()   { printf "${R}[✗]${N} %s\n" "$*" >&2; }

usage() {
  cat << 'EOF'
Usage: ./deploy.sh <target> [args...]

Targets:
  bot                        Update bot code on bot server
  vpn [region]               Update xray-client-api.sh on VPN server(s)
  relay                      Update relay-client-api.sh on relay server
  all                        Update everything (VPN + relay + bot)
  --init-bot [ip] [user]     Full bot server install
  --init-vpn [ip] [user]     Full VPN server install
  --init-relay [ip] [user]   Full relay server install

If IP/user not specified, reads from terraform output.
EOF
}

# ───────────────────────────────────────────────
# Terraform output helpers
# ───────────────────────────────────────────────
tf_output() {
  terraform -chdir="$TF_DIR" output -raw "$1" 2>/dev/null || true
}

tf_output_json() {
  terraform -chdir="$TF_DIR" output -json "$1" 2>/dev/null || echo "{}"
}

get_bot_ip() {
  tf_output bot_server_ip
}

get_ssh_user() {
  tf_output ssh_user
}

get_vpn_ips() {
  tf_output_json vpn_server_ips
}

get_relay_ip() {
  tf_output relay_server_ip
}

get_relay_ssh_user() {
  local user
  user=$(tf_output relay_ssh_user 2>/dev/null)
  echo "${user:-phantom}"
}

# ───────────────────────────────────────────────
# Deploy functions
# ───────────────────────────────────────────────
deploy_bot() {
  local ip="$1" user="$2"
  local target="${user}@${ip}"

  for f in "${BOT_FILES[@]}"; do
    [[ ! -f "$f" ]] && { err "Missing file: $f"; exit 1; }
  done

  printf "${C}📦 Deploying bot to ${target}...${N}\n"

  ssh "$target" "mkdir -p ~/phantom-setup"
  # scp sends only the filenames (basename) to remote
  scp "${BOT_FILES[@]}" "${target}:~/phantom-setup/"

  ssh "$target" << 'REMOTE'
    set -e
    sudo cp ~/phantom-setup/phantom_bot.py ~/phantom-setup/xray-client-api.sh ~/phantom-setup/requirements.txt /opt/phantom-vpn/
    [[ -f ~/phantom-setup/relay-client-api.sh ]] && sudo cp ~/phantom-setup/relay-client-api.sh /opt/phantom-vpn/
    rm -rf ~/phantom-setup
    cd /opt/phantom-vpn
    sudo ./venv/bin/pip install -q -r requirements.txt 2>/dev/null || true
    sudo chmod +x xray-client-api.sh
    [[ -f relay-client-api.sh ]] && sudo chmod +x relay-client-api.sh
    sudo systemctl restart phantom-vpn
    sleep 2
    if systemctl is-active --quiet phantom-vpn; then
      echo "✅ Bot deploy OK — phantom-vpn is running"
    else
      echo "❌ phantom-vpn failed to start"
      echo "   journalctl -u phantom-vpn -n 30"
      exit 1
    fi
REMOTE

  info "Bot deploy to ${ip} complete"
}

deploy_vpn() {
  local ip="$1" user="$2" region="${3:-unknown}"
  local target="${user}@${ip}"

  for f in "${VPN_FILES[@]}"; do
    [[ ! -f "$f" ]] && { err "Missing file: $f"; exit 1; }
  done

  printf "${C}📦 Deploying VPN files to ${target} (${region})...${N}\n"

  ssh "$target" "mkdir -p ~/phantom-setup"
  scp "${VPN_FILES[@]}" "${target}:~/phantom-setup/"

  ssh "$target" << 'REMOTE'
    set -e
    sudo cp ~/phantom-setup/xray-client-api.sh /opt/phantom-vpn/
    rm -rf ~/phantom-setup
    sudo chmod +x /opt/phantom-vpn/xray-client-api.sh
    echo "✅ VPN files updated"
REMOTE

  info "VPN deploy to ${ip} (${region}) complete"
}

init_bot() {
  local ip="$1" user="$2"
  local target="${user}@${ip}"

  [[ ! -f "${SCRIPTS_DIR}/install-bot.sh" ]] && { err "Missing scripts/install-bot.sh"; exit 1; }

  printf "${C}🚀 Full bot install on ${target}${N}\n"

  ssh "$target" "mkdir -p ~/phantom-setup"
  scp "${SCRIPTS_DIR}/install-bot.sh" "${BOT_FILES[@]}" "${target}:~/phantom-setup/"

  if [[ -n "${BOT_TOKEN:-}" && -n "${OWNER_ID:-}" ]]; then
    ssh -t "$target" "sudo BOT_TOKEN='${BOT_TOKEN}' OWNER_ID='${OWNER_ID}' SSH_USER='${user}' bash ~/phantom-setup/install-bot.sh && rm -rf ~/phantom-setup"
  else
    warn "BOT_TOKEN / OWNER_ID not set — install will prompt interactively."
    ssh -t "$target" "sudo bash ~/phantom-setup/install-bot.sh && rm -rf ~/phantom-setup"
  fi
}

init_vpn() {
  local ip="$1" user="$2"
  local target="${user}@${ip}"

  [[ ! -f "${SCRIPTS_DIR}/install-vpn.sh" ]] && { err "Missing scripts/install-vpn.sh"; exit 1; }

  printf "${C}🚀 Full VPN install on ${target}${N}\n"

  ssh "$target" "mkdir -p ~/phantom-setup"
  scp "${SCRIPTS_DIR}/install-vpn.sh" "${SCRIPT_DIR}/xray-client-api.sh" "${target}:~/phantom-setup/"
  ssh -t "$target" "sudo bash ~/phantom-setup/install-vpn.sh && rm -rf ~/phantom-setup"
}

deploy_relay() {
  local ip="$1" user="$2"
  local target="${user}@${ip}"

  for f in "${RELAY_FILES[@]}"; do
    [[ ! -f "$f" ]] && { err "Missing file: $f"; exit 1; }
  done

  printf "${C}📦 Deploying relay files to ${target}...${N}\n"

  ssh "$target" "mkdir -p ~/phantom-setup"
  scp "${RELAY_FILES[@]}" "${target}:~/phantom-setup/"

  ssh "$target" << 'REMOTE'
    set -e
    sudo cp ~/phantom-setup/relay-client-api.sh /opt/phantom-vpn/
    rm -rf ~/phantom-setup
    sudo chmod +x /opt/phantom-vpn/relay-client-api.sh
    echo "✅ Relay files updated"
REMOTE

  info "Relay deploy to ${ip} complete"
}

init_relay() {
  local ip="$1" user="$2"
  local target="${user}@${ip}"

  [[ ! -f "${SCRIPTS_DIR}/install-relay.sh" ]] && { err "Missing scripts/install-relay.sh"; exit 1; }
  [[ ! -f "${SCRIPTS_DIR}/relay-client-api.sh" ]] && { err "Missing scripts/relay-client-api.sh"; exit 1; }

  printf "${C}🚀 Full relay install on ${target}${N}\n"

  # Build VPN_SERVERS JSON from terraform output
  local vpn_json vpn_servers_env=""
  vpn_json=$(get_vpn_ips)
  if [[ "$vpn_json" != "{}" && -n "$vpn_json" ]]; then
    local vpn_port
    vpn_port=$(tf_output vpn_port 2>/dev/null || echo "10443")
    # Convert {region: ip} to {region: {ip: ip, port: port}}
    vpn_servers_env=$(echo "$vpn_json" | jq -c --argjson port "${vpn_port}" \
      '[to_entries[] | {(.key): {ip: .value, port: $port}}] | add // {}')
  fi

  local relay_sni
  relay_sni=$(tf_output relay_sni 2>/dev/null || echo "ya.ru")

  ssh "$target" "mkdir -p ~/phantom-setup"
  scp "${SCRIPTS_DIR}/install-relay.sh" "${SCRIPTS_DIR}/relay-client-api.sh" "${target}:~/phantom-setup/"

  if [[ -n "$vpn_servers_env" ]]; then
    ssh -t "$target" "sudo VPN_SERVERS='${vpn_servers_env}' RELAY_SNI='${relay_sni}' bash ~/phantom-setup/install-relay.sh && rm -rf ~/phantom-setup"
  else
    err "Cannot determine VPN server IPs from terraform output."
    err "Pass VPN_SERVERS env manually:"
    err "  VPN_SERVERS='{\"europe-north2\":{\"ip\":\"1.2.3.4\",\"port\":10443}}' sudo bash install-relay.sh"
    exit 1
  fi
}

# ───────────────────────────────────────────────
# Main
# ───────────────────────────────────────────────
TARGET="${1:-}"
shift 2>/dev/null || true

case "$TARGET" in
  bot)
    BOT_IP="${1:-$(get_bot_ip)}"
    SSH_USER="${2:-$(get_ssh_user)}"
    [[ -z "$BOT_IP" || -z "$SSH_USER" ]] && { err "Cannot determine bot server. Provide args or run from terraform dir."; exit 1; }
    deploy_bot "$BOT_IP" "$SSH_USER"
    ;;

  vpn)
    REGION="${1:-}"
    shift 2>/dev/null || true
    SSH_USER="${1:-$(get_ssh_user)}"

    if [[ -n "$REGION" && "$REGION" != *"."* ]]; then
      # Specific region
      VPN_IP=$(tf_output_json vpn_server_ips | jq -r ".\"${REGION}\" // empty" 2>/dev/null)
      [[ -z "$VPN_IP" ]] && { err "Cannot find IP for region: $REGION"; exit 1; }
      deploy_vpn "$VPN_IP" "$SSH_USER" "$REGION"
    elif [[ -n "$REGION" && "$REGION" == *"."* ]]; then
      # IP was passed directly
      deploy_vpn "$REGION" "$SSH_USER" "manual"
    else
      # All VPN servers
      VPN_JSON=$(get_vpn_ips)
      if [[ "$VPN_JSON" == "{}" ]]; then
        err "No VPN servers found in terraform output."; exit 1
      fi
      for region in $(echo "$VPN_JSON" | jq -r 'keys[]'); do
        ip=$(echo "$VPN_JSON" | jq -r ".\"${region}\"")
        deploy_vpn "$ip" "$SSH_USER" "$region"
      done
    fi
    ;;

  relay)
    RELAY_IP="${1:-$(get_relay_ip)}"
    RELAY_USER="${2:-$(get_relay_ssh_user)}"
    [[ -z "$RELAY_IP" || -z "$RELAY_USER" ]] && { err "Cannot determine relay server. Provide args or run from terraform dir."; exit 1; }
    deploy_relay "$RELAY_IP" "$RELAY_USER"
    ;;

  all)
    SSH_USER="${1:-$(get_ssh_user)}"
    [[ -z "$SSH_USER" ]] && { err "Cannot determine SSH user."; exit 1; }

    # Deploy VPN servers first
    VPN_JSON=$(get_vpn_ips)
    if [[ "$VPN_JSON" != "{}" ]]; then
      for region in $(echo "$VPN_JSON" | jq -r 'keys[]'); do
        ip=$(echo "$VPN_JSON" | jq -r ".\"${region}\"")
        deploy_vpn "$ip" "$SSH_USER" "$region"
      done
    fi

    # Then relay
    RELAY_IP="$(get_relay_ip)"
    RELAY_USER="$(get_relay_ssh_user)"
    if [[ -n "$RELAY_IP" ]]; then
      deploy_relay "$RELAY_IP" "$RELAY_USER"
    else
      warn "No relay server found -- skipping"
    fi

    # Then bot
    BOT_IP="$(get_bot_ip)"
    [[ -n "$BOT_IP" ]] && deploy_bot "$BOT_IP" "$SSH_USER"
    ;;

  --init-bot)
    IP="${1:-$(get_bot_ip)}"
    USER="${2:-$(get_ssh_user)}"
    [[ -z "$IP" || -z "$USER" ]] && { err "Provide IP and user."; exit 1; }
    init_bot "$IP" "$USER"
    ;;

  --init-vpn)
    IP="${1:-}"
    USER="${2:-$(get_ssh_user)}"
    [[ -z "$IP" || -z "$USER" ]] && { err "Provide IP and user."; exit 1; }
    init_vpn "$IP" "$USER"
    ;;

  --init-relay)
    IP="${1:-$(get_relay_ip)}"
    USER="${2:-$(get_relay_ssh_user)}"
    [[ -z "$IP" || -z "$USER" ]] && { err "Provide IP and user."; exit 1; }
    init_relay "$IP" "$USER"
    ;;

  --help|-h|"")
    usage; exit 0
    ;;

  *)
    err "Unknown target: $TARGET"
    usage; exit 1
    ;;
esac
