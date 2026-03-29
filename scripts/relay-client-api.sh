#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'
umask 077

# JSON API used over SSH to manage clients and routing on the relay server.

XRAY_DIR="/usr/local/etc/xray"
XRAY_CONF="${XRAY_DIR}/config.json"
REALITY_ENV="${XRAY_DIR}/reality.env"
LOCK_FILE="${XRAY_DIR}/relay.lock"

ACTION="${1:-}"
CLIENT_NAME="${2:-}"
CLIENT_UUID="${3:-}"
REGION_TAG="${4:-}"

json_ok()  { printf '{"ok":true,%s}\n' "$1"; }
json_err() { printf '{"ok":false,"error":"%s"}\n' "$1"; exit 1; }

[[ "${EUID:-$(id -u)}" -ne 0 ]] && json_err "run as root"
[[ ! -f "$XRAY_CONF" ]] && json_err "xray config missing"
command -v jq >/dev/null 2>&1 || json_err "jq not installed"

safe_name() {
  printf '%s' "$1" | tr -cd 'a-zA-Z0-9_-' | head -c 64
}

resolve_outbound_tag() {
  local region="$1"
  jq -r --arg region "$region" '
    ($region | ascii_downcase | gsub("-"; "")) as $want
    | [
        .outbounds[]
        | select(.tag | startswith("gcp-"))
        | .tag
        | select((sub("^gcp-"; "") | ascii_downcase | gsub("-"; "")) == $want)
      ][0] // empty
  ' "$XRAY_CONF" 2>/dev/null || true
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
    [[ -z "$CLIENT_UUID" ]] && json_err "uuid required"
    [[ -z "$REGION_TAG" ]] && json_err "region_tag required"
    SAFE="$(safe_name "$CLIENT_NAME")"
    [[ -z "$SAFE" ]] && json_err "invalid name"

    EMAIL="${REGION_TAG}_${SAFE}"
    OUTBOUND_TAG="$(resolve_outbound_tag "$REGION_TAG")"
    [[ -z "$OUTBOUND_TAG" ]] && OUTBOUND_TAG="gcp-${REGION_TAG}"

    with_lock

    # Check client doesn't already exist
    EXISTS=$(jq --arg email "$EMAIL" \
      '[.inbounds[0].settings.clients[] | select(.email == $email)] | length' \
      "$XRAY_CONF" 2>/dev/null || echo 0)
    [[ "$EXISTS" -gt 0 ]] && json_err "client already exists on relay"

    # Verify outbound tag exists
    OB_EXISTS=$(jq --arg tag "$OUTBOUND_TAG" \
      '[.outbounds[] | select(.tag == $tag)] | length' \
      "$XRAY_CONF" 2>/dev/null || echo 0)
    [[ "$OB_EXISTS" -eq 0 ]] && json_err "outbound ${OUTBOUND_TAG} not found"

    # Add client to inbound
    TMP="$(mktemp)"
    jq --arg uuid "$CLIENT_UUID" --arg email "$EMAIL" \
      '.inbounds[0].settings.clients += [{"id":$uuid,"flow":"xtls-rprx-vision","email":$email}]' \
      "$XRAY_CONF" > "$TMP"
    [[ ! -s "$TMP" ]] && { rm -f "$TMP"; json_err "jq add client failed"; }

    # Add routing rule
    jq --arg email "$EMAIL" --arg tag "$OUTBOUND_TAG" \
      '.routing.rules += [{"type":"field","user":[$email],"outboundTag":$tag}]' \
      "$TMP" > "${TMP}.2"
    [[ ! -s "${TMP}.2" ]] && { rm -f "$TMP" "${TMP}.2"; json_err "jq add rule failed"; }

    mv "${TMP}.2" "$XRAY_CONF"
    rm -f "$TMP"
    chmod 644 "$XRAY_CONF"

    reload_xray
    json_ok "$(printf '"name":"%s","uuid":"%s","email":"%s","outbound":"%s"' \
      "$SAFE" "$CLIENT_UUID" "$EMAIL" "$OUTBOUND_TAG")"
    ;;

  remove)
    [[ -z "$CLIENT_NAME" ]] && json_err "name required"
    SAFE="$(safe_name "$CLIENT_NAME")"
    [[ -z "$SAFE" ]] && json_err "invalid name"

    with_lock

    # Find client email (match suffix _SAFE)
    EMAIL=$(jq -r --arg suffix "_${SAFE}" \
      '[.inbounds[0].settings.clients[] | select(.email | endswith($suffix))] | .[0].email // empty' \
      "$XRAY_CONF" 2>/dev/null || echo "")
    [[ -z "$EMAIL" ]] && {
      # Client not on relay — not an error, just report success
      json_ok "$(printf '"name":"%s","removed":true,"was_missing":true' "$SAFE")"
      exit 0
    }

    # Remove client from inbound
    TMP="$(mktemp)"
    jq --arg email "$EMAIL" \
      '.inbounds[0].settings.clients = [.inbounds[0].settings.clients[] | select(.email != $email)]' \
      "$XRAY_CONF" > "$TMP"
    [[ ! -s "$TMP" ]] && { rm -f "$TMP"; json_err "jq remove client failed"; }

    # Remove routing rule
    jq --arg email "$EMAIL" \
      '.routing.rules = [.routing.rules[] | select(.user != [$email])]' \
      "$TMP" > "${TMP}.2"
    [[ ! -s "${TMP}.2" ]] && { rm -f "$TMP" "${TMP}.2"; json_err "jq remove rule failed"; }

    mv "${TMP}.2" "$XRAY_CONF"
    rm -f "$TMP"
    chmod 644 "$XRAY_CONF"

    reload_xray
    json_ok "$(printf '"name":"%s","removed":true,"email":"%s"' "$SAFE" "$EMAIL")"
    ;;

  list)
    CLIENTS=$(jq -c '[.inbounds[0].settings.clients[] | {name:.email,uuid:.id}]' \
      "$XRAY_CONF" 2>/dev/null || echo '[]')
    json_ok "$(printf '"clients":%s' "$CLIENTS")"
    ;;

  count)
    TOTAL=$(jq '.inbounds[0].settings.clients | length' "$XRAY_CONF" 2>/dev/null || echo 0)
    json_ok "$(printf '"count":%s' "$TOTAL")"
    ;;

  get_reality_keys)
    [[ ! -f "$REALITY_ENV" ]] && json_err "reality.env missing"
    # shellcheck source=/dev/null
    source "$REALITY_ENV"
    json_ok "$(printf '"public_key":"%s","short_id":"%s"' \
      "${REALITY_PUBLIC_KEY:-}" "${REALITY_SHORT_ID:-}")"
    ;;

  *)
    json_err "usage: $0 {add|remove|list|count|get_reality_keys} [args]"
    ;;
esac
