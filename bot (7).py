import asyncio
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
DB_NAME = "file_store_bot.db"

RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip()
KEEP_ALIVE_URL = os.getenv("KEEP_ALIVE_URL", "").strip()
KEEP_ALIVE_INTERVAL = int(os.getenv("KEEP_ALIVE_INTERVAL", "600"))

DEFAULT_CHANNEL_ID = os.getenv("DEFAULT_CHANNEL_ID", "").strip()
DEFAULT_KEY_URL = os.getenv("DEFAULT_KEY_URL", "").strip()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# ==========================================
# KEEP-ALIVE SERVER & LOOP
# ==========================================
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"BOOYAH HUNTERS FILE BOT IS LIVE!")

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
        headers={"User-Agent": "BooyahHuntersKeepAlive/1.0"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status


async def keep_alive_loop(app: Application):
    target_url = get_keep_alive_target_url()
    if not target_url:
        logger.info("Keep-alive loop idle (no RENDER_EXTERNAL_URL or KEEP_ALIVE_URL set).")
        return

    interval = max(60, KEEP_ALIVE_INTERVAL)
    logger.info(f"Keep-alive ping enabled for {target_url} every {interval}s")

    while True:
        await asyncio.sleep(interval)
        try:
            status = await asyncio.to_thread(_ping_once, target_url)
            logger.info(f"Keep-alive ping -> {target_url} [{status}]")
        except Exception as exc:
            logger.warning(f"Keep-alive ping failed for {target_url}: {exc}")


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
            target_channel TEXT DEFAULT '',
            channel_msg_id INTEGER,
            uploaded_by INTEGER,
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
        CREATE TABLE IF NOT EXISTS channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_input TEXT UNIQUE NOT NULL,
            title TEXT,
            invite_link TEXT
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

    defaults = {
        "welcome_text": (
            "👑⚡✨ <b>BOOYAH HUNTERS PREMIUM VAULT</b> ✨⚡👑\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            "💎 <b>হাই-স্পিড ফাইল ও কি ডেলিভারি সিস্টেম</b>\n"
            "🔐 নিচের চ্যানেলগুলোতে জয়েন করে <b>✅ I JOINED / VERIFY</b> চাপুন—সাথে সাথেই আপনার ফাইল বা কি পেয়ে যাবেন! 🚀"
        ),
        "force_join_enabled": "1",
        "publish_channel": DEFAULT_CHANNEL_ID,
        "default_key_url": DEFAULT_KEY_URL,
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
    total_users = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM files")
    total_files = cur.fetchone()[0]
    cur.execute("SELECT COALESCE(SUM(downloads), 0) FROM files")
    total_downloads = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM keys_vault")
    total_keys = cur.fetchone()[0]
    conn.close()
    return total_users, total_files, total_downloads, total_keys


def save_file_record(
    file_code: str,
    file_id: str,
    file_type: str,
    file_name: str,
    caption: str,
    uploaded_by: int,
    key_text: str = "NOKEY",
    key_url: str = "",
    target_channel: str = "",
):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO files (
            file_code, file_id, file_type, file_name, caption,
            key_text, key_url, target_channel, uploaded_by
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            file_code,
            file_id,
            file_type,
            file_name,
            caption,
            key_text,
            key_url,
            target_channel,
            uploaded_by,
        ),
    )
    conn.commit()
    conn.close()


def update_file_key_and_channel(
    file_code: str,
    key_text: str,
    key_url: str = "",
    target_channel: str = "",
    channel_msg_id: int | None = None,
):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    if channel_msg_id is not None:
        cur.execute(
            """
            UPDATE files
            SET key_text = ?, key_url = ?, target_channel = ?, channel_msg_id = ?
            WHERE file_code = ?
            """,
            (key_text, key_url, target_channel, channel_msg_id, file_code),
        )
    else:
        cur.execute(
            """
            UPDATE files
            SET key_text = ?, key_url = ?, target_channel = ?
            WHERE file_code = ?
            """,
            (key_text, key_url, target_channel, file_code),
        )
    conn.commit()
    conn.close()


def get_file_record(file_code: str):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT file_code, file_id, file_type, file_name, caption,
               key_text, key_url, target_channel, channel_msg_id, downloads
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
        "target_channel": row[7] or "",
        "channel_msg_id": row[8],
        "downloads": row[9] or 0,
    }


def get_recent_files(limit: int = 8) -> list[dict]:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT file_code, file_name, key_text, downloads, target_channel
        FROM files ORDER BY rowid DESC LIMIT ?
        """,
        (limit,),
    )
    rows = cur.fetchall()
    conn.close()
    return [
        {
            "file_code": r[0],
            "file_name": r[1] or "File",
            "key_text": r[2] or "NOKEY",
            "downloads": r[3] or 0,
            "target_channel": r[4] or "",
        }
        for r in rows
    ]


def delete_file_record(file_code: str) -> bool:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("DELETE FROM files WHERE file_code = ?", (file_code,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


def increment_download(file_code: str):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("UPDATE files SET downloads = downloads + 1 WHERE file_code = ?", (file_code,))
    conn.commit()
    conn.close()


def save_key_link_record(key_code: str, key_value: str, key_url: str = "", note: str = ""):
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


def get_key_link_record(key_code: str):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        "SELECT key_code, key_value, key_url, note FROM keys_vault WHERE key_code = ?",
        (key_code,),
    )
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    return {
        "key_code": row[0],
        "key_value": row[1],
        "key_url": row[2] or "",
        "note": row[3] or "",
    }


def add_force_channel(channel_input: str, title: str = "", invite_link: str = ""):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO channels (channel_input, title, invite_link)
        VALUES (?, ?, ?)
        ON CONFLICT(channel_input) DO UPDATE SET
            title = CASE WHEN excluded.title != '' THEN excluded.title ELSE channels.title END,
            invite_link = CASE WHEN excluded.invite_link != '' THEN excluded.invite_link ELSE channels.invite_link END
        """,
        (channel_input.strip(), title.strip(), invite_link.strip()),
    )
    conn.commit()
    conn.close()


