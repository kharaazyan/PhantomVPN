#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'
umask 077

# JSON API used over SSH to manage clients on a VPN server.

XRAY_DIR="/usr/local/etc/xray"
SERVER_ENV="${XRAY_DIR}/server.env"
XRAY_CONF="${XRAY_DIR}/config.json"
CLIENT_DIR="${XRAY_DIR}/clients"
CLIENT_DB="${CLIENT_DIR}/clients.json"
LOCK_FILE="${CLIENT_DIR}/clients.lock"

ACTION="${1:-}"
CLIENT_NAME="${2:-}"
CLIENT_UUID="${3:-}"

json_ok()  { printf '{"ok":true,%s}\n' "$1"; }
json_err() { printf '{"ok":false,"error":"%s"}\n' "$1"; exit 1; }

[[ "${EUID:-$(id -u)}" -ne 0 ]] && json_err "run as root"
[[ ! -f "$SERVER_ENV" ]] && json_err "server.env missing"
[[ ! -f "$XRAY_CONF" ]] && json_err "xray config missing"
command -v jq >/dev/null 2>&1 || json_err "jq not installed"

mkdir -p "$CLIENT_DIR"
[[ -f "$CLIENT_DB" ]] || printf '{"clients":{}}\n' > "$CLIENT_DB"
chmod 644 "$CLIENT_DB"

# shellcheck source=/dev/null
source "$SERVER_ENV"

XRAY_ENDPOINT="${XRAY_ENDPOINT:-}"
XRAY_PORT="${XRAY_PORT:-10443}"
[[ -z "$XRAY_ENDPOINT" ]] && json_err "XRAY_ENDPOINT missing"

RELAY_EMAIL="__relay__"

safe_name() {
  printf '%s' "$1" | tr -cd 'a-zA-Z0-9_-' | head -c 64
}

with_lock() {
  exec 9>"$LOCK_FILE"
  flock -x 9
}

reload_xray() {
  systemctl restart xray >/dev/null 2>&1 || true
}

