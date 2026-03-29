#!/usr/bin/env bash
set -euo pipefail

# Install PostgreSQL and the Telegram bot on the dedicated bot server.
# This script does not install Xray or any VPN server components.

BOT_DIR="/opt/phantom-vpn"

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
  +=====================================================+
  |  Phantom VPN -- Bot Server Setup                    |
  |      PostgreSQL + Telegram Bot                      |
  +=====================================================+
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
  local tries=0
  local max_tries=5
  local delay=8
  until "$@"; do
    local rc=$?
    tries=$((tries + 1))
    if [[ $tries -ge $max_tries ]]; then
      return "$rc"
    fi
    warn "Command failed (rc=$rc), retry ${tries}/${max_tries}: $*"
    sleep "$delay"
    wait_for_apt
  done
}

# ───────────────────────────────────────────────
# Read credentials: env vars -> .credentials file -> interactive
# ───────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "${SCRIPT_DIR}/.credentials" ]]; then
  # shellcheck source=/dev/null
  source "${SCRIPT_DIR}/.credentials"
fi

if [[ -z "${BOT_TOKEN:-}" ]]; then
  read -rp "Bot token (@BotFather): " BOT_TOKEN
  [[ -z "$BOT_TOKEN" ]] && { err "BOT_TOKEN required"; exit 1; }
fi
if [[ -z "${OWNER_ID:-}" ]]; then
  read -rp "Owner Telegram ID (@userinfobot): " OWNER_ID
  [[ -z "$OWNER_ID" ]] && { err "OWNER_ID required"; exit 1; }
fi
if [[ -z "${SSH_USER:-}" ]]; then
  read -rp "SSH user for VPN servers: " SSH_USER
  [[ -z "$SSH_USER" ]] && { err "SSH_USER required"; exit 1; }
fi

info "Credentials loaded (Owner: ${OWNER_ID})"

# ───────────────────────────────────────────────
# 1. System dependencies
# ───────────────────────────────────────────────
step "System Dependencies"

export DEBIAN_FRONTEND=noninteractive
wait_for_apt
apt_retry apt-get update
if ! apt_retry apt-get install -y \
    python3 python3-pip python3-venv \
    postgresql postgresql-contrib \
    jq curl qrencode openssl ca-certificates \
    fail2ban ufw unattended-upgrades; then
  warn "apt install failed, attempting dpkg repair..."
  dpkg --configure -a || true
  apt-get -f install -y || true
  wait_for_apt
  apt_retry apt-get install -y \
    python3 python3-pip python3-venv \
    postgresql postgresql-contrib \
    jq curl qrencode openssl ca-certificates \
    fail2ban ufw unattended-upgrades || {
    err "System package installation failed after retries"
    exit 100
  }
fi
info "System packages installed"

# ───────────────────────────────────────────────
# 2. PostgreSQL setup
# ───────────────────────────────────────────────
step "PostgreSQL"

# Ensure PostgreSQL is running before we configure it
systemctl enable postgresql >/dev/null 2>&1
systemctl start postgresql >/dev/null 2>&1

DB_USER="phantom_bot"
DB_NAME="phantom_vpn"
DB_PASSWORD="$(openssl rand -hex 16)"

# Create user (skip if exists)
# cd /tmp to avoid "could not change directory" warnings from sudo -u postgres
if cd /tmp && sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='${DB_USER}'" | grep -q 1; then
  info "PostgreSQL user '${DB_USER}' already exists -- keeping"
  # If user exists, try to read existing password from saved credentials
  if [[ -f "${BOT_DIR}/.db_credentials" ]]; then
    # shellcheck source=/dev/null
    source "${BOT_DIR}/.db_credentials"
    DB_PASSWORD="${DB_PASSWORD:-$(openssl rand -hex 16)}"
    info "Using existing database credentials"
  else
    # Update password since we can't recover the old one
    cd /tmp && sudo -u postgres psql -c "ALTER USER ${DB_USER} WITH PASSWORD '${DB_PASSWORD}';" >/dev/null 2>&1
    warn "Reset password for existing user '${DB_USER}'"
  fi
else
  cd /tmp && sudo -u postgres psql -c "CREATE USER ${DB_USER} WITH PASSWORD '${DB_PASSWORD}';" >/dev/null 2>&1
  info "PostgreSQL user '${DB_USER}' created"
fi

# Create database (skip if exists)
if cd /tmp && sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='${DB_NAME}'" | grep -q 1; then
  info "Database '${DB_NAME}' already exists -- keeping"
else
  cd /tmp && sudo -u postgres createdb "${DB_NAME}" -O "${DB_USER}"
  info "Database '${DB_NAME}' created (owner: ${DB_USER})"
fi

