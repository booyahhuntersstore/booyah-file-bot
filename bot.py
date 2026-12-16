import asyncio
import html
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
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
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

# ==============================================================================
# 1. CONFIGURATION & ENVIRONMENT
# ==============================================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9001272437:AAGLGwcvYSF4md3GKyInLDzc6tHqnShatVY").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "7267150215"))
DB_NAME = os.getenv("DB_NAME", "booyah_hunters_premium.db").strip()

RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip()
KEEP_ALIVE_URL = os.getenv("KEEP_ALIVE_URL", "").strip()
KEEP_ALIVE_INTERVAL = int(os.getenv("KEEP_ALIVE_INTERVAL", "600"))

DEFAULT_MAIN_CHANNEL = os.getenv("DEFAULT_MAIN_CHANNEL", "@DARKCORPORATIONOFC").strip()
DEFAULT_UPDATE_CHANNEL = os.getenv("DEFAULT_UPDATE_CHANNEL", "").strip()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("BooyahHuntersBot")


# ==============================================================================
# 2. KEEP-ALIVE SERVER & ASYNC LOOP (24/7 UPTIME)
# ==============================================================================
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"BOOYAH HUNTERS PREMIUM BOT IS LIVE & RUNNING!")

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
        headers={"User-Agent": "BooyahHuntersKeepAlive/3.0"},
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


# ==============================================================================
# 3. DATABASE SCHEMA & THREAD-SAFE HELPERS
# ==============================================================================
_DB_LOCK = threading.Lock()


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_NAME, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT DEFAULT '',
                first_name TEXT DEFAULT '',
                is_banned INTEGER DEFAULT 0,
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
                file_name TEXT DEFAULT 'File',
                file_size INTEGER DEFAULT 0,
                caption TEXT DEFAULT '',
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
                batch_title TEXT DEFAULT 'BATCH FILES',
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
                join_url TEXT NOT NULL,
                sort_order INTEGER DEFAULT 0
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
            CREATE TABLE IF NOT EXISTS extra_admins (
                user_id INTEGER PRIMARY KEY,
                added_by INTEGER,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        defaults = {
            "bot_title": "𝐁𝐎𝐎𝐘𝐀𝐇 𝐇𝐔𝐍𝐓𝐄𝐑𝐒 • 𝐏𝐑𝐄𝐌𝐈𝐔𝐌 𝐅𝐈𝐋𝐄𝐒",
            "main_channel": DEFAULT_MAIN_CHANNEL,
            "update_channel": DEFAULT_UPDATE_CHANNEL,
            "force_join_enabled": "1",
            "force_btn_title": "📢 Channel",
            "verify_btn_text": "✅ JOINED / VERIFY",
            "force_join_header": (
                "🔐 <b>Join all required channels below to unlock your file</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "After joining every channel, tap <b>✅ JOINED / VERIFY</b> below!"
            ),
            "auto_delete_enabled": "1",
            "auto_delete_seconds": "60",
            "auto_delete_notice": "1",
            "forward_lock_enabled": "1",
            "show_file_meta": "1",
            "show_key_badge": "1",
            "show_main_footer": "1",
            "maintenance_enabled": "0",
            "maintenance_msg": (
                "🛠️ <b>BOT UNDER MAINTENANCE</b> 🛠️\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "সার্ভার আপডেটের কাজ চলছে। কিছুক্ষণ পর আবার চেষ্টা করুন।"
            ),
            "welcome_msg": (
                "⚡ <b>Welcome to the Official File Store Bot</b> ⚡\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "📦 Get direct access to Files, APK, ZIP, Videos, and Key links.\n"
                "👇 Join the channels below and tap <b>JOINED / VERIFY</b> to continue!"
            ),
        }
        for k, v in defaults.items():
            cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

        conn.commit()
        conn.close()


def get_setting(key: str, default: str = "") -> str:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cur.fetchone()
        conn.close()
    if row and row["value"] is not None:
        return str(row["value"])
    return default


def set_setting(key: str, value: str):
    with _DB_LOCK:
        conn = get_conn()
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
    with _DB_LOCK:
        conn = get_conn()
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
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM users WHERE COALESCE(is_banned, 0) = 0")
        rows = [int(r["user_id"]) for r in cur.fetchall()]
        conn.close()
    return rows


def get_stats() -> tuple[int, int, int, int, int]:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) AS c FROM users")
        u = int(cur.fetchone()["c"])
        cur.execute("SELECT COUNT(*) AS c FROM files")
        f = int(cur.fetchone()["c"])
        cur.execute("SELECT COUNT(*) AS c FROM batches")
        b = int(cur.fetchone()["c"])
        cur.execute("SELECT COALESCE(SUM(downloads), 0) AS d FROM files")
        d = int(cur.fetchone()["d"])
        cur.execute("SELECT COUNT(*) AS c FROM force_channels")
        ch_cnt = int(cur.fetchone()["c"])
        conn.close()
    return u, f, b, d, ch_cnt


# ==============================================================================
# 4. LINK, CHANNEL & NUMBER FORMATTING HELPERS
# ==============================================================================
def esc(text: str) -> str:
    return html.escape(str(text or ""), quote=True)


def _bn_num(n: int) -> str:
    return str(n).translate(str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯"))


def format_size(size_bytes: int) -> str:
    if not size_bytes or size_bytes <= 0:
        return "N/A"
    units = ["B", "KB", "MB", "GB"]
    val = float(size_bytes)
    for u in units:
        if val < 1024.0 or u == units[-1]:
            return f"{val:.1f} {u}" if u != "B" else f"{int(val)} {u}"
        val /= 1024.0
    return f"{size_bytes} B"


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
    Accepts single-line or multi-line channel inputs cleanly:
      - https://t.me/DARKCORPORATIONOFC
      - https://t.me/+InviteHash
      - https://t.me/DARKCORPORATIONOFC | মেইন চ্যানেল
      - @DARKCORPORATIONOFC
      - -1001234567890 | প্রাইভেট চ্যানেল | https://t.me/+InviteHash
    Returns (chat_ref, btn_title, join_url)
    """
    cleaned = (raw or "").strip()
    if not cleaned:
        return "", "", ""

    parts = [p.strip() for p in cleaned.split("|") if p.strip()]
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
    with _DB_LOCK:
        conn = get_conn()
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


def update_force_channel_title(ch_id: int, new_title: str) -> bool:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("UPDATE force_channels SET btn_title = ? WHERE id = ?", (new_title.strip(), int(ch_id)))
        ok = cur.rowcount > 0
        conn.commit()
        conn.close()
    return ok


def remove_force_channel(target: str) -> bool:
    t = (target or "").strip()
    with _DB_LOCK:
        conn = get_conn()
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
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT id, channel_ref, btn_title, join_url FROM force_channels ORDER BY id ASC")
        rows = cur.fetchall()
        conn.close()
    return [
        {
            "id": int(r["id"]),
            "channel_ref": str(r["channel_ref"] or ""),
            "btn_title": str(r["btn_title"] or ""),
            "join_url": str(r["join_url"] or ""),
        }
        for r in rows
    ]


# ==============================================================================
# 5. FILES, BATCHES, KEYS & ADMINS DB OPERATIONS
# ==============================================================================
def save_file_record(
    file_code: str,
    file_id: str,
    file_type: str,
    file_name: str,
    caption: str,
    file_size: int = 0,
):
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO files (file_code, file_id, file_type, file_name, file_size, caption, key_text, key_url)
            VALUES (?, ?, ?, ?, ?, ?, 'NOKEY', '')
            """,
            (file_code, file_id, file_type, file_name, int(file_size or 0), caption),
        )
        conn.commit()
        conn.close()


def get_latest_file_code() -> str:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT file_code FROM files ORDER BY rowid DESC LIMIT 1")
        row = cur.fetchone()
        conn.close()
    return str(row["file_code"]) if row else ""