case "$ACTION" in
  add)
    [[ -z "$CLIENT_NAME" ]] && json_err "name required"
    SAFE="$(safe_name "$CLIENT_NAME")"
    [[ -z "$SAFE" ]] && json_err "invalid name"

    with_lock

    # Check in metadata DB
    if jq -e --arg n "$SAFE" '.clients[$n] != null' "$CLIENT_DB" >/dev/null 2>&1; then
      json_err "client already exists"
    fi

    # Generate UUID
    UUID="$(cat /proc/sys/kernel/random/uuid)"
    CREATED="$(date -u '+%Y-%m-%d %H:%M:%S')"

    # Add to XRay config
    TMP="$(mktemp)"
    jq --arg uuid "$UUID" --arg email "$SAFE" \
      '.inbounds[0].settings.clients += [{"id":$uuid,"email":$email}]' \
      "$XRAY_CONF" > "$TMP"
    [[ ! -s "$TMP" ]] && { rm -f "$TMP"; json_err "jq xray config failed"; }
    mv "$TMP" "$XRAY_CONF"
    chmod 644 "$XRAY_CONF"

    # Add to metadata DB
    TMP="$(mktemp)"
    jq --arg n "$SAFE" --arg u "$UUID" --arg ts "$CREATED" \
      '.clients[$n] = {"uuid":$u,"created_at":$ts}' \
      "$CLIENT_DB" > "$TMP"
    [[ ! -s "$TMP" ]] && { rm -f "$TMP"; json_err "jq metadata failed"; }
    mv "$TMP" "$CLIENT_DB"
    chmod 644 "$CLIENT_DB"

    reload_xray

    json_ok "$(printf '"name":"%s","uuid":"%s"' "$SAFE" "$UUID")"
    ;;

  import)
    [[ -z "$CLIENT_NAME" ]] && json_err "name required"
    [[ -z "$CLIENT_UUID" ]] && json_err "uuid required"
    SAFE="$(safe_name "$CLIENT_NAME")"
    [[ -z "$SAFE" ]] && json_err "invalid name"
    [[ "$SAFE" == "$RELAY_EMAIL" ]] && json_err "reserved name"
    UUID="$CLIENT_UUID"
    CREATED="$(date -u '+%Y-%m-%d %H:%M:%S')"

    with_lock

    # Upsert client in XRay config with exact UUID from backup
    TMP="$(mktemp)"
    jq --arg email "$SAFE" --arg uuid "$UUID" \
      '.inbounds[0].settings.clients = ([.inbounds[0].settings.clients[] | select(.email != $email)] + [{"id":$uuid,"email":$email}])' \
      "$XRAY_CONF" > "$TMP"
    [[ ! -s "$TMP" ]] && { rm -f "$TMP"; json_err "jq xray import failed"; }
    mv "$TMP" "$XRAY_CONF"
    chmod 644 "$XRAY_CONF"

    # Upsert metadata DB
    TMP="$(mktemp)"
    jq --arg n "$SAFE" --arg u "$UUID" --arg ts "$CREATED" \
      '.clients[$n] = {"uuid":$u,"created_at":(.clients[$n].created_at // $ts)}' \
      "$CLIENT_DB" > "$TMP"
    [[ ! -s "$TMP" ]] && { rm -f "$TMP"; json_err "jq metadata import failed"; }
    mv "$TMP" "$CLIENT_DB"
    chmod 644 "$CLIENT_DB"

    reload_xray
    json_ok "$(printf '"name":"%s","uuid":"%s","imported":true' "$SAFE" "$UUID")"
    ;;

  remove)
    [[ -z "$CLIENT_NAME" ]] && json_err "name required"
    SAFE="$(safe_name "$CLIENT_NAME")"
    [[ -z "$SAFE" ]] && json_err "invalid name"
    [[ "$SAFE" == "$RELAY_EMAIL" ]] && json_err "cannot remove relay client"

    with_lock

    # Get UUID from metadata
    UUID="$(jq -r --arg n "$SAFE" '.clients[$n].uuid // empty' "$CLIENT_DB" 2>/dev/null || echo "")"

    if [[ -n "$UUID" ]]; then
      # Remove from XRay config by email
      TMP="$(mktemp)"
      jq --arg email "$SAFE" \
        '.inbounds[0].settings.clients = [.inbounds[0].settings.clients[] | select(.email != $email)]' \
        "$XRAY_CONF" > "$TMP"
      [[ ! -s "$TMP" ]] && { rm -f "$TMP"; json_err "jq xray remove failed"; }
      mv "$TMP" "$XRAY_CONF"
      chmod 644 "$XRAY_CONF"

      # Remove from metadata
      TMP="$(mktemp)"
      jq --arg n "$SAFE" 'del(.clients[$n])' "$CLIENT_DB" > "$TMP"
      [[ ! -s "$TMP" ]] && { rm -f "$TMP"; json_err "jq metadata remove failed"; }
      mv "$TMP" "$CLIENT_DB"
      chmod 644 "$CLIENT_DB"

      reload_xray
    fi

    rm -f "${CLIENT_DIR}/${SAFE}.txt"
    json_ok "$(printf '"name":"%s","removed":true' "$SAFE")"
    ;;

  list)
    C="$(jq -c '[.clients | to_entries[] | select(.key != "'"$RELAY_EMAIL"'") | {name:.key,uuid:.value.uuid}]' "$CLIENT_DB" 2>/dev/null || echo '[]')"
    json_ok "$(printf '"clients":%s' "$C")"
    ;;

  exists)
    [[ -z "$CLIENT_NAME" ]] && json_err "name required"
    SAFE="$(safe_name "$CLIENT_NAME")"
    [[ -z "$SAFE" ]] && json_err "invalid name"

    if jq -e --arg n "$SAFE" '.clients[$n] != null' "$CLIENT_DB" >/dev/null 2>&1; then
      json_ok '"exists":true'
    else
      json_ok '"exists":false'
    fi
    ;;

  info)
    [[ -z "$CLIENT_NAME" ]] && json_err "name required"
    SAFE="$(safe_name "$CLIENT_NAME")"
    [[ -z "$SAFE" ]] && json_err "invalid name"

    UUID="$(jq -r --arg n "$SAFE" '.clients[$n].uuid // empty' "$CLIENT_DB")"
    [[ -z "$UUID" ]] && json_err "not found"

    json_ok "$(printf '"name":"%s","uuid":"%s"' "$SAFE" "$UUID")"
    ;;

  count)
    TOTAL="$(jq '[.clients | keys[] | select(. != "'"$RELAY_EMAIL"'")] | length' "$CLIENT_DB" 2>/dev/null || echo 0)"
    # Online count from XRay stats API (if enabled in future)
    ONLINE=0
    json_ok "$(printf '"count":%s,"online":%s' "$TOTAL" "$ONLINE")"
    ;;

  *)
    json_err "usage: $0 {add|import|remove|list|exists|info|count} [name]"
    ;;
esac