# Verify PostgreSQL listens on localhost only
PG_CONF="$(cd /tmp && sudo -u postgres psql -tAc "SHOW config_file" 2>/dev/null || find /etc/postgresql -name postgresql.conf 2>/dev/null | head -1)"
if [[ -n "$PG_CONF" && -f "$PG_CONF" ]]; then
  if grep -qE "^\s*listen_addresses\s*=\s*'localhost'" "$PG_CONF"; then
    info "PostgreSQL listens on localhost only"
  elif grep -qE "^\s*#\s*listen_addresses" "$PG_CONF"; then
    info "PostgreSQL listen_addresses is commented out (defaults to localhost)"
  else
    warn "Check listen_addresses in ${PG_CONF} -- should be 'localhost'"
  fi
fi

# Store database credentials
mkdir -p "${BOT_DIR}"
cat > "${BOT_DIR}/.db_credentials" <<EOF_DBCRED
DB_USER=${DB_USER}
DB_NAME=${DB_NAME}
DB_PASSWORD=${DB_PASSWORD}
EOF_DBCRED
chmod 600 "${BOT_DIR}/.db_credentials"
info "Database credentials saved to ${BOT_DIR}/.db_credentials"

DB_DSN="postgresql://${DB_USER}:${DB_PASSWORD}@localhost:5432/${DB_NAME}"

# ───────────────────────────────────────────────
# 3. Python venv + dependencies
# ───────────────────────────────────────────────
step "Python Environment"

mkdir -p "${BOT_DIR}/logs"

info "Setting up Python virtual environment..."
python3 -m venv "${BOT_DIR}/venv"
"${BOT_DIR}/venv/bin/pip" install --upgrade pip >/dev/null 2>&1

# Copy requirements.txt first so we can install from it
for search_dir in "${SCRIPT_DIR}/.." "${SCRIPT_DIR}" "$(pwd)"; do
  if [[ -f "${search_dir}/requirements.txt" ]]; then
    cp -f "${search_dir}/requirements.txt" "${BOT_DIR}/requirements.txt"
    break
  fi
done

if [[ -f "${BOT_DIR}/requirements.txt" ]]; then
  "${BOT_DIR}/venv/bin/pip" install -r "${BOT_DIR}/requirements.txt" >/dev/null 2>&1
else
  warn "requirements.txt not found -- installing default dependencies"
  "${BOT_DIR}/venv/bin/pip" install "python-telegram-bot[job-queue]==20.*" qrcode Pillow psycopg2-binary >/dev/null 2>&1
fi
info "Python dependencies installed"

# ───────────────────────────────────────────────
# 4. Copy files to /opt/phantom-vpn/
# ───────────────────────────────────────────────
step "Copy Files"

for f in phantom_bot.py xray-client-api.sh relay-client-api.sh requirements.txt; do
  for search_dir in "${SCRIPT_DIR}/.." "${SCRIPT_DIR}" "$(pwd)"; do
    if [[ -f "${search_dir}/${f}" ]]; then
      cp -f "${search_dir}/${f}" "${BOT_DIR}/${f}"
      info "Copied ${f}"
      break
    fi
  done
  if [[ ! -f "${BOT_DIR}/${f}" ]]; then
    warn "${f} not found in setup directory -- skipping"
  fi
done

# Copy servers.json
for search_dir in "${SCRIPT_DIR}/.." "${SCRIPT_DIR}" "$(pwd)"; do
  if [[ -f "${search_dir}/servers.json" ]]; then
    cp -f "${search_dir}/servers.json" "${BOT_DIR}/servers.json"
    info "Copied servers.json"
    break
  fi
done
if [[ ! -f "${BOT_DIR}/servers.json" ]]; then
  warn "servers.json not found -- you can add it later to ${BOT_DIR}/servers.json"
fi

chmod +x "${BOT_DIR}/xray-client-api.sh" 2>/dev/null || true
chmod +x "${BOT_DIR}/relay-client-api.sh" 2>/dev/null || true

# ───────────────────────────────────────────────
# 5. SSH key setup
# ───────────────────────────────────────────────
step "SSH Key Setup"

mkdir -p "${BOT_DIR}/.ssh"
chmod 700 "${BOT_DIR}/.ssh"

SSH_KEY_COPIED=false
for search_dir in "${SCRIPT_DIR}/.." "${SCRIPT_DIR}" "$(pwd)"; do
  if [[ -f "${search_dir}/bot_vpn_key" ]]; then
    cp -f "${search_dir}/bot_vpn_key" "${BOT_DIR}/.ssh/bot_vpn_key"
    chmod 600 "${BOT_DIR}/.ssh/bot_vpn_key"
    SSH_KEY_COPIED=true
    info "SSH key copied to ${BOT_DIR}/.ssh/bot_vpn_key"
    break
  fi
done

if [[ "$SSH_KEY_COPIED" != "true" ]]; then
  warn "bot_vpn_key not found in setup directory"
  warn "You must manually copy it to ${BOT_DIR}/.ssh/bot_vpn_key (chmod 600)"
fi

# ───────────────────────────────────────────────
# 6. Create .env file
# ───────────────────────────────────────────────
step "Environment File"