def get_file_record(file_code: str) -> dict | None:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT file_code, file_id, file_type, file_name, file_size, caption, key_text, key_url, channel_msg_id, downloads
            FROM files WHERE file_code = ?
            """,
            (file_code,),
        )
        row = cur.fetchone()
        conn.close()
    if not row:
        return None
    return {
        "file_code": str(row["file_code"]),
        "file_id": str(row["file_id"]),
        "file_type": str(row["file_type"]),
        "file_name": str(row["file_name"] or "File"),
        "file_size": int(row["file_size"] or 0),
        "caption": str(row["caption"] or ""),
        "key_text": str(row["key_text"] or "NOKEY"),
        "key_url": str(row["key_url"] or ""),
        "channel_msg_id": row["channel_msg_id"],
        "downloads": int(row["downloads"] or 0),
    }


def update_file_key(file_code: str, key_text: str, key_url: str = ""):
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "UPDATE files SET key_text = ?, key_url = ? WHERE file_code = ?",
            (key_text, key_url, file_code),
        )
        conn.commit()
        conn.close()


def update_file_channel_msg(file_code: str, msg_id: int):
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("UPDATE files SET channel_msg_id = ? WHERE file_code = ?", (int(msg_id), file_code))
        conn.commit()
        conn.close()


def increment_download(file_code: str):
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("UPDATE files SET downloads = downloads + 1 WHERE file_code = ?", (file_code,))
        conn.commit()
        conn.close()


def get_recent_files(limit: int = 15) -> list[dict]:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT file_code, file_name, file_size, key_text, downloads FROM files ORDER BY rowid DESC LIMIT ?",
            (int(limit),),
        )
        rows = cur.fetchall()
        conn.close()
    return [
        {
            "file_code": str(r["file_code"]),
            "file_name": str(r["file_name"] or "File"),
            "file_size": int(r["file_size"] or 0),
            "key_text": str(r["key_text"] or "NOKEY"),
            "downloads": int(r["downloads"] or 0),
        }
        for r in rows
    ]


def delete_file_record(file_code: str) -> bool:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("DELETE FROM files WHERE file_code = ?", (file_code.strip(),))
        ok = cur.rowcount > 0
        conn.commit()
        conn.close()
    return ok


def save_batch_record(batch_code: str, file_codes: list[str], key_text: str = "NOKEY", key_url: str = ""):
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO batches (batch_code, file_codes_json, key_text, key_url) VALUES (?, ?, ?, ?)",
            (batch_code, json.dumps(file_codes), key_text, key_url),
        )
        conn.commit()
        conn.close()


def get_batch_record(batch_code: str) -> dict | None:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT batch_code, file_codes_json, key_text, key_url FROM batches WHERE batch_code = ?", (batch_code,))
        row = cur.fetchone()
        conn.close()
    if not row:
        return None
    try:
        codes = json.loads(row["file_codes_json"] or "[]")
    except Exception:
        codes = []
    return {
        "batch_code": str(row["batch_code"]),
        "file_codes": codes,
        "key_text": str(row["key_text"] or "NOKEY"),
        "key_url": str(row["key_url"] or ""),
    }


def save_key_record(key_code: str, key_value: str, key_url: str = "", note: str = ""):
    with _DB_LOCK:
        conn = get_conn()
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
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT key_code, key_value, key_url, note FROM keys_vault WHERE key_code = ?", (key_code,))
        row = cur.fetchone()
        conn.close()
    if not row:
        return None
    return {
        "key_code": str(row["key_code"]),
        "key_value": str(row["key_value"]),
        "key_url": str(row["key_url"] or ""),
        "note": str(row["note"] or ""),
    }


def add_extra_admin(target_user_id: int, added_by: int):
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO extra_admins (user_id, added_by)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET added_by = excluded.added_by
            """,
            (int(target_user_id), int(added_by)),
        )
        conn.commit()
        conn.close()


def remove_extra_admin(target_user_id: int) -> bool:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("DELETE FROM extra_admins WHERE user_id = ?", (int(target_user_id),))
        ok = cur.rowcount > 0
        conn.commit()
        conn.close()
    return ok


def get_extra_admins() -> list[int]:
    with _DB_LOCK:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM extra_admins ORDER BY rowid ASC")
        rows = [int(r["user_id"]) for r in cur.fetchall()]
        conn.close()
    return rows


def is_admin(user_id: int | None) -> bool:
    if not user_id:
        return False
    if int(user_id) == int(ADMIN_ID):
        return True
    return int(user_id) in set(get_extra_admins())


def is_maintenance() -> bool:
    return get_setting("maintenance_enabled", "0") == "1"


# ==============================================================================
# 6. KEY PARSER & POST FORMATTERS
# ==============================================================================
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


def format_key_badge(key_text: str, key_url: str = "") -> str:
    if get_setting("show_key_badge", "1") != "1":
        return ""
    k = (key_text or "NOKEY").strip()
    if k.upper() == "NOKEY":
        return "🔑 <b>KEY:</b> <code>NOKEY</code> <i>(Direct / Free)</i>"
    if key_url and is_valid_url(key_url):
        return f'🔑 <b>KEY:</b> <a href="{esc(key_url)}">{esc(k)}</a>'
    return f"🔑 <b>KEY:</b> <code>{esc(k)}</code>"


def build_dark_style_post(record: dict, file_link: str, key_link: str = "") -> str:
    title = get_setting("bot_title", "𝐁𝐎𝐎𝐘𝐀𝐇 𝐇𝐔𝐍𝐓𝐄𝐑𝐒 • 𝐏𝐑𝐄𝐌𝐈𝐔𝐌 𝐅𝐈𝐋𝐄𝐒")
    main_ch = get_setting("main_channel", "@DARKCORPORATIONOFC").strip()
    key_badge = format_key_badge(record["key_text"], record.get("key_url", ""))
    note = (record.get("caption") or "").strip()
    size_str = format_size(record.get("file_size", 0))

    lines = [
        f"⚡ <b>{esc(title)}</b> ⚡",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"📦 <b>FILE:</b> <code>{esc(record['file_name'])}</code>",
    ]
    if get_setting("show_file_meta", "1") == "1":
        lines.append(f"💾 <b>SIZE:</b> <code>{esc(size_str)}</code>")
    if key_badge:
        lines.append(key_badge)
    lines.append(f'📥 <b>FILE LINK:</b> <a href="{esc(file_link)}">Click Here to Download</a>')
    if key_link:
        lines.append(f'🗝️ <b>KEY LINK:</b> <a href="{esc(key_link)}">Click Here for Key</a>')
    if note:
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append(f"📝 <b>NOTE:</b> {esc(note)}")
    if main_ch and get_setting("show_main_footer", "1") == "1":
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append(f"🔰 <b>MAIN:</b> {esc(main_ch)}")
    return "\n".join(lines)


# ==============================================================================
# 7. ROCK-SOLID FORCE-JOIN VERIFICATION ENGINE (NO FALSE POSITIVES)
# ==============================================================================
async def _candidate_chat_targets(bot, ch: dict) -> list:
    """
    Build deduplicated ordered chat targets (int chat_id or @username) for get_chat_member.
    Uses context-cached username -> chat_id resolution when available, falling back to get_chat.
    """
    targets = []
    raw_ref = (ch.get("channel_ref") or "").strip()
    join_url = (ch.get("join_url") or "").strip()
    btn_title = (ch.get("btn_title") or "").strip()

    for candidate_str in (raw_ref, join_url, btn_title):
        t = resolve_chat_target(candidate_str)
        if t is not None and t not in targets:
            targets.append(t)

    for blob in (raw_ref, join_url, btn_title):
        for m in re.findall(r"(-100\d{6,})", blob):
            cid = int(m)
            if cid not in targets:
                targets.append(cid)

    for blob in (raw_ref, join_url):
        if blob and is_valid_url(blob):
            parsed = urlparse(blob)
            segments = [s for s in parsed.path.strip("/").split("/") if s]
            if segments and not segments[0].startswith("+") and segments[0] not in ("joinchat", "c", "s"):
                uname = f"@{segments[0]}"
                if uname not in targets:
                    targets.append(uname)

    for item in list(targets):
        if isinstance(item, str) and item.startswith("@"):
            try:
                chat_obj = await bot.get_chat(item)
                cid = getattr(chat_obj, "id", None)
                if cid is not None and cid not in targets:
                    targets.append(cid)
            except Exception:
                pass

    return targets


