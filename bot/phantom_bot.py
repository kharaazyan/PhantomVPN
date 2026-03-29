#!/usr/bin/env python3
"""
Phantom VPN 👻 v5.0.0
Telegram bot with subscriptions, role-based access, and a full admin panel.
Multi-region setup with SSH-driven XRay management on VPN servers and an
optional Reality relay.

Roles:
  admin: full control over users, keys, roles, and settings
  mod: unlimited subscription access
  user: default subscription role
"""

import asyncio
import io
import json
import logging
import os
import re
import shlex
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import asyncssh
import psycopg2
import psycopg2.extras
import psycopg2.pool
import qrcode
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# Configuration
BOT_TOKEN       = os.environ.get("BOT_TOKEN", "")
OWNER_ID        = int(os.environ.get("OWNER_ID", "0"))
DB_DSN          = os.environ.get("DB_DSN", "postgresql://phantom_bot@localhost:5432/phantom_vpn")
SERVERS_JSON    = os.environ.get("SERVERS_JSON", "/opt/phantom-vpn/servers.json")
SSH_KEY_PATH    = os.environ.get("SSH_KEY_PATH", "/opt/phantom-vpn/.ssh/bot_vpn_key")
SSH_USER        = os.environ.get("SSH_USER", "phantom")
API_SCRIPT_PATH = os.environ.get("API_SCRIPT", "/opt/phantom-vpn/xray-client-api.sh")
RELAY_API_SCRIPT_PATH = os.environ.get("RELAY_API_SCRIPT", "/opt/phantom-vpn/relay-client-api.sh")
BACKUP_DIR      = Path(os.environ.get("BACKUP_DIR", "/opt/phantom-vpn/backups"))

BOT_NAME = "Phantom VPN 👻"
BOT_VER  = "5.0.0"
EXPIRATION_JOB_NAME = "expiration_check"
HEALTH_JOB_NAME = "health_check"
DB_BACKUP_JOB_NAME = "db_backup"
BACKUP_PREFIX = "phantom_db_backup_"
BACKUP_SUFFIX = ".json"
BACKUP_PAGE_SIZE = 8

if not BOT_TOKEN: print("❌ BOT_TOKEN"); sys.exit(1)
if not OWNER_ID:  print("❌ OWNER_ID"); sys.exit(1)

# Country flags and labels
COUNTRY_FLAGS = {
    "us": "\U0001F1FA\U0001F1F8", "de": "\U0001F1E9\U0001F1EA",
    "nl": "\U0001F1F3\U0001F1F1", "gb": "\U0001F1EC\U0001F1E7",
    "fr": "\U0001F1EB\U0001F1F7", "tw": "\U0001F1F9\U0001F1FC",
    "jp": "\U0001F1EF\U0001F1F5", "sg": "\U0001F1F8\U0001F1EC",
    "fi": "\U0001F1EB\U0001F1EE", "se": "\U0001F1F8\U0001F1EA",
    "ca": "\U0001F1E8\U0001F1E6", "au": "\U0001F1E6\U0001F1FA",
    "kr": "\U0001F1F0\U0001F1F7", "in": "\U0001F1EE\U0001F1F3",
    "br": "\U0001F1E7\U0001F1F7", "pl": "\U0001F1F5\U0001F1F1",
    "it": "\U0001F1EE\U0001F1F9", "es": "\U0001F1EA\U0001F1F8",
    "ch": "\U0001F1E8\U0001F1ED", "at": "\U0001F1E6\U0001F1F9",
}
COUNTRY_NAMES = {
    "us": "USA", "de": "Германия", "nl": "Нидерланды", "gb": "Великобритания",
    "fr": "Франция", "tw": "Тайвань", "jp": "Япония", "sg": "Сингапур",
    "fi": "Финляндия", "se": "Швеция", "ca": "Канада", "au": "Австралия",
    "kr": "Ю.Корея", "in": "Индия", "br": "Бразилия", "pl": "Польша",
    "it": "Италия", "es": "Испания", "ch": "Швейцария", "at": "Австрия",
}

# Server registry
@dataclass
class VPNServer:
    region: str
    ip: str
    country_code: str
    zone: str
    ssh_user: str
    display_name: str = ""
    is_healthy: bool = True
    last_check: Optional[datetime] = None
    client_count: int = 0
    online_count: int = 0
    first_unhealthy_at: Optional[datetime] = None
    owner_alerted: bool = False

@dataclass
class RelayServer:
    ip: str
    ssh_user: str
    is_healthy: bool = True
    last_check: Optional[datetime] = None
    client_count: int = 0
    first_unhealthy_at: Optional[datetime] = None
    owner_alerted: bool = False
    reality_public_key: str = ""
    reality_short_id: str = ""
    server_name: str = "ya.ru"


SERVERS: dict[str, VPNServer] = {}
RELAY: Optional[RelayServer] = None
_ssh_key: Optional[asyncssh.SSHKey] = None


def load_servers():
    """Load servers.json into SERVERS and RELAY.

    Supported formats:
      - List: [{"region": "us-west2", "ip": "...", ...}, ...]
      - Dict: {"us-west2": {"ip": "...", ...}, ...}

    Relay metadata is taken from the first entry that contains relay_ip.
    """
    global RELAY
    path = Path(SERVERS_JSON)
    if not path.exists():
        log.warning("servers.json not found: %s", SERVERS_JSON)
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        SERVERS.clear()
        # Normalize dict format into a list of entries with explicit region keys.
        if isinstance(data, dict):
            entries = [{"region": k, **v} for k, v in data.items()]
        else:
            entries = data

        relay_ip = ""
        relay_ssh_user = ""
        for entry in entries:
            region = entry["region"]
            SERVERS[region] = VPNServer(
                region=region,
                ip=entry["ip"],
                country_code=entry.get("country_code", "xx").lower(),
                zone=entry.get("zone", ""),
                ssh_user=entry.get("ssh_user", SSH_USER),
                display_name=entry.get("display_name", ""),
            )
            # Use the first relay definition found in the registry.
            if not relay_ip and entry.get("relay_ip"):
                relay_ip = entry["relay_ip"]
                relay_ssh_user = entry.get("relay_ssh_user", "phantom")

        # Build relay state only when relay data is present.
        if relay_ip:
            RELAY = RelayServer(ip=relay_ip, ssh_user=relay_ssh_user)
            log.info("Relay server configured: %s@%s", relay_ssh_user, relay_ip)
        else:
            log.info("No relay server configured (no relay_ip in servers.json)")

        log.info("Loaded %d servers from %s", len(SERVERS), SERVERS_JSON)
    except Exception as e:
        log.error("Failed to load servers.json: %s", e)


def load_ssh_key():
    """Load the SSH private key used to access VPN and relay servers."""
    global _ssh_key
    path = Path(SSH_KEY_PATH)
    if not path.exists():
        log.warning("SSH key not found: %s", SSH_KEY_PATH)
        return
    try:
        _ssh_key = asyncssh.read_private_key(str(path))
        log.info("SSH key loaded: %s", SSH_KEY_PATH)
    except Exception as e:
        log.error("Failed to load SSH key: %s", e)


def get_first_healthy_server() -> Optional[VPNServer]:
    """Return the first healthy VPN server, if any."""
    for srv in SERVERS.values():
        if srv.is_healthy:
            return srv
    return None


# Logging
LOG_DIR = Path(os.environ.get("LOG_DIR", "/opt/phantom-vpn/logs"))
LOG_DIR.mkdir(parents=True, exist_ok=True)
BACKUP_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "phantom.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("phantom")

# Roles
ROLE_USER  = "user"
ROLE_MOD   = "mod"
ROLE_ADMIN = "admin"
ROLE_LABELS = {ROLE_USER: "👤 Юзер", ROLE_MOD: "🛡 Модератор", ROLE_ADMIN: "⚙️ Админ"}

DEFAULT_SETTINGS = {
    "sub_days":          ("30",   "📅 Срок подписки (дней)"),
    "max_keys":          ("2",    "🔑 Макс ключей на юзера"),
    "warn_3d":           ("1",    "⚠️ Напоминание за 3 дня"),
    "warn_1d":           ("1",    "⚠️ Напоминание за 1 день"),
    "check_interval":    ("10800", "⏱ Проверка истёкших (сек)"),
    "db_backup_interval": ("43200", "💾 Интервал backup DB (сек)"),
    "db_backup_retention_days": ("30", "🗂 Хранить backup (дней)"),
    "new_users_enabled": ("1",    "🚪 Выдача новым юзерам"),
    "welcome_text":      ("Быстрый и невидимый VPN для доступа к безграничным ресурсам интернета.\nВыбери действие в меню ниже.",
                          "💬 Приветствие"),
    "mod_unlimited":     ("1",    "🛡 Безлимит модераторам"),
}

# PostgreSQL helpers
_pool: Optional[psycopg2.pool.ThreadedConnectionPool] = None


def _init_pool():
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=2, maxconn=10, dsn=DB_DSN,
        )
        log.info("PG pool created: %s", DB_DSN)


@contextmanager
def get_db():
    _init_pool()
    conn = _pool.getconn()
    conn.autocommit = False
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _pool.putconn(conn)


def db_query(sql, params=None, fetchone=False):
    """Run a SELECT query and return a list of dicts or a single row."""
    with get_db() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            if fetchone:
                row = cur.fetchone()
                return dict(row) if row else None
            return [dict(r) for r in cur.fetchall()]


def db_execute(sql, params=None):
    """Run a write query and return the affected row count."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.rowcount


def db_executemany(sql, params_list):
    """Run a bulk write query and return the affected row count."""
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.executemany(sql, params_list)
            return cur.rowcount


def init_db():
    with get_db() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS vpn_servers (
                    region       TEXT PRIMARY KEY,
                    ip           TEXT NOT NULL,
                    country_code TEXT NOT NULL,
                    zone         TEXT NOT NULL,
                    display_name TEXT DEFAULT '',
                    is_active    BOOLEAN DEFAULT TRUE,
                    created_at   TIMESTAMPTZ DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    tg_id      BIGINT PRIMARY KEY,
                    username   TEXT DEFAULT '',
                    first_name TEXT DEFAULT '',
                    role       TEXT DEFAULT 'user',
                    is_banned  BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS subscriptions (
                    id            SERIAL PRIMARY KEY,
                    tg_id         BIGINT NOT NULL,
                    client_name   TEXT UNIQUE NOT NULL,
                    uuid          TEXT NOT NULL,
                    vless_link    TEXT NOT NULL,
                    server_region TEXT NOT NULL REFERENCES vpn_servers(region),
                    created_at    TIMESTAMPTZ DEFAULT NOW(),
                    expires_at    TIMESTAMPTZ NOT NULL,
                    is_active     BOOLEAN DEFAULT TRUE,
                    warned_3d     BOOLEAN DEFAULT FALSE,
                    warned_1d     BOOLEAN DEFAULT FALSE,
                    CONSTRAINT fk_sub_user FOREIGN KEY (tg_id) REFERENCES users(tg_id)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS audit_log (
                    id       SERIAL PRIMARY KEY,
                    ts       TIMESTAMPTZ DEFAULT NOW(),
                    actor_id BIGINT,
                    action   TEXT,
                    target   TEXT,
                    details  TEXT
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_sub_tgid ON subscriptions(tg_id)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_sub_active ON subscriptions(is_active)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_sub_expires ON subscriptions(expires_at)
            """)
            # Backfill display_name for older installations.
            cur.execute("""
                DO $$ BEGIN
                    ALTER TABLE vpn_servers ADD COLUMN display_name TEXT DEFAULT '';
                EXCEPTION WHEN duplicate_column THEN NULL;
                END $$
            """)
    # Default settings
    for k, (v, _) in DEFAULT_SETTINGS.items():
        db_execute(
            "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
            (k, v),
        )
    if OWNER_ID:
        upsert_user(OWNER_ID, "", "", role=ROLE_ADMIN)
    log.info("DB OK: %s", DB_DSN)


def sync_servers_to_db():
    """Sync the in-memory server registry into vpn_servers."""
    for region, srv in SERVERS.items():
        db_execute(
            """
            INSERT INTO vpn_servers (region, ip, country_code, zone, display_name, is_active)
            VALUES (%s, %s, %s, %s, %s, TRUE)
            ON CONFLICT (region) DO UPDATE SET
                ip = EXCLUDED.ip,
                country_code = EXCLUDED.country_code,
                zone = EXCLUDED.zone,
                display_name = EXCLUDED.display_name,
                is_active = TRUE
            """,
            (region, srv.ip, srv.country_code, srv.zone, srv.display_name),
        )
    log.info("Synced %d servers to DB", len(SERVERS))


# Settings
def get_s(k):
    r = db_query("SELECT value FROM settings WHERE key = %s", (k,), fetchone=True)
    return r["value"] if r else DEFAULT_SETTINGS.get(k, ("", ""))[0]


def get_si(k):
    try:
        return int(get_s(k))
    except Exception:
        return int(DEFAULT_SETTINGS.get(k, ("0", ""))[0])


def set_s(k, v):
    db_execute(
        "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (k, v),
    )


def get_all_s():
    rows = db_query("SELECT key, value FROM settings")
    return {r["key"]: r["value"] for r in rows}


# ═══════════════════════════════════════════════════════════
# Backup / Restore
# ═══════════════════════════════════════════════════════════
def _backup_json_default(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


def _parse_backup_dt(value, default_now=False):
    if isinstance(value, datetime):
        dt = value
    else:
        raw = (str(value).strip() if value is not None else "")
        if not raw:
            return datetime.now(timezone.utc) if default_now else None
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except Exception:
            try:
                dt = datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S")
            except Exception:
                return datetime.now(timezone.utc) if default_now else None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _as_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "t", "yes", "y", "on"}
    return default


