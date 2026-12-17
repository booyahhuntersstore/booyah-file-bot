import asyncio
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ==========================================
# CONFIGURATION
# ==========================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9001272437:AAGLGwcvYSF4md3GKyInLDzc6tHqnShatVY")
ADMIN_ID = int(os.getenv("ADMIN_ID", "7267150215"))
DB_NAME = "dark_files_bot.db"

RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip()
KEEP_ALIVE_URL = os.getenv("KEEP_ALIVE_URL", "").strip()
KEEP_ALIVE_INTERVAL = int(os.getenv("KEEP_ALIVE_INTERVAL", "600"))

DEFAULT_MAIN_CHANNEL = os.getenv("DEFAULT_MAIN_CHANNEL", "@DARKCORPORATIONOFC").strip()
DEFAULT_UPDATE_CHANNEL = os.getenv("DEFAULT_UPDATE_CHANNEL", "").strip()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# ==========================================
# KEEP-ALIVE SERVER & LOOP (RENDER 24/7)
# ==========================================
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"FILE STORE BOT IS LIVE & RUNNING!")

    def log_message(self, format, *args):
        return


def start_keep_alive_server():
    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info(f"Keep-alive HTTP server listening on port {port}")


def get_keep_alive_target_url() -> str:
    url = KEEP_ALIVE_URL or RENDER_EXTERNAL_URL
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    return url.rstrip("/")