async def get_unjoined_channels(bot, user_id: int) -> tuple[list[dict], list[str]]:
    """
    Checks EVERY configured force-join channel strictly against Telegram's get_chat_member API.
    - Returns (unjoined_channels, diagnostic_errors).
    - If a channel check fails or returns left/kicked/non-member, that channel is kept in `unjoined`
      so a user can NEVER bypass force-join falsely.
    """
    if get_setting("force_join_enabled", "1") != "1":
        return [], []

    channels = get_force_channels()
    if not channels:
        return [], []

    unjoined: list[dict] = []
    errors: list[str] = []

    for ch in channels:
        targets = await _candidate_chat_targets(bot, ch)
        if not targets:
            unjoined.append(ch)
            label = ch.get("channel_ref") or ch.get("join_url") or f"Channel #{ch.get('id')}"
            errors.append(f"{label}: Private/unresolvable target — add bot as admin or use @username / -100 ID")
            continue

        checked_ok = False
        is_member = False
        last_err = ""

        for t in targets:
            try:
                member = await bot.get_chat_member(chat_id=t, user_id=int(user_id))
                status = str(getattr(member, "status", "") or "").lower()
                if status in ("creator", "administrator", "member"):
                    is_member = True
                    checked_ok = True
                    break
                if status == "restricted":
                    is_member = bool(getattr(member, "is_member", False))
                    checked_ok = True
                    break
                # 'left', 'kicked', 'banned', etc.
                is_member = False
                checked_ok = True
                break
            except Exception as exc:
                last_err = str(exc)
                continue

        if not checked_ok:
            unjoined.append(ch)
            label = ch.get("channel_ref") or ch.get("join_url") or f"Channel #{ch.get('id')}"
            errors.append(f"{label}: {last_err or 'Bot lacks channel access/admin'}")
        elif not is_member:
            unjoined.append(ch)

    return unjoined, errors


# ==============================================================================
# 8. KEYBOARDS & ADMIN CONTROL PANEL (PREMIUM UI)
# ==============================================================================
def build_channel_grid_rows(channels: list[dict], default_title: str = "📢 চ্যানেল") -> list[list[InlineKeyboardButton]]:
    """
    Renders ALL valid force-join channels into clean rows (2 buttons per row).
    Never drops channels when one has a long title or special URL.
    """
    url_buttons: list[InlineKeyboardButton] = []
    base_title = (default_title or "📢 চ্যানেল").strip()

    for idx, ch in enumerate(channels, start=1):
        url = (ch.get("join_url") or "").strip()
        if not is_valid_url(url) and (ch.get("channel_ref") or "").startswith("@"):
            url = f"https://t.me/{ch['channel_ref'].lstrip('@')}"
        if is_valid_url(url):
            raw_label = (ch.get("btn_title") or "").strip()
            label = raw_label[:34] if raw_label else f"{base_title} {_bn_num(idx)}"
            url_buttons.append(InlineKeyboardButton(label, url=url))

    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(url_buttons), 2):
        rows.append(url_buttons[i : i + 2])
    return rows


def build_force_join_markup(channels: list[dict], pending_code: str = "") -> InlineKeyboardMarkup:
    default_title = get_setting("force_btn_title", "📢 চ্যানেল")
    verify_label = get_setting("verify_btn_text", "✅ জয়েন করেছি / ভেরিফাই করুন").strip() or "✅ জয়েন করেছি / ভেরিফাই করুন"
    rows = build_channel_grid_rows(channels, default_title=default_title)
    cb = f"verify:{pending_code}" if pending_code else "verify:"
    rows.append([InlineKeyboardButton(verify_label[:40], callback_data=cb)])
    return InlineKeyboardMarkup(rows)


def build_admin_panel() -> InlineKeyboardMarkup:
    fj = "🔐 ফোর্স জয়েন: চালু 🟢" if get_setting("force_join_enabled", "1") == "1" else "🔒 ফোর্স জয়েন: বন্ধ 🔴"
    ad = "⏱️ অটো ডিলিট: চালু 🟢" if get_setting("auto_delete_enabled", "1") == "1" else "⏱️ অটো ডিলিট: বন্ধ 🔴"
    fl = "🛡️ ফরওয়ার্ড লক: চালু 🟢" if get_setting("forward_lock_enabled", "1") == "1" else "🛡️ ফরওয়ার্ড লক: বন্ধ 🔴"
    mt = "🛠️ মেইনটেন্যান্স: চালু 🟡" if is_maintenance() else "🛠️ মেইনটেন্যান্স: বন্ধ 🟢"
    delay = get_setting("auto_delete_seconds", "60")

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📤 ফাইল আপলোড", callback_data="p_upload"),
                InlineKeyboardButton("📦 ব্যাচ লিংক", callback_data="p_batch"),
            ],
            [
                InlineKeyboardButton("📂 সব ফাইল দেখুন", callback_data="p_files"),
                InlineKeyboardButton("🗑️ ফাইল ডিলিট", callback_data="p_delfile"),
            ],
            [
                InlineKeyboardButton(fj, callback_data="p_tog_fj"),
                InlineKeyboardButton("➕ ফোর্স চ্যানেল", callback_data="p_fchannels"),
            ],
            [
                InlineKeyboardButton("✍️ জয়েন উপরের লেখা", callback_data="p_fj_header"),
                InlineKeyboardButton("🔘 চ্যানেল বাটন নাম", callback_data="p_fj_btn"),
            ],
            [
                InlineKeyboardButton(ad, callback_data="p_tog_ad"),
                InlineKeyboardButton(f"⏳ ডিলিট সময় ({_bn_num(int(delay or 60))}s)", callback_data="p_set_adel_sec"),
            ],
            [
                InlineKeyboardButton(fl, callback_data="p_tog_fl"),
                InlineKeyboardButton("🎨 পোস্ট কাস্টমাইজ", callback_data="p_post_cfg"),
            ],
            [
                InlineKeyboardButton("🔰 মেইন চ্যানেল", callback_data="p_main_ch"),
                InlineKeyboardButton("📣 আপডেট চ্যানেল", callback_data="p_upd_ch"),
            ],
            [
                InlineKeyboardButton("🏷️ বটের নাম", callback_data="p_title"),
                InlineKeyboardButton("📝 ওয়েলকাম মেসেজ", callback_data="p_welcome"),
            ],
            [
                InlineKeyboardButton(mt, callback_data="p_tog_mt"),
                InlineKeyboardButton("📊 পরিসংখ্যান", callback_data="p_stats"),
            ],
            [
                InlineKeyboardButton("📡 ব্রডকাস্ট মেসেজ", callback_data="p_bcast"),
                InlineKeyboardButton("👮 অ্যাডমিন ম্যানেজ", callback_data="p_admins"),
            ],
        ]
    )


def build_post_customizer_markup() -> InlineKeyboardMarkup:
    meta_st = "🟢" if get_setting("show_file_meta", "1") == "1" else "🔴"
    key_st = "🟢" if get_setting("show_key_badge", "1") == "1" else "🔴"
    foot_st = "🟢" if get_setting("show_main_footer", "1") == "1" else "🔴"
    ad_notice = "🟢" if get_setting("auto_delete_notice", "1") == "1" else "🔴"

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"💾 ফাইল সাইজ: {meta_st}", callback_data="cfg_tog_meta"),
                InlineKeyboardButton(f"🔑 Key ব্যাজ: {key_st}", callback_data="cfg_tog_key"),
            ],
            [
                InlineKeyboardButton(f"🔰 মেইন ফুটার: {foot_st}", callback_data="cfg_tog_foot"),
                InlineKeyboardButton(f"⏱️ ডিলিট সতর্কতা: {ad_notice}", callback_data="cfg_tog_adn"),
            ],
            [
                InlineKeyboardButton("✅ ভেরিফাই বাটন লেখা", callback_data="p_set_verify_txt"),
                InlineKeyboardButton("🏠 অ্যাডমিন প্যানেল", callback_data="p_home"),
            ],
        ]
    )


def build_post_action_markup(file_code: str, key_link: str = "") -> InlineKeyboardMarkup:
    upd_ch = get_setting("update_channel", "").strip()
    btn_label = f"📣 চ্যানেলে পোস্ট করুন ({upd_ch})" if upd_ch else "📣 আপডেট চ্যানেলে পোস্ট করুন"
    rows = [
        [InlineKeyboardButton(btn_label[:38], callback_data=f"pub:{file_code}")],
    ]
    if key_link and is_valid_url(key_link):
        rows.append([InlineKeyboardButton("🗝️ Key লিংক খুলুন", url=key_link)])
    rows.append([InlineKeyboardButton("🏠 অ্যাডমিন প্যানেল", callback_data="p_home")])
    return InlineKeyboardMarkup(rows)


def admin_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("👑 অ্যাডমিন প্যানেল"), KeyboardButton("➕ ফোর্স চ্যানেল")],
            [KeyboardButton("📤 ফাইল আপলোড"), KeyboardButton("📊 পরিসংখ্যান")],
        ],
        resize_keyboard=True,
    )


# ==============================================================================
# 9. DELIVERY, AUTO-DELETE & CHANNEL PUBLISH ENGINE
# ==============================================================================
async def _auto_delete_task(bot, chat_id: int, msg_id: int, delay: int):
    await asyncio.sleep(max(5, int(delay)))
    try:
        await bot.delete_message(chat_id=chat_id, message_id=msg_id)
    except Exception:
        pass