def build_db_backup_payload():
    return {
        "meta": {
            "format": "phantom-db-backup",
            "version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "bot_version": BOT_VER,
        },
        "tables": {
            "vpn_servers": db_query(
                "SELECT region, ip, country_code, zone, display_name, is_active, created_at FROM vpn_servers ORDER BY region"
            ),
            "users": db_query(
                "SELECT tg_id, username, first_name, role, is_banned, created_at, updated_at FROM users ORDER BY tg_id"
            ),
            "subscriptions": db_query(
                """
                SELECT id, tg_id, client_name, uuid, vless_link, server_region, created_at, expires_at, is_active, warned_3d, warned_1d
                FROM subscriptions
                ORDER BY id
                """
            ),
            "settings": db_query("SELECT key, value FROM settings ORDER BY key"),
        },
    }


def make_backup_document(payload) -> tuple[io.BytesIO, str]:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"{BACKUP_PREFIX}{ts}{BACKUP_SUFFIX}"
    raw = json.dumps(payload, ensure_ascii=False, indent=2, default=_backup_json_default).encode("utf-8")
    buf = io.BytesIO(raw)
    buf.name = filename
    buf.seek(0)
    return buf, filename


def _backup_retention_days() -> int:
    return max(1, get_si("db_backup_retention_days"))


def _backup_token_from_filename(filename: str) -> str:
    if not filename.startswith(BACKUP_PREFIX) or not filename.endswith(BACKUP_SUFFIX):
        return ""
    token = filename[len(BACKUP_PREFIX):-len(BACKUP_SUFFIX)]
    if re.fullmatch(r"\d{8}_\d{6}", token):
        return token
    return ""


def _backup_path_by_token(token: str) -> Optional[Path]:
    if not re.fullmatch(r"\d{8}_\d{6}", token or ""):
        return None
    p = BACKUP_DIR / f"{BACKUP_PREFIX}{token}{BACKUP_SUFFIX}"
    return p if p.exists() and p.is_file() else None


def _list_backup_files() -> list[Path]:
    files: list[Path] = []
    for p in BACKUP_DIR.glob(f"{BACKUP_PREFIX}*{BACKUP_SUFFIX}"):
        if p.is_file() and _backup_token_from_filename(p.name):
            files.append(p)
    files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
    return files


def _save_backup_payload(payload: dict) -> Path:
    raw = json.dumps(payload, ensure_ascii=False, indent=2, default=_backup_json_default)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    path = BACKUP_DIR / f"{BACKUP_PREFIX}{ts}{BACKUP_SUFFIX}"
    path.write_text(raw, encoding="utf-8")
    return path


def prune_old_backups() -> int:
    keep_days = _backup_retention_days()
    cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
    removed = 0
    for p in _list_backup_files():
        try:
            mtime = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)
            if mtime < cutoff:
                p.unlink(missing_ok=True)
                removed += 1
        except Exception as e:
            log.warning("Backup cleanup failed for %s: %s", p, e)
    if removed:
        log.info("Backup cleanup: removed=%d keep_days=%d", removed, keep_days)
    return removed


async def send_db_backup(chat_id: int, bot, reason: str, actor_id: int = 0):
    payload = build_db_backup_payload()
    tables = payload.get("tables", {})
    users_n = len(tables.get("users", []))
    subs_n = len(tables.get("subscriptions", []))
    settings_n = len(tables.get("settings", []))
    backup_path = _save_backup_payload(payload)
    removed_old = prune_old_backups()
    size_kb = max(1, int((backup_path.stat().st_size + 1023) / 1024))
    caption = (
        "💾 Backup DB готов\n"
        f"Причина: {reason}\n"
        f"Файл: `{backup_path.name}`\n"
        f"Размер: {size_kb} KB\n"
        f"Пользователи: {users_n}\n"
        f"Подписки: {subs_n}\n"
        f"Настройки: {settings_n}"
    )
    if removed_old:
        caption += f"\n🧹 Удалено старых: {removed_old}"
    with open(backup_path, "rb") as f:
        await bot.send_document(chat_id=chat_id, document=f, caption=caption, parse_mode=ParseMode.MARKDOWN)
    if actor_id >= 0:
        audit(actor_id, "db_backup", reason, f"users={users_n}, subs={subs_n}, settings={settings_n}")
    return {
        "users": users_n,
        "subscriptions": subs_n,
        "settings": settings_n,
        "file_name": backup_path.name,
        "file_size_kb": size_kb,
        "removed_old": removed_old,
    }


def _format_user_title(tg_id: int):
    u = get_user(tg_id)
    if not u:
        return str(tg_id)
    if u.get("username"):
        return f"@{u['username']} ({tg_id})"
    if u.get("first_name"):
        return f"{u['first_name']} ({tg_id})"
    return str(tg_id)