def remove_force_channel(channel_id_or_input: str):
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    if channel_id_or_input.isdigit():
        cur.execute("DELETE FROM channels WHERE id = ?", (int(channel_id_or_input),))
    else:
        cur.execute("DELETE FROM channels WHERE channel_input = ?", (channel_id_or_input.strip(),))
    conn.commit()
    conn.close()


def get_force_channels() -> list[dict]:
    conn = sqlite3.connect(DB_NAME)
    cur = conn.cursor()
    cur.execute("SELECT id, channel_input, title, invite_link FROM channels ORDER BY id ASC")
    rows = cur.fetchall()
    conn.close()
    return [
        {"id": r[0], "channel_input": r[1], "title": r[2] or "", "invite_link": r[3] or ""}
        for r in rows
    ]


# ==========================================
# FORMATTING & PARSING HELPERS
# ==========================================
def is_admin(user_id: int | None) -> bool:
    return bool(user_id and user_id == ADMIN_ID)


def is_valid_http_url(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def parse_key_input(raw_text: str) -> tuple[str | None, str, str]:
    """
    Supports:
      KEY:- NOKEY
      KEY:- MYKEY
      KEY:- MYKEY | Note text
      KEY: Click Here | https://example.com
    Returns (key_value_or_None, optional_key_url, optional_note)
    """
    text = (raw_text or "").strip()
    match = re.match(r"^KEY\s*[:\-]+\s*(.+)$", text, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return None, "", ""

    body = match.group(1).strip()
    if not body:
        return None, "", ""

    key_url = ""
    note = ""

    if "|" in body:
        parts = [p.strip() for p in body.split("|")]
        body = parts[0]
        for extra in parts[1:]:
            if not key_url and is_valid_http_url(extra):
                key_url = extra
            elif extra:
                note = f"{note} | {extra}".strip(" |")
    else:
        url_match = re.search(r"(https?://\S+)$", body)
        if url_match:
            candidate_url = url_match.group(1).strip()
            if is_valid_http_url(candidate_url):
                key_url = candidate_url
                body = body[: url_match.start()].strip()

    if not body and key_url:
        body = "Click Here"

    return (body or "NOKEY"), key_url, note


def format_key_display(key_text: str, key_url: str = "") -> str:
    clean_key = (key_text or "NOKEY").strip()
    if clean_key.upper() == "NOKEY":
        return "🔑 <b>Key:</b> <code>NOKEY</code> ✨ (ফ্রি / কি লাগবে না)"
    if key_url and is_valid_http_url(key_url):
        return f'🔑 <b>Key:</b> <a href="{key_url}">{clean_key}</a> 🔗'
    return f"🔑 <b>Key:</b> <code>{clean_key}</code>"


def build_channel_post_text(record: dict, share_url: str, key_link: str = "") -> str:
    clean_name = record["file_name"]
    clean_key_line = format_key_display(record["key_text"], record.get("key_url", ""))
    extra_caption = (record.get("caption") or "").strip()

    lines = [
        "👑⚡💎 <b>BOOYAH HUNTERS OFFICIAL RELEASE</b> 💎⚡👑",
        "━━━━━━━━━━━━━━━━━━━━━━━",
        f"📦 <b>File:</b> <code>{clean_name}</code>",
        clean_key_line,
        f'📥 <b>File Link:</b> <a href="{share_url}">Get File Now 🚀</a>',
    ]
    if key_link:
        lines.append(f'🗝️ <b>Key Link:</b> <a href="{key_link}">Open Key Link 🔐</a>')
    if extra_caption:
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━")
        lines.append(f"📝 <b>Note:</b> {extra_caption}")
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━")
    lines.append("✨💎 <i>Powered by Booyah Hunters File Bot</i>")
    return "\n".join(lines)


def resolve_channel_chat_id(raw_channel: str):
    val = (raw_channel or "").strip()
    if not val:
        return None
    if val.lstrip("-").isdigit():
        return int(val)
    if not val.startswith("@"):
        return f"@{val}"
    return val


async def check_user_membership(bot, user_id: int) -> list[dict]:
    if get_setting("force_join_enabled", "1") != "1":
        return []

    channels = get_force_channels()
    unjoined = []

    for ch in channels:
        chat_ref = resolve_channel_chat_id(ch["channel_input"])
        if chat_ref is None:
            continue
        try:
            member = await bot.get_chat_member(chat_id=chat_ref, user_id=user_id)
            if member.status in ("left", "kicked"):
                unjoined.append(ch)
        except Exception as exc:
            logger.warning(f"Membership check warning for {ch['channel_input']}: {exc}")
            unjoined.append(ch)

    return unjoined


def build_force_join_keyboard(unjoined: list[dict], pending_code: str = "") -> InlineKeyboardMarkup:
    rows = []
    for idx, ch in enumerate(unjoined, start=1):
        btn_text = ch["title"] or f"💖⚡ JOIN CHANNEL #{idx} ✨"
        url = ch["invite_link"]
        if not url and ch["channel_input"].startswith("@"):
            url = f"https://t.me/{ch['channel_input'].lstrip('@')}"
        elif not url and not ch["channel_input"].lstrip("-").isdigit():
            url = f"https://t.me/{ch['channel_input']}"

        if url and is_valid_http_url(url):
            rows.append([InlineKeyboardButton(btn_text, url=url)])
        else:
            rows.append([InlineKeyboardButton(btn_text, callback_data="noop_channel")])

    verify_cb = f"verify_join:{pending_code}" if pending_code else "verify_join:"
    rows.append([InlineKeyboardButton("✅ I JOINED / VERIFY", callback_data=verify_cb)])
    return InlineKeyboardMarkup(rows)


def build_admin_keyboard() -> InlineKeyboardMarkup:
    force_state = "ON 🟢" if get_setting("force_join_enabled", "1") == "1" else "OFF 🔴"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📤 ফাইল আপলোড", callback_data="adm_upload"),
                InlineKeyboardButton("🗝️ কি লিংক জেনারেটর", callback_data="adm_gen_key"),
            ],
            [
                InlineKeyboardButton("📂 ফাইল ম্যানেজার", callback_data="adm_files"),
                InlineKeyboardButton("📊 স্ট্যাটাস রিপোর্ট", callback_data="adm_stats"),
            ],
            [
                InlineKeyboardButton("📢 ফোর্স জয়েন", callback_data="adm_channels"),
                InlineKeyboardButton("📣 পোস্ট চ্যানেল", callback_data="adm_pub_channel"),
            ],
            [
                InlineKeyboardButton(f"🔐 ফোর্স জয়েন: {force_state}", callback_data="adm_toggle_force"),
                InlineKeyboardButton("🔗 ডিফল্ট কি URL", callback_data="adm_def_key_url"),
            ],
            [
                InlineKeyboardButton("✏️ ওয়েলকাম মেসেজ", callback_data="adm_welcome"),
                InlineKeyboardButton("📡 ব্রডকাস্ট", callback_data="adm_broadcast"),
            ],
        ]
    )