def _ping_once(target_url: str) -> int:
    import urllib.request

    req = urllib.request.Request(
        target_url,
        headers={"User-Agent": "BooyahHuntersKeepAlive/2.0"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status


async def keep_alive_loop(app: Application):
    target_url = get_keep_alive_target_url()
    if not target_url:
        return
    interval = max(60, KEEP_ALIVE_INTERVAL)
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(_ping_once, target_url)
        except Exception as exc:
            logger.warning(f"Keep-alive ping warning: {exc}")


# ==========================================
# DATABASE SETUP & HELPERS
# ==========================================
def init_db():
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS files (
            file_code TEXT PRIMARY KEY,
            file_id TEXT NOT NULL,
            file_type TEXT NOT NULL,
            file_name TEXT,
            caption TEXT,
            key_text TEXT DEFAULT 'NOKEY',
            key_url TEXT DEFAULT '',
            channel_msg_id INTEGER,
            downloads INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS batches (
            batch_code TEXT PRIMARY KEY,
            file_codes_json TEXT NOT NULL,
            key_text TEXT DEFAULT 'NOKEY',
            key_url TEXT DEFAULT '',
            downloads INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS keys_vault (
            key_code TEXT PRIMARY KEY,
            key_value TEXT NOT NULL,
            key_url TEXT DEFAULT '',
            note TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS force_channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_ref TEXT UNIQUE NOT NULL,
            btn_title TEXT DEFAULT '',
            join_url TEXT NOT NULL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS admins (
            user_id INTEGER PRIMARY KEY,
            added_by INTEGER,
            added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    defaults = {
        "bot_title": "𝐁𝐎𝐎𝐘𝐀𝐇 𝐇𝐔𝐍𝐓𝐄𝐑𝐒 𝐅𝐈𝐋𝐄𝐒",
        "main_channel": DEFAULT_MAIN_CHANNEL,
        "update_channel": DEFAULT_UPDATE_CHANNEL,
        "force_join_enabled": "0",
        "force_btn_title": "📢 JOIN CHANNEL",
        "auto_delete_enabled": "0",
        "auto_delete_seconds": "60",
        "forward_lock_enabled": "0",
        "hide_nokey_line": "1",
        "maintenance_enabled": "0",
        "maintenance_msg": (
            "🛠️ <b>BOT UNDER MAINTENANCE</b> 🛠️\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "সার্ভার আপডেটের কাজ চলছে। কিছুক্ষণ পর আবার চেষ্টা করুন।"
        ),
        "welcome_msg": (
            "⚡ <b>স্বাগতম! আমাদের অফিসিয়াল ফাইল স্টোর বটে</b> ⚡\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "📦 এখান থেকে সরাসরি ফাইল, APK, ZIP এবং Key লিংক পাবেন।\n"
            "👇 নিচের চ্যানেলগুলোতে জয়েন করে <b>✅ VERIFY / JOINED</b> চাপুন!"
        ),
    }
    for k, v in defaults.items():
        cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

    conn.commit()
    conn.close()


def get_setting(key: str, default: str = "") -> str:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT value FROM settings WHERE key = ?", (key,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row and row[0] is not None else default


def set_setting(key: str, value: str):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
    conn.commit()
    conn.close()


def register_user(user):
    if not user:
        return
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO users (user_id, username, first_name)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            username = excluded.username,
            first_name = excluded.first_name
        """,
        (user.id, user.username or "", user.first_name or ""),
    )
    conn.commit()
    conn.close()


def get_all_users() -> list[int]:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT user_id FROM users")
    rows = [r[0] for r in cur.fetchall()]
    conn.close()
    return rows


def get_stats() -> tuple[int, int, int, int]:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM users")
    u = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM files")
    f = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM batches")
    b = cur.fetchone()[0]
    cur.execute("SELECT COALESCE(SUM(downloads), 0) FROM files")
    d = cur.fetchone()[0]
    conn.close()
    return u, f, b, d


# ==========================================
# LINK & CHANNEL PARSERS (ZERO-ERROR)
# ==========================================
def is_valid_url(url: str) -> bool:
    if not url:
        return False
    try:
        p = urlparse(url.strip())
        return p.scheme in ("http", "https") and bool(p.netloc)
    except Exception:
        return False


def parse_channel_input(raw: str) -> tuple[str, str, str]:
    """
    Accepts ANY format cleanly:
      - https://t.me/DARKCORPORATIONOFC
      - https://t.me/+InviteHash
      - https://t.me/DARKCORPORATIONOFC | Main Channel
      - @DARKCORPORATIONOFC
      - -1001234567890 | Private Channel | https://t.me/+InviteHash
    Returns (chat_ref, btn_title, join_url)
    """
    parts = [p.strip() for p in (raw or "").strip().split("|") if p.strip()]
    if not parts:
        return "", "", ""

    first = parts[0]
    btn_title = ""
    join_url = ""
    chat_ref = first

    for p in parts[1:]:
        if is_valid_url(p) and not join_url:
            join_url = p
        elif not btn_title:
            btn_title = p

    if is_valid_url(first):
        join_url = first
        parsed = urlparse(first)
        segments = [s for s in parsed.path.strip("/").split("/") if s]
        if segments:
            slug = segments[0]
            if slug.startswith("+") or slug == "joinchat":
                chat_ref = first
            elif slug not in ("c", "s"):
                chat_ref = f"@{slug}"
            else:
                chat_ref = first
    else:
        if first.lstrip("-").isdigit():
            chat_ref = first
        elif not first.startswith("@"):
            chat_ref = f"@{first}"
        else:
            chat_ref = first

        if not join_url and chat_ref.startswith("@"):
            join_url = f"https://t.me/{chat_ref.lstrip('@')}"

    return chat_ref, btn_title, join_url


def resolve_chat_target(ref: str):
    val = (ref or "").strip()
    if not val:
        return None
    if is_valid_url(val):
        parsed = urlparse(val)
        segments = [s for s in parsed.path.strip("/").split("/") if s]
        if segments and not segments[0].startswith("+") and segments[0] not in ("joinchat", "c", "s"):
            return f"@{segments[0]}"
        return None
    if val.lstrip("-").isdigit():
        return int(val)
    return val if val.startswith("@") else f"@{val}"


def add_force_channel(chat_ref: str, btn_title: str, join_url: str):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO force_channels (channel_ref, btn_title, join_url)
        VALUES (?, ?, ?)
        ON CONFLICT(channel_ref) DO UPDATE SET
            btn_title = CASE WHEN excluded.btn_title != '' THEN excluded.btn_title ELSE force_channels.btn_title END,
            join_url = CASE WHEN excluded.join_url != '' THEN excluded.join_url ELSE force_channels.join_url END
        """,
        (chat_ref.strip(), btn_title.strip(), join_url.strip()),
    )
    conn.commit()
    conn.close()


def remove_force_channel(target: str) -> bool:
    t = (target or "").strip()
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    if t.lower() == "all":
        cur.execute("DELETE FROM force_channels")
    elif t.isdigit():
        cur.execute("DELETE FROM force_channels WHERE id = ?", (int(t),))
    else:
        ref, _, _ = parse_channel_input(t)
        cur.execute("DELETE FROM force_channels WHERE channel_ref = ? OR channel_ref = ?", (t, ref))
    ok = cur.rowcount > 0
    conn.commit()
    conn.close()
    return ok


def get_force_channels() -> list[dict]:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT id, channel_ref, btn_title, join_url FROM force_channels ORDER BY id ASC")
    rows = cur.fetchall()
    conn.close()
    return [
        {"id": r[0], "channel_ref": r[1], "btn_title": r[2] or "", "join_url": r[3] or ""}
        for r in rows
    ]


# ==========================================
# FILES, BATCHES & KEYS DB OPERATIONS
# ==========================================
def save_file_record(file_code: str, file_id: str, file_type: str, file_name: str, caption: str):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO files (file_code, file_id, file_type, file_name, caption, key_text, key_url)
        VALUES (?, ?, ?, ?, ?, 'NOKEY', '')
        """,
        (file_code, file_id, file_type, file_name, caption),
    )
    conn.commit()
    conn.close()


def get_latest_file_code() -> str:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT file_code FROM files ORDER BY rowid DESC LIMIT 1")
    row = cur.fetchone()
    conn.close()
    return row[0] if row else ""


def get_file_record(file_code: str) -> dict | None:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT file_code, file_id, file_type, file_name, caption, key_text, key_url, channel_msg_id, downloads
        FROM files WHERE file_code = ?
        """,
        (file_code,),
    )
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    return {
        "file_code": row[0],
        "file_id": row[1],
        "file_type": row[2],
        "file_name": row[3] or "File",
        "caption": row[4] or "",
        "key_text": row[5] or "NOKEY",
        "key_url": row[6] or "",
        "channel_msg_id": row[7],
        "downloads": row[8] or 0,
    }


def update_file_key(file_code: str, key_text: str, key_url: str = ""):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        "UPDATE files SET key_text = ?, key_url = ? WHERE file_code = ?",
        (key_text, key_url, file_code),
    )
    conn.commit()
    conn.close()


def update_file_channel_msg(file_code: str, msg_id: int):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("UPDATE files SET channel_msg_id = ? WHERE file_code = ?", (msg_id, file_code))
    conn.commit()
    conn.close()


def increment_download(file_code: str):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("UPDATE files SET downloads = downloads + 1 WHERE file_code = ?", (file_code,))
    conn.commit()
    conn.close()


def get_recent_files(limit: int = 12) -> list[dict]:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT file_code, file_name, key_text, downloads FROM files ORDER BY rowid DESC LIMIT ?", (limit,))
    rows = cur.fetchall()
    conn.close()
    return [{"file_code": r[0], "file_name": r[1] or "File", "key_text": r[2] or "NOKEY", "downloads": r[3] or 0} for r in rows]


def delete_file_record(file_code: str) -> bool:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("DELETE FROM files WHERE file_code = ?", (file_code.strip(),))
    ok = cur.rowcount > 0
    conn.commit()
    conn.close()
    return ok


def save_batch_record(batch_code: str, file_codes: list[str], key_text: str = "NOKEY", key_url: str = ""):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO batches (batch_code, file_codes_json, key_text, key_url) VALUES (?, ?, ?, ?)",
        (batch_code, json.dumps(file_codes), key_text, key_url),
    )
    conn.commit()
    conn.close()


def get_batch_record(batch_code: str) -> dict | None:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT batch_code, file_codes_json, key_text, key_url FROM batches WHERE batch_code = ?", (batch_code,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    try:
        codes = json.loads(row[1] or "[]")
    except Exception:
        codes = []
    return {"batch_code": row[0], "file_codes": codes, "key_text": row[2] or "NOKEY", "key_url": row[3] or ""}


def save_key_record(key_code: str, key_value: str, key_url: str = "", note: str = ""):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO keys_vault (key_code, key_value, key_url, note)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(key_code) DO UPDATE SET
            key_value = excluded.key_value,
            key_url = excluded.key_url,
            note = excluded.note
        """,
        (key_code, key_value, key_url, note),
    )
    conn.commit()
    conn.close()


def get_key_record(key_code: str) -> dict | None:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT key_code, key_value, key_url, note FROM keys_vault WHERE key_code = ?", (key_code,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    return {"key_code": row[0], "key_value": row[1], "key_url": row[2] or "", "note": row[3] or ""}


# ==========================================
# FORMATTING & PARSING HELPERS
# ==========================================
def add_bot_admin(user_id: int, added_by: int):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        "INSERT OR REPLACE INTO admins (user_id, added_by) VALUES (?, ?)",
        (int(user_id), int(added_by)),
    )
    conn.commit()
    conn.close()


def remove_bot_admin(user_id: int) -> bool:
    if int(user_id) == ADMIN_ID:
        return False
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("DELETE FROM admins WHERE user_id = ?", (int(user_id),))
    ok = cur.rowcount > 0
    conn.commit()
    conn.close()
    return ok


def get_bot_admins() -> list[int]:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT user_id FROM admins ORDER BY added_at ASC")
    rows = [int(r[0]) for r in cur.fetchall()]
    conn.close()
    if ADMIN_ID not in rows:
        rows.insert(0, ADMIN_ID)
    return rows


def is_admin(user_id: int | None) -> bool:
    if not user_id:
        return False
    if int(user_id) == ADMIN_ID:
        return True
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM admins WHERE user_id = ?", (int(user_id),))
    ok = cur.fetchone() is not None
    conn.close()
    return ok


def is_maintenance() -> bool:
    return get_setting("maintenance_enabled", "0") == "1"


def parse_key_command(raw_text: str) -> tuple[str | None, str, str]:
    text = (raw_text or "").strip()
    m = re.match(r"^KEY\s*[:\-]+\s*(.+)$", text, flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return None, "", ""
    body = m.group(1).strip()
    if not body:
        return None, "", ""

    key_url = ""
    note = ""
    if "|" in body:
        parts = [p.strip() for p in body.split("|") if p.strip()]
        body = parts[0]
        for extra in parts[1:]:
            if is_valid_url(extra) and not key_url:
                key_url = extra
            else:
                note = f"{note} | {extra}".strip(" |")
    else:
        url_m = re.search(r"(https?://\S+)$", body)
        if url_m and is_valid_url(url_m.group(1)):
            key_url = url_m.group(1).strip()
            body = body[: url_m.start()].strip()

    if not body and key_url:
        body = "GET KEY"
    return (body or "NOKEY"), key_url, note


def has_active_key(key_text: str, key_url: str = "") -> bool:
    k = (key_text or "").strip()
    u = (key_url or "").strip()
    has_text = bool(k) and k.upper() not in ("NOKEY", "NONE", "OFF", "NULL")
    has_url = bool(u) and is_valid_url(u)
    return has_text or has_url


def format_key_badge(key_text: str, key_url: str = "") -> str:
    k = (key_text or "").strip()
    u = (key_url or "").strip()
    if not has_active_key(k, u):
        if get_setting("hide_nokey_line", "1") == "1":
            return ""
        return "🔑 <b>KEY:</b> <code>NOKEY</code> <i>(Direct / Free)</i>"
    display_k = k if (k and k.upper() not in ("NOKEY", "NONE", "OFF", "NULL")) else "GET KEY"
    if u and is_valid_url(u):
        return f'🔑 <b>KEY:</b> <a href="{u}">{display_k}</a>'
    return f"🔑 <b>KEY:</b> <code>{display_k}</code>"


def build_dark_style_post(record: dict, file_link: str, key_link: str = "") -> str:
    title = get_setting("bot_title", "𝐁𝐎𝐎𝐘𝐀𝐇 𝐇𝐔𝐍𝐓𝐄𝐑𝐒 𝐅𝐈𝐋𝐄𝐒")
    main_ch = get_setting("main_channel", "@DARKCORPORATIONOFC").strip()
    key_badge = format_key_badge(record["key_text"], record.get("key_url", ""))
    note = (record.get("caption") or "").strip()

    lines = [
        f"⚡ <b>{title}</b> ⚡",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"📦 <b>FILE:</b> <code>{record['file_name']}</code>",
    ]
    if key_badge:
        lines.append(key_badge)
    lines.append(f'📥 <b>FILE LINK:</b> <a href="{file_link}">Click Here to Download</a>')
    if key_link:
        lines.append(f'🗝️ <b>KEY LINK:</b> <a href="{key_link}">Click Here for Key</a>')
    if note:
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append(f"📝 <b>NOTE:</b> {note}")
    lines.append("━━━━━━━━━━━━━━━━━━━━━━")
    if main_ch:
        lines.append(f"🔰 <b>MAIN:</b> {main_ch}")
    return "\n".join(lines)


async def get_unjoined_channels(bot, user_id: int) -> list[dict]:
    if get_setting("force_join_enabled", "0") != "1":
        return []
    channels = get_force_channels()
    unjoined = []
    for ch in channels:
        target = resolve_chat_target(ch["channel_ref"])
        if target is None:
            # Invite-only / unresolved URL: still show it to user so they can join manually
            if is_valid_url(ch["join_url"]):
                unjoined.append(ch)
            continue
        try:
            member = await bot.get_chat_member(chat_id=target, user_id=user_id)
            if member.status in ("left", "kicked"):
                unjoined.append(ch)
        except Exception as exc:
            logger.warning(f"Force join check warning for {ch['channel_ref']}: {exc}")
            # If bot can't verify (e.g. not admin yet), still include it so file isn't leaked without prompt
            unjoined.append(ch)
    return unjoined


async def check_force_join_health(bot) -> list[str]:
    fj_on = get_setting("force_join_enabled", "0") == "1"
    channels = get_force_channels()
    report = [
        f"🔐 <b>Force Join Status:</b> {'ON 🟢' if fj_on else 'OFF 🔴'}",
        f"📢 <b>Total Channels:</b> <code>{len(channels)}</code>",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    if not fj_on:
        report.append("⚠️ <b>সতর্কতা:</b> Force Join বন্ধ আছে! এখন কেউ লিংকে ক্লিক করলে চ্যানেল দেখাবে না, সরাসরি ফাইল চলে যাবে।")
    if not channels:
        report.append("⚠️ <b>সতর্কতা:</b> কোনো Force Channel অ্যাড করা নেই!")
    for idx, ch in enumerate(channels, start=1):
        target = resolve_chat_target(ch["channel_ref"])
        if target is None:
            report.append(f"{idx}. <code>{ch['channel_ref']}</code>\n   ⚠️ Invite Link / ID নেই — শো করবে, তবে অটো-ভেরিফাই নাও হতে পারে।")
            continue
        try:
            me = await bot.get_me()
            bot_member = await bot.get_chat_member(chat_id=target, user_id=me.id)
            if bot_member.status in ("administrator", "creator"):
                report.append(f"{idx}. <code>{ch['channel_ref']}</code>\n   ✅ বট অ্যাডমিন আছে — চ্যানেল শো করবে ও ভেরিফাই কাজ করবে!")
            else:
                report.append(f"{idx}. <code>{ch['channel_ref']}</code>\n   ❌ বট অ্যাডমিন নয় ({bot_member.status}) — চ্যানেলে Admin বানান!")
        except Exception as exc:
            report.append(f"{idx}. <code>{ch['channel_ref']}</code>\n   ❌ চেক করা যায়নি (বটকে চ্যানেলে Admin বানান): <code>{str(exc)[:60]}</code>")
    return report


def build_force_join_markup(channels: list[dict], pending_code: str = "") -> InlineKeyboardMarkup:
    default_title = get_setting("force_btn_title", "📢 JOIN CHANNEL")
    rows = []
    for idx, ch in enumerate(channels, start=1):
        label = ch["btn_title"] or f"{default_title} {idx}"
        url = ch["join_url"]
        if is_valid_url(url):
            rows.append([InlineKeyboardButton(label, url=url)])
    cb = f"verify:{pending_code}" if pending_code else "verify:"
    rows.append([InlineKeyboardButton("✅ VERIFY / I JOINED", callback_data=cb)])
    return InlineKeyboardMarkup(rows)


def build_admin_panel() -> InlineKeyboardMarkup:
    fj = "🔐 Force Join: ON 🟢" if get_setting("force_join_enabled", "0") == "1" else "🔒 Force Join: OFF 🔴"
    ad = "⏱️ Auto Delete: ON 🟢" if get_setting("auto_delete_enabled", "0") == "1" else "⏱️ Auto Delete: OFF 🔴"
    fl = "🛡️ Forward Lock: ON 🟢" if get_setting("forward_lock_enabled", "0") == "1" else "🛡️ Forward Lock: OFF 🔴"
    mt = "🛠️ Maintenance: ON 🟡" if is_maintenance() else "🛠️ Maintenance: OFF 🟢"

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📤 Upload File", callback_data="p_upload"),
                InlineKeyboardButton("📦 Batch Link", callback_data="p_batch"),
            ],
            [
                InlineKeyboardButton("📂 All Files", callback_data="p_files"),
                InlineKeyboardButton("🗑️ Delete File", callback_data="p_delfile"),
            ],
            [
                InlineKeyboardButton(fj, callback_data="p_tog_fj"),
                InlineKeyboardButton("➕ Force Channels", callback_data="p_fchannels"),
            ],
            [
                InlineKeyboardButton("🔍 Check Force Join", callback_data="p_check_fj"),
                InlineKeyboardButton("👁️ Preview User View", callback_data="p_preview_fj"),
            ],
            [
                InlineKeyboardButton("🔰 Main Channel", callback_data="p_main_ch"),
                InlineKeyboardButton("📣 Update Channel", callback_data="p_upd_ch"),
            ],
            [
                InlineKeyboardButton("🏷️ Bot Title", callback_data="p_title"),
                InlineKeyboardButton("📝 Welcome Text", callback_data="p_welcome"),
            ],
            [
                InlineKeyboardButton(ad, callback_data="p_tog_ad"),
                InlineKeyboardButton(fl, callback_data="p_tog_fl"),
            ],
            [
                InlineKeyboardButton(mt, callback_data="p_tog_mt"),
                InlineKeyboardButton("📊 Stats", callback_data="p_stats"),
            ],
            [
                InlineKeyboardButton(
                    "🔑 Key Mode: Only Set Files ✅" if get_setting("hide_nokey_line", "1") == "1" else "🔑 Key Mode: Show NOKEY",
                    callback_data="p_tog_keymode",
                ),
                InlineKeyboardButton("🗝️ Set/Clear File Key", callback_data="p_filekey"),
            ],
            [
                InlineKeyboardButton("👑 Manage Admins", callback_data="p_admins"),
                InlineKeyboardButton("📡 Broadcast", callback_data="p_bcast"),
            ],
        ]
    )


def build_post_action_markup(file_code: str, key_link: str = "") -> InlineKeyboardMarkup:
    upd_ch = get_setting("update_channel", "").strip()
    btn_label = f"📣 Post to Channel ({upd_ch})" if upd_ch else "📣 Post to Update Channel"
    rows = [
        [InlineKeyboardButton(btn_label, callback_data=f"pub:{file_code}")],
    ]
    if key_link:
        rows.append([InlineKeyboardButton("🗝️ Open Key Link", url=key_link)])
    rows.append([InlineKeyboardButton("🏠 Admin Panel", callback_data="p_home")])
    return InlineKeyboardMarkup(rows)


# ==========================================
# DELIVERY & CHANNEL PUBLISH
# ==========================================
async def _auto_delete_task(bot, chat_id: int, msg_id: int, delay: int):
    await asyncio.sleep(max(5, delay))
    try:
        await bot.delete_message(chat_id=chat_id, message_id=msg_id)
    except Exception:
        pass


async def send_item_to_user(context: ContextTypes.DEFAULT_TYPE, chat_id: int, code: str):
    protect = get_setting("forward_lock_enabled", "0") == "1"
    autodel = get_setting("auto_delete_enabled", "0") == "1"
    delay = int(get_setting("auto_delete_seconds", "60") or "60")
    main_ch = get_setting("main_channel", "@DARKCORPORATIONOFC").strip()

    if code.startswith("batch_"):
        brec = get_batch_record(code)
        if not brec or not brec["file_codes"]:
            await context.bot.send_message(chat_id=chat_id, text="❌ এই ব্যাচ লিংকের ফাইল পাওয়া যায়নি।")
            return
        batch_badge = format_key_badge(brec["key_text"], brec["key_url"])
        batch_hdr_text = f"📦 <b>BATCH FILES ({len(brec['file_codes'])})</b>"
        if batch_badge:
            batch_hdr_text += f"\n{batch_badge}"
        hdr = await context.bot.send_message(
            chat_id=chat_id,
            text=batch_hdr_text,
            parse_mode="HTML",
            protect_content=protect,
        )
        if autodel:
            asyncio.create_task(_auto_delete_task(context.bot, chat_id, hdr.message_id, delay))
        for fc in brec["file_codes"]:
            await send_item_to_user(context, chat_id, fc)
        return

    if code.startswith("key_"):
        krec = get_key_record(code)
        if not krec:
            await context.bot.send_message(chat_id=chat_id, text="❌ এই Key লিংকটি পাওয়া যায়নি বা মেয়াদ শেষ।")
            return
        lines = [
            f"🗝️ <b>{get_setting('bot_title', 'BOOYAH HUNTERS FILES')}</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"🔑 <b>KEY:</b> <code>{krec['key_value']}</code>",
        ]
        if krec["note"]:
            lines.append(f"📝 <b>INFO:</b> {krec['note']}")
        if main_ch:
            lines.append(f"🔰 <b>MAIN:</b> {main_ch}")
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🌐 Open Link", url=krec["key_url"])]]) if is_valid_url(krec["key_url"]) else None
        sent = await context.bot.send_message(
            chat_id=chat_id,
            text="\n".join(lines),
            reply_markup=kb,
            parse_mode="HTML",
            protect_content=protect,
        )
        if autodel:
            asyncio.create_task(_auto_delete_task(context.bot, chat_id, sent.message_id, delay))
        return

    rec = get_file_record(code)
    if not rec:
        await context.bot.send_message(chat_id=chat_id, text="❌ ফাইলটি খুঁজে পাওয়া যায়নি বা মুছে ফেলা হয়েছে।")
        return

    increment_download(code)
    cap_lines = [
        f"⚡ <b>{get_setting('bot_title', 'BOOYAH HUNTERS FILES')}</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"📄 <b>FILE:</b> <code>{rec['file_name']}</code>",
    ]
    key_badge = format_key_badge(rec["key_text"], rec["key_url"])
    if key_badge:
        cap_lines.append(key_badge)
    if rec["caption"]:
        cap_lines.append(f"📝 <b>NOTE:</b> {rec['caption']}")
    if autodel:
        cap_lines.append(f"⏱️ <i>Auto-deletes in {delay}s</i>")
    if main_ch:
        cap_lines.append(f"🔰 <b>MAIN:</b> {main_ch}")
    final_cap = "\n".join(cap_lines)

    ftype = rec["file_type"]
    fid = rec["file_id"]
    if ftype == "document":
        sent = await context.bot.send_document(chat_id=chat_id, document=fid, caption=final_cap, parse_mode="HTML", protect_content=protect)
    elif ftype == "video":
        sent = await context.bot.send_video(chat_id=chat_id, video=fid, caption=final_cap, parse_mode="HTML", protect_content=protect)
    elif ftype == "photo":
        sent = await context.bot.send_photo(chat_id=chat_id, photo=fid, caption=final_cap, parse_mode="HTML", protect_content=protect)
    elif ftype == "audio":
        sent = await context.bot.send_audio(chat_id=chat_id, audio=fid, caption=final_cap, parse_mode="HTML", protect_content=protect)
    else:
        sent = await context.bot.send_document(chat_id=chat_id, document=fid, caption=final_cap, parse_mode="HTML", protect_content=protect)

    if autodel and sent:
        asyncio.create_task(_auto_delete_task(context.bot, chat_id, sent.message_id, delay))


async def post_to_update_channel(context: ContextTypes.DEFAULT_TYPE, file_code: str, key_link: str = "") -> tuple[bool, str]:
    rec = get_file_record(file_code)
    if not rec:
        return False, "❌ ফাইল রেকর্ড পাওয়া যায়নি।"

    raw_ch = get_setting("update_channel", "").strip()
    target = resolve_chat_target(raw_ch)
    if target is None:
        return (
            False,
            "⚠️ <b>Update Channel সেট করা নেই!</b>\n"
            "আগে <b>📣 Update Channel</b> বাটনে চাপ দিয়ে চ্যানেল লিংক বা <code>@username</code> সেট করুন।",
        )

    bot_user = context.bot.username or "your_bot"
    file_link = f"https://t.me/{bot_user}?start={file_code}"
    post_text = build_dark_style_post(rec, file_link, key_link)

    btns = [[InlineKeyboardButton("📥 DOWNLOAD FILE", url=file_link)]]
    if key_link:
        btns.append([InlineKeyboardButton("🗝️ GET KEY", url=key_link)])
    markup = InlineKeyboardMarkup(btns)

    try:
        if rec.get("channel_msg_id"):
            try:
                await context.bot.edit_message_text(
                    chat_id=target,
                    message_id=int(rec["channel_msg_id"]),
                    text=post_text,
                    parse_mode="HTML",
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )
                return True, f"✅ চ্যানেল পোস্ট আপডেট হয়েছে! (<code>{raw_ch}</code>)"
            except Exception:
                pass

        sent = await context.bot.send_message(
            chat_id=target,
            text=post_text,
            parse_mode="HTML",
            reply_markup=markup,
            disable_web_page_preview=True,
        )
        update_file_channel_msg(file_code, sent.message_id)
        return True, f"✅ চ্যানেলে পোস্ট পাবলিশ হয়েছে! (<code>{raw_ch}</code>)"
    except Exception as exc:
        return (
            False,
            f"❌ চ্যানেলে পোস্ট করা যায়নি (<code>{raw_ch}</code>)।\n"
            f"বটটিকে ওই চ্যানেলে <b>Admin</b> বানিয়ে <b>Post Messages</b> পারমিশন দিন।\n"
            f"Error: <code>{exc}</code>",
        )


# ==========================================
# COMMANDS
# ==========================================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)

    if is_maintenance() and not is_admin(user.id):
        await update.message.reply_text(get_setting("maintenance_msg"), parse_mode="HTML")
        return

    code = context.args[0].strip() if context.args else ""
    if code:
        context.user_data["pending_code"] = code

    unjoined = await get_unjoined_channels(context.bot, user.id)
    if unjoined:
        await update.message.reply_text(
            "🔐 <b>ফাইল আনলক করতে নিচের চ্যানেলগুলোতে জয়েন করুন</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "জয়েন করার পর <b>✅ VERIFY / I JOINED</b> বাটনে চাপ দিন!",
            reply_markup=build_force_join_markup(unjoined, code),
            parse_mode="HTML",
        )
        return

    if code:
        await send_item_to_user(context, update.effective_chat.id, code)
        context.user_data.pop("pending_code", None)
        return

    main_ch = get_setting("main_channel", "@DARKCORPORATIONOFC").strip()
    welcome = get_setting("welcome_msg")
    if main_ch:
        welcome += f"\n\n🔰 <b>MAIN:</b> {main_ch}"

    rows = []
    channels = get_force_channels()
    default_title = get_setting("force_btn_title", "📢 JOIN CHANNEL")
    for idx, ch in enumerate(channels, start=1):
        if is_valid_url(ch["join_url"]):
            rows.append([InlineKeyboardButton(ch["btn_title"] or f"{default_title} {idx}", url=ch["join_url"])])

    if not rows and main_ch:
        _, _, main_url = parse_channel_input(main_ch)
        if is_valid_url(main_url):
            rows.append([InlineKeyboardButton("🔰 MAIN CHANNEL", url=main_url)])

    # Always show Verify button on welcome / start screen so users can verify anytime
    rows.append([InlineKeyboardButton("✅ VERIFY / I JOINED", callback_data="verify:")])

    if is_admin(user.id):
        rows.append([InlineKeyboardButton("👑 Admin Control Panel", callback_data="p_home")])

    await update.message.reply_text(
        welcome,
        reply_markup=InlineKeyboardMarkup(rows) if rows else None,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    if not is_admin(user.id):
        return
    context.user_data["mode"] = None
    u, f, b, d = get_stats()
    main_ch = get_setting("main_channel", "@DARKCORPORATIONOFC") or "Not Set"
    upd_ch = get_setting("update_channel", "") or "Not Set"
    text = (
        f"👑 <b>{get_setting('bot_title')} — ADMIN PANEL</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 Users: <code>{u}</code> | 📁 Files: <code>{f}</code> | 📦 Batches: <code>{b}</code> | 📥 DL: <code>{d}</code>\n"
        f"🔰 Main: <code>{main_ch}</code>\n"
        f"📣 Update: <code>{upd_ch}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "📤 যেকোনো ফাইল পাঠান, সাথে সাথেই ডাউনলোড লিংক তৈরি হয়ে যাবে!"
    )
    await update.message.reply_text(text, reply_markup=build_admin_panel(), parse_mode="HTML")


async def clear_channels_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    remove_force_channel("all")
    await update.message.reply_text("🗑️ সব Force Join চ্যানেল মুছে ফেলা হয়েছে।")


# ==========================================
# FILE & TEXT HANDLERS (INSTANT LINK + KEY)
# ==========================================
async def on_file_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    if not is_admin(user.id):
        if is_maintenance():
            await update.message.reply_text(get_setting("maintenance_msg"), parse_mode="HTML")
        return

    msg = update.message
    if msg.document:
        fid, ftype, fname = msg.document.file_id, "document", msg.document.file_name or "Document"
    elif msg.video:
        fid, ftype, fname = msg.video.file_id, "video", msg.video.file_name or "Video.mp4"
    elif msg.photo:
        fid, ftype, fname = msg.photo[-1].file_id, "photo", "Photo.jpg"
    elif msg.audio:
        fid, ftype, fname = msg.audio.file_id, "audio", msg.audio.file_name or "Audio.mp3"
    else:
        return

    file_code = secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:8]
    save_file_record(file_code, fid, ftype, fname, msg.caption or "")

    if context.user_data.get("mode") == "batch_collect":
        blist = context.user_data.setdefault("batch_list", [])
        blist.append(file_code)
        await msg.reply_text(
            f"📦 ব্যাচে যুক্ত হয়েছে (<b>{len(blist)}</b> ফাইল): <code>{fname}</code>\n"
            "আরও ফাইল পাঠান অথবা শেষ করতে <b>DONE</b> লিখুন।",
            parse_mode="HTML",
        )
        return

    context.user_data["active_file_code"] = file_code
    # Keep mode None so multiple files sent together each get their own instant unique link!
    if context.user_data.get("mode") == "awaiting_key":
        context.user_data["mode"] = None

    bot_user = context.bot.username or "your_bot"
    file_link = f"https://t.me/{bot_user}?start={file_code}"

    await msg.reply_text(
        "✅ <b>FILE SAVED & LINK READY!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 <b>File:</b> <code>{fname}</code>\n"
        f"🆔 <b>Code:</b> <code>{file_code}</code>\n"
        f"🔗 <b>Link:</b> <code>{file_link}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🗝️ শুধু এই ফাইলে Key দিতে লিখুন: <code>KEY:- YOUR_KEY</code>\n"
        "🗑️ শুধু এই ফাইল ডিলিট করতে নিচের বাটনে চাপুন।",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📣 Post to Update Channel", callback_data=f"pub:{file_code}")],
                [InlineKeyboardButton("🗑️ Delete This File", callback_data=f"delf:{file_code}")],
                [InlineKeyboardButton("🏠 Admin Panel", callback_data="p_home")],
            ]
        ),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def on_text_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    if not update.message or not update.message.text:
        return

    if is_maintenance() and not is_admin(user.id):
        await update.message.reply_text(get_setting("maintenance_msg"), parse_mode="HTML")
        return

    if not is_admin(user.id):
        return

    text = update.message.text.strip()
    mode = context.user_data.get("mode")

    if mode == "batch_collect" and text.upper() == "DONE":
        codes = context.user_data.pop("batch_list", [])
        context.user_data["mode"] = None
        if not codes:
            await update.message.reply_text("⚠️ কোনো ফাইল দেওয়া হয়নি।", reply_markup=build_admin_panel())
            return
        bcode = "batch_" + secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:7]
        save_batch_record(bcode, codes)
        bot_user = context.bot.username or "your_bot"
        blink = f"https://t.me/{bot_user}?start={bcode}"
        await update.message.reply_text(
            f"📦 <b>BATCH LINK READY ({len(codes)} FILES)!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔗 <code>{blink}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        return

    if mode == "set_main_ch":
        chat_ref, _, _ = parse_channel_input(text)
        val = chat_ref or text
        set_setting("main_channel", val)
        context.user_data["mode"] = None
        await update.message.reply_text(
            f"✅ <b>Main Channel সেট হয়েছে:</b> <code>{val}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "set_upd_ch":
        chat_ref, _, _ = parse_channel_input(text)
        val = chat_ref or text
        set_setting("update_channel", val)
        context.user_data["mode"] = None
        await update.message.reply_text(
            f"✅ <b>Update Channel সেট হয়েছে:</b> <code>{val}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "add_fch":
        chat_ref, btn_title, join_url = parse_channel_input(text)
        if not chat_ref or not join_url:
            await update.message.reply_text("⚠️ সঠিক চ্যানেল লিংক বা <code>@username</code> দিন।", parse_mode="HTML")
            return
        add_force_channel(chat_ref, btn_title, join_url)
        context.user_data["mode"] = None
        await update.message.reply_text(
            f"✅ <b>Force Channel যুক্ত হয়েছে:</b> <code>{chat_ref}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "del_fch":
        ok = remove_force_channel(text)
        context.user_data["mode"] = None
        msg_txt = "🗑️ চ্যানেল রিমুভ হয়েছে।" if ok else "❌ চ্যানেল খুঁজে পাওয়া যায়নি।"
        await update.message.reply_text(msg_txt, reply_markup=build_admin_panel())
        return

    if mode == "del_file":
        ok = delete_file_record(text)
        context.user_data["mode"] = None
        msg_txt = f"🗑️ ফাইল <code>{text}</code> ডিলিট হয়েছে।" if ok else "❌ ফাইল কোড পাওয়া যায়নি।"
        await update.message.reply_text(msg_txt, reply_markup=build_admin_panel(), parse_mode="HTML")
        return

    if mode == "set_title":
        set_setting("bot_title", text)
        context.user_data["mode"] = None
        await update.message.reply_text(f"✅ Bot Title আপডেট হয়েছে: <b>{text}</b>", reply_markup=build_admin_panel(), parse_mode="HTML")
        return

    if mode == "set_welcome":
        set_setting("welcome_msg", text)
        context.user_data["mode"] = None
        await update.message.reply_text("✅ Welcome Message আপডেট হয়েছে!", reply_markup=build_admin_panel())
        return

    if mode == "add_admin":
        context.user_data["mode"] = None
        if not text.isdigit():
            await update.message.reply_text("⚠️ সঠিক Telegram User ID (সংখ্যা) দিন।", reply_markup=build_admin_panel())
            return
        new_aid = int(text)
        add_bot_admin(new_aid, user.id)
        await update.message.reply_text(
            f"✅ নতুন অ্যাডমিন যুক্ত হয়েছে: <code>{new_aid}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "del_admin":
        context.user_data["mode"] = None
        if not text.isdigit():
            await update.message.reply_text("⚠️ সঠিক Telegram User ID (সংখ্যা) দিন।", reply_markup=build_admin_panel())
            return
        rem_aid = int(text)
        if rem_aid == ADMIN_ID:
            await update.message.reply_text("⛔ মেইন ওনারকে রিমুভ করা যাবে না।", reply_markup=build_admin_panel())
            return
        ok = remove_bot_admin(rem_aid)
        msg_txt = f"🗑️ অ্যাডমিন <code>{rem_aid}</code> রিমুভ করা হয়েছে।" if ok else "❌ এই ID অ্যাডমিন লিস্টে নেই।"
        await update.message.reply_text(msg_txt, reply_markup=build_admin_panel(), parse_mode="HTML")
        return

    if mode == "set_file_key":
        context.user_data["mode"] = None
        parts = text.split(None, 1)
        if len(parts) < 2:
            await update.message.reply_text(
                "⚠️ সঠিক নিয়মে লিখুন:\n"
                "<code>file_code KEY:- YOUR_KEY</code> অথবা <code>file_code NOKEY</code>",
                reply_markup=build_admin_panel(),
                parse_mode="HTML",
            )
            return
        target_code, rest_cmd = parts[0].strip(), parts[1].strip()
        rec_target = get_file_record(target_code)
        if not rec_target:
            await update.message.reply_text(
                f"❌ <code>{target_code}</code> কোডের কোনো ফাইল পাওয়া যায়নি।",
                reply_markup=build_admin_panel(),
                parse_mode="HTML",
            )
            return
        if rest_cmd.upper() in ("NOKEY", "NONE", "CLEAR", "REMOVE", "OFF", "KEY:- NOKEY", "KEY: NOKEY"):
            update_file_key(target_code, "NOKEY", "")
            await update.message.reply_text(
                f"🗑️ <b><code>{rec_target['file_name']}</code></b> (<code>{target_code}</code>) ফাইল থেকে Key রিমুভ করা হয়েছে।",
                reply_markup=build_admin_panel(),
                parse_mode="HTML",
            )
            return
        p_key, p_url, _ = parse_key_command(rest_cmd)
        final_k = p_key if p_key is not None else rest_cmd
        update_file_key(target_code, final_k, p_url)
        await update.message.reply_text(
            f"✅ <b><code>{rec_target['file_name']}</code></b> (<code>{target_code}</code>) ফাইলে Key সেট হয়েছে:\n"
            f"{format_key_badge(final_k, p_url)}",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "broadcast":
        context.user_data["mode"] = None
        users = get_all_users()
        sent = 0
        for uid in users:
            try:
                await context.bot.send_message(chat_id=uid, text=f"📣 <b>ANNOUNCEMENT</b>\n━━━━━━━━━━━━━━━━━━━━━━\n{text}", parse_mode="HTML")
                sent += 1
                await asyncio.sleep(0.05)
            except Exception:
                pass
        await update.message.reply_text(f"✅ ব্রডকাস্ট সম্পন্ন: <b>{sent}/{len(users)}</b>", reply_markup=build_admin_panel(), parse_mode="HTML")
        return

    # KEY:- ... or plain key when awaiting_key
    parsed_key, parsed_url, note = parse_key_command(text)
    key_val = parsed_key if parsed_key is not None else (text if mode == "awaiting_key" else None)

    if key_val is not None:
        context.user_data["mode"] = None
        fcode = context.user_data.get("active_file_code") or get_latest_file_code()

        kcode = "key_" + secrets.token_urlsafe(4).replace("-", "").replace("_", "")[:6]
        save_key_record(kcode, key_val, parsed_url, note)
        bot_user = context.bot.username or "your_bot"
        key_link = f"https://t.me/{bot_user}?start={kcode}"
        context.user_data["last_key_link"] = key_link

        if not fcode:
            await update.message.reply_text(
                f"🗝️ <b>KEY LINK READY!</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"{format_key_badge(key_val, parsed_url)}\n"
                f"🔗 <b>Key Link:</b> <code>{key_link}</code>",
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            return

        update_file_key(fcode, key_val, parsed_url)
        rec = get_file_record(fcode)
        file_link = f"https://t.me/{bot_user}?start={fcode}"

        await update.message.reply_text(
            f"✅ <b>KEY UPDATED!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>File:</b> <code>{rec['file_name']}</code>\n"
            f"{format_key_badge(key_val, parsed_url)}\n"
            f"📥 <b>File Link:</b> <code>{file_link}</code>\n"
            f"🗝️ <b>Key Link:</b> <code>{key_link}</code>",
            reply_markup=build_post_action_markup(fcode, key_link),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )


# ==========================================
# CALLBACK HANDLER
# ==========================================
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    register_user(user)
    data = query.data or ""

    if is_maintenance() and not is_admin(user.id):
        await query.answer("🛠️ Maintenance চলছে! কিছুক্ষণ পর চেষ্টা করুন।", show_alert=True)
        return

    if data.startswith("verify:"):
        code = data.split(":", 1)[1].strip() or context.user_data.get("pending_code", "")
        unjoined = await get_unjoined_channels(context.bot, user.id)
        if unjoined:
            await query.answer("❌ এখনো সব চ্যানেলে জয়েন করেননি!", show_alert=True)
            try:
                await query.message.edit_reply_markup(reply_markup=build_force_join_markup(unjoined, code))
            except Exception:
                pass
            return
        await query.answer("✅ Verified!", show_alert=False)
        try:
            await query.message.delete()
        except Exception:
            pass
        if code:
            await send_item_to_user(context, query.message.chat_id, code)
            context.user_data.pop("pending_code", None)
        else:
            await context.bot.send_message(chat_id=query.message.chat_id, text="✅ ভেরিফিকেশন সম্পন্ন! এখন ফাইল লিংকে ক্লিক করুন।")
        return

    if not is_admin(user.id):
        await query.answer("⛔ Admin Only", show_alert=True)
        return

    if data.startswith("delf:"):
        fcode = data.split(":", 1)[1].strip()
        ok = delete_file_record(fcode)
        await query.answer("🗑️ ডিলিট হয়েছে!" if ok else "ফাইল পাওয়া যায়নি।", show_alert=False)
        await query.edit_message_text(
            f"🗑️ ফাইল <code>{fcode}</code> আলাদাভাবে ডিলিট করা হয়েছে।" if ok else "❌ ফাইলটি খুঁজে পাওয়া যায়নি।",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if data.startswith("pub:"):
        fcode = data.split(":", 1)[1].strip()
        klink = context.user_data.get("last_key_link", "")
        await query.answer("⏳ চ্যানেলে পোস্ট হচ্ছে...")
        ok, status = await post_to_update_channel(context, fcode, klink)
        await query.edit_message_text(status, reply_markup=build_admin_panel(), parse_mode="HTML")
        return

    await query.answer()

    if data == "p_home":
        context.user_data["mode"] = None
        u, f, b, d = get_stats()
        main_ch = get_setting("main_channel", "@DARKCORPORATIONOFC") or "Not Set"
        upd_ch = get_setting("update_channel", "") or "Not Set"
        await query.edit_message_text(
            f"👑 <b>{get_setting('bot_title')} — ADMIN PANEL</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 Users: <code>{u}</code> | 📁 Files: <code>{f}</code> | 📦 Batches: <code>{b}</code> | 📥 DL: <code>{d}</code>\n"
            f"🔰 Main: <code>{main_ch}</code>\n"
            f"📣 Update: <code>{upd_ch}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_upload":
        context.user_data["mode"] = "awaiting_key"
        await query.edit_message_text(
            "📤 <b>যেকোনো ফাইল (APK, ZIP, Video, Photo) পাঠান</b>—সাথে সাথেই লিংক তৈরি হয়ে যাবে!",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_batch":
        context.user_data["mode"] = "batch_collect"
        context.user_data["batch_list"] = []
        await query.edit_message_text(
            "📦 <b>Batch Mode চালু হয়েছে!</b>\nএকাধিক ফাইল এক এক করে পাঠান, তারপর <code>DONE</code> লিখুন।",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_files":
        items = get_recent_files(12)
        bot_user = context.bot.username or "your_bot"
        lines = ["📂 <b>RECENT FILES</b>", "━━━━━━━━━━━━━━━━━━━━━━"]
        if not items:
            lines.append("কোনো ফাইল নেই।")
        else:
            for it in items:
                lines.append(f"• <code>{it['file_code']}</code> | <b>{it['file_name']}</b> (📥 {it['downloads']})\n  <code>https://t.me/{bot_user}?start={it['file_code']}</code>")
        await query.edit_message_text("\n".join(lines), reply_markup=build_admin_panel(), parse_mode="HTML", disable_web_page_preview=True)

    elif data == "p_delfile":
        items = get_recent_files(15)
        context.user_data["mode"] = "del_file"
        rows = []
        for it in items:
            short_name = (it["file_name"] or "File")[:22]
            rows.append([InlineKeyboardButton(f"🗑️ {short_name} ({it['file_code']})", callback_data=f"delf:{it['file_code']}")])
        rows.append([InlineKeyboardButton("🏠 Admin Panel", callback_data="p_home")])
        await query.edit_message_text(
            "🗑️ <b>যে ফাইলটি আলাদাভাবে ডিলিট করবেন সেটিতে চাপ দিন</b>\n"
            "অথবা নিচে সরাসরি তার <b>File Code</b> লিখে পাঠান:",
            reply_markup=InlineKeyboardMarkup(rows),
            parse_mode="HTML",
        )

    elif data == "p_check_fj":
        await query.answer("⏳ চ্যানেল চেক করা হচ্ছে...")
        lines = await check_force_join_health(context.bot)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("👁️ Preview User View", callback_data="p_preview_fj")],
            [InlineKeyboardButton("🏠 Admin Panel", callback_data="p_home")],
        ])
        await query.edit_message_text("\n".join(lines), reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)

    elif data == "p_preview_fj":
        fj_on = get_setting("force_join_enabled", "0") == "1"
        chs = get_force_channels()
        if not fj_on or not chs:
            await query.edit_message_text(
                "⚠️ <b>কাস্টমার ভিউ:</b> এখন লিংকে ক্লিক করলে চ্যানেল দেখাবে না, <b>ডিরেক্ট ফাইল চলে যাবে!</b>\n"
                "কারণ Force Join বন্ধ আছে অথবা কোনো চ্যানেল অ্যাড করা নেই।",
                reply_markup=build_admin_panel(),
                parse_mode="HTML",
            )
        else:
            await query.edit_message_text(
                "👁️ <b>কাস্টমার ভিউ (লিংকে ক্লিক করলে যেমন দেখাবে):</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "🔐 <b>ফাইল আনলক করতে নিচের চ্যানেলগুলোতে জয়েন করুন</b>\n"
                "জয়েন করার পর <b>✅ VERIFY / I JOINED</b> বাটনে চাপ দিন!",
                reply_markup=build_force_join_markup(chs, ""),
                parse_mode="HTML",
            )

    elif data == "p_tog_fj":
        nv = "0" if get_setting("force_join_enabled", "0") == "1" else "1"
        set_setting("force_join_enabled", nv)
        await query.edit_message_text(f"🔐 Force Join এখন: <b>{'ON 🟢' if nv == '1' else 'OFF 🔴'}</b>", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_fchannels":
        chs = get_force_channels()
        lines = ["📢 <b>FORCE JOIN CHANNELS</b>", "━━━━━━━━━━━━━━━━━━━━━━"]
        if not chs:
            lines.append("কোনো চ্যানেল নেই।")
        else:
            for c in chs:
                lines.append(f"• <code>{c['id']}</code> | <code>{c['channel_ref']}</code>")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("➕ চ্যানেল অ্যাড করতে সরাসরি লিংক পাঠান:\n<code>https://t.me/DARKCORPORATIONOFC</code>\n\n🗑️ সব মুছতে: <code>/clearchannels</code>")
        context.user_data["mode"] = "add_fch"
        await query.edit_message_text("\n".join(lines), reply_markup=build_admin_panel(), parse_mode="HTML", disable_web_page_preview=True)

    elif data == "p_main_ch":
        context.user_data["mode"] = "set_main_ch"
        await query.edit_message_text(
            f"🔰 <b>Main Channel সেট করুন</b> (বর্তমান: <code>{get_setting('main_channel')}</code>)\n\n"
            "চ্যানেল লিংক বা <code>@username</code> পাঠান (যেমন: <code>@DARKCORPORATIONOFC</code>):",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_upd_ch":
        context.user_data["mode"] = "set_upd_ch"
        await query.edit_message_text(
            f"📣 <b>Update Channel সেট করুন</b> (বর্তমান: <code>{get_setting('update_channel') or 'Not Set'}</code>)\n\n"
            "যে চ্যানেলে বট অটো-পোস্ট করবে তার লিংক বা <code>@username</code> পাঠান:",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_title":
        context.user_data["mode"] = "set_title"
        await query.edit_message_text("🏷️ বটের নতুন <b>Header Title</b> লিখে পাঠান:", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_welcome":
        context.user_data["mode"] = "set_welcome"
        await query.edit_message_text("📝 নতুন <b>Welcome Message</b> লিখে পাঠান:", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_tog_ad":
        nv = "0" if get_setting("auto_delete_enabled", "0") == "1" else "1"
        set_setting("auto_delete_enabled", nv)
        await query.edit_message_text(f"⏱️ Auto Delete এখন: <b>{'ON 🟢' if nv == '1' else 'OFF 🔴'}</b>", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_tog_fl":
        nv = "0" if get_setting("forward_lock_enabled", "0") == "1" else "1"
        set_setting("forward_lock_enabled", nv)
        await query.edit_message_text(f"🛡️ Forward Lock এখন: <b>{'ON 🟢' if nv == '1' else 'OFF 🔴'}</b>", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_tog_mt":
        nv = "0" if is_maintenance() else "1"
        set_setting("maintenance_enabled", nv)
        await query.edit_message_text(f"🛠️ Maintenance Mode এখন: <b>{'ON 🟡' if nv == '1' else 'OFF 🟢'}</b>", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_stats":
        u, f, b, d = get_stats()
        await query.edit_message_text(
            f"📊 <b>BOT STATISTICS</b>\n━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 Users: <code>{u}</code>\n📁 Files: <code>{f}</code>\n📦 Batches: <code>{b}</code>\n📥 Downloads: <code>{d}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_tog_keymode":
        nv = "0" if get_setting("hide_nokey_line", "1") == "1" else "1"
        set_setting("hide_nokey_line", nv)
        status_txt = (
            "🔑 Key Mode: <b>শুধু যে ফাইলে Key দেবেন সেগুলোতেই Key দেখাবে ✅</b>"
            if nv == "1"
            else "🔑 Key Mode: <b>সব ফাইলেই NOKEY দেখাবে</b>"
        )
        await query.edit_message_text(status_txt, reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_filekey":
        context.user_data["mode"] = "set_file_key"
        await query.edit_message_text(
            "🗝️ <b>নির্দিষ্ট ফাইলের Key সেট বা রিমুভ করুন</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "• Key দিতে লিখুন:\n"
            "<code>abc12345 KEY:- MY_NEW_KEY</code>\n"
            "• Key সরাতে লিখুন:\n"
            "<code>abc12345 NOKEY</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_admins":
        admins = get_bot_admins()
        lines = ["👑 <b>BOT ADMINS LIST</b>", "━━━━━━━━━━━━━━━━━━━━━━"]
        for aid in admins:
            tag = " (Owner)" if aid == ADMIN_ID else ""
            lines.append(f"• <code>{aid}</code>{tag}")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Add Admin", callback_data="p_add_admin"), InlineKeyboardButton("➖ Remove Admin", callback_data="p_del_admin")],
            [InlineKeyboardButton("🏠 Admin Panel", callback_data="p_home")],
        ])
        await query.edit_message_text("\n".join(lines), reply_markup=kb, parse_mode="HTML")

    elif data == "p_add_admin":
        context.user_data["mode"] = "add_admin"
        await query.edit_message_text("➕ নতুন অ্যাডমিন বানানোর জন্য তার <b>Telegram User ID</b> লিখে পাঠান:", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_del_admin":
        context.user_data["mode"] = "del_admin"
        await query.edit_message_text("➖ যে অ্যাডমিনকে রিমুভ করবেন তার <b>Telegram User ID</b> লিখে পাঠান:", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_bcast":
        context.user_data["mode"] = "broadcast"
        await query.edit_message_text("📡 সব ইউজারকে যে মেসেজ পাঠাতে চান তা লিখুন:", reply_markup=build_admin_panel(), parse_mode="HTML")


# ==========================================
# MAIN ENTRYPOINT
# ==========================================
async def post_init(application: Application):
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Start Bot / Get Files"),
            BotCommand("admin", "Admin Control Panel"),
        ]
    )
    application.create_task(keep_alive_loop(application))


def main():
    init_db()
    start_keep_alive_server()

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(MessageHandler(filters.Document.ALL | filters.VIDEO | filters.PHOTO | filters.AUDIO, on_file_received))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text_received))
    app.add_handler(CallbackQueryHandler(on_callback))

    logger.info("Bot started cleanly!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