async def restore_db_backup_payload(payload: dict):
    tables = payload.get("tables", {}) if isinstance(payload, dict) else {}
    if not isinstance(tables, dict):
        raise ValueError("Invalid backup format: missing 'tables' key")

    if RELAY is not None and not RELAY.reality_public_key:
        try:
            await fetch_relay_keys()
        except Exception as e:
            log.warning("Failed to refresh relay keys during restore: %s", e)

    # Ensure current regions exist in vpn_servers before inserting subscriptions.
    sync_servers_to_db()

    user_rows = tables.get("users", [])
    settings_rows = tables.get("settings", [])
    sub_rows = tables.get("subscriptions", [])
    if not isinstance(user_rows, list) or not isinstance(settings_rows, list) or not isinstance(sub_rows, list):
        raise ValueError("Invalid backup format: users/settings/subscriptions must be lists")

    imported_users = 0
    imported_settings = 0
    imported_subs = 0
    skipped_regions = []
    skipped_invalid = []
    sync_targets = []

    with get_db() as conn:
        with conn.cursor() as cur:
            for u in user_rows:
                if not isinstance(u, dict):
                    continue
                try:
                    tg_id = int(u.get("tg_id"))
                except Exception:
                    continue
                role = str(u.get("role") or ROLE_USER).strip()
                if role not in (ROLE_USER, ROLE_MOD, ROLE_ADMIN):
                    role = ROLE_USER
                created_at = _parse_backup_dt(u.get("created_at"), default_now=True)
                updated_at = _parse_backup_dt(u.get("updated_at"), default_now=True)
                cur.execute(
                    """
                    INSERT INTO users (tg_id, username, first_name, role, is_banned, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tg_id) DO UPDATE SET
                        username = EXCLUDED.username,
                        first_name = EXCLUDED.first_name,
                        role = EXCLUDED.role,
                        is_banned = EXCLUDED.is_banned,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        tg_id,
                        str(u.get("username") or ""),
                        str(u.get("first_name") or ""),
                        role,
                        _as_bool(u.get("is_banned"), default=False),
                        created_at,
                        updated_at,
                    ),
                )
                imported_users += 1

            for s in settings_rows:
                if not isinstance(s, dict):
                    continue
                key = str(s.get("key") or "").strip()
                if not key:
                    continue
                cur.execute(
                    """
                    INSERT INTO settings (key, value) VALUES (%s, %s)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                    """,
                    (key, str(s.get("value") or "")),
                )
                imported_settings += 1

            for sub in sub_rows:
                if not isinstance(sub, dict):
                    continue
                client_name = str(sub.get("client_name") or "").strip()
                uuid = str(sub.get("uuid") or "").strip()
                region = str(sub.get("server_region") or "").strip()
                if not client_name or not uuid or not region:
                    skipped_invalid.append(client_name or "<empty>")
                    continue
                if region not in SERVERS:
                    skipped_regions.append(f"{client_name} ({region})")
                    continue
                try:
                    tg_id = int(sub.get("tg_id"))
                except Exception:
                    skipped_invalid.append(client_name)
                    continue

                cur.execute(
                    """
                    INSERT INTO users (tg_id, username, first_name, role, is_banned)
                    VALUES (%s, '', '', %s, FALSE)
                    ON CONFLICT (tg_id) DO NOTHING
                    """,
                    (tg_id, ROLE_USER),
                )

                created_at = _parse_backup_dt(sub.get("created_at"), default_now=True)
                expires_at = _parse_backup_dt(sub.get("expires_at"), default_now=True)
                is_active = _as_bool(sub.get("is_active"), default=True)
                warn_3d = _as_bool(sub.get("warned_3d"), default=False)
                warn_1d = _as_bool(sub.get("warned_1d"), default=False)
                backup_link = str(sub.get("vless_link") or "")
                srv = SERVERS[region]
                # Preserve the stored backup link until relay keys are available again.
                if RELAY is not None and not RELAY.reality_public_key and backup_link:
                    vless_link = backup_link
                else:
                    vless_link = make_vless_link(uuid, client_name, srv)

                cur.execute(
                    """
                    INSERT INTO subscriptions (
                        tg_id, client_name, uuid, vless_link, server_region,
                        created_at, expires_at, is_active, warned_3d, warned_1d
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (client_name) DO UPDATE SET
                        tg_id = EXCLUDED.tg_id,
                        uuid = EXCLUDED.uuid,
                        vless_link = EXCLUDED.vless_link,
                        server_region = EXCLUDED.server_region,
                        created_at = EXCLUDED.created_at,
                        expires_at = EXCLUDED.expires_at,
                        is_active = EXCLUDED.is_active,
                        warned_3d = EXCLUDED.warned_3d,
                        warned_1d = EXCLUDED.warned_1d
                    """,
                    (
                        tg_id,
                        client_name,
                        uuid,
                        vless_link,
                        region,
                        created_at,
                        expires_at,
                        is_active,
                        warn_3d,
                        warn_1d,
                    ),
                )
                imported_subs += 1

                if is_active and expires_at and expires_at > datetime.now(timezone.utc):
                    sync_targets.append({
                        "tg_id": tg_id,
                        "client_name": client_name,
                        "uuid": uuid,
                        "region": region,
                    })

    sync_ok = []
    sync_errors = []
    uuid_rewritten = []
    for sub in sync_targets:
        srv = SERVERS.get(sub["region"])
        if not srv:
            continue
        client_name = sub["client_name"]
        region = sub["region"]
        actual_uuid = sub["uuid"]

        xr = await call_xray(srv, "import", client_name, actual_uuid)
        if not xr.get("ok"):
            # Fall back to legacy API scripts that do not support import.
            add_resp = await call_xray(srv, "add", client_name)
            if add_resp.get("ok"):
                actual_uuid = add_resp.get("uuid") or actual_uuid
            elif add_resp.get("error") == "client already exists":
                info_resp = await call_xray(srv, "info", client_name)
                if info_resp.get("ok") and info_resp.get("uuid"):
                    actual_uuid = info_resp["uuid"]
                else:
                    sync_errors.append(f"{client_name} ({region}): xray {info_resp.get('error', '?')}")
                    continue
            else:
                sync_errors.append(f"{client_name} ({region}): xray {add_resp.get('error', '?')}")
                continue
        else:
            actual_uuid = xr.get("uuid") or actual_uuid

        if actual_uuid != sub["uuid"]:
            if RELAY is not None and not RELAY.reality_public_key and sub.get("vless_link"):
                new_link = sub["vless_link"]
            else:
                new_link = make_vless_link(actual_uuid, client_name, srv)
            db_execute(
                "UPDATE subscriptions SET uuid = %s, vless_link = %s WHERE client_name = %s",
                (actual_uuid, new_link, client_name),
            )
            uuid_rewritten.append(f"{client_name}: {sub['uuid']} -> {actual_uuid}")
            sub["uuid"] = actual_uuid

        if RELAY:
            await call_relay("remove", client_name)
            rel = await call_relay("add", client_name, sub["uuid"], region)
            if not rel.get("ok"):
                sync_errors.append(f"{client_name} ({region}): relay {rel.get('error', '?')}")
                continue
        sync_ok.append(sub)

    created_lines = [
        f"{_format_user_title(item['tg_id'])}: {item['client_name']} -> {server_label(item['region'])}"
        for item in sync_ok
    ]
    return {
        "imported_users": imported_users,
        "imported_settings": imported_settings,
        "imported_subscriptions": imported_subs,
        "skipped_regions": skipped_regions,
        "skipped_invalid": skipped_invalid,
        "synced": len(sync_ok),
        "sync_errors": sync_errors,
        "created_lines": created_lines,
        "uuid_rewritten": uuid_rewritten,
    }


# Users
def upsert_user(tg_id, username="", first_name="", role=None):
    ex = db_query("SELECT role FROM users WHERE tg_id = %s", (tg_id,), fetchone=True)
    if ex:
        if role and role != ex["role"]:
            db_execute(
                "UPDATE users SET username = %s, first_name = %s, role = %s, updated_at = NOW() WHERE tg_id = %s",
                (username, first_name, role, tg_id),
            )
        else:
            db_execute(
                "UPDATE users SET username = %s, first_name = %s, updated_at = NOW() WHERE tg_id = %s",
                (username, first_name, tg_id),
            )
    else:
        db_execute(
            "INSERT INTO users (tg_id, username, first_name, role) VALUES (%s, %s, %s, %s)",
            (tg_id, username, first_name, role or ROLE_USER),
        )


def get_user(tg_id):
    return db_query("SELECT * FROM users WHERE tg_id = %s", (tg_id,), fetchone=True)


def get_role(tg_id):
    if tg_id == OWNER_ID:
        return ROLE_ADMIN
    u = get_user(tg_id)
    return u["role"] if u else ROLE_USER


def set_role(tg_id, role):
    db_execute("UPDATE users SET role = %s, updated_at = NOW() WHERE tg_id = %s", (role, tg_id))


def is_admin(uid):
    return get_role(uid) == ROLE_ADMIN


def is_mod(uid):
    return get_role(uid) in (ROLE_MOD, ROLE_ADMIN)


def is_banned(tg_id):
    u = get_user(tg_id)
    return bool(u and u["is_banned"])


def set_banned(tg_id, b):
    db_execute("UPDATE users SET is_banned = %s WHERE tg_id = %s", (b, tg_id))


def get_users_by_role(role):
    return db_query("SELECT * FROM users WHERE role = %s ORDER BY updated_at DESC", (role,))


def get_all_users_page(offset=0, limit=20):
    rows = db_query(
        """
        SELECT u.*,
               (
                 SELECT COUNT(*)
                 FROM subscriptions s
                 WHERE s.tg_id = u.tg_id AND s.is_active = TRUE AND s.expires_at > NOW()
               ) AS active_keys
        FROM users u ORDER BY u.updated_at DESC LIMIT %s OFFSET %s
        """,
        (limit, offset),
    )
    r = db_query("SELECT COUNT(*) AS c FROM users", fetchone=True)
    total = r["c"] if r else 0
    return rows, total


def search_user(query):
    """Search for a user by Telegram ID, username, or display name."""
    if query.isdigit():
        r = db_query("SELECT * FROM users WHERE tg_id = %s", (int(query),))
        if r:
            return r
    return db_query(
        "SELECT * FROM users WHERE username ILIKE %s OR first_name ILIKE %s LIMIT 10",
        (f"%{query}%", f"%{query}%"),
    )


# Audit
def audit(actor, action, target="", details=""):
    db_execute(
        "INSERT INTO audit_log (actor_id, action, target, details) VALUES (%s, %s, %s, %s)",
        (actor, action, target, details),
    )


# Subscriptions
def get_active_sub(tg_id):
    return db_query(
        """
        SELECT * FROM subscriptions
        WHERE tg_id = %s AND is_active = TRUE AND expires_at > NOW()
        ORDER BY created_at DESC
        LIMIT 1
        """,
        (tg_id,),
        fetchone=True,
    )


def get_active_subs(tg_id):
    return db_query(
        """
        SELECT * FROM subscriptions
        WHERE tg_id = %s AND is_active = TRUE AND expires_at > NOW()
        ORDER BY created_at DESC
        """,
        (tg_id,),
    )


def count_active_subs(tg_id):
    r = db_query(
        "SELECT COUNT(*) AS c FROM subscriptions WHERE tg_id = %s AND is_active = TRUE AND expires_at > NOW()",
        (tg_id,),
        fetchone=True,
    )
    return r["c"] if r else 0


def create_sub(tg_id, client_name, uuid, vless_link, days, server_region=""):
    expires = (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S+00")
    db_execute(
        """
        INSERT INTO subscriptions (tg_id, client_name, uuid, vless_link, server_region, expires_at, is_active, warned_3d, warned_1d)
        VALUES (%s, %s, %s, %s, %s, %s, TRUE, FALSE, FALSE)
        ON CONFLICT (client_name) DO UPDATE SET
            tg_id = EXCLUDED.tg_id,
            uuid = EXCLUDED.uuid,
            vless_link = EXCLUDED.vless_link,
            server_region = EXCLUDED.server_region,
            expires_at = EXCLUDED.expires_at,
            is_active = TRUE,
            warned_3d = FALSE,
            warned_1d = FALSE
        """,
        (tg_id, client_name, uuid, vless_link, server_region, expires),
    )
    return {"client_name": client_name, "uuid": uuid, "vless_link": vless_link,
            "expires_at": expires, "server_region": server_region}


def deactivate_sub(client_name):
    db_execute("UPDATE subscriptions SET is_active = FALSE WHERE client_name = %s", (client_name,))


def deactivate_all_subs(tg_id):
    """Deactivate all active subscriptions for a user and return their metadata."""
    rows = db_query(
        "SELECT client_name, server_region FROM subscriptions WHERE tg_id = %s AND is_active = TRUE",
        (tg_id,),
    )
    db_execute("UPDATE subscriptions SET is_active = FALSE WHERE tg_id = %s AND is_active = TRUE", (tg_id,))
    return rows


def extend_sub(client_name, days):
    db_execute(
        """
        UPDATE subscriptions SET
            expires_at = CASE
                WHEN expires_at > NOW() THEN expires_at + (%s || ' days')::INTERVAL
                ELSE NOW() + (%s || ' days')::INTERVAL
            END,
            warned_3d = FALSE,
            warned_1d = FALSE
        WHERE client_name = %s AND is_active = TRUE
        """,
        (str(days), str(days), client_name),
    )


def get_all_active_subs():
    return db_query(
        """
        SELECT s.*, u.username, u.first_name, u.role FROM subscriptions s
        LEFT JOIN users u ON s.tg_id = u.tg_id
        WHERE s.is_active = TRUE ORDER BY s.expires_at ASC
        """
    )


def get_expired_subs():
    rows = db_query(
        """
        SELECT s.*, u.role FROM subscriptions s
        LEFT JOIN users u ON s.tg_id = u.tg_id
        WHERE s.is_active = TRUE AND s.expires_at <= NOW()
        """
    )
    result = []
    mu = get_s("mod_unlimited") == "1"
    for d in rows:
        if mu and d.get("role") in (ROLE_MOD, ROLE_ADMIN):
            extend_sub(d["client_name"], get_si("sub_days"))
        else:
            result.append(d)
    return result


def get_expiring_subs_3d():
    """Return subscriptions expiring within three days that were not warned yet."""
    rows = db_query(
        """
        SELECT s.*, u.role FROM subscriptions s
        LEFT JOIN users u ON s.tg_id = u.tg_id
        WHERE s.is_active = TRUE AND s.warned_3d = FALSE
          AND s.expires_at <= NOW() + INTERVAL '3 days' AND s.expires_at > NOW()
        """
    )
    mu = get_s("mod_unlimited") == "1"
    return [r for r in rows if not (mu and r.get("role") in (ROLE_MOD, ROLE_ADMIN))]


def get_expiring_subs_1d():
    """Return subscriptions expiring within one day that were not warned yet."""
    rows = db_query(
        """
        SELECT s.*, u.role FROM subscriptions s
        LEFT JOIN users u ON s.tg_id = u.tg_id
        WHERE s.is_active = TRUE AND s.warned_1d = FALSE
          AND s.expires_at <= NOW() + INTERVAL '1 day' AND s.expires_at > NOW()
        """
    )
    mu = get_s("mod_unlimited") == "1"
    return [r for r in rows if not (mu and r.get("role") in (ROLE_MOD, ROLE_ADMIN))]


def mark_warned_3d(sub_id):
    db_execute("UPDATE subscriptions SET warned_3d = TRUE WHERE id = %s", (sub_id,))


def mark_warned_1d(sub_id):
    db_execute("UPDATE subscriptions SET warned_1d = TRUE WHERE id = %s", (sub_id,))


def get_stats():
    def g(q):
        r = db_query(q, fetchone=True)
        return r["c"] if r else 0
    return {
        "total_users": g("SELECT COUNT(*) AS c FROM users"),
        "admins":      g("SELECT COUNT(*) AS c FROM users WHERE role = 'admin'"),
        "mods":        g("SELECT COUNT(*) AS c FROM users WHERE role = 'mod'"),
        "active_subs": g("SELECT COUNT(*) AS c FROM subscriptions WHERE is_active = TRUE"),
        "total_subs":  g("SELECT COUNT(*) AS c FROM subscriptions"),
        "today_new":   g("SELECT COUNT(*) AS c FROM subscriptions WHERE created_at >= CURRENT_DATE"),
        "expiring_3d": g("SELECT COUNT(*) AS c FROM subscriptions WHERE is_active = TRUE AND expires_at <= NOW() + INTERVAL '3 days' AND expires_at > NOW()"),
        "banned":      g("SELECT COUNT(*) AS c FROM users WHERE is_banned = TRUE"),
    }


def get_per_server_stats():
    """Return the number of active keys grouped by server."""
    return db_query(
        """
        SELECT server_region, COUNT(*) AS cnt
        FROM subscriptions
        WHERE is_active = TRUE AND expires_at > NOW()
        GROUP BY server_region
        ORDER BY server_region
        """
    )


# VPN API over SSH
async def call_xray(server: VPNServer, action: str, *args: str) -> dict:
    """Execute the VPN API script on a remote VPN server over SSH."""
    if _ssh_key is None:
        return {"ok": False, "error": "SSH key not loaded"}
    cmd_parts = ["sudo", "bash", API_SCRIPT_PATH, action, *[a for a in args if a is not None and a != ""]]
    cmd = " ".join(shlex.quote(str(p)) for p in cmd_parts)
    try:
        async with asyncssh.connect(
            server.ip,
            username=server.ssh_user,
            client_keys=[_ssh_key],
            known_hosts=None,
            connect_timeout=10,
        ) as ssh:
            result = await asyncio.wait_for(ssh.run(cmd), timeout=30)
            raw = (result.stdout or "").strip() or (result.stderr or "").strip()
            if not raw:
                return {"ok": False, "error": "empty"}
            return json.loads(raw)
    except asyncio.TimeoutError:
        return {"ok": False, "error": "timeout"}
    except json.JSONDecodeError as e:
        return {"ok": False, "error": f"json: {e}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def call_relay(action: str, *args: str) -> dict:
    """Execute relay-client-api.sh on the relay server over SSH."""
    if RELAY is None:
        return {"ok": False, "error": "relay not configured"}
    if _ssh_key is None:
        return {"ok": False, "error": "SSH key not loaded"}
    cmd_parts = ["sudo", "bash", RELAY_API_SCRIPT_PATH, action, *[a for a in args if a is not None and a != ""]]
    cmd = " ".join(shlex.quote(str(p)) for p in cmd_parts)
    try:
        async with asyncssh.connect(
            RELAY.ip,
            username=RELAY.ssh_user,
            client_keys=[_ssh_key],
            known_hosts=None,
            connect_timeout=10,
        ) as ssh:
            result = await asyncio.wait_for(ssh.run(cmd), timeout=30)
            raw = (result.stdout or "").strip() or (result.stderr or "").strip()
            if not raw:
                return {"ok": False, "error": "empty"}
            return json.loads(raw)
    except asyncio.TimeoutError:
        return {"ok": False, "error": "relay timeout"}
    except json.JSONDecodeError as e:
        return {"ok": False, "error": f"relay json: {e}"}
    except Exception as e:
        return {"ok": False, "error": f"relay: {e}"}


async def fetch_relay_keys():
    """Fetch the Reality public key and short ID from the relay server."""
    if RELAY is None:
        return
    resp = await call_relay("get_reality_keys")
    if resp.get("ok"):
        RELAY.reality_public_key = resp.get("public_key", "")
        RELAY.reality_short_id = resp.get("short_id", "")
        log.info("Relay Reality keys loaded (pk: %s...)", RELAY.reality_public_key[:12] if RELAY.reality_public_key else "?")
    else:
        log.error("Failed to fetch relay keys: %s", resp.get("error", "?"))


def make_vless_link(uuid: str, client_name: str, server: "VPNServer") -> str:
    """Build a vless:// URL.

    With relay enabled, the link points to the relay using Reality params.
    Without relay, it connects directly to the VPN server over VLESS+TLS.
    """
    from urllib.parse import quote
    label = server.display_name or server.region

    if RELAY is not None and RELAY.reality_public_key:
        # Relay mode: VLESS+Reality -> relay -> VPN.
        params = (
            f"security=reality"
            f"&encryption=none"
            f"&pbk={quote(RELAY.reality_public_key)}"
            f"&headerType=none"
            f"&fp=chrome"
            f"&type=tcp"
            f"&flow=xtls-rprx-vision"
            f"&sni={quote(RELAY.server_name)}"
            f"&sid={quote(RELAY.reality_short_id)}"
        )
        return f"vless://{uuid}@{RELAY.ip}:443?{params}#{quote(label)}"

    # Direct mode: VLESS+TLS -> VPN server.
    port = 10443
    params = (
        f"security=tls"
        f"&encryption=none"
        f"&headerType=none"
        f"&fp=chrome"
        f"&type=tcp"
        f"&alpn=h2%2Chttp%2F1.1"
        f"&allowInsecure=1"
    )
    return f"vless://{uuid}@{server.ip}:{port}?{params}#{quote(label)}"


# Utilities
def sanitize(n):
    return re.sub(r'[^a-zA-Z0-9_-]', '', n)[:48]


def make_cn(tg_id, username="", country_code="xx"):
    base = sanitize(username).lower()[:18] if username else ""
    if not base:
        base = f"u{str(tg_id)[-8:]}"
    return f"ph-{country_code}-{base}-{str(tg_id)[-4:]}"


def make_unique_cn(tg_id, username="", country_code="xx"):
    base = sanitize(username).lower()[:18] if username else ""
    if not base:
        base = f"u{str(tg_id)[-8:]}"
    ts = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
    rnd = f"{(int.from_bytes(os.urandom(2), 'big') % 100):02d}"
    return f"ph-{country_code}-{base}-{ts}{rnd}"


def make_qr(data):
    qr = qrcode.QRCode(version=1, box_size=8, border=2)
    qr.add_data(data)
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
    buf.seek(0)
    return buf


def fmt_dt(s):
    if not s:
        return "—"
    try:
        if isinstance(s, datetime):
            return s.strftime("%d.%m.%Y %H:%M")
        return datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y %H:%M")
    except Exception:
        return str(s)


def days_left(exp):
    try:
        if isinstance(exp, datetime):
            e = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
        else:
            e = datetime.strptime(str(exp)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return max(0, (e - datetime.now(timezone.utc)).days)
    except Exception:
        return 0


def dl_text(d):
    if d == 0:
        return "⚠️ Сегодня"
    if d == 1:
        return "⚠️ 1 день"
    if d <= 4:
        return f"⏳ {d} дня"
    return f"⏳ {d} дней"


def ri(role):
    return {"admin": "⚙️", "mod": "🛡", "user": "👤"}.get(role, "👤")


def server_flag(region_or_cc):
    """Return the country flag for a region name or country code."""
    srv = SERVERS.get(region_or_cc)
    cc = srv.country_code if srv else region_or_cc
    return COUNTRY_FLAGS.get(cc, "🌐")


def server_country_name(region_or_cc):
    """Return the country name for a region name or country code."""
    srv = SERVERS.get(region_or_cc)
    cc = srv.country_code if srv else region_or_cc
    return COUNTRY_NAMES.get(cc, cc.upper() if cc else "?")


def server_label(region: str) -> str:
    """Return a display label using display_name or a flag/name fallback."""
    srv = SERVERS.get(region)
    if not srv:
        return region
    if srv.display_name:
        return srv.display_name
    flag = COUNTRY_FLAGS.get(srv.country_code, "🌐")
    name = COUNTRY_NAMES.get(srv.country_code, srv.country_code.upper())
    return f"{flag} {name}"


# Key provisioning
async def generate_key_for_user(
    tg_id: int,
    username: str = "",
    days: int = None,
    server: VPNServer = None,
    replace_existing: bool = True,
) -> dict:
    """
    Generate a VPN key for the given tg_id on the selected server.

    Returns {"ok": True, "sub": {...}, "resp": {...}} on success or
    {"ok": False, "error": "..."} on failure.
    """
    if server is None:
        server = get_first_healthy_server()
    if server is None:
        return {"ok": False, "error": "Нет доступных серверов"}

    role = get_role(tg_id)
    if days is None:
        mu = get_s("mod_unlimited") == "1"
        days = 9999 if (mu and role in (ROLE_MOD, ROLE_ADMIN)) else get_si("sub_days")

    cc = server.country_code
    client_name = make_cn(tg_id, username, cc) if replace_existing else make_unique_cn(tg_id, username, cc)

    if replace_existing:
        old_sub = get_active_sub(tg_id)
        if old_sub:
            old_region = old_sub.get("server_region", "")
            old_srv = SERVERS.get(old_region)
            if old_srv:
                await call_xray(old_srv, "remove", old_sub["client_name"])
            if RELAY:
                await call_relay("remove", old_sub["client_name"])
            deactivate_sub(old_sub["client_name"])

    resp = {"ok": False, "error": "unknown"}
    attempts = 4 if replace_existing else 6
    for _ in range(attempts):
        resp = await call_xray(server, "add", client_name)
        if resp.get("ok"):
            break
        if resp.get("error") != "client already exists":
            return {"ok": False, "error": resp.get("error", "unknown")}
        if replace_existing:
            await call_xray(server, "remove", client_name)
        else:
            client_name = make_unique_cn(tg_id, username, cc)

    if not resp.get("ok"):
        if resp.get("error") == "client already exists":
            info = await call_xray(server, "info", client_name)
            if info.get("ok"):
                uuid = info.get("uuid", "")
                vless_link = make_vless_link(uuid, client_name, server)
                # Mirror the recovered client on the relay when it is enabled.
                if RELAY and uuid:
                    region_tag = server.region
                    await call_relay("add", client_name, uuid, region_tag)
                sub = create_sub(tg_id, client_name, uuid, vless_link, days, server_region=server.region)
                return {"ok": True, "sub": sub, "resp": info, "days": days, "recovered": True}
        return {"ok": False, "error": resp.get("error", "unknown")}

    uuid = resp.get("uuid", "")

    # Register the client on the relay so routing rules can be created.
    if RELAY and uuid:
        region_tag = server.region
        relay_resp = await call_relay("add", client_name, uuid, region_tag)
        if not relay_resp.get("ok"):
            # Roll back the VPN-side client if relay registration fails.
            log.error("Relay add failed for %s: %s — rolling back GCP", client_name, relay_resp.get("error"))
            await call_xray(server, "remove", client_name)
            return {"ok": False, "error": f"relay: {relay_resp.get('error', 'unknown')}"}

    # Build the final client link for the current topology.
    vless_link = make_vless_link(uuid, client_name, server)

    sub = create_sub(
        tg_id, client_name, uuid, vless_link,
        days, server_region=server.region,
    )
    return {"ok": True, "sub": sub, "resp": resp, "days": days}


async def revoke_key_for_user(tg_id: int) -> dict:
    """
    Revoke every active VPN key for a user on both VPN servers and relay.

    Returns {"ok": True, "removed": [...]} or {"ok": False, ...}.
    """
    subs = deactivate_all_subs(tg_id)
    removed_names = []
    for s in subs:
        name = s["client_name"]
        region = s.get("server_region", "")
        srv = SERVERS.get(region)
        if srv:
            await call_xray(srv, "remove", name)
        if RELAY:
            await call_relay("remove", name)
        removed_names.append(name)
    return {"ok": True, "removed": removed_names}


# Middleware
async def middleware(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    upsert_user(user.id, user.username or "", user.first_name or "")
    if is_banned(user.id) and user.id != OWNER_ID:
        if update.message:
            await update.message.reply_text(
                "⛔ Доступ к боту ограничен.\n"
                "Если это ошибка, напиши администратору."
            )
        elif update.callback_query:
            await update.callback_query.answer("⛔ Доступ ограничен", show_alert=True)
        raise ApplicationHandlerStop()


# Inline keyboards
def kb_main(uid):
    b = [
        [InlineKeyboardButton("🔑 Получить VPN", callback_data="get_vpn"),
         InlineKeyboardButton("📊 Мой ключ", callback_data="my_key")],
        [InlineKeyboardButton("❓ Как подключиться", callback_data="howto")],
    ]
    if is_admin(uid):
        b.append([InlineKeyboardButton("⚙️ Админ-панель", callback_data="adm")])
    return InlineKeyboardMarkup(b)


def kb_admin():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📈 Статистика", callback_data="adm_stats"),
         InlineKeyboardButton("👥 Юзеры", callback_data="adm_users")],
        [InlineKeyboardButton("🔑 Ключи", callback_data="adm_clients"),
         InlineKeyboardButton("🛡 Роли", callback_data="adm_roles")],
        [InlineKeyboardButton("⚙️ Настройки", callback_data="adm_settings"),
         InlineKeyboardButton("📋 Аудит", callback_data="adm_audit")],
        [InlineKeyboardButton("💾 Backup сейчас", callback_data="adm_backup_now"),
         InlineKeyboardButton("📥 Импорт backup", callback_data="adm_backup_import")],
        [InlineKeyboardButton("🗂 Архив backup", callback_data="adm_backup_list_0")],
        [InlineKeyboardButton("📢 Рассылка", callback_data="adm_broadcast"),
         InlineKeyboardButton("🔧 Серверы", callback_data="adm_server")],
        [InlineKeyboardButton("◀️ Назад", callback_data="back_main")],
    ])


def kb_back(to="adm"):
    return InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Назад", callback_data=to)]])


def kb_country_select(callback_prefix="vpn_region_", back_data="back_main"):
    """Build a country picker with healthy servers only, two buttons per row."""
    buttons = []
    row = []
    for region, srv in SERVERS.items():
        if not srv.is_healthy:
            continue
        label = server_label(region)
        row.append(InlineKeyboardButton(label, callback_data=f"{callback_prefix}{region}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("◀️ Назад", callback_data=back_data)])
    return InlineKeyboardMarkup(buttons)


# /start
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    role = get_role(u.id)
    welcome = get_s("welcome_text")
    subs = get_active_subs(u.id)

    if subs:
        mu = get_s("mod_unlimited") == "1" and role in (ROLE_MOD, ROLE_ADMIN)
        if mu:
            sub_line = f"🔑 Ключей: *{len(subs)}* · ♾ бессрочно"
        else:
            nearest = min(days_left(s["expires_at"]) for s in subs)
            sub_line = f"🔑 Ключей: *{len(subs)}* · {dl_text(nearest)}"
    else:
        sub_line = "🔑 У тебя пока нет ключа"

    text = (
        f"👻 *{BOT_NAME}*\n"
        "━━━━━━━━━━━━━━━━━━━\n\n"
        f"Привет, *{u.first_name}*!\n\n"
        f"{welcome}\n\n"
        f"{sub_line}"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_main(u.id))


# User VPN provisioning flow
async def handle_get_vpn(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    user = (q.from_user if q else update.effective_user)
    msg = (q.message if q else update.message)
    role = get_role(user.id)

    # Block new user provisioning when it is disabled in settings.
    if role == ROLE_USER and get_s("new_users_enabled") != "1":
        await msg.reply_text("🚫 Выдача ключей временно приостановлена.\nПопробуй позже!")
        return

    # Enforce the per-user key limit.
    max_keys = max(1, get_si("max_keys"))
    if count_active_subs(user.id) >= max_keys:
        await msg.reply_text(
            f"⚠️ У тебя уже *{max_keys}* ключ(а).\nДождись истечения или удали старый через «📊 Мой ключ».",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    # Skip provisioning if there are no healthy servers.
    healthy = [s for s in SERVERS.values() if s.is_healthy]
    if not healthy:
        await msg.reply_text("❌ Серверы временно недоступны.\nПопробуй через пару минут.")
        return

    # Auto-select the only healthy server to avoid an extra click.
    if len(healthy) == 1:
        ctx.user_data["vpn_auto_region"] = healthy[0].region
        await _generate_vpn_for_region(update, ctx, healthy[0].region)
        return

    # Otherwise let the user choose a region manually.
    await msg.reply_text(
        "🌍 *Выбери сервер:*\n\nЧем ближе к тебе — тем быстрее скорость.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_country_select(),
    )


async def handle_vpn_region(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Handle a vpn_region_{region} callback."""
    q = update.callback_query
    await q.answer()
    region = q.data[len("vpn_region_"):]
    await _generate_vpn_for_region(update, ctx, region)


async def _generate_vpn_for_region(update: Update, ctx: ContextTypes.DEFAULT_TYPE, region: str):
    """Generate a key on the selected server."""
    q = update.callback_query
    user = (q.from_user if q else update.effective_user)
    msg = (q.message if q else update.message)
    role = get_role(user.id)

    server = SERVERS.get(region)
    if not server or not server.is_healthy:
        await msg.reply_text(
            "❌ Этот сервер сейчас недоступен.\nВыбери другой:",
            reply_markup=kb_country_select(),
        )
        return

    # Re-check the limit to avoid races between callbacks.
    max_keys = max(1, get_si("max_keys"))
    if count_active_subs(user.id) >= max_keys:
        await msg.reply_text(
            f"⚠️ У тебя уже *{max_keys}* ключ(а).\n"
            "Дождись истечения или удали старый через «📊 Мой ключ».",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    label = server_label(region)
    wait = await msg.reply_text(f"⏳ Создаю ключ на {label}...")

    result = await generate_key_for_user(
        user.id,
        user.username or "",
        server=server,
        replace_existing=False,
    )
    if not result["ok"]:
        await wait.edit_text(
            f"❌ Не удалось создать ключ.\nПопробуй другой сервер или повтори позже.\n\n_Ошибка: {result['error']}_",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    audit(user.id, "key_self", result["sub"]["client_name"], f"{result['days']}d region:{region}")
    log.info("Self key: %s @%s role:%s %dd region:%s", result["sub"]["client_name"],
             user.username or "?", role, result["days"], region)

    await wait.delete()
    await send_key(msg, result["resp"], result["sub"], user.first_name, role)


# Active key view
async def handle_my_key(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    user = (q.from_user if q else update.effective_user)
    msg = (q.message if q else update.message)

    subs = get_active_subs(user.id)
    if not subs:
        await msg.reply_text(
            "У тебя пока нет VPN-ключа.\nВыбери действие ниже:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔑 Получить VPN", callback_data="get_vpn")],
                [InlineKeyboardButton("❓ Как подключиться", callback_data="howto")],
            ]),
        )
        return
    if len(subs) > 1:
        await msg.reply_text(f"🔑 Активных ключей: *{len(subs)}*", parse_mode=ParseMode.MARKDOWN)
    role = get_role(user.id)
    for sub in subs:
        await send_key(msg, sub, sub, user.first_name, role, show_actions=True)


async def send_key(msg, data, sub, first_name, role, show_actions=False):
    key_link = data.get("vless_link") or sub.get("vless_link", "")
    region = sub.get("server_region", "") or data.get("server_region", "")
    uuid = data.get("uuid") or sub.get("uuid", "")
    client_name = sub.get("client_name", "") or data.get("name", "")
    srv = SERVERS.get(region) if region else None
    # Rebuild the link from the current topology instead of trusting stale backups.
    if srv and uuid:
        if RELAY is None or RELAY.reality_public_key or not key_link:
            key_link = make_vless_link(uuid, client_name, srv)

    dl = days_left(sub.get("expires_at", ""))
    mu = get_s("mod_unlimited") == "1" and role in (ROLE_MOD, ROLE_ADMIN)
    exp_line = "♾ Бессрочно" if mu else f"⏳ Осталось *{dl}* дн. (до {fmt_dt(sub.get('expires_at', ''))})"

    # Show the server label only when the subscription is bound to a region.
    label = server_label(region) if region else ""
    server_line = f"🌍 *{label}*" if label else ""

    text = (
        f"✅ *Твой VPN-ключ готов!*\n"
        "━━━━━━━━━━━━━━━━━━━\n\n"
        f"{server_line}\n"
        f"{exp_line}\n\n"
        "🔗 Ссылку для подключения отправлю *следующим сообщением*.\n"
        "Зажми ссылку и скопируй её.\n"
        "Далее открой Hiddify → `+` → «Вставить из буфера».\n\n"
        "📱 QR-код тоже отправлю ниже.\n"
        "❓ Нет приложения? Открой раздел *«Как подключиться»*"
    )

    # Keep action buttons separate from the link and QR payload.
    buttons = []
    if show_actions:
        sub_id = sub.get("id", 0)
        buttons.append([
            InlineKeyboardButton("🔄 Сменить сервер", callback_data=f"key_change_{sub_id}"),
            InlineKeyboardButton("🗑 Удалить ключ", callback_data=f"key_delete_{sub_id}"),
        ])
    buttons.append([InlineKeyboardButton("❓ Как подключиться", callback_data="howto")])
    buttons.append([InlineKeyboardButton("◀️ Меню", callback_data="back_main")])
    kb = InlineKeyboardMarkup(buttons)

    await msg.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb)
    if key_link:
        try:
            await msg.reply_text(
                key_link,
                disable_web_page_preview=True,
            )
        except Exception as e:
            log.warning("Link send: %s", e)
        try:
            await msg.reply_photo(
                photo=make_qr(key_link),
                caption=f"📱 QR-код — отсканируй в Hiddify\n🌍 {label}" if label else "📱 QR-код — отсканируй в Hiddify",
            )
        except Exception as e:
            log.warning("QR: %s", e)