def build_key_stage_keyboard(file_code: str, key_link: str = "") -> InlineKeyboardMarkup:
    pub_channel = get_setting("publish_channel", "").strip() or "Set Channel"
    rows = [
        [InlineKeyboardButton("• cancel", callback_data=f"cancel_key:{file_code}")],
        [
            InlineKeyboardButton(
                f"📺 UPDATE CHANNEL ({pub_channel})",
                callback_data=f"update_channel:{file_code}",
            )
        ],
    ]
    if key_link:
        rows.append([InlineKeyboardButton("🗝️ Key Link কপি/ওপেন করুন", url=key_link)])
    return InlineKeyboardMarkup(rows)


# ==========================================
# DELIVERY & CHANNEL PUBLISH LOGIC
# ==========================================
async def deliver_payload_by_code(context: ContextTypes.DEFAULT_TYPE, chat_id: int, code: str):
    if code.startswith("key_"):
        krec = get_key_link_record(code)
        if not krec:
            await context.bot.send_message(
                chat_id=chat_id,
                text="❌ <b>দুঃখিত!</b> এই Key Link টি পাওয়া যায়নি বা মেয়াদ শেষ হয়েছে।",
                parse_mode="HTML",
            )
            return

        lines = [
            "👑🗝️✨ <b>BOOYAH HUNTERS KEY VAULT</b> ✨🗝️👑",
            "━━━━━━━━━━━━━━━━━━━━━━━",
            f"🔑 <b>Key:</b> <code>{krec['key_value']}</code>",
        ]
        if krec.get("note"):
            lines.append(f"📝 <b>Note:</b> {krec['note']}")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("⚡ <i>কপি করে ব্যবহার করুন!</i>")

        kb = None
        if krec.get("key_url") and is_valid_http_url(krec["key_url"]):
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("🌐 Extra Key Link", url=krec["key_url"])]])

        await context.bot.send_message(
            chat_id=chat_id,
            text="\n".join(lines),
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    record = get_file_record(code)
    if not record:
        await context.bot.send_message(
            chat_id=chat_id,
            text="❌ <b>দুঃখিত!</b> এই ফাইল কোডটি খুঁজে পাওয়া যায়নি বা মুছে ফেলা হয়েছে।",
            parse_mode="HTML",
        )
        return

    increment_download(code)
    key_line = format_key_display(record["key_text"], record.get("key_url", ""))
    caption_parts = [
        "👑⚡💎 <b>BOOYAH HUNTERS FILE</b> 💎⚡👑",
        "━━━━━━━━━━━━━━━━━━━━━━━",
        f"📄 <b>File:</b> <code>{record['file_name']}</code>",
        key_line,
    ]
    if record["caption"]:
        caption_parts.append(f"📝 <b>Info:</b> {record['caption']}")
    caption_parts.append("━━━━━━━━━━━━━━━━━━━━━━━")
    caption_parts.append("🔥✨ <i>Enjoy & Stay Tuned!</i>")
    final_caption = "\n".join(caption_parts)

    ftype = record["file_type"]
    fid = record["file_id"]

    if ftype == "document":
        await context.bot.send_document(
            chat_id=chat_id, document=fid, caption=final_caption, parse_mode="HTML"
        )
    elif ftype == "video":
        await context.bot.send_video(
            chat_id=chat_id, video=fid, caption=final_caption, parse_mode="HTML"
        )
    elif ftype == "photo":
        await context.bot.send_photo(
            chat_id=chat_id, photo=fid, caption=final_caption, parse_mode="HTML"
        )
    elif ftype == "audio":
        await context.bot.send_audio(
            chat_id=chat_id, audio=fid, caption=final_caption, parse_mode="HTML"
        )
    else:
        await context.bot.send_document(
            chat_id=chat_id, document=fid, caption=final_caption, parse_mode="HTML"
        )


async def publish_file_to_channel(
    context: ContextTypes.DEFAULT_TYPE,
    file_code: str,
    override_channel: str = "",
    key_link: str = "",
) -> tuple[bool, str]:
    record = get_file_record(file_code)
    if not record:
        return False, "❌ ফাইল রেকর্ড পাওয়া যায়নি।"

    raw_ch = (override_channel or record.get("target_channel") or get_setting("publish_channel", "")).strip()
    chat_ref = resolve_channel_chat_id(raw_ch)
    if chat_ref is None:
        return (
            False,
            "⚠️ <b>পোস্ট চ্যানেল সেট করা নেই!</b>\n"
            "আগে <b>📣 পোস্ট চ্যানেল</b> বাটন বা <code>/setchannel @YourChannel</code> দিয়ে চ্যানেল সেট করুন।",
        )

    bot_username = context.bot.username or "your_bot"
    share_url = f"https://t.me/{bot_username}?start={file_code}"
    post_text = build_channel_post_text(record, share_url, key_link=key_link)

    btn_rows = [[InlineKeyboardButton("📥 Download File 🚀", url=share_url)]]
    if key_link:
        btn_rows.append([InlineKeyboardButton("🗝️ Get Key Link 🔐", url=key_link)])
    reply_markup = InlineKeyboardMarkup(btn_rows)

    try:
        existing_msg_id = record.get("channel_msg_id")
        existing_ch = record.get("target_channel")

        if existing_msg_id and existing_ch == raw_ch:
            try:
                await context.bot.edit_message_text(
                    chat_id=chat_ref,
                    message_id=int(existing_msg_id),
                    text=post_text,
                    parse_mode="HTML",
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
                update_file_key_and_channel(
                    file_code=file_code,
                    key_text=record["key_text"],
                    key_url=record.get("key_url", ""),
                    target_channel=raw_ch,
                    channel_msg_id=int(existing_msg_id),
                )
                return True, f"✅✨ চ্যানেল পোস্ট সফলভাবে আপডেট হয়েছে! (<code>{raw_ch}</code>)"
            except Exception:
                pass

        sent = await context.bot.send_message(
            chat_id=chat_ref,
            text=post_text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        update_file_key_and_channel(
            file_code=file_code,
            key_text=record["key_text"],
            key_url=record.get("key_url", ""),
            target_channel=raw_ch,
            channel_msg_id=sent.message_id,
        )
        return True, f"✅✨ চ্যানেলে পোস্ট সফলভাবে পাবলিশ হয়েছে! (<code>{raw_ch}</code>)"
    except Exception as exc:
        logger.error(f"Channel publish failed ({raw_ch}): {exc}")
        return (
            False,
            f"❌ চ্যানেলে পোস্ট করা যায়নি (<code>{raw_ch}</code>)।\n"
            f"বট কি ওই চ্যানেলে <b>Admin</b> এবং <b>Post Messages / Edit Messages</b> পারমিশন পেয়েছে?\n"
            f"<code>{exc}</code>",
        )


# ==========================================
# COMMAND HANDLERS
# ==========================================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)

    args = context.args or []
    pending_code = args[0].strip() if args else ""

    if pending_code:
        context.user_data["pending_file_code"] = pending_code

    unjoined = await check_user_membership(context.bot, user.id)
    if unjoined:
        kb = build_force_join_keyboard(unjoined, pending_code)
        await update.message.reply_text(
            "🔐✨💎 <b>ফাইল/কি আনলক করতে চ্যানেলে জয়েন করুন</b> 💎✨🔐\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            "নিচের চ্যানেলগুলোতে জয়েন করে <b>✅ I JOINED / VERIFY</b> চাপুন—সাথে সাথেই পেয়ে যাবেন! 🚀",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    if pending_code:
        await deliver_payload_by_code(context, update.effective_chat.id, pending_code)
        context.user_data.pop("pending_file_code", None)
        return

    welcome_text = get_setting("welcome_text")
    buttons = []
    for idx, ch in enumerate(get_force_channels(), start=1):
        label = ch["title"] or f"💖⚡ JOIN CHANNEL #{idx} ✨"
        url = ch["invite_link"]
        if not url and ch["channel_input"].startswith("@"):
            url = f"https://t.me/{ch['channel_input'].lstrip('@')}"
        if url and is_valid_http_url(url):
            buttons.append([InlineKeyboardButton(label, url=url)])

    buttons.append([InlineKeyboardButton("✅ I JOINED / VERIFY", callback_data="verify_join:")])
    if is_admin(user.id):
        buttons.append([InlineKeyboardButton("👑 অ্যাডমিন কন্ট্রোল প্যানেল", callback_data="adm_home")])

    await update.message.reply_text(
        welcome_text,
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="HTML",
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    if not is_admin(user.id):
        await update.message.reply_text("⛔ শুধুমাত্র অ্যাডমিন এই কমান্ড ব্যবহার করতে পারবেন।")
        return

    total_users, total_files, total_downloads, total_keys = get_stats()
    pub_ch = get_setting("publish_channel", "").strip() or "Set করা নেই"

    text = (
        "👑⚡💎 <b>BOOYAH HUNTERS ADMIN PANEL</b> 💎⚡👑\n"
        "━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 <b>Total Users:</b> <code>{total_users}</code>   |   📁 <b>Files:</b> <code>{total_files}</code>\n"
        f"📥 <b>Downloads:</b> <code>{total_downloads}</code>   |   🗝️ <b>Key Links:</b> <code>{total_keys}</code>\n"
        f"📺 <b>Publish Channel:</b> <code>{pub_ch}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━\n"
        "📤 যেকোনো <b>APK, ZIP, Document, Video, Photo</b> পাঠান অথবা নিচের প্যানেল ব্যবহার করুন।"
    )
    await update.message.reply_text(text, reply_markup=build_admin_keyboard(), parse_mode="HTML")


async def setchannel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        current = get_setting("publish_channel", "").strip() or "Set করা নেই"
        await update.message.reply_text(
            f"📺 বর্তমান পোস্ট চ্যানেল: <code>{current}</code>\n"
            "ব্যবহার: <code>/setchannel @channel_username</code> অথবা <code>/setchannel -1001234567890</code>",
            parse_mode="HTML",
        )
        return

    ch_val = " ".join(context.args).strip()
    set_setting("publish_channel", ch_val)
    await update.message.reply_text(
        f"✅ পোস্ট চ্যানেল সেট করা হয়েছে: <code>{ch_val}</code>",
        parse_mode="HTML",
    )


async def addchannel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text(
            "ব্যবহার: <code>/addchannel @channel_username | Button Title | https://t.me/...</code>",
            parse_mode="HTML",
        )
        return

    raw = " ".join(context.args)
    parts = [p.strip() for p in raw.split("|")]
    ch_input = parts[0]
    title = parts[1] if len(parts) > 1 else ""
    link = parts[2] if len(parts) > 2 else ""
    add_force_channel(ch_input, title, link)
    await update.message.reply_text(
        f"✅ ফোর্স জয়েন চ্যানেল যুক্ত হয়েছে: <code>{ch_input}</code>",
        parse_mode="HTML",
    )


async def delchannel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("ব্যবহার: <code>/delchannel @channel বা ID</code>", parse_mode="HTML")
        return
    remove_force_channel(" ".join(context.args).strip())
    await update.message.reply_text("🗑️ চ্যানেল রিমুভ করা হয়েছে।")


# ==========================================
# FILE UPLOAD & KEY / CHANNEL HANDLERS
# ==========================================
async def handle_uploaded_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    if not is_admin(user.id):
        return

    msg = update.message
    file_id = ""
    file_type = ""
    file_name = "File"

    if msg.document:
        file_id = msg.document.file_id
        file_type = "document"
        file_name = msg.document.file_name or "Document"
    elif msg.video:
        file_id = msg.video.file_id
        file_type = "video"
        file_name = msg.video.file_name or "Video.mp4"
    elif msg.photo:
        file_id = msg.photo[-1].file_id
        file_type = "photo"
        file_name = "Photo.jpg"
    elif msg.audio:
        file_id = msg.audio.file_id
        file_type = "audio"
        file_name = msg.audio.file_name or "Audio.mp3"
    else:
        return

    file_code = secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:8]
    caption = msg.caption or ""
    pub_ch = get_setting("publish_channel", "").strip()

    save_file_record(
        file_code=file_code,
        file_id=file_id,
        file_type=file_type,
        file_name=file_name,
        caption=caption,
        uploaded_by=user.id,
        key_text="NOKEY",
        key_url=get_setting("default_key_url", "").strip(),
        target_channel=pub_ch,
    )

    context.user_data["active_file_code"] = file_code
    context.user_data["admin_mode"] = "awaiting_key"

    bot_username = context.bot.username or "your_bot"
    share_link = f"https://t.me/{bot_username}?start={file_code}"

    await msg.reply_text(
        "✅✨💎 <b>ফাইল সফলভাবে সংরক্ষিত হয়েছে!</b> 💎✨✅\n"
        "━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 <b>File:</b> <code>{file_name}</code>\n"
        f"🆔 <b>Code:</b> <code>{file_code}</code>\n"
        f"🔗 <b>File Link:</b> <code>{share_link}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🗝️ এখন যেকোনো Key পাঠান (লিখে বা কপি করে):\n"
        "• <code>KEY:- NOKEY</code>\n"
        "• <code>KEY:- YOUR_KEY_HERE</code>\n"
        "• <code>KEY:- YOUR_KEY | নোট</code>\n"
        "অথবা সরাসরি শুধু Key টেক্সট লিখলেও সেট হয়ে যাবে!",
        reply_markup=build_key_stage_keyboard(file_code),
        parse_mode="HTML",
    )


async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    if not is_admin(user.id) or not update.message or not update.message.text:
        return

    text = update.message.text.strip()
    admin_mode = context.user_data.get("admin_mode", "")

    if admin_mode == "set_welcome":
        set_setting("welcome_text", text)
        context.user_data["admin_mode"] = None
        await update.message.reply_text(
            "✅ নতুন ওয়েলকাম মেসেজ সেভ করা হয়েছে!",
            reply_markup=build_admin_keyboard(),
        )
        return

    if admin_mode == "set_pub_channel":
        set_setting("publish_channel", text)
        context.user_data["admin_mode"] = None
        active_code = context.user_data.get("active_file_code")
        if active_code:
            rec = get_file_record(active_code)
            if rec:
                update_file_key_and_channel(
                    file_code=active_code,
                    key_text=rec["key_text"],
                    key_url=rec.get("key_url", ""),
                    target_channel=text,
                )
        await update.message.reply_text(
            f"✅ পোস্ট চ্যানেল সেট হয়েছে: <code>{text}</code>",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )
        return

    if admin_mode == "set_def_key_url":
        set_setting("default_key_url", text if is_valid_http_url(text) else "")
        context.user_data["admin_mode"] = None
        await update.message.reply_text(
            f"✅ ডিফল্ট Key URL সেট হয়েছে: <code>{text}</code>",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )
        return

    if admin_mode == "add_force_ch":
        parts = [p.strip() for p in text.split("|")]
        ch_input = parts[0]
        title = parts[1] if len(parts) > 1 else ""
        link = parts[2] if len(parts) > 2 else ""
        add_force_channel(ch_input, title, link)
        context.user_data["admin_mode"] = None
        await update.message.reply_text(
            f"✅ ফোর্স জয়েন চ্যানেল যুক্ত হয়েছে: <code>{ch_input}</code>",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )
        return

    if admin_mode == "delete_file":
        context.user_data["admin_mode"] = None
        removed = delete_file_record(text)
        msg_out = f"🗑️ ফাইল কোড <code>{text}</code> মুছে ফেলা হয়েছে।" if removed else "❌ এই কোডের কোনো ফাইল পাওয়া যায়নি।"
        await update.message.reply_text(msg_out, reply_markup=build_admin_keyboard(), parse_mode="HTML")
        return

    if admin_mode == "gen_key_link":
        context.user_data["admin_mode"] = None
        parsed_key, parsed_url, note = parse_key_input(text)
        key_val = parsed_key if parsed_key is not None else text
        extra_url = parsed_url or get_setting("default_key_url", "").strip()
        key_code = "key_" + secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:7]
        save_key_link_record(key_code, key_val, extra_url, note)
        bot_username = context.bot.username or "your_bot"
        key_share_link = f"https://t.me/{bot_username}?start={key_code}"
        await update.message.reply_text(
            "🗝️✨💎 <b>নতুন Key Link তৈরি হয়েছে!</b> 💎✨🗝️\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔑 <b>Key:</b> <code>{key_val}</code>\n"
            f"🔗 <b>Key Link:</b> <code>{key_share_link}</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            "এই লিংকটি শেয়ার করলে ইউজার ফাইল লিংকের মতোই Key পেয়ে যাবে!",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )
        return

    if admin_mode == "broadcast":
        context.user_data["admin_mode"] = None
        users = get_all_users()
        sent_count = 0
        await update.message.reply_text(f"📡 {len(users)} জন ইউজারকে ব্রডকাস্ট পাঠানো শুরু হচ্ছে...")
        for uid in users:
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text=f"📣✨💎 <b>ANNOUNCEMENT</b> 💎✨📣\n━━━━━━━━━━━━━━━━━━━━━━━\n{text}",
                    parse_mode="HTML",
                )
                sent_count += 1
                await asyncio.sleep(0.05)
            except Exception:
                pass
        await update.message.reply_text(
            f"✅ ব্রডকাস্ট সম্পন্ন! মোট <b>{sent_count}/{len(users)}</b> জন পেয়েছেন।",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )
        return

    # Handle KEY:- ... OR plain key text when awaiting_key or active file exists
    parsed_key, parsed_url, note = parse_key_input(text)
    effective_key = None
    effective_url = ""

    if parsed_key is not None:
        effective_key = parsed_key
        effective_url = parsed_url
    elif admin_mode == "awaiting_key" and context.user_data.get("active_file_code"):
        effective_key = text
        effective_url = ""

    if effective_key is not None:
        file_code = context.user_data.get("active_file_code")
        if not file_code:
            await update.message.reply_text(
                "⚠️ আগে একটি ফাইল আপলোড করুন, তারপর Key বা <code>KEY:- ...</code> পাঠান।",
                parse_mode="HTML",
            )
            return

        record = get_file_record(file_code)
        if not record:
            await update.message.reply_text("❌ অ্যাক্টিভ ফাইল খুঁজে পাওয়া যায়নি। নতুন করে ফাইল পাঠান।")
            return

        wait_msg = await update.message.reply_text(
            "⏳ <b>Please wait...</b>",
            reply_markup=build_key_stage_keyboard(file_code),
            parse_mode="HTML",
        )

        final_url = effective_url or record.get("key_url") or get_setting("default_key_url", "").strip()
        target_ch = record.get("target_channel") or get_setting("publish_channel", "").strip()
        merged_caption = record.get("caption") or note

        conn = sqlite3.connect(DB_NAME)
        cur = conn.cursor()
        cur.execute("UPDATE files SET caption = ? WHERE file_code = ?", (merged_caption, file_code))
        conn.commit()
        conn.close()

        update_file_key_and_channel(
            file_code=file_code,
            key_text=effective_key,
            key_url=final_url,
            target_channel=target_ch,
        )

        # Auto-create a shareable Key Link just like a file link
        key_code = "key_" + secrets.token_urlsafe(4).replace("-", "").replace("_", "")[:6]
        save_key_link_record(key_code, effective_key, final_url, f"File: {record['file_name']}")
        bot_username = context.bot.username or "your_bot"
        key_share_link = f"https://t.me/{bot_username}?start={key_code}"
        context.user_data["last_key_link"] = key_share_link

        key_summary = format_key_display(effective_key, final_url)
        await wait_msg.edit_text(
            f"✅✨ <b>Key & Link Ready!</b> ✨✅\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>File:</b> <code>{record['file_name']}</code>\n"
            f"{key_summary}\n"
            f"🗝️ <b>Key Link:</b> <code>{key_share_link}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"চ্যানেলে পোস্ট পাঠাতে বা আপডেট করতে নিচের <b>UPDATE CHANNEL</b> বাটনে চাপ দিন।",
            reply_markup=build_key_stage_keyboard(file_code, key_share_link),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        return


# ==========================================
# CALLBACK QUERY HANDLER
# ==========================================
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    register_user(user)
    data = query.data or ""

    if data == "noop_channel":
        await query.answer("চ্যানেল লিংক সেট করা নেই। অ্যাডমিনের সাথে যোগাযোগ করুন।", show_alert=False)
        return

    if data.startswith("verify_join:"):
        pending_code = data.split(":", 1)[1].strip() or context.user_data.get("pending_file_code", "")
        unjoined = await check_user_membership(context.bot, user.id)
        if unjoined:
            await query.answer("❌ আপনি এখনো সব চ্যানেলে জয়েন করেননি!", show_alert=True)
            kb = build_force_join_keyboard(unjoined, pending_code)
            try:
                await query.message.edit_reply_markup(reply_markup=kb)
            except Exception:
                pass
            return

        await query.answer("✅ ভেরিফিকেশন সফল হয়েছে!", show_alert=False)
        try:
            await query.message.delete()
        except Exception:
            pass

        if pending_code:
            await deliver_payload_by_code(context, query.message.chat_id, pending_code)
            context.user_data.pop("pending_file_code", None)
        else:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="🎉✨💎 <b>ভেরিফিকেশন সম্পন্ন!</b> এখন আপনার ফাইল বা কি লিংকে ক্লিক করুন।",
                parse_mode="HTML",
            )
        return

    if data.startswith("cancel_key:"):
        if not is_admin(user.id):
            await query.answer("⛔ অনুমোদিত নয়।", show_alert=True)
            return
        context.user_data["admin_mode"] = None
        await query.answer("❌ বাতিল করা হয়েছে।", show_alert=False)
        await query.edit_message_text(
            "🛑 <b>Key / Channel আপডেট প্রসেস বাতিল করা হয়েছে।</b>",
            parse_mode="HTML",
        )
        return

    if data.startswith("update_channel:"):
        if not is_admin(user.id):
            await query.answer("⛔ অনুমোদিত নয়।", show_alert=True)
            return
        file_code = data.split(":", 1)[1].strip()
        key_link = context.user_data.get("last_key_link", "")
        await query.answer("⏳ চ্যানেল আপডেট হচ্ছে...", show_alert=False)
        await query.edit_message_text("⏳ <b>Please wait... Updating channel...</b>", parse_mode="HTML")

        ok, status_msg = await publish_file_to_channel(context, file_code, key_link=key_link)
        await query.edit_message_text(
            status_msg,
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )
        return

    if not is_admin(user.id):
        await query.answer("⛔ শুধুমাত্র অ্যাডমিন ব্যবহার করতে পারবেন।", show_alert=True)
        return

    await query.answer()

    if data == "adm_home":
        total_users, total_files, total_downloads, total_keys = get_stats()
        pub_ch = get_setting("publish_channel", "").strip() or "Set করা নেই"
        await query.edit_message_text(
            "👑⚡💎 <b>BOOYAH HUNTERS ADMIN PANEL</b> 💎⚡👑\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 <b>Total Users:</b> <code>{total_users}</code>   |   📁 <b>Files:</b> <code>{total_files}</code>\n"
            f"📥 <b>Downloads:</b> <code>{total_downloads}</code>   |   🗝️ <b>Key Links:</b> <code>{total_keys}</code>\n"
            f"📺 <b>Publish Channel:</b> <code>{pub_ch}</code>",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_upload":
        context.user_data["admin_mode"] = "awaiting_key"
        await query.edit_message_text(
            "📤✨💎 <b>নতুন ফাইল আপলোড</b> 💎✨📤\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            "যেকোনো <b>APK, ZIP, Document, Video, Photo</b> সরাসরি এই চ্যাটে পাঠান।\n"
            "তারপর যেকোনো Key বা <code>KEY:- NOKEY</code> লিখে <b>UPDATE CHANNEL</b> চাপুন।",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_gen_key":
        context.user_data["admin_mode"] = "gen_key_link"
        await query.edit_message_text(
            "🗝️✨💎 <b>Key Link জেনারেটর</b> 💎✨🗝️\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            "যে Key-এর জন্য ফাইল লিংকের মতো Key Link বানাতে চান তা লিখে পাঠান:\n"
            "• উদাহরণ: <code>VIP-KEY-999</code> অথবা <code>KEY:- FREE-KEY | নোট</code>",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_files":
        recent = get_recent_files(8)
        lines = ["📂✨💎 <b>সাম্প্রতিক ফাইল তালিকা</b> 💎✨📂", "━━━━━━━━━━━━━━━━━━━━━━━"]
        if not recent:
            lines.append("কোনো ফাইল সেভ করা নেই।")
        else:
            for item in recent:
                lines.append(
                    f"• <code>{item['file_code']}</code> | <b>{item['file_name']}</b> | Key: <code>{item['key_text']}</code> | 📥 {item['downloads']}"
                )
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("কোনো ফাইল ডিলিট করতে কোড পাঠান (বা Cancel করুন):")
        context.user_data["admin_mode"] = "delete_file"
        await query.edit_message_text(
            "\n".join(lines),
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_stats":
        total_users, total_files, total_downloads, total_keys = get_stats()
        pub_ch = get_setting("publish_channel", "").strip() or "Set করা নেই"
        await query.edit_message_text(
            "📊✨💎 <b>বট স্ট্যাটাস রিপোর্ট</b> 💎✨📊\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 <b>মোট ইউজার:</b> <code>{total_users}</code>\n"
            f"📁 <b>মোট ফাইল:</b> <code>{total_files}</code>\n"
            f"📥 <b>মোট ডাউনলোড:</b> <code>{total_downloads}</code>\n"
            f"🗝️ <b>মোট Key Links:</b> <code>{total_keys}</code>\n"
            f"📺 <b>পোস্ট চ্যানেল:</b> <code>{pub_ch}</code>",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_toggle_force":
        cur_val = get_setting("force_join_enabled", "1")
        new_val = "0" if cur_val == "1" else "1"
        set_setting("force_join_enabled", new_val)
        state_label = "চালু (ON 🟢)" if new_val == "1" else "বন্ধ (OFF 🔴)"
        await query.edit_message_text(
            f"🔐 ফোর্স জয়েন ভেরিফিকেশন এখন <b>{state_label}</b> করা হয়েছে।",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_def_key_url":
        current = get_setting("default_key_url", "").strip() or "Set করা নেই"
        context.user_data["admin_mode"] = "set_def_key_url"
        await query.edit_message_text(
            f"🔗✨ <b>ডিফল্ট Key URL সেট করুন</b> ✨🔗\n"
            f"বর্তমান URL: <code>{current}</code>\n\n"
            "নতুন <code>https://...</code> লিংক লিখে পাঠান:",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_channels":
        chs = get_force_channels()
        lines = ["📢✨💎 <b>ফোর্স জয়েন চ্যানেল তালিকা</b> 💎✨📢", "━━━━━━━━━━━━━━━━━━━━━━━"]
        if not chs:
            lines.append("কোনো চ্যানেল যোগ করা হয়নি।")
        else:
            for c in chs:
                lines.append(f"• ID: <code>{c['id']}</code> | <code>{c['channel_input']}</code> ({c['title'] or 'No title'})")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("নতুন চ্যানেল যোগ করতে পাঠান:\n<code>@channel | Button Name | https://t.me/...</code>")
        context.user_data["admin_mode"] = "add_force_ch"
        await query.edit_message_text(
            "\n".join(lines),
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_pub_channel":
        current = get_setting("publish_channel", "").strip() or "Set করা নেই"
        context.user_data["admin_mode"] = "set_pub_channel"
        await query.edit_message_text(
            "📺✨💎 <b>পোস্ট চ্যানেল সেট করুন</b> 💎✨📺\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"বর্তমান চ্যানেল: <code>{current}</code>\n\n"
            "নতুন চ্যানেলের <code>@username</code> অথবা <code>-100...</code> ID লিখে পাঠান:",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_welcome":
        context.user_data["admin_mode"] = "set_welcome"
        await query.edit_message_text(
            "✏️✨💎 <b>নতুন ওয়েলকাম মেসেজ লিখুন</b> 💎✨✏️\n"
            "HTML ট্যাগ (যেমন <code>&lt;b&gt;</code>, <code>&lt;code&gt;</code>) ব্যবহার করতে পারেন:",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )

    elif data == "adm_broadcast":
        context.user_data["admin_mode"] = "broadcast"
        await query.edit_message_text(
            "📡✨💎 <b>ব্রডকাস্ট মেসেজ পাঠান</b> 💎✨📡\n"
            "সব ইউজারকে যে মেসেজ পাঠাতে চান তা লিখে পাঠান:",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML",
        )


# ==========================================
# APPLICATION LIFECYCLE & MAIN
# ==========================================
async def post_init(application: Application):
    await application.bot.set_my_commands(
        [
            BotCommand("start", "বট চালু করুন বা ফাইল/কি নিন"),
            BotCommand("admin", "অ্যাডমিন কন্ট্রোল প্যানেল"),
            BotCommand("setchannel", "পোস্ট চ্যানেল সেট করুন"),
            BotCommand("addchannel", "ফোর্স জয়েন চ্যানেল যুক্ত করুন"),
            BotCommand("delchannel", "ফোর্স জয়েন চ্যানেল মুছুন"),
        ]
    )
    application.create_task(keep_alive_loop(application))


def main():
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        raise RuntimeError("BOT_TOKEN missing!")

    init_db()
    start_keep_alive_server()

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("setchannel", setchannel_cmd))
    app.add_handler(CommandHandler("addchannel", addchannel_cmd))
    app.add_handler(CommandHandler("delchannel", delchannel_cmd))

    app.add_handler(
        MessageHandler(
            filters.Document.ALL | filters.VIDEO | filters.PHOTO | filters.AUDIO,
            handle_uploaded_file,
        )
    )
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_message))
    app.add_handler(CallbackQueryHandler(callback_handler))

    logger.info("Booyah Hunters File Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