async def send_item_to_user(context: ContextTypes.DEFAULT_TYPE, chat_id: int, code: str):
    protect = get_setting("forward_lock_enabled", "1") == "1"
    autodel = get_setting("auto_delete_enabled", "1") == "1"
    show_notice = get_setting("auto_delete_notice", "1") == "1"
    try:
        delay = max(5, int(get_setting("auto_delete_seconds", "60") or "60"))
    except ValueError:
        delay = 60

    main_ch = get_setting("main_channel", "@DARKCORPORATIONOFC").strip()
    bot_title = get_setting("bot_title", "𝐁𝐎𝐎𝐘𝐀𝐇 𝐇𝐔𝐍𝐓𝐄𝐑𝐒 • 𝐏𝐑𝐄𝐌𝐈𝐔𝐌 𝐅𝐈𝐋𝐄𝐒")

    if code.startswith("batch_"):
        brec = get_batch_record(code)
        if not brec or not brec["file_codes"]:
            await context.bot.send_message(chat_id=chat_id, text="❌ এই ব্যাচ লিংকের ফাইল পাওয়া যায়নি।")
            return
        hdr_lines = [
            f"📦 <b>BATCH FILES ({_bn_num(len(brec['file_codes']))})</b>",
            format_key_badge(brec["key_text"], brec["key_url"]),
        ]
        if autodel and show_notice:
            hdr_lines.append(f"⏱️ <i>{_bn_num(delay)} সেকেন্ড পর মেসেজগুলো অটো ডিলিট হবে।</i>")
        hdr = await context.bot.send_message(
            chat_id=chat_id,
            text="\n".join([x for x in hdr_lines if x]),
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
            f"🗝️ <b>{esc(bot_title)}</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"🔑 <b>KEY:</b> <code>{esc(krec['key_value'])}</code>",
        ]
        if krec["note"]:
            lines.append(f"📝 <b>INFO:</b> {esc(krec['note'])}")
        if autodel and show_notice:
            lines.append(f"⏱️ <i>{_bn_num(delay)} সেকেন্ড পর অটো ডিলিট হবে</i>")
        if main_ch and get_setting("show_main_footer", "1") == "1":
            lines.append(f"🔰 <b>MAIN:</b> {esc(main_ch)}")
        kb = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🌐 Open Link", url=krec["key_url"])]])
            if is_valid_url(krec["key_url"])
            else None
        )
        sent = await context.bot.send_message(
            chat_id=chat_id,
            text="\n".join(lines),
            reply_markup=kb,
            parse_mode="HTML",
            protect_content=protect,
        )
        if autodel and sent:
            asyncio.create_task(_auto_delete_task(context.bot, chat_id, sent.message_id, delay))
        return

    rec = get_file_record(code)
    if not rec:
        await context.bot.send_message(chat_id=chat_id, text="❌ ফাইলটি খুঁজে পাওয়া যায়নি বা মুছে ফেলা হয়েছে।")
        return

    increment_download(code)
    cap_lines = [
        f"⚡ <b>{esc(bot_title)}</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"📄 <b>FILE:</b> <code>{esc(rec['file_name'])}</code>",
    ]
    if get_setting("show_file_meta", "1") == "1":
        cap_lines.append(f"💾 <b>SIZE:</b> <code>{esc(format_size(rec.get('file_size', 0)))}</code>")

    kbadge = format_key_badge(rec["key_text"], rec.get("key_url", ""))
    if kbadge:
        cap_lines.append(kbadge)

    if rec["caption"]:
        cap_lines.append(f"📝 <b>NOTE:</b> {esc(rec['caption'])}")
    if autodel and show_notice:
        cap_lines.append(f"⏱️ <i>Auto-deletes in {_bn_num(delay)}s</i>")
    if main_ch and get_setting("show_main_footer", "1") == "1":
        cap_lines.append(f"🔰 <b>MAIN:</b> {esc(main_ch)}")

    final_cap = "\n".join(cap_lines)
    ftype = rec["file_type"]
    fid = rec["file_id"]

    if ftype == "document":
        sent = await context.bot.send_document(
            chat_id=chat_id, document=fid, caption=final_cap, parse_mode="HTML", protect_content=protect
        )
    elif ftype == "video":
        sent = await context.bot.send_video(
            chat_id=chat_id, video=fid, caption=final_cap, parse_mode="HTML", protect_content=protect
        )
    elif ftype == "photo":
        sent = await context.bot.send_photo(
            chat_id=chat_id, photo=fid, caption=final_cap, parse_mode="HTML", protect_content=protect
        )
    elif ftype == "audio":
        sent = await context.bot.send_audio(
            chat_id=chat_id, audio=fid, caption=final_cap, parse_mode="HTML", protect_content=protect
        )
    else:
        sent = await context.bot.send_document(
            chat_id=chat_id, document=fid, caption=final_cap, parse_mode="HTML", protect_content=protect
        )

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
            "আগে <b>📣 আপডেট চ্যানেল</b> বাটনে চাপ দিয়ে চ্যানেল লিংক বা <code>@username</code> সেট করুন।",
        )

    bot_user = context.bot.username or "your_bot"
    file_link = f"https://t.me/{bot_user}?start={file_code}"
    post_text = build_dark_style_post(rec, file_link, key_link)

    btns = [[InlineKeyboardButton("📥 DOWNLOAD FILE", url=file_link)]]
    if key_link and is_valid_url(key_link):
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
                return True, f"✅ চ্যানেল পোস্ট আপডেট হয়েছে! (<code>{esc(raw_ch)}</code>)"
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
        return True, f"✅ চ্যানেলে পোস্ট পাবলিশ হয়েছে! (<code>{esc(raw_ch)}</code>)"
    except Exception as exc:
        return (
            False,
            f"❌ চ্যানেলে পোস্ট করা যায়নি (<code>{esc(raw_ch)}</code>)।\n"
            f"বটটিকে ওই চ্যানেলে <b>Admin</b> বানিয়ে <b>Post Messages</b> পারমিশন দিন।\n"
            f"Error: <code>{esc(str(exc))}</code>",
        )