# Key rotation and deletion
def _get_sub_by_id(sub_id: int) -> dict:
    return db_query("SELECT * FROM subscriptions WHERE id = %s AND is_active = TRUE", (sub_id,), fetchone=True)


async def handle_key_change(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Start the server-change flow by showing the region picker."""
    q = update.callback_query
    await q.answer()
    sub_id = int(q.data[len("key_change_"):])
    sub = _get_sub_by_id(sub_id)
    if not sub or sub["tg_id"] != q.from_user.id:
        await q.message.reply_text("❌ Ключ не найден.\nОткрой «📊 Мой ключ» и попробуй снова.")
        return

    dl = days_left(sub["expires_at"])
    if dl <= 0:
        await q.message.reply_text("❌ Этот ключ уже истёк.\nСоздай новый через «🔑 Получить VPN».")
        return

    # Store the current subscription context for the next callback step.
    ctx.user_data["change_sub_id"] = sub_id
    ctx.user_data["change_remaining_days"] = dl

    await q.message.reply_text(
        f"🔄 *Сменить сервер*\n"
        "━━━━━━━━━━━━━━━━━━━\n\n"
        f"Твой ключ будет перенесён на новый сервер.\n"
        f"Оставшийся срок сохранится: *{dl}* дн.\n\n"
        "Выбери новый сервер:",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_country_select(callback_prefix="key_newrgn_", back_data="my_key"),
    )


async def handle_key_new_region(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Generate a replacement key on a new server with preserved remaining time."""
    q = update.callback_query
    await q.answer()
    region = q.data[len("key_newrgn_"):]
    sub_id = ctx.user_data.get("change_sub_id")
    remaining = ctx.user_data.get("change_remaining_days")

    if not sub_id or not remaining:
        await q.message.reply_text("❌ Сессия истекла. Попробуй ещё раз через «📊 Мой ключ».")
        return

    sub = _get_sub_by_id(sub_id)
    if not sub or sub["tg_id"] != q.from_user.id:
        await q.message.reply_text("❌ Ключ не найден.\nОткрой «📊 Мой ключ» и попробуй снова.")
        return

    server = SERVERS.get(region)
    if not server or not server.is_healthy:
        await q.message.reply_text("❌ Выбранный сервер сейчас недоступен.\nПопробуй другой.")
        return

    label = server_label(region)
    await q.message.reply_text(f"⏳ Переношу ключ на {label}...", parse_mode=ParseMode.MARKDOWN)

    # Remove the old key before creating the replacement.
    old_region = sub.get("server_region", "")
    old_srv = SERVERS.get(old_region)
    if old_srv:
        await call_xray(old_srv, "remove", sub["client_name"])
    if RELAY:
        await call_relay("remove", sub["client_name"])
    deactivate_sub(sub["client_name"])

    # Create a new key while preserving the original remaining days.
    result = await generate_key_for_user(
        q.from_user.id,
        username=q.from_user.username or "",
        days=remaining,
        server=server,
        replace_existing=False,
    )

    if not result.get("ok"):
        await q.message.reply_text(
            f"❌ Не удалось перенести ключ.\n"
            f"_Ошибка: {result.get('error', '?')}_",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    role = get_role(q.from_user.id)
    await send_key(q.message, result["resp"], result["sub"], q.from_user.first_name, role, show_actions=True)
    audit(q.from_user.id, "key_change_server", region, f"sub_id={sub_id}, remaining={remaining}d")

    # Clear temporary flow state.
    ctx.user_data.pop("change_sub_id", None)
    ctx.user_data.pop("change_remaining_days", None)


async def handle_key_delete(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Ask the user to confirm key deletion."""
    q = update.callback_query
    await q.answer()
    sub_id = int(q.data[len("key_delete_"):])
    sub = _get_sub_by_id(sub_id)
    if not sub or sub["tg_id"] != q.from_user.id:
        await q.message.reply_text("❌ Ключ не найден.\nОткрой «📊 Мой ключ» и попробуй снова.")
        return

    region = sub.get("server_region", "")
    label = server_label(region) if region else "?"
    dl = days_left(sub["expires_at"])
    await q.message.reply_text(
        f"🗑 *Удалить ключ?*\n"
        "━━━━━━━━━━━━━━━━━━━\n\n"
        f"🌍 {label}\n"
        f"⏳ Осталось: *{dl}* дн.\n\n"
        "⚠️ Ключ будет удалён безвозвратно.\n"
        "Ты сможешь создать новый через «🔑 Получить VPN».",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑 Да, удалить", callback_data=f"key_delok_{sub_id}"),
             InlineKeyboardButton("◀️ Отмена", callback_data="my_key")],
        ]),
    )


async def handle_key_delete_confirm(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Delete a key after confirmation."""
    q = update.callback_query
    await q.answer()
    sub_id = int(q.data[len("key_delok_"):])
    sub = _get_sub_by_id(sub_id)
    if not sub or sub["tg_id"] != q.from_user.id:
        await q.message.reply_text("❌ Ключ не найден.\nОткрой «📊 Мой ключ» и попробуй снова.")
        return

    region = sub.get("server_region", "")
    srv = SERVERS.get(region)
    if srv:
        await call_xray(srv, "remove", sub["client_name"])
    if RELAY:
        await call_relay("remove", sub["client_name"])
    deactivate_sub(sub["client_name"])

    await q.message.reply_text(
        f"✅ Ключ удалён.\n\n"
        "Хочешь получить новый?",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔑 Получить VPN", callback_data="get_vpn")],
            [InlineKeyboardButton("◀️ Меню", callback_data="back_main")],
        ]),
    )
    audit(q.from_user.id, "key_self_delete", str(sub_id), sub["client_name"])


async def handle_howto(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    msg = (q.message if q else update.message)
    text = (
        f"*{BOT_NAME} — Как подключиться*\n"
        "━━━━━━━━━━━━━━━━━━━\n\n"
        "*1️⃣  Скачай приложение Hiddify:*\n\n"
        "📱 *Android:*  [Google Play](https://play.google.com/store/apps/details?id=app.hiddify.com) "
        "· [APK](https://github.com/hiddify/hiddify-app/releases/latest)\n"
        "🍏 *iPhone/iPad:*  [App Store](https://apps.apple.com/app/hiddify-proxy-vpn/id6596777532)\n"
        "💻 *Windows:*  [Скачать](https://github.com/hiddify/hiddify-app/releases/latest)\n"
        "🍎 *macOS:*  [Скачать](https://github.com/hiddify/hiddify-app/releases/latest)\n\n"
        "━━━━━━━━━━━━━━━━━━━\n\n"
        "*2️⃣  Получи ключ:*\n"
        "Нажми *«🔑 Получить VPN»* → выбери сервер\n\n"
        "*3️⃣  Добавь ключ в приложение:*\n"
        "• Скопируй ссылку → в Hiddify нажми *＋* → *Вставить из буфера*\n"
        "• Или отсканируй QR-код камерой в приложении\n\n"
        "*4️⃣  Подключайся!* 🚀\n"
        "Открой профиль в Hiddify и включи подключение.\n\n"
        "━━━━━━━━━━━━━━━━━━━\n"
        "💡 *Совет:* если не работает — попробуй другой сервер и сообщите о проблеме."
    )
    await msg.reply_text(text, parse_mode=ParseMode.MARKDOWN, disable_web_page_preview=True)


# Admin panel
async def handle_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
    user = (q.from_user if q else update.effective_user)
    msg = (q.message if q else update.message)
    if not is_admin(user.id):
        await msg.reply_text("⛔ Недостаточно прав для доступа к админ-панели.")
        return
    await msg.reply_text("⚙️ *Админ-панель*", parse_mode=ParseMode.MARKDOWN, reply_markup=kb_admin())
# User management
async def adm_users(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    users, total = get_all_users_page(0, 30)
    if not users:
        await q.message.reply_text("👥 Пользователей пока нет.", reply_markup=kb_back())
        return

    lines = [f"👥 Пользователи: {total}\n"]
    buttons = []
    for u in users[:30]:
        ico = ri(u["role"])
        ban = "⛔" if u["is_banned"] else ""
        keys = u.get("active_keys", 0)
        key_ico = f"🔑{keys}"
        uname = f"@{u['username']}" if u["username"] else u["first_name"] or "—"
        lines.append(f"{ico}{ban} {uname} {u['tg_id']} {key_ico}")
        buttons.append([InlineKeyboardButton(
            f"{ico} {uname[:25]} ({u['tg_id']})", callback_data=f"uu_{u['tg_id']}"
        )])

    buttons.append([InlineKeyboardButton("🔍 Поиск юзера", callback_data="adm_usearch")])
    buttons.append([InlineKeyboardButton("◀️ Назад", callback_data="adm")])

    await q.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))


async def adm_user_search(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    ctx.user_data["awaiting_usearch"] = True
    await q.message.reply_text(
        "🔍 Отправь *ID*, *@username* или имя пользователя:",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ Отмена", callback_data="adm_users")]]
        ),
    )


# User details
async def adm_user_info(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    tg_id = int(q.data[3:])  # uu_<id>
    u = get_user(tg_id)
    if not u:
        await q.message.reply_text("❌ Пользователь не найден.", reply_markup=kb_back("adm_users"))
        return

    subs = get_active_subs(tg_id)
    role = u["role"]
    ban_s = "⛔ *Забанен*" if u["is_banned"] else "✅ Активен"

    text = (
        f"👤 *Карточка пользователя* `{tg_id}`\n"
        "━━━━━━━━━━━━━━━━━━━\n\n"
        f"📛 {u.get('first_name', '—')} (@{u.get('username', '—')})\n"
        f"{ri(role)} {ROLE_LABELS.get(role, role)}\n"
        f"Статус: {ban_s}\n"
        f"📅 Регистрация: {fmt_dt(u.get('created_at', ''))}\n\n"
    )

    if subs:
        mu = get_s("mod_unlimited") == "1" and role in (ROLE_MOD, ROLE_ADMIN)
        text += f"🔑 *VPN-ключей:* {len(subs)}\n"
        for s in subs[:20]:
            dl = days_left(s["expires_at"])
            exp = "♾ Бессрочно" if mu else f"{fmt_dt(s['expires_at'])} ({dl_text(dl)})"
            region = s.get("server_region", "")
            flag = server_flag(region)
            text += f"  • `{s['client_name']}` — {flag} {exp}\n"
        if len(subs) > 20:
            text += f"  …и ещё {len(subs) - 20}\n"
    else:
        text += "🔑 *VPN-ключей:* 0\n"

    # Action buttons.
    b = []

    # Grant or revoke VPN access.
    if subs:
        b.append([InlineKeyboardButton("🚫 Забрать VPN", callback_data=f"ur_{tg_id}")])
        b.append([
            InlineKeyboardButton("➕30д", callback_data=f"ue_{tg_id}_30"),
            InlineKeyboardButton("➕7д", callback_data=f"ue_{tg_id}_7"),
            InlineKeyboardButton("➕1д", callback_data=f"ue_{tg_id}_1"),
        ])
    else:
        b.append([InlineKeyboardButton("✅ Выдать VPN", callback_data=f"ug_{tg_id}")])

    # Role controls.
    role_buttons = []
    if role != ROLE_ADMIN:
        role_buttons.append(InlineKeyboardButton("⚙️→Админ", callback_data=f"urol_{tg_id}_admin"))
    if role != ROLE_MOD:
        role_buttons.append(InlineKeyboardButton("🛡→Мод", callback_data=f"urol_{tg_id}_mod"))
    if role != ROLE_USER:
        role_buttons.append(InlineKeyboardButton("👤→Юзер", callback_data=f"urol_{tg_id}_user"))
    if role_buttons:
        b.append(role_buttons)

    # Ban controls.
    if u["is_banned"]:
        b.append([InlineKeyboardButton("✅ Разбанить", callback_data=f"uub_{tg_id}")])
    else:
        b.append([InlineKeyboardButton("⛔ Забанить", callback_data=f"ubn_{tg_id}")])

    b.append([InlineKeyboardButton("◀️ Юзеры", callback_data="adm_users")])

    await q.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(b))


# Admin grant flow
async def adm_user_grant(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    tg_id = int(q.data[3:])  # ug_<id>
    u = get_user(tg_id)
    username = u.get("username", "") if u else ""

    server = get_first_healthy_server()
    if not server:
        await q.message.reply_text("❌ Нет доступных VPN-серверов.")
        return

    wait = await q.message.reply_text(
        f"⏳ Выдаю ключ пользователю `{tg_id}`...",
        parse_mode=ParseMode.MARKDOWN,
    )
    result = await generate_key_for_user(tg_id, username, server=server)

    if not result["ok"]:
        await wait.edit_text(
            f"❌ Не удалось выдать ключ.\n_Ошибка: {result['error']}_",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    audit(q.from_user.id, "admin_grant", str(tg_id), f"{result['days']}d region:{server.region}")
    log.info("Admin %d granted VPN to %d (%dd) region:%s", q.from_user.id, tg_id, result["days"], server.region)

    flag = server_flag(server.region)
    country = server_country_name(server.region)
    await wait.edit_text(
        f"✅ Ключ выдан пользователю `{tg_id}` на *{result['days']}* дн.\n\n"
        f"🌍 Сервер: {flag} {country}\n"
        f"Ключ: `{result['sub']['client_name']}`",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("◀️ Юзер", callback_data=f"uu_{tg_id}")]]
        ),
    )

    # Notify the target user when Telegram delivery is available.
    try:
        await ctx.bot.send_message(
            tg_id,
            "🎉 *Тебе выдан VPN!*\n\n"
            "Нажми /mykey чтобы получить ключ и инструкцию.",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception:
        pass


# Admin revoke flow
async def adm_user_revoke(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    tg_id = int(q.data[3:])

    await q.message.reply_text(
        f"⚠️ Забрать VPN у `{tg_id}`?\n"
        "Все активные ключи пользователя будут удалены.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🚫 Да, забрать", callback_data=f"urc_{tg_id}"),
             InlineKeyboardButton("◀️ Отмена", callback_data=f"uu_{tg_id}")],
        ]),
    )


