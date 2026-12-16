import asyncio
import logging
import os
import re
import secrets
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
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

# ==========================================================
# CONFIGURATION
# ==========================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9001272437:AAGLGwcvYSf4md3GKyInLDzc6tHqnShatVY")
ADMIN_ID = int(os.getenv("ADMIN_ID", "7267150215"))
DB_NAME = "file_store_bot.db"
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip()
KEEP_ALIVE_URL = os.getenv("KEEP_ALIVE_URL", "").strip()
KEEP_ALIVE_INTERVAL = int(os.getenv("KEEP_ALIVE_INTERVAL", "600"))

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Dark Files Bot is running!")

    def log_message(self, format, *args):
        return


def start_keep_alive_server():
    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def get_keep_alive_target_url() -> str:
    url = KEEP_ALIVE_URL or RENDER_EXTERNAL_URL
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    return url.rstrip("/")


def _ping_once(target_url: str):
    import urllib.request

    req = urllib.request.Request(target_url, headers={"User-Agent": "RenderKeepAliveBot/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status


async def keep_alive_loop(app: Application):
    target_url = get_keep_alive_target_url()
    if not target_url:
        logger.info("Keep-alive self-ping URL not set yet; health server is running on PORT.")
        return

    interval = max(120, min(KEEP_ALIVE_INTERVAL, 780))
    logger.info(f"Keep-alive ping enabled for {target_url} every {interval}s")
    await asyncio.sleep(30)
    while True:
        try:
            status = await asyncio.to_thread(_ping_once, target_url)
            logger.debug(f"Keep-alive ping {target_url} -> {status}")
        except Exception as e:
            logger.warning(f"Keep-alive ping failed for {target_url}: {e}")
        await asyncio.sleep(interval)


def get_conn():
    conn = sqlite3.connect(DB_NAME, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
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
            CREATE TABLE IF NOT EXISTS stored_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE NOT NULL,
                file_type TEXT NOT NULL,
                file_id TEXT NOT NULL,
                file_name TEXT DEFAULT '',
                caption TEXT DEFAULT '',
                downloads INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS force_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id TEXT NOT NULL,
                title TEXT NOT NULL,
                invite_link TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        defaults = {
            "bot_title": "BOOYAH HUNTERS FILE BOT",
            "update_channel_url": "https://t.me/DARKCORPORATIONOFC",
            "update_channel_btn": "JOIN CHANNEL TER POR PANEL",
            "force_btn_label": "JOIN CHANNEL",
            "verify_btn_label": "✅ I JOINED / VERIFY",
            "welcome_text": (
                "🎬 *বইয়া হান্টার্স ফাইল বট !!*\n\n"
                "🖤 দ্রুত • নিরাপদ • আনলিমিটেড ফাইল\n\n"
                "📢 লেটেস্ট ফাইল, এপিকে এবং আপডেট পেতে নিচের চ্যানেলগুলোতে জয়েন করুন।\n"
                "👇 চ্যানেলের ফাইল লিংকে ট্যাপ করলেই সাথে সাথে ফাইল পেয়ে যাবেন!"
            ),
            "force_join": "0",
            "auto_delete_sec": "0",
            "protect_content": "0",
        }
        for k, v in defaults.items():
            cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
        conn.commit()


def get_setting(key: str, default: str = "") -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
        conn.commit()


def get_channel_button_text() -> str:
    return get_setting("force_btn_label", "JOIN CHANNEL").strip() or "JOIN CHANNEL"


def get_verify_button_text() -> str:
    return get_setting("verify_btn_label", "✅ I JOINED / VERIFY").strip() or "✅ I JOINED / VERIFY"


def generate_code(length: int = 8) -> str:
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def register_user(user):
    if not user:
        return
    with get_conn() as conn:
        conn.execute(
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


def parse_links_only(raw_text: str) -> list[tuple[str, str, str]]:
    """
    Extracts channel links directly from text (any format, single or multiple links):
    - https://t.me/ChannelName
    - https://t.me/+InviteHash
    - https://t.me/joinchat/InviteHash
    - t.me/ChannelName or @ChannelName
    """
    tokens = re.findall(r"(?:https?://)?t\.me/[^\s,|]+|@[A-Za-z0-9_]{4,}", raw_text)
    entries: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    for raw in tokens:
        item = raw.strip().rstrip(".,!?)")
        if item.startswith("@"):
            slug = item.lstrip("@")
            link = f"https://t.me/{slug}"
            chat_ref = f"@{slug}"
            title = slug
        else:
            no_proto = re.sub(r"^https?://", "", item, flags=re.IGNORECASE)
            link = f"https://{no_proto}"
            slug = no_proto.split("/", 1)[1].strip("/") if "/" in no_proto else ""
            if not slug:
                continue
            if slug.startswith("+") or slug.startswith("joinchat/"):
                chat_ref = link
                title = f"Channel ({slug[-6:]})"
            else:
                base_slug = slug.split("/")[0]
                chat_ref = f"@{base_slug}"
                title = base_slug

        dedup_key = f"{chat_ref}|{link}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        entries.append((chat_ref, title, link))

    return entries


async def check_user_joined_all(bot, user_id: int) -> list[sqlite3.Row]:
    """Returns list of channels the user has NOT joined yet."""
    if user_id == ADMIN_ID or get_setting("force_join", "0") != "1":
        return []
    with get_conn() as conn:
        channels = conn.execute("SELECT * FROM force_channels ORDER BY id ASC").fetchall()
    not_joined = []
    for ch in channels:
        ref = ch["channel_id"]
        if not ref.startswith("@") and not ref.startswith("-100"):
            not_joined.append(ch)
            continue
        try:
            member = await bot.get_chat_member(chat_id=ref, user_id=user_id)
            if member.status in ("left", "kicked"):
                not_joined.append(ch)
        except Exception as e:
            logger.warning(f"Force join check skipped for {ref}: {e}")
    return not_joined


def build_start_buttons(user_id: int) -> InlineKeyboardMarkup:
    upd_url = get_setting("update_channel_url", "https://t.me/DARKCORPORATIONOFC")
    upd_btn = get_setting("update_channel_btn", "JOIN CHANNEL TER POR PANEL")
    btn_text = get_channel_button_text()
    verify_text = get_verify_button_text()

    rows: list[list[InlineKeyboardButton]] = []
    has_channel_btn = False

    if upd_url.startswith("http"):
        rows.append([InlineKeyboardButton(upd_btn, url=upd_url)])
        has_channel_btn = True

    with get_conn() as conn:
        f_chs = conn.execute("SELECT * FROM force_channels ORDER BY id ASC").fetchall()

    for ch in f_chs:
        ch_link = ch["invite_link"]
        if ch_link.startswith("http") and ch_link != upd_url:
            rows.append([InlineKeyboardButton(btn_text, url=ch_link)])
            has_channel_btn = True

    if has_channel_btn:
        rows.append([InlineKeyboardButton(verify_text, callback_data="u_verify_join")])

    if user_id == ADMIN_ID:
        rows.append([InlineKeyboardButton("⚙️ অ্যাডমিন কন্ট্রোল প্যানেল", callback_data="adm_home")])

    return InlineKeyboardMarkup(rows)


def admin_keyboard() -> InlineKeyboardMarkup:
    fj_status = "🟢 চালু" if get_setting("force_join", "0") == "1" else "🔴 বন্ধ"
    pc_status = "🟢 চালু" if get_setting("protect_content", "0") == "1" else "🔴 বন্ধ"
    del_sec = get_setting("auto_delete_sec", "0")
    del_lbl = f"{del_sec} সেকেন্ড" if del_sec != "0" else "বন্ধ"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📤 নতুন ফাইল আপলোড", callback_data="adm_upload"),
                InlineKeyboardButton("📦 ব্যাচ লিংক (একাধিক ফাইল)", callback_data="adm_batch"),
            ],
            [
                InlineKeyboardButton("📁 সব ফাইল ও লিংক লিস্ট", callback_data="adm_files"),
                InlineKeyboardButton("🗑 ফাইল ডিলিট", callback_data="adm_del_files"),
            ],
            [
                InlineKeyboardButton(f"🔐 ফোর্স জয়েন: {fj_status}", callback_data="adm_tog_fj"),
                InlineKeyboardButton("➕ ফোর্স চ্যানেল ম্যানেজ", callback_data="adm_channels"),
            ],
            [
                InlineKeyboardButton("📢 আপডেট চ্যানেল লিংক", callback_data="adm_upd_ch"),
                InlineKeyboardButton("✏️ আপডেট বাটনের নাম", callback_data="adm_upd_btn"),
            ],
            [
                InlineKeyboardButton("🏷 ফোর্স বাটনের নাম", callback_data="adm_force_btn_name"),
                InlineKeyboardButton("🏷 বটের নাম সেট", callback_data="adm_bot_title"),
            ],
            [
                InlineKeyboardButton("✏️ ওয়েলকাম মেসেজ", callback_data="adm_wel_txt"),
                InlineKeyboardButton(f"⏱ অটো ডিলিট: {del_lbl}", callback_data="adm_auto_del"),
            ],
            [
                InlineKeyboardButton(f"🛡 ফরওয়ার্ড লক: {pc_status}", callback_data="adm_tog_pc"),
                InlineKeyboardButton("📊 বট স্ট্যাটাস", callback_data="adm_stats"),
            ],
            [
                InlineKeyboardButton("📣 ব্রডকাস্ট", callback_data="adm_bcast"),
            ],
        ]
    )


async def send_admin_panel(target_msg, is_edit: bool = False):
    with get_conn() as conn:
        total_u = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        total_f = conn.execute("SELECT COUNT(*) AS c FROM stored_files").fetchone()["c"]
        total_dl = conn.execute("SELECT COALESCE(SUM(downloads), 0) AS s FROM stored_files").fetchone()["s"]
        total_ch = conn.execute("SELECT COUNT(*) AS c FROM force_channels").fetchone()["c"]

    bot_title = get_setting("bot_title", "BOOYAH HUNTERS FILE BOT")
    txt = (
        f"⚙️ *{bot_title} — অ্যাডমিন কন্ট্রোল প্যানেল*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• মোট ইউজার: *{total_u}* জন\n"
        f"• সংরক্ষিত ফাইল: *{total_f}* টি\n"
        f"• মোট ডাউনলোড: *{total_dl}* বার\n"
        f"• ফোর্স চ্যানেল: *{total_ch}* টি (যত খুশি লিংক যোগ করুন)\n\n"
        "💡 *টিপস:* আপনি সরাসরি যেকোনো ফাইল (APK, ZIP, Document, Video, Photo) এই বটে পাঠালেই সাথে সাথে শেয়ার লিংক তৈরি হয়ে যাবে!"
    )
    if is_edit:
        await target_msg.edit_message_text(txt, reply_markup=admin_keyboard(), parse_mode="Markdown")
    else:
        await target_msg.reply_text(txt, reply_markup=admin_keyboard(), parse_mode="Markdown")


async def schedule_auto_delete(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_ids: list[int]):
    sec = int(get_setting("auto_delete_sec", "0") or "0")
    if sec <= 0:
        return

    async def _delete_later():
        await asyncio.sleep(sec)
        for mid in message_ids:
            try:
                await context.bot.delete_message(chat_id=chat_id, message_id=mid)
            except Exception:
                pass

    asyncio.create_task(_delete_later())


async def deliver_files_by_code(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str):
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return

    missing_channels = await check_user_joined_all(context.bot, user.id)
    if missing_channels:
        bot_username = context.bot.username
        btn_text = get_channel_button_text()
        verify_text = get_verify_button_text()
        btns = [
            [InlineKeyboardButton(btn_text, url=ch["invite_link"])]
            for ch in missing_channels
            if ch["invite_link"].startswith("http")
        ]
        btns.append(
            [InlineKeyboardButton(verify_text, url=f"https://t.me/{bot_username}?start={code}")]
        )
        await message.reply_text(
            "🔒 *Access Locked!*\n\n"
            "Please join our channel(s) below first, then tap *I Joined / Verify* to receive your file automatically:",
            reply_markup=InlineKeyboardMarkup(btns),
            parse_mode="Markdown",
        )
        return

    with get_conn() as conn:
        if code.startswith("batch_"):
            rows = conn.execute(
                "SELECT * FROM stored_files WHERE code LIKE ? ORDER BY id ASC",
                (f"{code}_%",),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM stored_files WHERE code = ?",
                (code,),
            ).fetchall()

    if not rows:
        await message.reply_text(
            "❌ *File Not Found!*\nThis link may have been deleted or expired.",
            parse_mode="Markdown",
        )
        return

    upd_url = get_setting("update_channel_url", "https://t.me/DARKCORPORATIONOFC")
    upd_btn = get_setting("update_channel_btn", "JOIN CHANNEL TER POR PANEL")

    wait_msg = await message.reply_text(
        "Please wait...",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("• cancel", callback_data="u_cancel_wait")],
                [InlineKeyboardButton(upd_btn, url=upd_url)],
            ]
        ),
    )

    protect = get_setting("protect_content", "0") == "1"
    sent_ids = []

    with get_conn() as conn:
        for row in rows:
            ftype = row["file_type"]
            fid = row["file_id"]
            cap = row["caption"] or ""
            try:
                if ftype == "document":
                    m = await message.reply_document(document=fid, caption=cap, protect_content=protect)
                elif ftype == "video":
                    m = await message.reply_video(video=fid, caption=cap, protect_content=protect)
                elif ftype == "photo":
                    m = await message.reply_photo(photo=fid, caption=cap, protect_content=protect)
                elif ftype == "audio":
                    m = await message.reply_audio(audio=fid, caption=cap, protect_content=protect)
                else:
                    m = await message.reply_document(document=fid, caption=cap, protect_content=protect)
                sent_ids.append(m.message_id)
                conn.execute("UPDATE stored_files SET downloads = downloads + 1 WHERE id = ?", (row["id"],))
            except Exception as e:
                logger.error(f"Failed sending file {row['code']}: {e}")
        conn.commit()

    try:
        await wait_msg.delete()
    except Exception:
        pass

    del_sec = int(get_setting("auto_delete_sec", "0") or "0")
    if del_sec > 0 and sent_ids:
        note = await message.reply_text(
            f"⚠️ _Note: This file will be auto-deleted in {del_sec} seconds. Forward or save it now!_",
            parse_mode="Markdown",
        )
        sent_ids.append(note.message_id)
        await schedule_auto_delete(context, message.chat_id, sent_ids)


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message
    if not user or not message:
        return
    register_user(user)

    if context.args:
        payload = context.args[0].strip()
        await deliver_files_by_code(update, context, payload)
        return

    welcome = get_setting("welcome_text")
    await message.reply_text(
        welcome,
        reply_markup=build_start_buttons(user.id),
        parse_mode="Markdown",
        disable_web_page_preview=True,
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message
    if not user or not message:
        return
    if user.id != ADMIN_ID:
        await message.reply_text("🔒 এই কমান্ডটি শুধুমাত্র অ্যাডমিনের জন্য।")
        return
    context.user_data.clear()
    await send_admin_panel(message, is_edit=False)


def extract_media_info(message):
    if message.document:
        return "document", message.document.file_id, message.document.file_name or "File.bin"
    if message.video:
        return "video", message.video.file_id, message.video.file_name or "Video.mp4"
    if message.photo:
        return "photo", message.photo[-1].file_id, "Photo.jpg"
    if message.audio:
        return "audio", message.audio.file_id, message.audio.file_name or "Audio.mp3"
    return None, None, None


async def media_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message
    if not user or not message:
        return
    if user.id != ADMIN_ID:
        await message.reply_text("👋 Please use a valid file link from our channel to get files.")
        return

    ftype, fid, fname = extract_media_info(message)
    if not ftype:
        return

    caption = message.caption or ""
    mode = context.user_data.get("mode")

    if mode == "batch_collect":
        batch_list = context.user_data.setdefault("batch_files", [])
        batch_list.append((ftype, fid, fname, caption))
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(f"✅ লিংক তৈরি করুন ({len(batch_list)}টি ফাইল)", callback_data="adm_batch_done")],
                [InlineKeyboardButton("❌ বাতিল", callback_data="adm_home")],
            ]
        )
        await message.reply_text(
            f"📥 ব্যাচে যুক্ত হয়েছে ({len(batch_list)}টি): `{fname}`\nআরও ফাইল পাঠান অথবা নিচের বাটনে চাপ দিয়ে একটি লিংক তৈরি করুন:",
            reply_markup=kb,
            parse_mode="Markdown",
        )
        return

    code = generate_code(8)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO stored_files (code, file_type, file_id, file_name, caption) VALUES (?, ?, ?, ?, ?)",
            (code, ftype, fid, fname, caption),
        )
        conn.commit()

    bot_username = context.bot.username
    share_link = f"https://t.me/{bot_username}?start={code}"
    html_tag = f'<a href="{share_link}">Click Here</a>'

    await message.reply_text(
        "✅ *ফাইল সফলভাবে সেভ হয়েছে!*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📄 *ফাইল:* `{fname}`\n"
        f"🔗 *ডিরেক্ট লিংক (কপি করতে ট্যাপ করুন):*\n`{share_link}`\n\n"
        f"📝 *চ্যানেল পোস্টের জন্য (Click Here):*\n`{html_tag}`",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ অ্যাডমিন প্যানেল", callback_data="adm_home")]]),
        disable_web_page_preview=True,
    )


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message
    if not user or not message or user.id != ADMIN_ID:
        return

    awaiting = context.user_data.get("awaiting")
    if not awaiting:
        return
    txt = (message.text or "").strip()
    context.user_data.pop("awaiting", None)

    if awaiting == "set_upd_ch":
        set_setting("update_channel_url", txt)
        await message.reply_text(f"✅ আপডেট চ্যানেল লিংক সেট হয়েছে:\n`{txt}`", reply_markup=admin_keyboard(), parse_mode="Markdown")
        return

    if awaiting == "set_upd_btn":
        set_setting("update_channel_btn", txt)
        await message.reply_text(f"✅ আপডেট বাটনের নাম সেট হয়েছে: *{txt}*", reply_markup=admin_keyboard(), parse_mode="Markdown")
        return

    if awaiting == "set_force_btn_label":
        set_setting("force_btn_label", txt)
        await message.reply_text(f"✅ ফোর্স বাটনের নাম সেট হয়েছে: *{txt}*", reply_markup=admin_keyboard(), parse_mode="Markdown")
        return

    if awaiting == "set_bot_title":
        set_setting("bot_title", txt)
        await message.reply_text(f"✅ বটের নাম সেট হয়েছে: *{txt}*", reply_markup=admin_keyboard(), parse_mode="Markdown")
        return

    if awaiting == "set_wel_txt":
        set_setting("welcome_text", txt)
        await message.reply_text("✅ ওয়েলকাম মেসেজ আপডেট হয়েছে!", reply_markup=admin_keyboard())
        return

    if awaiting == "set_auto_del":
        try:
            sec = max(0, int(txt))
        except ValueError:
            await message.reply_text("⚠️ শুধু সংখ্যা লিখুন (যেমন `30` বা বন্ধ করতে `0`)।", reply_markup=admin_keyboard(), parse_mode="Markdown")
            return
        set_setting("auto_delete_sec", str(sec))
        await message.reply_text(f"✅ অটো ডিলিট সময় *{sec} সেকেন্ড* সেট করা হয়েছে।", reply_markup=admin_keyboard(), parse_mode="Markdown")
        return

    if awaiting == "add_force_ch":
        entries = parse_links_only(txt)
        if not entries:
            await message.reply_text(
                "⚠️ শুধু চ্যানেলের লিংক পাঠান (১টা বা যত খুশি):\n`https://t.me/ChannelUsername`",
                reply_markup=admin_keyboard(),
                parse_mode="Markdown",
            )
            return
        added_links = []
        with get_conn() as conn:
            for chat_ref, title, link in entries:
                existing = conn.execute(
                    "SELECT id FROM force_channels WHERE invite_link = ?",
                    (link,),
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE force_channels SET channel_id = ?, title = ? WHERE id = ?",
                        (chat_ref, title, existing["id"]),
                    )
                else:
                    conn.execute(
                        "INSERT INTO force_channels (channel_id, title, invite_link) VALUES (?, ?, ?)",
                        (chat_ref, title, link),
                    )
                added_links.append(f"• {link}")
            conn.commit()
        await message.reply_text(
            f"✅ *{len(added_links)}টি চ্যানেল লিংক যুক্ত হয়েছে!*\n\n" + "\n".join(added_links),
            reply_markup=admin_keyboard(),
            parse_mode="Markdown",
            disable_web_page_preview=True,
        )
        return

    if awaiting == "broadcast":
        with get_conn() as conn:
            users = conn.execute("SELECT user_id FROM users").fetchall()
        sent = 0
        for u in users:
            try:
                await context.bot.send_message(chat_id=u["user_id"], text=txt, parse_mode="Markdown")
                sent += 1
            except Exception:
                pass
        await message.reply_text(f"📣 *{sent}* / *{len(users)}* জন ইউজারকে ব্রডকাস্ট পাঠানো হয়েছে।", reply_markup=admin_keyboard(), parse_mode="Markdown")


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    user = query.from_user
    data = query.data or ""

    if data == "u_verify_join":
        missing_channels = await check_user_joined_all(context.bot, user.id)
        if missing_channels:
            await query.answer("❌ আপনি এখনো সব চ্যানেলে জয়েন করেননি! আগে জয়েন করুন।", show_alert=True)
            return
        await query.answer("✅ ভেরিফিকেশন সফল! আপনি সব চ্যানেলে জয়েন আছেন।", show_alert=True)
        try:
            await query.message.reply_text(
                "✅ *ভেরিফিকেশন সম্পন্ন হয়েছে!*\nএখন চ্যানেলের যেকোনো ফাইল লিংকে ট্যাপ করে ফাইল নিতে পারবেন।",
                parse_mode="Markdown",
            )
        except Exception:
            pass
        return

    await query.answer()

    if data == "u_cancel_wait":
        try:
            await query.message.delete()
        except Exception:
            pass
        return

    if user.id != ADMIN_ID:
        return

    if data == "adm_home":
        context.user_data.clear()
        await send_admin_panel(query, is_edit=True)
        return

    if data == "adm_upload":
        context.user_data.clear()
        await query.edit_message_text(
            "📤 *নতুন ফাইল আপলোড*\n\n"
            "আপনার যেকোনো **APK, ZIP, Document, Video বা Photo** সরাসরি এই চ্যাটে ফরওয়ার্ড বা আপলোড করুন। বট সাথে সাথেই শেয়ার লিংক তৈরি করে দেবে!",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ পেছনে", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return

    if data == "adm_batch":
        context.user_data.clear()
        context.user_data["mode"] = "batch_collect"
        context.user_data["batch_files"] = []
        await query.edit_message_text(
            "📦 *ব্যাচ ফাইল মোড চালু হয়েছে*\n\n"
            "এখন একে একে আপনার সব ফাইল এখানে পাঠান। সবগুলো পাঠানো শেষ হলে **✅ লিংক তৈরি করুন** বাটনে চাপ দেবেন—সব ফাইলের জন্য একটি লিংক তৈরি হবে!",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return

    if data == "adm_batch_done":
        batch_list = context.user_data.get("batch_files") or []
        if not batch_list:
            await query.edit_message_text("⚠️ কোনো ফাইল যোগ করা হয়নি!", reply_markup=admin_keyboard())
            return
        batch_prefix = f"batch_{generate_code(6)}"
        with get_conn() as conn:
            for idx, (ftype, fid, fname, cap) in enumerate(batch_list, start=1):
                conn.execute(
                    "INSERT INTO stored_files (code, file_type, file_id, file_name, caption) VALUES (?, ?, ?, ?, ?)",
                    (f"{batch_prefix}_{idx}", ftype, fid, fname, cap),
                )
            conn.commit()
        context.user_data.clear()
        bot_username = context.bot.username
        share_link = f"https://t.me/{bot_username}?start={batch_prefix}"
        await query.edit_message_text(
            f"✅ *{len(batch_list)}টি ফাইলের ব্যাচ লিংক তৈরি হয়েছে!*\n\n"
            f"🔗 *ব্যাচ লিংক:*\n`{share_link}`",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ অ্যাডমিন প্যানেল", callback_data="adm_home")]]),
            parse_mode="Markdown",
            disable_web_page_preview=True,
        )
        return

    if data == "adm_files":
        with get_conn() as conn:
            files = conn.execute("SELECT * FROM stored_files ORDER BY id DESC LIMIT 15").fetchall()
        if not files:
            await query.edit_message_text("📭 এখনো কোনো ফাইল আপলোড করা হয়নি।", reply_markup=admin_keyboard())
            return
        bot_username = context.bot.username
        lines = ["📁 *সর্বশেষ আপলোডকৃত ফাইল ও লিংক:*\n"]
        for f in files:
            link = f"https://t.me/{bot_username}?start={f['code']}"
            lines.append(f"• `{f['file_name'][:28]}` ({f['downloads']} DL)\n  `{link}`")
        await query.edit_message_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ পেছনে", callback_data="adm_home")]]),
            parse_mode="Markdown",
            disable_web_page_preview=True,
        )
        return

    if data == "adm_del_files":
        with get_conn() as conn:
            files = conn.execute("SELECT id, file_name, code FROM stored_files ORDER BY id DESC LIMIT 12").fetchall()
        if not files:
            await query.edit_message_text("📭 ডিলিট করার মতো কোনো ফাইল নেই।", reply_markup=admin_keyboard())
            return
        btns = [
            [InlineKeyboardButton(f"🗑 {f['file_name'][:30]}", callback_data=f"del_f:{f['id']}")]
            for f in files
        ]
        btns.append([InlineKeyboardButton("⬅️ পেছনে", callback_data="adm_home")])
        await query.edit_message_text("🗑 *যে ফাইলটি ডিলিট করতে চান তাতে চাপ দিন:*", reply_markup=InlineKeyboardMarkup(btns), parse_mode="Markdown")
        return

    if data.startswith("del_f:"):
        fid = int(data.split(":", 1)[1])
        with get_conn() as conn:
            conn.execute("DELETE FROM stored_files WHERE id = ?", (fid,))
            conn.commit()
        await query.edit_message_text("✅ ফাইলটি ডিলিট করা হয়েছে।", reply_markup=admin_keyboard())
        return

    if data == "adm_tog_fj":
        cur = get_setting("force_join", "0")
        set_setting("force_join", "0" if cur == "1" else "1")
        await send_admin_panel(query, is_edit=True)
        return

    if data == "adm_tog_pc":
        cur = get_setting("protect_content", "0")
        set_setting("protect_content", "0" if cur == "1" else "1")
        await send_admin_panel(query, is_edit=True)
        return

    if data == "adm_channels":
        with get_conn() as conn:
            chs = conn.execute("SELECT * FROM force_channels ORDER BY id ASC").fetchall()
        btns = [[InlineKeyboardButton("➕ লিংক দিয়ে চ্যানেল যোগ", callback_data="adm_add_fch")]]
        if chs:
            btns.append([InlineKeyboardButton("🗑 সব চ্যানেল মুছুন", callback_data="del_all_fch")])
        for c in chs:
            btns.append([InlineKeyboardButton(f"🗑 মুছুন: {c['invite_link'][-24:]}", callback_data=f"del_fch:{c['id']}")])
        btns.append([InlineKeyboardButton("⬅️ পেছনে", callback_data="adm_home")])
        ch_lines = [f"• {c['invite_link']}" for c in chs] or ["• এখনো কোনো চ্যানেল লিংক যোগ করা হয়নি"]
        await query.edit_message_text(
            f"🔐 *ফোর্স চ্যানেল লিস্ট ({len(chs)}টি)*\n\n" + "\n".join(ch_lines),
            reply_markup=InlineKeyboardMarkup(btns),
            parse_mode="Markdown",
            disable_web_page_preview=True,
        )
        return

    if data == "adm_force_btn_name":
        context.user_data["awaiting"] = "set_force_btn_label"
        await query.edit_message_text(
            f"🏷 *ফোর্স চ্যানেল বাটনের নাম সেট করুন*\nবর্তমান নাম: *{get_channel_button_text()}*\n\nনতুন বাটনের নাম পাঠান (যেমন: `JOIN CHANNEL`):",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return

    if data == "adm_add_fch":
        context.user_data["awaiting"] = "add_force_ch"
        await query.edit_message_text(
            "➕ *শুধু চ্যানেলের লিংক পাঠান*\n\n"
            "একটা লিংক বা যত খুশি লিংক (স্পেস বা নতুন লাইন দিয়ে) পাঠিয়ে দিন:\n"
            "`https://t.me/Channel1`\n"
            "`https://t.me/Channel2`",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="adm_channels")]]),
            parse_mode="Markdown",
        )
        return

    if data == "del_all_fch":
        with get_conn() as conn:
            conn.execute("DELETE FROM force_channels")
            conn.commit()
        await query.edit_message_text("✅ সব চ্যানেল লিংক মুছে ফেলা হয়েছে।", reply_markup=admin_keyboard())
        return

    if data.startswith("del_fch:"):
        cid = int(data.split(":", 1)[1])
        with get_conn() as conn:
            conn.execute("DELETE FROM force_channels WHERE id = ?", (cid,))
            conn.commit()
        await query.edit_message_text("✅ চ্যানেল লিংকটি রিমুভ করা হয়েছে।", reply_markup=admin_keyboard())
        return

    if data == "adm_upd_ch":
        context.user_data["awaiting"] = "set_upd_ch"
        await query.edit_message_text(
            f"📢 *আপডেট চ্যানেল লিংক সেট করুন*\nবর্তমান লিংক: `{get_setting('update_channel_url')}`\n\nনতুন চ্যানেল লিংক পাঠান:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return

    if data == "adm_upd_btn":
        context.user_data["awaiting"] = "set_upd_btn"
        await query.edit_message_text(
            f"✏️ *আপডেট বাটনের নতুন নাম পাঠান*\nবর্তমান নাম: *{get_setting('update_channel_btn')}*",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return

    if data == "adm_bot_title":
        context.user_data["awaiting"] = "set_bot_title"
        await query.edit_message_text(
            f"🏷 *বটের নতুন নাম পাঠান*\nবর্তমান নাম: *{get_setting('bot_title')}*",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return

    if data == "adm_wel_txt":
        context.user_data["awaiting"] = "set_wel_txt"
        await query.edit_message_text(
            "✏️ *নতুন ওয়েলকাম মেসেজ পাঠান:*",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return

    if data == "adm_auto_del":
        context.user_data["awaiting"] = "set_auto_del"
        await query.edit_message_text(
            "⏱ *অটো ফাইল ডিলিট সময় (সেকেন্ডে)*\n\n"
            "ফাইল পাঠানোর কত সেকেন্ড পর অটো ডিলিট হবে তা সংখ্যায় লিখুন (যেমন: `30` বা `60`)। বন্ধ রাখতে `0` লিখুন:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return

    if data == "adm_stats":
        with get_conn() as conn:
            u = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            f = conn.execute("SELECT COUNT(*) AS c FROM stored_files").fetchone()["c"]
            d = conn.execute("SELECT COALESCE(SUM(downloads), 0) AS s FROM stored_files").fetchone()["s"]
        await query.edit_message_text(
            f"📊 *বট স্ট্যাটাস*\n\n• মোট ইউজার: *{u}*\n• মোট ফাইল: *{f}*\n• মোট ডাউনলোড: *{d}*",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ পেছনে", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return

    if data == "adm_bcast":
        context.user_data["awaiting"] = "broadcast"
        await query.edit_message_text(
            "📣 *সব ইউজারকে পাঠানোর মেসেজ লিখুন:*",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ বাতিল", callback_data="adm_home")]]),
            parse_mode="Markdown",
        )
        return


async def post_init(app: Application):
    try:
        await app.bot.set_my_commands(
            [
                BotCommand("start", "Start the bot"),
                BotCommand("admin", "Admin control panel"),
            ]
        )
    except Exception:
        pass
    app.create_task(keep_alive_loop(app))


def main():
    init_db()
    start_keep_alive_server()
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(
        MessageHandler(
            filters.Document.ALL | filters.VIDEO | filters.PHOTO | filters.AUDIO,
            media_handler,
        )
    )
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))
    logger.info("File Store Bot is live!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