# ==============================================================================
# 10. COMMAND HANDLERS
# ==============================================================================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)

    if is_maintenance() and not is_admin(user.id):
        await update.message.reply_text(get_setting("maintenance_msg"), parse_mode="HTML")
        return

    code = context.args[0].strip() if context.args else ""
    if code:
        context.user_data["pending_code"] = code

    # Enforce channel join check strictly before delivering any file or key
    if get_setting("force_join_enabled", "1") == "1":
        channels_cfg = get_force_channels()
        if not channels_cfg:
            main_ch_fb = get_setting("main_channel", "").strip()
            if main_ch_fb:
                ref_fb, title_fb, url_fb = parse_channel_input(main_ch_fb)
                if ref_fb and url_fb:
                    add_force_channel(ref_fb, title_fb or "🔰 MAIN CHANNEL", url_fb)
                    channels_cfg = get_force_channels()

        if channels_cfg:
            unjoined, fj_errors = await get_unjoined_channels(context.bot, user.id)
            if unjoined:
                err_note = ""
                if fj_errors and is_admin(user.id):
                    err_note = "\n\n⚠️ <b>অ্যাডমিন ডায়াগনস্টিক (চ্যানেল চেক):</b>\n<code>" + esc("\n".join(fj_errors[:5])) + "</code>"
                fj_header = get_setting(
                    "force_join_header",
                    "🔐 <b>Join all required channels below to unlock your file</b>\n━━━━━━━━━━━━━━━━━━━━━━\nAfter joining every channel, tap <b>✅ JOINED / VERIFY</b> below!",
                )
                await update.message.reply_text(
                    fj_header + err_note,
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
    if main_ch and get_setting("show_main_footer", "1") == "1":
        welcome += f"\n\n🔰 <b>MAIN CHANNEL:</b> {esc(main_ch)}"

    channels = get_force_channels()
    default_title = get_setting("force_btn_title", "📢 Channel")
    verify_label = get_setting("verify_btn_text", "✅ JOINED / VERIFY").strip() or "✅ JOINED / VERIFY"
    rows = build_channel_grid_rows(channels, default_title=default_title)

    if not rows and main_ch:
        _, _, main_url = parse_channel_input(main_ch)
        if is_valid_url(main_url):
            rows.append([InlineKeyboardButton("🔰 Main Channel", url=main_url)])

    rows.append([InlineKeyboardButton(verify_label[:40], callback_data="verify:")])

    if is_admin(user.id):
        rows.append([InlineKeyboardButton("👑 অ্যাডমিন কন্ট্রোল প্যানেল", callback_data="p_home")])

    await update.message.reply_text(
        welcome,
        reply_markup=InlineKeyboardMarkup(rows) if rows else None,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


def _render_admin_header_text() -> str:
    u, f, b, d, ch_cnt = get_stats()
    main_ch = get_setting("main_channel", "@DARKCORPORATIONOFC") or "সেট করা নেই"
    upd_ch = get_setting("update_channel", "") or "সেট করা নেই"
    ad_sec = get_setting("auto_delete_seconds", "60")
    return (
        f"👑 <b>{esc(get_setting('bot_title'))} — অ্যাডমিন প্যানেল</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 ইউজার: <code>{_bn_num(u)}</code> | 📁 ফাইল: <code>{_bn_num(f)}</code> | 📦 ব্যাচ: <code>{_bn_num(b)}</code>\n"
        f"📥 ডাউনলোড: <code>{_bn_num(d)}</code> | 📢 ফোর্স চ্যানেল: <code>{_bn_num(ch_cnt)}</code> | ⏱️ ডিলিট: <code>{_bn_num(int(ad_sec or 60))}s</code>\n"
        f"🔰 মেইন চ্যানেল: <code>{esc(main_ch)}</code>\n"
        f"📣 আপডেট চ্যানেল: <code>{esc(upd_ch)}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "📤 যেকোনো ফাইল পাঠান, সাথে সাথেই ডাউনলোড লিংক তৈরি হয়ে যাবে!"
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    if not is_admin(user.id):
        return
    context.user_data["mode"] = None
    await update.message.reply_text(
        _render_admin_header_text(),
        reply_markup=build_admin_panel(),
        parse_mode="HTML",
    )


async def clear_channels_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    remove_force_channel("all")
    await update.message.reply_text("🗑️ সব Force Join চ্যানেল মুছে ফেলা হয়েছে।", reply_markup=build_admin_panel())


# ==============================================================================
# 11. FILE & TEXT HANDLERS (BULK ADD, SINGLE DELETE, KEY, CUSTOMIZE)
# ==============================================================================
async def on_file_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    if not is_admin(user.id):
        if is_maintenance():
            await update.message.reply_text(get_setting("maintenance_msg"), parse_mode="HTML")
        return

    msg = update.message
    fsize = 0
    if msg.document:
        fid = msg.document.file_id
        ftype = "document"
        fname = msg.document.file_name or "Document"
        fsize = msg.document.file_size or 0
    elif msg.video:
        fid = msg.video.file_id
        ftype = "video"
        fname = msg.video.file_name or "Video.mp4"
        fsize = msg.video.file_size or 0
    elif msg.photo:
        fid = msg.photo[-1].file_id
        ftype = "photo"
        fname = "Photo.jpg"
        fsize = msg.photo[-1].file_size or 0
    elif msg.audio:
        fid = msg.audio.file_id
        ftype = "audio"
        fname = msg.audio.file_name or "Audio.mp3"
        fsize = msg.audio.file_size or 0
    else:
        return

    file_code = secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:8]
    save_file_record(file_code, fid, ftype, fname, msg.caption or "", file_size=fsize)

    if context.user_data.get("mode") == "batch_collect":
        blist = context.user_data.setdefault("batch_list", [])
        blist.append(file_code)
        await msg.reply_text(
            f"📦 ব্যাচে যুক্ত হয়েছে (<b>{_bn_num(len(blist))}</b> ফাইল): <code>{esc(fname)}</code>\n"
            "আরও ফাইল পাঠান অথবা শেষ করতে <b>DONE</b> লিখুন।",
            parse_mode="HTML",
        )
        return

    context.user_data["active_file_code"] = file_code
    context.user_data["mode"] = "awaiting_key"

    bot_user = context.bot.username or "your_bot"
    file_link = f"https://t.me/{bot_user}?start={file_code}"

    await msg.reply_text(
        "✅ <b>FILE SAVED & LINK READY!</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 <b>File:</b> <code>{esc(fname)}</code> (<code>{esc(format_size(fsize))}</code>)\n"
        f"🔗 <b>Link:</b> <code>{esc(file_link)}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🗝️ এখন চাইলে Key সেট করতে লিখুন:\n"
        "<code>KEY:- NOKEY</code> অথবা <code>KEY:- YOUR_KEY</code>",
        reply_markup=build_post_action_markup(file_code),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


async def _render_fchannels_view_text() -> tuple[str, InlineKeyboardMarkup]:
    chs = get_force_channels()
    lines = [
        f"📢 <b>ফোর্স জয়েন চ্যানেল ম্যানেজার ({_bn_num(len(chs))}টি চ্যানেল)</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]
    kb_rows: list[list[InlineKeyboardButton]] = []
    if not chs:
        lines.append("বর্তমানে কোনো চ্যানেল যুক্ত নেই।")
    else:
        for idx, c in enumerate(chs, start=1):
            label_ref = c["btn_title"] or c["channel_ref"]
            lines.append(f"{_bn_num(idx)}. <code>{esc(c['channel_ref'])}</code> — <b>{esc(label_ref)}</b>")
            kb_rows.append(
                [InlineKeyboardButton(f"❌ ডিলিট #{_bn_num(idx)}: {label_ref[:24]}", callback_data=f"del_fch:{c['id']}")]
            )
        kb_rows.append([InlineKeyboardButton("🧹 সব চ্যানেল একসাথে ডিলিট করুন", callback_data="del_fch:all")])

    lines.append("━━━━━━━━━━━━━━━━━━━━━━")
    lines.append(
        "⚡ <b>শর্টকাটে ১টি বা ১০টি+ চ্যানেল একসাথে অ্যাড করুন:</b>\n"
        "প্রতি লাইনে ১টি করে চ্যানেল লিংক বা <code>@username</code> নিচে নিচে দিয়ে পাঠান (চাইলে <code>| বাটন নাম</code> দিতে পারেন)।"
    )
    kb_rows.append([InlineKeyboardButton("🏠 অ্যাডমিন প্যানেল", callback_data="p_home")])
    return "\n".join(lines), InlineKeyboardMarkup(kb_rows)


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

    # Quick reply-keyboard shortcuts when idle
    if not mode:
        if text == "👑 অ্যাডমিন প্যানেল":
            await update.message.reply_text(_render_admin_header_text(), reply_markup=build_admin_panel(), parse_mode="HTML")
            return
        if text == "➕ ফোর্স চ্যানেল":
            context.user_data["mode"] = "add_fch"
            f_txt, f_kb = await _render_fchannels_view_text()
            await update.message.reply_text(f_txt, reply_markup=f_kb, parse_mode="HTML", disable_web_page_preview=True)
            return
        if text == "📤 ফাইল আপলোড":
            context.user_data["mode"] = "awaiting_key"
            await update.message.reply_text(
                "📤 <b>যেকোনো ফাইল (APK, ZIP, ভিডিও, ছবি) পাঠান</b>—সাথে সাথেই ডাউনলোড লিংক তৈরি হয়ে যাবে!",
                reply_markup=build_admin_panel(),
                parse_mode="HTML",
            )
            return
        if text == "📊 পরিসংখ্যান":
            u, f, b, d, ch_cnt = get_stats()
            await update.message.reply_text(
                f"📊 <b>বটের পরিসংখ্যান</b>\n━━━━━━━━━━━━━━━━━━━━━━\n"
                f"👥 মোট ইউজার: <code>{_bn_num(u)}</code>\n📁 মোট ফাইল: <code>{_bn_num(f)}</code>\n"
                f"📦 মোট ব্যাচ: <code>{_bn_num(b)}</code>\n📥 মোট ডাউনলোড: <code>{_bn_num(d)}</code>\n"
                f"📢 ফোর্স চ্যানেল: <code>{_bn_num(ch_cnt)}</code>",
                reply_markup=build_admin_panel(),
                parse_mode="HTML",
            )
            return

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
            f"📦 <b>BATCH LINK READY ({_bn_num(len(codes))} FILES)!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔗 <code>{esc(blink)}</code>",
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
            f"✅ <b>Main Channel সেট হয়েছে:</b> <code>{esc(val)}</code>",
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
            f"✅ <b>Update Channel সেট হয়েছে:</b> <code>{esc(val)}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "add_fch":
        lines_in = [ln.strip() for ln in text.splitlines() if ln.strip()]
        added_list: list[str] = []
        failed_list: list[str] = []

        for ln in lines_in:
            chat_ref, btn_title, join_url = parse_channel_input(ln)
            if chat_ref and join_url:
                add_force_channel(chat_ref, btn_title, join_url)
                added_list.append(btn_title or chat_ref)
            else:
                failed_list.append(ln)

        if not added_list:
            await update.message.reply_text(
                "⚠️ সঠিক চ্যানেল লিংক বা <code>@username</code> দিন (প্রতি লাইনে ১টি করে ১০টা চ্যানেল পর্যন্ত একসাথে দিতে পারেন)।",
                reply_markup=build_admin_panel(),
                parse_mode="HTML",
            )
            return

        # Keep add_fch mode ready or return to clean panel with full summary
        context.user_data["mode"] = None
        summary = [
            f"✅ <b>মোট {_bn_num(len(added_list))}টি চ্যানেল সফলভাবে যুক্ত হয়েছে!</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
        ]
        for idx, item in enumerate(added_list, start=1):
            summary.append(f"{_bn_num(idx)}. <code>{esc(item)}</code>")
        if failed_list:
            summary.append("")
            summary.append("⚠️ বাদ পড়েছে:")
            for bad in failed_list[:5]:
                summary.append(f"• <code>{esc(bad)}</code>")
        summary.append("━━━━━━━━━━━━━━━━━━━━━━")
        summary.append("💡 <i>বটটিকে সব চ্যানেলে Admin করলে জয়েন ভেরিফিকেশন একদম নিখুঁত কাজ করবে।</i>")

        await update.message.reply_text(
            "\n".join(summary),
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        return

    if mode == "del_fch":
        ok = remove_force_channel(text)
        context.user_data["mode"] = None
        msg_txt = "🗑️ চ্যানেল রিমুভ হয়েছে।" if ok else "❌ চ্যানেল খুঁজে পাওয়া যায়নি।"
        await update.message.reply_text(msg_txt, reply_markup=build_admin_panel())
        return

    if mode == "del_file":
        tokens = [t.strip() for t in re.split(r"[\s,]+", text) if t.strip()]
        deleted_ok = []
        not_found = []
        for tk in tokens:
            if delete_file_record(tk):
                deleted_ok.append(tk)
            else:
                not_found.append(tk)
        context.user_data["mode"] = None
        parts = []
        if deleted_ok:
            parts.append("🗑️ ডিলিট হয়েছে: " + ", ".join(f"<code>{esc(x)}</code>" for x in deleted_ok))
        if not_found:
            parts.append("❌ পাওয়া যায়নি: " + ", ".join(f"<code>{esc(x)}</code>" for x in not_found))
        await update.message.reply_text(
            "\n".join(parts) or "❌ ফাইল কোড পাওয়া যায়নি।",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "set_adel_sec":
        digits_m = re.search(r"(\d+)", text)
        if not digits_m:
            await update.message.reply_text(
                "⚠️ সঠিক সেকেন্ড সংখ্যা লিখুন (যেমন: <code>30</code>, <code>60</code>, <code>120</code>)।",
                reply_markup=build_admin_panel(),
                parse_mode="HTML",
            )
            return
        sec = max(5, min(86400, int(digits_m.group(1))))
        set_setting("auto_delete_seconds", str(sec))
        context.user_data["mode"] = None
        await update.message.reply_text(
            f"✅ <b>অটো ডিলিট টাইমার আপডেট হয়েছে:</b> <code>{_bn_num(sec)} সেকেন্ড</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "set_verify_txt":
        set_setting("verify_btn_text", text[:45])
        context.user_data["mode"] = None
        await update.message.reply_text(
            f"✅ <b>ভেরিফাই বাটনের লেখা আপডেট হয়েছে:</b> <code>{esc(text[:45])}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "set_title":
        set_setting("bot_title", text)
        context.user_data["mode"] = None
        await update.message.reply_text(
            f"✅ Bot Title আপডেট হয়েছে: <b>{esc(text)}</b>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "set_welcome":
        set_setting("welcome_msg", text)
        context.user_data["mode"] = None
        await update.message.reply_text("✅ ওয়েলকাম মেসেজ আপডেট হয়েছে!", reply_markup=build_admin_panel())
        return

    if mode == "set_fj_header":
        set_setting("force_join_header", text)
        context.user_data["mode"] = None
        await update.message.reply_text(
            "✅ <b>চ্যানেলে জয়েন করার উপরের লেখা আপডেট হয়েছে!</b>\n\nপ্রিভিউ:\n" + text,
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "set_fj_btn":
        set_setting("force_btn_title", text)
        context.user_data["mode"] = None
        await update.message.reply_text(
            f"✅ <b>চ্যানেল বাটনের নাম আপডেট হয়েছে:</b> <code>{esc(text)} ১, {esc(text)} ২...</code>",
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
                await context.bot.send_message(
                    chat_id=uid,
                    text=f"📣 <b>ANNOUNCEMENT</b>\n━━━━━━━━━━━━━━━━━━━━━━\n{esc(text)}",
                    parse_mode="HTML",
                )
                sent += 1
                await asyncio.sleep(0.05)
            except Exception:
                pass
        await update.message.reply_text(
            f"✅ ব্রডকাস্ট সম্পন্ন: <b>{_bn_num(sent)}/{_bn_num(len(users))}</b>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
        return

    if mode == "add_admin":
        context.user_data["mode"] = None
        raw_id = text.lstrip("@").strip()
        target_id = None
        if raw_id.lstrip("-").isdigit():
            target_id = int(raw_id)
        else:
            with _DB_LOCK:
                conn = get_conn()
                cur = conn.cursor()
                cur.execute("SELECT user_id FROM users WHERE LOWER(username) = LOWER(?)", (raw_id,))
                row = cur.fetchone()
                conn.close()
            if row:
                target_id = int(row["user_id"])
        if not target_id:
            await update.message.reply_text(
                "⚠️ সঠিক <b>User ID</b> (যেমন: <code>123456789</code>) অথবা বটে আগে <code>/start</code> করা <code>@username</code> দিন।",
                reply_markup=build_admin_panel(),
                parse_mode="HTML",
            )
            return
        if int(target_id) == int(ADMIN_ID):
            await update.message.reply_text("👑 উনি ইতিমধ্যেই মেইন অ্যাডমিন।", reply_markup=build_admin_panel())
            return
        add_extra_admin(target_id, user.id)
        await update.message.reply_text(
            f"✅ নতুন অ্যাডমিন যুক্ত হয়েছে: <code>{target_id}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )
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
                f"🔗 <b>Key Link:</b> <code>{esc(key_link)}</code>",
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
            f"📦 <b>File:</b> <code>{esc(rec['file_name'])}</code>\n"
            f"{format_key_badge(key_val, parsed_url)}\n"
            f"📥 <b>File Link:</b> <code>{esc(file_link)}</code>\n"
            f"🗝️ <b>Key Link:</b> <code>{esc(key_link)}</code>",
            reply_markup=build_post_action_markup(fcode, key_link),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )


# ==============================================================================
# 12. CALLBACK QUERY HANDLER
# ==============================================================================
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
        if get_setting("force_join_enabled", "1") != "1":
            if code:
                await query.answer("✅ Verified!", show_alert=False)
                try:
                    await query.message.delete()
                except Exception:
                    pass
                await send_item_to_user(context, query.message.chat_id, code)
                context.user_data.pop("pending_code", None)
            else:
                await query.answer("ℹ️ Force Join is currently disabled.", show_alert=True)
            return

        all_channels = get_force_channels()
        if not all_channels:
            main_ch_fb = get_setting("main_channel", "").strip()
            if main_ch_fb:
                ref_fb, title_fb, url_fb = parse_channel_input(main_ch_fb)
                if ref_fb and url_fb:
                    add_force_channel(ref_fb, title_fb or "🔰 MAIN CHANNEL", url_fb)
                    all_channels = get_force_channels()

        if not all_channels:
            if code:
                await query.answer("✅ Verified!", show_alert=False)
                try:
                    await query.message.delete()
                except Exception:
                    pass
                await send_item_to_user(context, query.message.chat_id, code)
                context.user_data.pop("pending_code", None)
            else:
                await query.answer("⚠️ No channels configured yet.", show_alert=True)
            return

        unjoined, fj_errors = await get_unjoined_channels(context.bot, user.id)
        if unjoined:
            missing_names = [
                (c.get("btn_title") or c.get("channel_ref") or "Channel").strip()
                for c in unjoined
            ]
            missing_preview = ", ".join(missing_names[:3])
            if len(missing_names) > 3:
                missing_preview += f" (+{len(missing_names) - 3} more)"

            alert_msg = (
                f"❌ Verification failed! You haven't joined ({len(unjoined)}): {missing_preview}. "
                f"Join all required channels first!"
            )[:195]
            await query.answer(alert_msg, show_alert=True)

            err_note = ""
            if fj_errors and is_admin(user.id):
                err_note = "\n\n⚠️ <b>অ্যাডমিন ডায়াগনস্টিক:</b>\n<code>" + esc("\n".join(fj_errors[:5])) + "</code>"

            missing_bullets = "\n".join(f"• <b>{esc(name)}</b>" for name in missing_names)
            fj_header = get_setting(
                "force_join_header",
                "🔐 <b>Join all required channels below to unlock your file</b>\n━━━━━━━━━━━━━━━━━━━━━━\nAfter joining every channel, tap <b>✅ JOINED / VERIFY</b> below!",
            )
            status_text = (
                f"{fj_header}\n\n"
                f"❌ <b>Not joined yet:</b>\n{missing_bullets}"
                f"{err_note}"
            )
            try:
                await query.message.edit_text(
                    status_text,
                    reply_markup=build_force_join_markup(all_channels, code),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception:
                try:
                    await query.message.edit_reply_markup(reply_markup=build_force_join_markup(all_channels, code))
                except Exception:
                    pass
            return

        await query.answer("✅ All channels verified! Sending your file...", show_alert=False)
        try:
            await query.message.delete()
        except Exception:
            pass
        if code:
            await send_item_to_user(context, query.message.chat_id, code)
            context.user_data.pop("pending_code", None)
        else:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="✅ All channels verified! Click your file link to receive the file.",
            )
        return

    if not is_admin(user.id):
        await query.answer("⛔ শুধুমাত্র অ্যাডমিনের জন্য", show_alert=True)
        return

    if data.startswith("pub:"):
        fcode = data.split(":", 1)[1].strip()
        klink = context.user_data.get("last_key_link", "")
        await query.answer("⏳ চ্যানেলে পোস্ট হচ্ছে...")
        _, status = await post_to_update_channel(context, fcode, klink)
        await query.edit_message_text(status, reply_markup=build_admin_panel(), parse_mode="HTML")
        return

    await query.answer()

    if data == "p_home":
        context.user_data["mode"] = None
        await query.edit_message_text(
            _render_admin_header_text(),
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_upload":
        context.user_data["mode"] = "awaiting_key"
        await query.edit_message_text(
            "📤 <b>যেকোনো ফাইল (APK, ZIP, ভিডিও, ছবি) পাঠান</b>—সাথে সাথেই ডাউনলোড লিংক তৈরি হয়ে যাবে!",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_batch":
        context.user_data["mode"] = "batch_collect"
        context.user_data["batch_list"] = []
        await query.edit_message_text(
            "📦 <b>ব্যাচ মোড চালু হয়েছে!</b>\nএকাধিক ফাইল এক এক করে পাঠান, তারপর <code>DONE</code> লিখুন।",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_files":
        items = get_recent_files(15)
        bot_user = context.bot.username or "your_bot"
        lines = ["📂 <b>সাম্প্রতিক ফাইলসমূহ</b>", "━━━━━━━━━━━━━━━━━━━━━━"]
        if not items:
            lines.append("কোনো ফাইল নেই।")
        else:
            for idx, it in enumerate(items, start=1):
                sz = format_size(it.get("file_size", 0))
                lines.append(
                    f"{_bn_num(idx)}. <code>{esc(it['file_code'])}</code> | <b>{esc(it['file_name'])}</b> (<code>{esc(sz)}</code>, 📥 {_bn_num(it['downloads'])})\n"
                    f"   <code>https://t.me/{bot_user}?start={esc(it['file_code'])}</code>"
                )
        await query.edit_message_text(
            "\n".join(lines),
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )

    elif data == "p_delfile":
        context.user_data["mode"] = "del_file"
        await query.edit_message_text(
            "🗑️ যে ফাইল বা ফাইলগুলো ডিলিট করবেন তার <b>ফাইল কোড</b> লিখুন (একাধিক কোড স্পেস বা কমা দিয়ে দিতে পারেন):",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_tog_fj":
        nv = "0" if get_setting("force_join_enabled", "1") == "1" else "1"
        set_setting("force_join_enabled", nv)
        await query.edit_message_text(
            f"🔐 ফোর্স জয়েন এখন: <b>{'চালু 🟢' if nv == '1' else 'বন্ধ 🔴'}</b>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_fj_header":
        context.user_data["mode"] = "set_fj_header"
        cur_h = get_setting("force_join_header", "")
        await query.edit_message_text(
            "✍️ <b>জয়েন বাটনগুলোর উপরের লেখা পরিবর্তন করুন</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"বর্তমান লেখা:\n{cur_h}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "এখন নতুন লেখাটি পাঠান:",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_fj_btn":
        context.user_data["mode"] = "set_fj_btn"
        cur_b = get_setting("force_btn_title", "📢 চ্যানেল")
        await query.edit_message_text(
            "🔘 <b>চ্যানেল বাটনের নাম পরিবর্তন করুন</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"বর্তমান নাম: <code>{esc(cur_b)}</code>\n"
            "নতুন নাম পাঠান (যেমন: <code>📢 আমাদের চ্যানেল</code> — দিলে বাটনে <b>আমাদের চ্যানেল ১, ২</b> দেখাবে):",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_fchannels":
        context.user_data["mode"] = "add_fch"
        f_txt, f_kb = await _render_fchannels_view_text()
        await query.edit_message_text(f_txt, reply_markup=f_kb, parse_mode="HTML", disable_web_page_preview=True)

    elif data.startswith("del_fch:"):
        ch_id = data.split(":", 1)[1].strip()
        remove_force_channel(ch_id)
        context.user_data["mode"] = "add_fch"
        f_txt, f_kb = await _render_fchannels_view_text()
        notice = "🗑️ সব চ্যানেল ডিলিট করা হয়েছে!\n\n" if ch_id.lower() == "all" else "🗑️ চ্যানেলটি ডিলিট করা হয়েছে!\n\n"
        await query.edit_message_text(notice + f_txt, reply_markup=f_kb, parse_mode="HTML", disable_web_page_preview=True)

    elif data == "p_set_adel_sec":
        context.user_data["mode"] = "set_adel_sec"
        cur_s = get_setting("auto_delete_seconds", "60")
        await query.edit_message_text(
            f"⏳ <b>অটো ডিলিট টাইমার সেট করুন</b> (বর্তমান: <code>{_bn_num(int(cur_s or 60))} সেকেন্ড</code>)\n\n"
            "নতুন সেকেন্ড সংখ্যা লিখুন (যেমন: <code>30</code>, <code>60</code>, <code>120</code>):",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_post_cfg":
        await query.edit_message_text(
            "🎨 <b>ফাইল ও চ্যানেল পোস্ট কাস্টমাইজেশন</b>\n━━━━━━━━━━━━━━━━━━━━━━\n"
            "কোন কোন সেকশন মেসেজে/পোস্টে দেখাবে তা এখান থেকে অন/অফ করুন:",
            reply_markup=build_post_customizer_markup(),
            parse_mode="HTML",
        )

    elif data == "cfg_tog_meta":
        nv = "0" if get_setting("show_file_meta", "1") == "1" else "1"
        set_setting("show_file_meta", nv)
        await query.edit_message_reply_markup(reply_markup=build_post_customizer_markup())

    elif data == "cfg_tog_key":
        nv = "0" if get_setting("show_key_badge", "1") == "1" else "1"
        set_setting("show_key_badge", nv)
        await query.edit_message_reply_markup(reply_markup=build_post_customizer_markup())

    elif data == "cfg_tog_foot":
        nv = "0" if get_setting("show_main_footer", "1") == "1" else "1"
        set_setting("show_main_footer", nv)
        await query.edit_message_reply_markup(reply_markup=build_post_customizer_markup())

    elif data == "cfg_tog_adn":
        nv = "0" if get_setting("auto_delete_notice", "1") == "1" else "1"
        set_setting("auto_delete_notice", nv)
        await query.edit_message_reply_markup(reply_markup=build_post_customizer_markup())

    elif data == "p_set_verify_txt":
        context.user_data["mode"] = "set_verify_txt"
        await query.edit_message_text(
            f"✅ <b>ভেরিফাই বাটনের নতুন লেখা পাঠান</b>\nবর্তমান: <code>{esc(get_setting('verify_btn_text'))}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_admins":
        extras = get_extra_admins()
        lines = [
            "👮 <b>অ্যাডমিন ম্যানেজমেন্ট</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"👑 মেইন অ্যাডমিন: <code>{ADMIN_ID}</code>",
        ]
        kb_rows: list[list[InlineKeyboardButton]] = []
        if not extras:
            lines.append("• অতিরিক্ত কোনো অ্যাডমিন যুক্ত নেই।")
        else:
            for aid in extras:
                lines.append(f"• অতিরিক্ত অ্যাডমিন: <code>{aid}</code>")
                kb_rows.append([InlineKeyboardButton(f"🗑️ অ্যাডমিন সরান: {aid}", callback_data=f"del_adm:{aid}")])
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("➕ নতুন অ্যাডমিন দিতে ইউজারের <b>User ID</b> (যেমন: <code>987654321</code>) বা <code>@username</code> লিখে পাঠান:")
        kb_rows.append([InlineKeyboardButton("🏠 অ্যাডমিন প্যানেল", callback_data="p_home")])
        context.user_data["mode"] = "add_admin"
        await query.edit_message_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(kb_rows),
            parse_mode="HTML",
        )

    elif data.startswith("del_adm:"):
        target_adm = data.split(":", 1)[1].strip()
        if target_adm.isdigit():
            remove_extra_admin(int(target_adm))
        extras = get_extra_admins()
        lines = [
            "🗑️ অ্যাডমিন রিমুভ করা হয়েছে!",
            "",
            "👮 <b>অ্যাডমিন ম্যানেজমেন্ট</b>",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"👑 মেইন অ্যাডমিন: <code>{ADMIN_ID}</code>",
        ]
        kb_rows = []
        if not extras:
            lines.append("• অতিরিক্ত কোনো অ্যাডমিন নেই।")
        else:
            for aid in extras:
                lines.append(f"• অতিরিক্ত অ্যাডমিন: <code>{aid}</code>")
                kb_rows.append([InlineKeyboardButton(f"🗑️ অ্যাডমিন সরান: {aid}", callback_data=f"del_adm:{aid}")])
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("➕ নতুন অ্যাডমিন দিতে <b>User ID</b> বা <code>@username</code> পাঠান:")
        kb_rows.append([InlineKeyboardButton("🏠 অ্যাডমিন প্যানেল", callback_data="p_home")])
        context.user_data["mode"] = "add_admin"
        await query.edit_message_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(kb_rows),
            parse_mode="HTML",
        )

    elif data == "p_main_ch":
        context.user_data["mode"] = "set_main_ch"
        await query.edit_message_text(
            f"🔰 <b>মেইন চ্যানেল সেট করুন</b> (বর্তমান: <code>{esc(get_setting('main_channel'))}</code>)\n\n"
            "চ্যানেল লিংক বা <code>@username</code> পাঠান (যেমন: <code>@DARKCORPORATIONOFC</code>):",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_upd_ch":
        context.user_data["mode"] = "set_upd_ch"
        await query.edit_message_text(
            f"📣 <b>আপডেট চ্যানেল সেট করুন</b> (বর্তমান: <code>{esc(get_setting('update_channel') or 'সেট করা নেই')}</code>)\n\n"
            "যে চ্যানেলে বট অটো-পোস্ট করবে তার লিংক বা <code>@username</code> পাঠান:",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_title":
        context.user_data["mode"] = "set_title"
        await query.edit_message_text("🏷️ বটের নতুন <b>হেডার নাম</b> লিখে পাঠান:", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_welcome":
        context.user_data["mode"] = "set_welcome"
        await query.edit_message_text("📝 নতুন <b>ওয়েলকাম মেসেজ</b> লিখে পাঠান:", reply_markup=build_admin_panel(), parse_mode="HTML")

    elif data == "p_tog_ad":
        nv = "0" if get_setting("auto_delete_enabled", "1") == "1" else "1"
        set_setting("auto_delete_enabled", nv)
        await query.edit_message_text(
            f"⏱️ অটো ডিলিট এখন: <b>{'চালু 🟢' if nv == '1' else 'বন্ধ 🔴'}</b>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_tog_fl":
        nv = "0" if get_setting("forward_lock_enabled", "1") == "1" else "1"
        set_setting("forward_lock_enabled", nv)
        await query.edit_message_text(
            f"🛡️ ফরওয়ার্ড লক এখন: <b>{'চালু 🟢' if nv == '1' else 'বন্ধ 🔴'}</b>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_tog_mt":
        nv = "0" if is_maintenance() else "1"
        set_setting("maintenance_enabled", nv)
        await query.edit_message_text(
            f"🛠️ মেইনটেন্যান্স মোড এখন: <b>{'চালু 🟡' if nv == '1' else 'বন্ধ 🟢'}</b>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_stats":
        u, f, b, d, ch_cnt = get_stats()
        await query.edit_message_text(
            f"📊 <b>বটের পরিসংখ্যান</b>\n━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 মোট ইউজার: <code>{_bn_num(u)}</code>\n📁 মোট ফাইল: <code>{_bn_num(f)}</code>\n"
            f"📦 মোট ব্যাচ: <code>{_bn_num(b)}</code>\n📥 মোট ডাউনলোড: <code>{_bn_num(d)}</code>\n"
            f"📢 ফোর্স চ্যানেল: <code>{_bn_num(ch_cnt)}</code>",
            reply_markup=build_admin_panel(),
            parse_mode="HTML",
        )

    elif data == "p_bcast":
        context.user_data["mode"] = "broadcast"
        await query.edit_message_text("📡 সব ইউজারকে যে মেসেজ পাঠাতে চান তা লিখুন:", reply_markup=build_admin_panel(), parse_mode="HTML")


# ==============================================================================
# 13. MAIN ENTRYPOINT
# ==============================================================================
async def post_init(application: Application):
    await application.bot.set_my_commands(
        [
            BotCommand("start", "Start Bot & Unlock Files"),
            BotCommand("admin", "Admin Control Panel"),
            BotCommand("clearchannels", "Clear All Force Join Channels"),
        ]
    )
    application.create_task(keep_alive_loop(application))


def main():
    init_db()
    start_keep_alive_server()

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("clearchannels", clear_channels_cmd))
    app.add_handler(
        MessageHandler(filters.Document.ALL | filters.VIDEO | filters.PHOTO | filters.AUDIO, on_file_received)
    )
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text_received))
    app.add_handler(CallbackQueryHandler(on_callback))

    logger.info("BOOYAH HUNTERS PREMIUM BOT started cleanly!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()


# ==============================================================================
# 14. EXTENDED CUSTOMIZATION PRESETS, DIAGNOSTICS & ADMIN UTILITIES
# ==============================================================================
PRESET_HEADERS = {
    "booyah": "⚡ <b>𝐁𝐎𝐎𝐘𝐀𝐇 𝐇𝐔𝐍𝐓𝐄𝐑𝐒 • 𝐏𝐑𝐄𝐌𝐈𝐔𝐌 𝐅𝐈𝐋𝐄𝐒</b> ⚡\n━━━━━━━━━━━━━━━━━━━━━━",
    "dark": "🖤 <b>𝐃𝐀𝐑𝐊 𝐂𝐎𝐑𝐏𝐎𝐑𝐀𝐓𝐈𝐎𝐍 • 𝐕𝐀𝐔𝐋𝐓</b> 🖤\n━━━━━━━━━━━━━━━━━━━━━━",
    "vip": "👑 <b>𝐕𝐈𝐏 𝐀𝐂𝐂𝐄𝐒𝐒 • 𝐕𝐄𝐑𝐈𝐅𝐈𝐄𝐃 𝐃𝐑𝐎𝐏</b> 👑\n━━━━━━━━━━━━━━━━━━━━━━",
}


def get_system_health_summary() -> str:
    u, f, b, d, ch_cnt = get_stats()
    fj_on = "ON" if get_setting("force_join_enabled", "1") == "1" else "OFF"
    ad_on = "ON" if get_setting("auto_delete_enabled", "1") == "1" else "OFF"
    fl_on = "ON" if get_setting("forward_lock_enabled", "1") == "1" else "OFF"
    mt_on = "ON" if is_maintenance() else "OFF"
    sec = get_setting("auto_delete_seconds", "60")
    return (
        f"Users={u} | Files={f} | Batches={b} | Downloads={d} | "
        f"ForceChannels={ch_cnt} | FJ={fj_on} | AutoDel={ad_on}({sec}s) | "
        f"FwdLock={fl_on} | Maint={mt_on}"
    )