cat > "${BOT_DIR}/.env" <<EOF_ENVBOT
BOT_TOKEN=${BOT_TOKEN}
OWNER_ID=${OWNER_ID}
DB_DSN=${DB_DSN}
SERVERS_JSON=${BOT_DIR}/servers.json
SSH_KEY_PATH=${BOT_DIR}/.ssh/bot_vpn_key
SSH_USER=${SSH_USER}
API_SCRIPT=${BOT_DIR}/xray-client-api.sh
RELAY_API_SCRIPT=${BOT_DIR}/relay-client-api.sh
LOG_DIR=${BOT_DIR}/logs
BACKUP_DIR=${BOT_DIR}/backups
EOF_ENVBOT
chmod 600 "${BOT_DIR}/.env"
info ".env created"

# ───────────────────────────────────────────────
# 7. Logrotate
# ───────────────────────────────────────────────
step "Log Rotation"

cat > /etc/logrotate.d/phantom-vpn << 'EOF_LOG'
/opt/phantom-vpn/logs/*.log {
    daily
    rotate 7
    compress
    missingok
    notifempty
    copytruncate
}
EOF_LOG
info "Log rotation configured"

# ───────────────────────────────────────────────
# 8. Systemd service
# ───────────────────────────────────────────────
step "Systemd Service"

cat > /etc/systemd/system/phantom-vpn.service <<EOF_SVC
[Unit]
Description=Phantom VPN Telegram Bot
After=network.target postgresql.service

[Service]
Type=simple
User=root
WorkingDirectory=${BOT_DIR}
EnvironmentFile=${BOT_DIR}/.env
ExecStart=${BOT_DIR}/venv/bin/python3 ${BOT_DIR}/phantom_bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF_SVC
info "phantom-vpn.service created"

# ───────────────────────────────────────────────
# 9. Security hardening
# ───────────────────────────────────────────────
step "Security Hardening"

# --- fail2ban ---
systemctl enable fail2ban >/dev/null 2>&1
systemctl start fail2ban >/dev/null 2>&1 || true
if systemctl is-active --quiet fail2ban; then
  info "fail2ban: active"
else
  warn "fail2ban: failed to start (non-fatal)"
fi

# --- UFW firewall (SSH only -- no VPN ports on bot server) ---
ufw default deny incoming >/dev/null 2>&1
ufw default allow outgoing >/dev/null 2>&1
ufw allow 22/tcp >/dev/null 2>&1
yes | ufw enable >/dev/null 2>&1 || true
if ufw status | grep -q "Status: active"; then
  info "UFW: active (allow 22/tcp only)"
else
  warn "UFW: failed to enable (non-fatal)"
fi

# --- unattended-upgrades ---
if dpkg-reconfigure -f noninteractive unattended-upgrades >/dev/null 2>&1; then
  info "unattended-upgrades: enabled"
else
  warn "unattended-upgrades: configuration failed (non-fatal)"
fi

# ───────────────────────────────────────────────
# 10. Start services
# ───────────────────────────────────────────────
step "Start Services"

systemctl daemon-reload
systemctl enable postgresql >/dev/null 2>&1
systemctl start postgresql >/dev/null 2>&1
systemctl enable phantom-vpn >/dev/null 2>&1
systemctl restart phantom-vpn
sleep 2

# ───────────────────────────────────────────────
# 11. Verification
# ───────────────────────────────────────────────
step "Verification"

FAIL=0
if systemctl is-active --quiet postgresql; then
  info "PostgreSQL: running"
else
  err "PostgreSQL: FAILED"; FAIL=1
fi

if systemctl is-active --quiet phantom-vpn; then
  info "Phantom VPN Bot: running"
else
  err "Phantom VPN Bot: FAILED -- journalctl -u phantom-vpn -n 30"; FAIL=1
fi

[[ $FAIL -ne 0 ]] && exit 1

printf "\n${C}"
cat << 'DONE'
  +=====================================================+
  |  Phantom VPN Bot Server installed successfully!     |
  |  (PostgreSQL + Telegram Bot)                        |
  +=====================================================+
DONE
printf "${N}\n"

echo "  Bot dir:      ${BOT_DIR}"
echo "  Database:     ${DB_DSN}"
echo "  DB creds:     ${BOT_DIR}/.db_credentials"
echo "  Servers:      ${BOT_DIR}/servers.json"
echo "  SSH key:      ${BOT_DIR}/.ssh/bot_vpn_key"
echo "  Env file:     ${BOT_DIR}/.env"
echo "  Owner ID:     ${OWNER_ID}"
echo ""
echo "  Service management:"
echo "    systemctl status postgresql"
echo "    systemctl restart postgresql"
echo ""
echo "    systemctl status phantom-vpn"
echo "    systemctl restart phantom-vpn"
echo "    journalctl -u phantom-vpn -f"
echo ""
echo "  Security:"
echo "    ufw status"
echo "    fail2ban-client status"
echo "    systemctl status unattended-upgrades"
echo ""
echo "  Open your bot in Telegram -> /start"
echo ""