async def adm_user_revoke_confirm(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    tg_id = int(q.data[4:])  # urc_<id>
    result = await revoke_key_for_user(tg_id)
    audit(q.from_user.id, "admin_revoke", str(tg_id), f"removed: {result['removed']}")
    log.info("Admin %d revoked VPN from %d", q.from_user.id, tg_id)

    await q.message.reply_text(
        f"🚫 VPN забран у `{tg_id}`.\n"
        f"Удалено ключей: *{len(result['removed'])}*",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("◀️ Юзер", callback_data=f"uu_{tg_id}")]]
        ),
    )

    # Notify the target user when Telegram delivery is available.
    try:
        await ctx.bot.send_message(
            tg_id,
            "⚠️ *Твой VPN-ключ отозван.*\n\n"
            "Обратись к администратору если есть вопросы.",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception:
        pass


# Admin extension flow
async def adm_user_extend(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    parts = q.data[3:].rsplit("_", 1)  # ue_<id>_<days>
    tg_id, d = int(parts[0]), int(parts[1])
    subs = get_active_subs(tg_id)
    if not subs:
        await q.message.reply_text("❌ У пользователя нет активных ключей.", reply_markup=kb_back(f"uu_{tg_id}"))
        return

    for s in subs:
        extend_sub(s["client_name"], d)
    audit(q.from_user.id, "extend", str(tg_id), f"+{d}d x{len(subs)}")
    await q.message.reply_text(
        f"✅ Продлены все ключи (*{len(subs)}*) на *{d}* дн.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_back(f"uu_{tg_id}"),
    )


# Admin role changes
async def adm_user_role(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    parts = q.data[5:].rsplit("_", 1)  # urol_<id>_<role>
    tg_id, new_role = int(parts[0]), parts[1]

    if tg_id == OWNER_ID and new_role != ROLE_ADMIN:
        await q.message.reply_text("❌ Нельзя менять роль владельца.")
        return

    u = get_user(tg_id)
    if not u:
        upsert_user(tg_id, "", "", role=new_role)
    else:
        set_role(tg_id, new_role)

    audit(q.from_user.id, "role_change", str(tg_id), f"→{new_role}")
    await q.message.reply_text(
        f"✅ Роль пользователя `{tg_id}` изменена:\n{ROLE_LABELS.get(new_role)}",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_back(f"uu_{tg_id}"),
    )


# Admin ban controls
async def adm_user_ban(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    tg_id = int(q.data[4:])
    if tg_id == OWNER_ID:
        await q.message.reply_text("❌ Владельца бота нельзя заблокировать.")
        return
    set_banned(tg_id, True)
    audit(q.from_user.id, "ban", str(tg_id))
    await q.message.reply_text(
        f"⛔ `{tg_id}` забанен.", parse_mode=ParseMode.MARKDOWN, reply_markup=kb_back(f"uu_{tg_id}")
    )


async def adm_user_unban(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    tg_id = int(q.data[4:])
    set_banned(tg_id, False)
    audit(q.from_user.id, "unban", str(tg_id))
    await q.message.reply_text(
        f"✅ `{tg_id}` разблокирован.", parse_mode=ParseMode.MARKDOWN, reply_markup=kb_back(f"uu_{tg_id}")
    )


# Admin slash commands
async def cmd_grant(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not ctx.args or not ctx.args[0].isdigit():
        await update.message.reply_text(
            "Использование:\n`/grant tg_id [дней]`\n\nПример:\n`/grant 123456789 30`",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    tg_id = int(ctx.args[0])
    days = int(ctx.args[1]) if len(ctx.args) > 1 and ctx.args[1].isdigit() else None
    u = get_user(tg_id)

    server = get_first_healthy_server()
    if not server:
        await update.message.reply_text("❌ Нет доступных VPN-серверов.")
        return

    result = await generate_key_for_user(tg_id, u.get("username", "") if u else "", days, server=server)
    if not result["ok"]:
        await update.message.reply_text(
            f"❌ Не удалось выдать ключ.\nОшибка: {result['error']}"
        )
        return

    audit(update.effective_user.id, "cmd_grant", str(tg_id), f"{result['days']}d region:{server.region}")
    flag = server_flag(server.region)
    await update.message.reply_text(
        f"✅ VPN выдан `{tg_id}` на *{result['days']}* дн.\n"
        f"🌍 {flag}\n"
        f"🔑 `{result['sub']['client_name']}`",
        parse_mode=ParseMode.MARKDOWN,
    )

    try:
        await ctx.bot.send_message(
            tg_id,
            "🎉 *Тебе выдан VPN!*\n\n"
            "Нажми /mykey чтобы получить ключ и инструкцию.",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception:
        pass


async def cmd_revoke(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not ctx.args or not ctx.args[0].isdigit():
        await update.message.reply_text(
            "Использование:\n`/revoke tg_id`",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    tg_id = int(ctx.args[0])
    result = await revoke_key_for_user(tg_id)
    audit(update.effective_user.id, "cmd_revoke", str(tg_id), f"{result['removed']}")
    await update.message.reply_text(
        f"🚫 VPN забран у `{tg_id}`.\n"
        f"Удалено ключей: *{len(result['removed'])}*",
        parse_mode=ParseMode.MARKDOWN,
    )

    try:
        await ctx.bot.send_message(
            tg_id,
            "⚠️ *Твой VPN-ключ отозван.*\n\n"
            "Обратись к администратору если есть вопросы.",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception:
        pass


# Remaining admin views
async def adm_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    s = get_stats()
    text = (
        "📈 *Статистика проекта*\n"
        "━━━━━━━━━━━━━━━━━━━\n\n"
        f"👥 Юзеров: *{s['total_users']}* (⚙️{s['admins']} 🛡{s['mods']} ⛔{s['banned']})\n"
        f"🔑 Ключей: *{s['active_subs']}* активных / *{s['total_subs']}* всего\n"
        f"🆕 Сегодня: *{s['today_new']}*\n"
        f"⏳ Истекают (3д): *{s['expiring_3d']}*\n\n"
    )

    # Per-server breakdown.
    per_server = get_per_server_stats()
    if per_server:
        text += "🌍 *По серверам:*\n"
        for row in per_server:
            region = row["server_region"]
            cnt = row["cnt"]
            flag = server_flag(region)
            name = server_country_name(region)
            text += f"  {flag} {name} (`{region}`): *{cnt}*\n"

    await q.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_back())


async def adm_clients(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    subs = get_all_active_subs()
    if not subs:
        await q.message.reply_text("🔑 Активных ключей пока нет.", reply_markup=kb_back())
        return

    lines = [f"🔑 *Активные ключи: {len(subs)}*\n"]
    buttons = []
    for s in subs[:40]:
        n = s["client_name"]
        u = s.get("username") or str(s["tg_id"])
        dl = days_left(s["expires_at"])
        icon = "🟢" if dl > 3 else ("🟡" if dl > 0 else "🔴")
        r = ri(s.get("role", "user"))
        region = s.get("server_region", "")
        flag = server_flag(region)
        lines.append(f"{icon}{r}{flag} `{n}` @{u} {dl}д")
        buttons.append([InlineKeyboardButton(f"{icon} {n[:30]}", callback_data=f"uu_{s['tg_id']}")])

    buttons.append([InlineKeyboardButton("◀️ Назад", callback_data="adm")])
    await q.message.reply_text(
        "\n".join(lines), parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(buttons)
    )


async def adm_roles(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    admins = get_users_by_role(ROLE_ADMIN)
    mods = get_users_by_role(ROLE_MOD)

    lines = ["🛡 *Роли и доступы*\n", f"*Админы ({len(admins)}):*"]
    for u in admins:
        o = " 👑" if u["tg_id"] == OWNER_ID else ""
        lines.append(f"  ⚙️ @{u['username'] or '—'} `{u['tg_id']}`{o}")
    lines.append(f"\n*Модераторы ({len(mods)}):*")
    for u in mods:
        lines.append(f"  🛡 @{u['username'] or '—'} `{u['tg_id']}`")
    if not mods:
        lines.append("  —")
    lines.append("\nКоманда смены роли:\n`/role admin|mod|user tg_id`")

    await q.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN, reply_markup=kb_back())


async def cmd_role(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if len(ctx.args) < 2:
        await update.message.reply_text(
            "Использование:\n`/role admin|mod|user tg_id`",
            parse_mode=ParseMode.MARKDOWN,
        )
        return
    new_role = ctx.args[0].lower()
    if new_role not in (ROLE_USER, ROLE_MOD, ROLE_ADMIN):
        await update.message.reply_text("Доступные роли: `admin`, `mod`, `user`", parse_mode=ParseMode.MARKDOWN)
        return
    if not ctx.args[1].isdigit():
        await update.message.reply_text("ID должен быть числом.")
        return
    tid = int(ctx.args[1])
    if tid == OWNER_ID and new_role != ROLE_ADMIN:
        await update.message.reply_text("❌ Нельзя менять владельца.")
        return
    u = get_user(tid)
    if not u:
        upsert_user(tid, "", "", role=new_role)
    else:
        set_role(tid, new_role)
    audit(update.effective_user.id, "role_change", str(tid), f"→{new_role}")
    await update.message.reply_text(
        f"✅ `{tid}` → {ROLE_LABELS.get(new_role)}", parse_mode=ParseMode.MARKDOWN
    )


async def cmd_ban(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not ctx.args or not ctx.args[0].isdigit():
        await update.message.reply_text("Использование:\n`/ban tg_id`", parse_mode=ParseMode.MARKDOWN)
        return
    tid = int(ctx.args[0])
    if tid == OWNER_ID:
        await update.message.reply_text("❌ Владельца бота нельзя заблокировать.")
        return
    set_banned(tid, True)
    audit(update.effective_user.id, "ban", str(tid))
    await update.message.reply_text(f"⛔ `{tid}` забанен.", parse_mode=ParseMode.MARKDOWN)


async def cmd_unban(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not ctx.args or not ctx.args[0].isdigit():
        await update.message.reply_text("Использование:\n`/unban tg_id`", parse_mode=ParseMode.MARKDOWN)
        return
    tid = int(ctx.args[0])
    set_banned(tid, False)
    audit(update.effective_user.id, "unban", str(tid))
    await update.message.reply_text(f"✅ `{tid}` разблокирован.", parse_mode=ParseMode.MARKDOWN)


# Settings management
async def adm_settings(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    cur = get_all_s()
    lines = ["⚙️ *Настройки бота*\n"]
    buttons = []
    for k, (_, label) in DEFAULT_SETTINGS.items():
        v = cur.get(k, "?")
        if k in ("warn_3d", "warn_1d", "new_users_enabled", "mod_unlimited"):
            disp = "✅" if v == "1" else "❌"
        else:
            disp = (v[:35] + "…") if len(v) > 35 else v
        lines.append(f"{label}: `{disp}`")
        buttons.append([InlineKeyboardButton(
            f"✏️ {label.split(' ', 1)[-1][:22]}", callback_data=f"se_{k}"
        )])

    buttons.append([InlineKeyboardButton("◀️ Назад", callback_data="adm")])
    await q.message.reply_text(
        "\n".join(lines), parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(buttons)
    )


async def adm_setting_edit(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    key = q.data[3:]
    cur = get_s(key)
    label = DEFAULT_SETTINGS.get(key, ("", "?"))[1]
    if key in ("warn_3d", "warn_1d", "new_users_enabled", "mod_unlimited"):
        nv = "0" if cur == "1" else "1"
        set_s(key, nv)
        audit(q.from_user.id, "setting", key, f"{cur}→{nv}")
        st = "✅ Вкл" if nv == "1" else "❌ Выкл"
        await q.message.reply_text(f"⚙️ {label}: {st}", reply_markup=kb_back("adm_settings"))
        return
    ctx.user_data["awaiting_setting"] = key
    await q.message.reply_text(
        f"✏️ *{label}*\n"
        f"Текущее значение: `{cur}`\n\n"
        "Отправь новое значение одним сообщением:",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ Отмена", callback_data="adm_settings")]]
        ),
    )


# Backup and restore
async def adm_backup_now(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    wait = await q.message.reply_text("⏳ Формирую backup DB...")
    try:
        stats = await send_db_backup(
            chat_id=q.from_user.id,
            bot=ctx.bot,
            reason="manual",
            actor_id=q.from_user.id,
        )
        await wait.edit_text(
            "✅ Backup отправлен.\n"
            f"Файл: `{stats['file_name']}` ({stats['file_size_kb']} KB)\n"
            f"Пользователи: {stats['users']}\n"
            f"Подписки: {stats['subscriptions']}\n"
            f"Настройки: {stats['settings']}\n"
            f"Хранение: {_backup_retention_days()} дн.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=kb_back("adm"),
        )
    except Exception as e:
        log.exception("Manual backup failed: %s", e)
        await wait.edit_text(
            f"❌ Не удалось сделать backup.\n{e}",
            reply_markup=kb_back("adm"),
        )


async def adm_backup_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    m = re.match(r"^adm_backup_list_(\d+)$", q.data or "")
    page = int(m.group(1)) if m else 0
    page = max(0, page)

    removed_old = prune_old_backups()
    files = _list_backup_files()
    if not files:
        await q.message.reply_text(
            "🗂 Архив backup пуст.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Назад", callback_data="adm")]]),
        )
        return

    total = len(files)
    pages = (total + BACKUP_PAGE_SIZE - 1) // BACKUP_PAGE_SIZE
    page = min(page, max(0, pages - 1))
    start = page * BACKUP_PAGE_SIZE
    chunk = files[start:start + BACKUP_PAGE_SIZE]

    lines = [
        "🗂 *Архив backup*",
        f"Всего файлов: {total}",
        f"Страница: {page + 1}/{pages}",
        f"Хранение: {_backup_retention_days()} дн.",
    ]
    if removed_old:
        lines.append(f"🧹 Удалено старых: {removed_old}")
    lines.append("")

    buttons = []
    for p in chunk:
        token = _backup_token_from_filename(p.name)
        if not token:
            continue
        dt = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
        size_kb = max(1, int((p.stat().st_size + 1023) / 1024))
        lines.append(f"`{p.name}` • {size_kb} KB • {dt}")
        buttons.append([InlineKeyboardButton(
            f"⬇️ {token} ({size_kb} KB)",
            callback_data=f"adm_backup_get_{token}",
        )])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️", callback_data=f"adm_backup_list_{page - 1}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton("➡️", callback_data=f"adm_backup_list_{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton("◀️ Назад", callback_data="adm")])

    text = "\n".join(lines)
    if len(text) > 3900:
        text = text[:3890] + "\n..."
    await q.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(buttons))


async def adm_backup_get(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    m = re.match(r"^adm_backup_get_(\d{8}_\d{6})$", q.data or "")
    if not m:
        await q.message.reply_text("❌ Некорректный ID backup.", reply_markup=kb_back("adm"))
        return
    token = m.group(1)
    path = _backup_path_by_token(token)
    if path is None:
        await q.message.reply_text(
            "❌ Файл не найден (возможно, уже удалён по сроку хранения).",
            reply_markup=kb_back("adm"),
        )
        return

    size_kb = max(1, int((path.stat().st_size + 1023) / 1024))
    dt = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    caption = f"📦 `{path.name}`\nРазмер: {size_kb} KB\nДата: {dt}"
    with open(path, "rb") as f:
        await ctx.bot.send_document(
            chat_id=q.from_user.id,
            document=f,
            caption=caption,
            parse_mode=ParseMode.MARKDOWN,
        )
    audit(q.from_user.id, "db_backup_download", path.name, f"size_kb={size_kb}")


async def adm_backup_import(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    ctx.user_data["awaiting_backup_import"] = True
    await q.message.reply_text(
        "📥 Отправь JSON-файл backup одним документом.\n"
        "Импорт добавит пользователей/настройки/подписки и синхронизирует активные ключи с серверами.\n"
        "Если регион из backup больше не существует, такой ключ будет пропущен.",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("◀️ Отмена", callback_data="adm")]]
        ),
    )


async def handle_backup_document(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not ctx.user_data.get("awaiting_backup_import"):
        return
    ctx.user_data.pop("awaiting_backup_import", None)
    if not is_admin(update.effective_user.id):
        return

    doc = update.message.document
    if not doc:
        return
    if doc.file_size and doc.file_size > 40 * 1024 * 1024:
        await update.message.reply_text("❌ Файл слишком большой (>40MB).")
        return

    wait = await update.message.reply_text("⏳ Загружаю и применяю backup...")
    try:
        tg_file = await ctx.bot.get_file(doc.file_id)
        data = await tg_file.download_as_bytearray()
        payload = json.loads(bytes(data).decode("utf-8-sig"))
    except Exception as e:
        await wait.edit_text(f"❌ Не удалось прочитать файл backup:\n{e}")
        return

    try:
        result = await restore_db_backup_payload(payload)
    except Exception as e:
        log.exception("Backup restore failed: %s", e)
        await wait.edit_text(f"❌ Ошибка импорта backup:\n{e}")
        return

    report = [
        "✅ Импорт backup завершён",
        f"Пользователи: {result['imported_users']}",
        f"Настройки: {result['imported_settings']}",
        f"Подписки: {result['imported_subscriptions']}",
        f"Синхронизировано ключей на серверах: {result['synced']}",
    ]
    if result["skipped_regions"]:
        report.append(f"Пропущено (неактуальный регион): {len(result['skipped_regions'])}")
    if result["skipped_invalid"]:
        report.append(f"Пропущено (некорректные записи): {len(result['skipped_invalid'])}")
    if result["sync_errors"]:
        report.append(f"Ошибки синхронизации: {len(result['sync_errors'])}")
    if result.get("uuid_rewritten"):
        report.append(f"UUID пересоздано: {len(result['uuid_rewritten'])}")
    details = "\n".join(report)
    await wait.edit_text(details)

    key_lines = result["created_lines"]
    if key_lines:
        text = "📋 Кому какие ключи созданы:\n\n" + "\n".join(key_lines)
        if len(text) > 3900:
            text = text[:3890] + "\n..."
        await update.message.reply_text(text)
    else:
        await update.message.reply_text("📋 Новых активных ключей для синхронизации не было.")

    if result["skipped_regions"]:
        txt = "⏭ Пропущенные регионы:\n" + "\n".join(result["skipped_regions"][:50])
        if len(txt) > 3900:
            txt = txt[:3890] + "\n..."
        await update.message.reply_text(txt)
    if result["sync_errors"]:
        txt = "⚠️ Ошибки синхронизации:\n" + "\n".join(result["sync_errors"][:50])
        if len(txt) > 3900:
            txt = txt[:3890] + "\n..."
        await update.message.reply_text(txt)
    if result.get("uuid_rewritten"):
        txt = "♻️ UUID были обновлены (fallback):\n" + "\n".join(result["uuid_rewritten"][:50])
        if len(txt) > 3900:
            txt = txt[:3890] + "\n..."
        await update.message.reply_text(txt)

    # Apply updated scheduler intervals after importing settings from backup.
    reschedule_expiration_job(ctx.application)
    reschedule_db_backup_job(ctx.application)

    audit(
        update.effective_user.id,
        "db_restore",
        doc.file_name or "",
        (
            f"users={result['imported_users']} settings={result['imported_settings']} "
            f"subs={result['imported_subscriptions']} synced={result['synced']} "
            f"skip_region={len(result['skipped_regions'])} errors={len(result['sync_errors'])} "
            f"uuid_rewritten={len(result.get('uuid_rewritten', []))}"
        ),
    )


# Audit log
async def adm_audit(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    rows = db_query("SELECT * FROM audit_log ORDER BY id DESC LIMIT 25")
    if not rows:
        await q.message.reply_text("📋 Журнал аудита пока пуст.", reply_markup=kb_back())
        return
    lines = ["📋 Аудит: последние 25 действий", ""]
    for r in rows:
        ts = fmt_dt(r.get("ts", ""))[:16]
        action = r["action"] or "-"
        target = r["target"] or "—"
        details = (r["details"] or "").strip()
        if details:
            short = details if len(details) <= 80 else details[:77] + "..."
            lines.append(f"{ts} | {action} | {target} | {short}")
        else:
            lines.append(f"{ts} | {action} | {target}")
    text = "\n".join(lines)
    if len(text) > 3900:
        text = text[:3890] + "\n..."
    await q.message.reply_text(text, reply_markup=kb_back())


# Broadcasts
async def adm_broadcast(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return
    ctx.user_data["awaiting_broadcast"] = True
    n = len(get_all_active_subs())
    await q.message.reply_text(
        f"📢 *Рассылка*\n"
        f"Получателей с активным VPN: *{n}*\n\n"
        "Отправь текст рассылки одним сообщением:",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ Отмена", callback_data="adm")]]
        ),
    )


# Server management
async def adm_server(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    lines = ["🔧 *Серверы*\n"]
    buttons = []

    # Relay status.
    if RELAY is not None:
        r_status = "🟢 Онлайн" if RELAY.is_healthy else "🔴 Оффлайн"
        r_count = f" | 🔑 Клиентов: {RELAY.client_count}" if RELAY.is_healthy else ""
        lines.append(f"🔀 *Relay* (`{RELAY.ip}`): {r_status}{r_count}")
        buttons.append([InlineKeyboardButton(
            "🔄 Перезапустить Relay", callback_data="srv_restart_relay"
        )])
        lines.append("")

    for region, srv in SERVERS.items():
        label = server_label(region)
        status = "🟢 Онлайн" if srv.is_healthy else "🔴 Оффлайн"
        count_str = ""
        if srv.is_healthy:
            count_str = f" | 📡 Онлайн: {srv.online_count} | 🔑 Всего: {srv.client_count}"
        lines.append(f"{label}: {status}{count_str}")
        buttons.append([InlineKeyboardButton(
            f"🔄 Перезапустить {label}", callback_data=f"srv_restart_{region}"
        )])

    if not SERVERS:
        lines.append("Серверы не найдены в конфигурации.")

    lines.append(f"\nВерсия бота: v{BOT_VER}")
    buttons.append([InlineKeyboardButton("◀️ Назад", callback_data="adm")])
    await q.message.reply_text(
        "\n".join(lines), parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup(buttons)
    )


async def srv_restart(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user.id):
        return

    region = q.data[len("srv_restart_"):]

    # Handle relay restart separately from VPN nodes.
    if region == "relay":
        if RELAY is None:
            await q.message.reply_text("❌ Relay не настроен.", reply_markup=kb_back("adm_server"))
            return
        await q.message.reply_text("🔄 Перезапускаю XRay на Relay...", parse_mode=ParseMode.MARKDOWN)
        if _ssh_key is None:
            await q.message.reply_text("❌ SSH-ключ бота не загружен.", reply_markup=kb_back("adm_server"))
            return
        try:
            async with asyncssh.connect(
                RELAY.ip, username=RELAY.ssh_user,
                client_keys=[_ssh_key], known_hosts=None, connect_timeout=10,
            ) as ssh:
                await asyncio.wait_for(ssh.run("sudo systemctl restart xray"), timeout=15)
                await asyncio.sleep(1)
                result = await asyncio.wait_for(ssh.run("systemctl is-active xray"), timeout=5)
                ok = "active" in (result.stdout or "")
                if ok:
                    await q.message.reply_text("✅ Relay: XRay перезапущен.", reply_markup=kb_back("adm_server"))
                else:
                    await q.message.reply_text("❌ Relay: XRay не поднялся.", reply_markup=kb_back("adm_server"))
        except Exception as e:
            await q.message.reply_text(f"❌ {e}", reply_markup=kb_back("adm_server"))
        audit(q.from_user.id, "xray_restart", "relay")
        return

    server = SERVERS.get(region)
    if not server:
        await q.message.reply_text(f"❌ Сервер `{region}` не найден.", parse_mode=ParseMode.MARKDOWN)
        return

    label = server_label(region)
    await q.message.reply_text(f"🔄 Перезапускаю XRay на {label}...", parse_mode=ParseMode.MARKDOWN)

    if _ssh_key is None:
        await q.message.reply_text("❌ SSH-ключ бота не загружен.", reply_markup=kb_back("adm_server"))
        return

    try:
        async with asyncssh.connect(
            server.ip,
            username=server.ssh_user,
            client_keys=[_ssh_key],
            known_hosts=None,
            connect_timeout=10,
        ) as ssh:
            await asyncio.wait_for(
                ssh.run("sudo systemctl restart xray"),
                timeout=15,
            )
            await asyncio.sleep(1)
            result = await asyncio.wait_for(
                ssh.run("systemctl is-active xray"),
                timeout=5,
            )
            ok = "active" in (result.stdout or "")
            if ok:
                await q.message.reply_text(
                    f"✅ {label}: XRay успешно перезапущен.",
                    parse_mode=ParseMode.MARKDOWN,
                    reply_markup=kb_back("adm_server"),
                )
            else:
                await q.message.reply_text(
                    f"❌ {label}: XRay не поднялся после перезапуска.",
                    parse_mode=ParseMode.MARKDOWN,
                    reply_markup=kb_back("adm_server"),
                )
    except Exception as e:
        await q.message.reply_text(f"❌ {e}", reply_markup=kb_back("adm_server"))

    audit(q.from_user.id, "xray_restart", region)


# Text input handlers
async def handle_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if ctx.user_data.get("awaiting_backup_import"):
        if is_admin(update.effective_user.id):
            await update.message.reply_text(
                "📥 Жду файл backup документом (JSON).\n"
                "Если передумал — нажми «◀️ Отмена» в админке."
            )
        return

    key = ctx.user_data.pop("awaiting_setting", None)
    bc = ctx.user_data.pop("awaiting_broadcast", None)
    us = ctx.user_data.pop("awaiting_usearch", None)

    if key:
        if not is_admin(update.effective_user.id):
            return
        val = update.message.text.strip()
        if key in ("sub_days", "max_keys", "check_interval", "db_backup_interval", "db_backup_retention_days"):
            if not val.isdigit() or int(val) < 1:
                await update.message.reply_text("❌ Введи положительное целое число.")
                ctx.user_data["awaiting_setting"] = key
                return
        if key == "db_backup_interval" and int(val) < 300:
            await update.message.reply_text("❌ Минимум 300 секунд (5 минут).")
            ctx.user_data["awaiting_setting"] = key
            return
        if key == "db_backup_retention_days" and int(val) < 1:
            await update.message.reply_text("❌ Минимум 1 день.")
            ctx.user_data["awaiting_setting"] = key
            return
        old = get_s(key)
        set_s(key, val)
        if key == "check_interval":
            reschedule_expiration_job(ctx.application)
        if key == "db_backup_interval":
            reschedule_db_backup_job(ctx.application)
        if key == "db_backup_retention_days":
            prune_old_backups()
        audit(update.effective_user.id, "setting", key, f"{old}→{val}")
        label = DEFAULT_SETTINGS.get(key, ("", key))[1]
        await update.message.reply_text(
            f"✅ {label} обновлено: `{val}`",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=kb_back("adm_settings"),
        )

    elif bc:
        if not is_admin(update.effective_user.id):
            return
        text = update.message.text.strip()
        subs = get_all_active_subs()
        sent = failed = 0
        for s in subs:
            if s["tg_id"] == 0:
                continue
            try:
                await ctx.bot.send_message(
                    s["tg_id"],
                    f"📢 *{BOT_NAME}*\n\n{text}",
                    parse_mode=ParseMode.MARKDOWN,
                )
                sent += 1
                await asyncio.sleep(0.05)
            except Exception:
                failed += 1
        audit(update.effective_user.id, "broadcast", "", f"s={sent} f={failed}")
        await update.message.reply_text(
            f"📢 Рассылка завершена.\n"
            f"Доставлено: *{sent}*\n"
            f"Ошибок: *{failed}*",
            parse_mode=ParseMode.MARKDOWN,
        )

    elif us:
        if not is_admin(update.effective_user.id):
            return
        query = update.message.text.strip().lstrip("@")
        results = search_user(query)
        if not results:
            await update.message.reply_text(
                "Ничего не найдено.\nПопробуй другой запрос или точный ID.",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("◀️ Юзеры", callback_data="adm_users")]]
                ),
            )
            return
        buttons = []
        for u in results:
            uname = f"@{u['username']}" if u["username"] else u.get("first_name", "—")
            buttons.append([InlineKeyboardButton(
                f"{ri(u['role'])} {uname} ({u['tg_id']})", callback_data=f"uu_{u['tg_id']}"
            )])
        buttons.append([InlineKeyboardButton("◀️ Юзеры", callback_data="adm_users")])
        await update.message.reply_text(
            f"🔍 Найдено пользователей: {len(results)}",
            reply_markup=InlineKeyboardMarkup(buttons),
        )


# Background jobs
async def check_expirations(ctx: ContextTypes.DEFAULT_TYPE):
    log.info("Expiration check...")
    for s in get_expired_subs():
        region = s.get("server_region", "")
        srv = SERVERS.get(region)
        if srv:
            await call_xray(srv, "remove", s["client_name"])
        if RELAY:
            await call_relay("remove", s["client_name"])
        deactivate_sub(s["client_name"])
        audit(0, "auto_expired", s["client_name"])
        if s["tg_id"]:
            try:
                region = s.get("server_region", "")
                label = server_label(region) if region else ""
                await ctx.bot.send_message(
                    s["tg_id"],
                    f"⏰ *Ключ истёк*\n\n"
                    f"{'🌍 ' + label + chr(10) if label else ''}"
                    "VPN больше не работает.\n"
                    "Нажми /start чтобы получить новый ключ.",
                    parse_mode=ParseMode.MARKDOWN,
                )
            except Exception:
                pass

    if get_s("warn_3d") == "1":
        for s in get_expiring_subs_3d():
            if s["tg_id"]:
                dl = days_left(s['expires_at'])
                try:
                    await ctx.bot.send_message(
                        s["tg_id"],
                        f"⚠️ *Ключ истекает через {dl} дн.*\n\n"
                        "После истечения VPN перестанет работать.\n"
                        "Нажми /start чтобы продлить или получить новый.",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                except Exception:
                    pass
            mark_warned_3d(s["id"])

    if get_s("warn_1d") == "1":
        for s in get_expiring_subs_1d():
            if s["tg_id"]:
                try:
                    await ctx.bot.send_message(
                        s["tg_id"],
                        "🔴 *Ключ истекает завтра!*\n\n"
                        "Завтра VPN перестанет работать.\n"
                        "Нажми /start чтобы получить новый ключ.",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                except Exception:
                    pass
            mark_warned_1d(s["id"])


async def health_check(ctx: ContextTypes.DEFAULT_TYPE):
    """Run health checks for VPN and relay nodes every 60 seconds."""
    now = datetime.now(timezone.utc)
    for region, srv in SERVERS.items():
        try:
            resp = await call_xray(srv, "count")
            if resp.get("ok"):
                srv.is_healthy = True
                srv.client_count = resp.get("count", 0)
                srv.online_count = resp.get("online", 0)
            else:
                srv.is_healthy = False
                srv.client_count = 0
                srv.online_count = 0
        except Exception as e:
            log.warning("Health check failed for %s: %s", region, e)
            srv.is_healthy = False
            srv.client_count = 0
            srv.online_count = 0
        srv.last_check = now

        # Notify the owner when a server stays down for at least one minute.
        label = server_label(region)
        if not srv.is_healthy:
            if srv.first_unhealthy_at is None:
                srv.first_unhealthy_at = now
            elapsed = (now - srv.first_unhealthy_at).total_seconds()
            if elapsed >= 60 and not srv.owner_alerted and OWNER_ID:
                mins = int(elapsed // 60)
                try:
                    await ctx.bot.send_message(
                        OWNER_ID,
                        f"🔴 *Сервер не отвечает*\n\n"
                        f"{label}\n"
                        f"Не отвечает уже {mins} мин.\n"
                        f"IP: `{srv.ip}`",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                    srv.owner_alerted = True
                    log.warning("Owner alerted: %s down for %d min", region, mins)
                except Exception as e:
                    log.error("Failed to alert owner about %s: %s", region, e)
        else:
            # Notify the owner when the server recovers.
            if srv.owner_alerted and OWNER_ID:
                try:
                    await ctx.bot.send_message(
                        OWNER_ID,
                        f"🟢 *Сервер снова онлайн*\n\n{label}\nIP: `{srv.ip}`",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                    log.info("Owner notified: %s recovered", region)
                except Exception as e:
                    log.error("Failed to notify recovery for %s: %s", region, e)
            srv.first_unhealthy_at = None
            srv.owner_alerted = False

    # Relay health check.
    if RELAY is not None:
        try:
            resp = await call_relay("count")
            if resp.get("ok"):
                RELAY.is_healthy = True
                RELAY.client_count = resp.get("count", 0)
            else:
                RELAY.is_healthy = False
                RELAY.client_count = 0
        except Exception as e:
            log.warning("Relay health check failed: %s", e)
            RELAY.is_healthy = False
            RELAY.client_count = 0
        RELAY.last_check = now

        if not RELAY.is_healthy:
            if RELAY.first_unhealthy_at is None:
                RELAY.first_unhealthy_at = now
            elapsed = (now - RELAY.first_unhealthy_at).total_seconds()
            if elapsed >= 60 and not RELAY.owner_alerted and OWNER_ID:
                mins = int(elapsed // 60)
                try:
                    await ctx.bot.send_message(
                        OWNER_ID,
                        f"🔴 *Relay не отвечает*\n\n"
                        f"IP: `{RELAY.ip}`\n"
                        f"Не отвечает уже {mins} мин.",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                    RELAY.owner_alerted = True
                    log.warning("Owner alerted: relay down for %d min", mins)
                except Exception as e:
                    log.error("Failed to alert owner about relay: %s", e)
        else:
            if RELAY.owner_alerted and OWNER_ID:
                try:
                    await ctx.bot.send_message(
                        OWNER_ID,
                        f"🟢 *Relay снова онлайн*\n\nIP: `{RELAY.ip}`",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                    log.info("Owner notified: relay recovered")
                except Exception as e:
                    log.error("Failed to notify relay recovery: %s", e)
            RELAY.first_unhealthy_at = None
            RELAY.owner_alerted = False

    log.debug("Health check done: %s", {r: s.is_healthy for r, s in SERVERS.items()})


def reschedule_expiration_job(app: Application):
    interval = max(1, get_si("check_interval"))
    for j in app.job_queue.get_jobs_by_name(EXPIRATION_JOB_NAME):
        j.schedule_removal()
    app.job_queue.run_repeating(
        check_expirations,
        interval=interval,
        first=10,
        name=EXPIRATION_JOB_NAME,
    )
    log.info("Expiration check interval set to %ss", interval)


async def auto_db_backup_job(ctx: ContextTypes.DEFAULT_TYPE):
    if not OWNER_ID:
        return
    try:
        await send_db_backup(
            chat_id=OWNER_ID,
            bot=ctx.bot,
            reason="auto",
            actor_id=0,
        )
        log.info("Auto DB backup sent to owner")
    except Exception as e:
        log.error("Auto DB backup failed: %s", e)


def reschedule_db_backup_job(app: Application):
    interval = max(300, get_si("db_backup_interval"))
    for j in app.job_queue.get_jobs_by_name(DB_BACKUP_JOB_NAME):
        j.schedule_removal()
    app.job_queue.run_repeating(
        auto_db_backup_job,
        interval=interval,
        first=interval,
        name=DB_BACKUP_JOB_NAME,
    )
    log.info("DB backup interval set to %ss", interval)


# Callback router
async def cb_router(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    d = q.data
    if d != "adm_backup_import":
        ctx.user_data.pop("awaiting_backup_import", None)
    try:
        if d == "get_vpn":
            await handle_get_vpn(update, ctx)
        elif d == "my_key":
            await handle_my_key(update, ctx)
        elif d == "howto":
            await handle_howto(update, ctx)
        elif d == "back_main":
            await q.answer()
            await q.message.reply_text("Главное меню 👇", reply_markup=kb_main(q.from_user.id))
        elif d == "adm":
            await handle_admin(update, ctx)
        elif d == "adm_stats":
            await adm_stats(update, ctx)
        elif d == "adm_users":
            await adm_users(update, ctx)
        elif d == "adm_usearch":
            await adm_user_search(update, ctx)
        elif d == "adm_clients":
            await adm_clients(update, ctx)
        elif d == "adm_roles":
            await adm_roles(update, ctx)
        elif d == "adm_settings":
            await adm_settings(update, ctx)
        elif d == "adm_audit":
            await adm_audit(update, ctx)
        elif d == "adm_broadcast":
            await adm_broadcast(update, ctx)
        elif d == "adm_server":
            await adm_server(update, ctx)
        elif d == "adm_backup_now":
            await adm_backup_now(update, ctx)
        elif d == "adm_backup_import":
            await adm_backup_import(update, ctx)
        elif d.startswith("adm_backup_list_"):
            await adm_backup_list(update, ctx)
        elif d.startswith("adm_backup_get_"):
            await adm_backup_get(update, ctx)
        # Region selection callbacks.
        elif d.startswith("vpn_region_"):
            await handle_vpn_region(update, ctx)
        # Server restart callbacks.
        elif d.startswith("srv_restart_"):
            await srv_restart(update, ctx)
        # User key actions.
        elif d.startswith("key_change_"):
            await handle_key_change(update, ctx)
        elif d.startswith("key_newrgn_"):
            await handle_key_new_region(update, ctx)
        elif d.startswith("key_delete_"):
            await handle_key_delete(update, ctx)
        elif d.startswith("key_delok_"):
            await handle_key_delete_confirm(update, ctx)
        # User card actions.
        elif d.startswith("uu_"):
            await adm_user_info(update, ctx)
        elif d.startswith("ug_"):
            await adm_user_grant(update, ctx)
        elif d.startswith("ur_"):
            await adm_user_revoke(update, ctx)
        elif d.startswith("urc_"):
            await adm_user_revoke_confirm(update, ctx)
        elif d.startswith("ue_"):
            await adm_user_extend(update, ctx)
        elif d.startswith("urol_"):
            await adm_user_role(update, ctx)
        elif d.startswith("ubn_"):
            await adm_user_ban(update, ctx)
        elif d.startswith("uub_"):
            await adm_user_unban(update, ctx)
        # Settings actions.
        elif d.startswith("se_"):
            await adm_setting_edit(update, ctx)
        else:
            await q.answer("Неизвестная команда")
    except Exception as e:
        log.exception("CB error: %s", e)
        try:
            await q.answer("Произошла ошибка")
        except Exception:
            pass


# Main entry point
def main():
    load_servers()
    load_ssh_key()
    init_db()
    sync_servers_to_db()

    # Fetch relay Reality keys once during startup.
    if RELAY is not None:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(fetch_relay_keys())
        except Exception as e:
            log.error("Failed to fetch relay keys at startup: %s", e)
        finally:
            loop.close()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(MessageHandler(filters.ALL, middleware), group=-1)
    app.add_handler(CallbackQueryHandler(lambda u, c: middleware(u, c), pattern=".*"), group=-1)

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", handle_howto))
    app.add_handler(CommandHandler("getkey", handle_get_vpn))
    app.add_handler(CommandHandler("mykey", handle_my_key))
    app.add_handler(CommandHandler("role", cmd_role))
    app.add_handler(CommandHandler("ban", cmd_ban))
    app.add_handler(CommandHandler("unban", cmd_unban))
    app.add_handler(CommandHandler("grant", cmd_grant))
    app.add_handler(CommandHandler("revoke", cmd_revoke))

    app.add_handler(CallbackQueryHandler(cb_router))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_backup_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    reschedule_expiration_job(app)
    reschedule_db_backup_job(app)

    # Run health checks frequently enough for owner alerts to stay useful.
    app.job_queue.run_repeating(
        health_check,
        interval=60,
        first=5,
        name=HEALTH_JOB_NAME,
    )

    log.info("🚀 %s v%s | Owner: %d | Servers: %d", BOT_NAME, BOT_VER, OWNER_ID, len(SERVERS))
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
