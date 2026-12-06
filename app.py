import os
import io
import logging
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urlencode

import qrcode
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ContextTypes, filters
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "9186761931:AAFjVg53AIy2ZL27dRTkV8U9bWoy-zoldzI").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "8076922044"))
UPI_VPA = os.getenv("UPI_VPA", "").strip()
UPI_PAYEE = os.getenv("UPI_PAYEE", "ROCKS GUILD BOT").strip()
BOT_PRICE = max(1, int(os.getenv("BOT_PRICE", "10")))
REFERRAL_TARGET = max(1, int(os.getenv("REFERRAL_TARGET", "5")))
BOTS_PER_CREDIT = max(1, int(os.getenv("BOTS_PER_CREDIT", "4")))
OWNER_CONTACT = os.getenv("OWNER_CONTACT", "@rocks_4bhai").strip()
DB_PATH = os.getenv("DB_PATH", "rocks_guild_store.sqlite3")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
logger = logging.getLogger("rocks-guild-store")


def connect_db():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():
    with connect_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT NOT NULL DEFAULT '',
            first_name TEXT NOT NULL DEFAULT '',
            referrer_id INTEGER,
            free_slots INTEGER NOT NULL DEFAULT 0,
            paid_slots INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            invite_url TEXT NOT NULL,
            channel_type TEXT NOT NULL DEFAULT 'public'
        );

        CREATE TABLE IF NOT EXISTS referrals (
            referred_id INTEGER PRIMARY KEY,
            referrer_id INTEGER NOT NULL,
            verified_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS referral_claims (
            user_id INTEGER NOT NULL,
            batch_number INTEGER NOT NULL,
            claimed_at TEXT NOT NULL,
            PRIMARY KEY (user_id, batch_number)
        );

        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            utr TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'PENDING',
            created_at TEXT NOT NULL,
            reviewed_at TEXT
        );

        CREATE TABLE IF NOT EXISTS guild_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            server TEXT NOT NULL,
            guild_id TEXT NOT NULL,
            screenshot_file_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING_ADMIN',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS user_states (
            user_id INTEGER PRIMARY KEY,
            state TEXT NOT NULL,
            payload TEXT NOT NULL DEFAULT ''
        );
        """)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def set_user_state(user_id, state, payload=""):
    with connect_db() as conn:
        conn.execute(
            """INSERT INTO user_states(user_id, state, payload) VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET state=excluded.state, payload=excluded.payload""",
            (user_id, state, payload)
        )


def get_user_state(user_id):
    with connect_db() as conn:
        return conn.execute(
            "SELECT state, payload FROM user_states WHERE user_id=?",
            (user_id,)
        ).fetchone()


def clear_user_state(user_id):
    with connect_db() as conn:
        conn.execute("DELETE FROM user_states WHERE user_id=?", (user_id,))


def get_user(user_id):
    with connect_db() as conn:
        return conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()


def save_user(tg_user, referrer_id=None):
    if referrer_id == tg_user.id:
        referrer_id = None
    with connect_db() as conn:
        existing = conn.execute(
            "SELECT user_id, referrer_id FROM users WHERE user_id=?",
            (tg_user.id,)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE users SET username=?, first_name=? WHERE user_id=?",
                (tg_user.username or "", tg_user.first_name or "", tg_user.id)
            )
        else:
            conn.execute(
                """INSERT INTO users
                   (user_id, username, first_name, referrer_id, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (tg_user.id, tg_user.username or "", tg_user.first_name or "",
                 referrer_id, now_iso())
            )


def get_channels():
    with connect_db() as conn:
        return conn.execute("SELECT * FROM channels ORDER BY id").fetchall()


def is_admin(user_id):
    return user_id == ADMIN_ID


def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎁 FREE GUILD BOT", callback_data="free")],
        [InlineKeyboardButton("💎 PAID GUILD BOT", callback_data="paid")],
        [InlineKeyboardButton("🚀 GUILD SETUP", callback_data="guild_setup")],
        [
            InlineKeyboardButton("📜 HISTORY", callback_data="history"),
            InlineKeyboardButton("👑 OWNER CONTACT", callback_data="owner")
        ],
        [InlineKeyboardButton("🛠 ADMIN PANEL", callback_data="admin")]
    ])


def channels_keyboard(channel_rows):
    keyboard = []
    for channel in channel_rows:
        keyboard.append([
            InlineKeyboardButton("📢 " + channel["title"], url=channel["invite_url"])
        ])
    keyboard.append([
        InlineKeyboardButton("✅ VERIFY MEMBERSHIP", callback_data="verify")
    ])
    return InlineKeyboardMarkup(keyboard)


async def find_missing_channels(bot, user_id):
    missing = []
    for channel in get_channels():
        try:
            member = await bot.get_chat_member(channel["chat_id"], user_id)
            if member.status in ("left", "kicked"):
                missing.append(channel)
            elif member.status == "restricted" and not getattr(member, "is_member", False):
                missing.append(channel)
        except Exception as exc:
            logger.warning("Membership check failed for chat %s: %s", channel["chat_id"], exc)
            missing.append(channel)
    return missing


async def check_membership_or_prompt(message, bot, user_id):
    missing = await find_missing_channels(bot, user_id)
    if missing:
        await message.reply_text(
            "Please join every required channel and then tap VERIFY MEMBERSHIP.",
            reply_markup=channels_keyboard(missing)
        )
        return False
    return True


async def complete_referral_if_eligible(user_id):
    with connect_db() as conn:
        user = conn.execute(
            "SELECT referrer_id FROM users WHERE user_id=?",
            (user_id,)
        ).fetchone()
        if not user or not user["referrer_id"] or user["referrer_id"] == user_id:
            return None
        referrer_id = user["referrer_id"]
        conn.execute(
            "INSERT OR IGNORE INTO referrals(referred_id, referrer_id, verified_at) VALUES (?, ?, ?)",
            (user_id, referrer_id, now_iso())
        )
        conn.execute(
            "UPDATE users SET referrer_id=NULL WHERE user_id=?",
            (user_id,)
        )
        return referrer_id


def referral_total(user_id):
    with connect_db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS total FROM referrals WHERE referrer_id=?",
            (user_id,)
        ).fetchone()
        return int(row["total"])


def create_payment_qr(amount):
    if not UPI_VPA:
        raise RuntimeError("UPI_VPA is not configured")
    payload = "upi://pay?" + urlencode({
        "pa": UPI_VPA,
        "pn": UPI_PAYEE,
        "am": str(amount),
        "cu": "INR",
        "tn": "ROCKS GUILD BOT"
    })
    image = qrcode.make(payload)
    buffer = io.BytesIO()
    buffer.name = "payment_qr.png"
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    referrer_id = None
    if context.args:
        value = context.args[0]
        if value.startswith("ref_") and value[4:].isdigit():
            referrer_id = int(value[4:])
    save_user(update.effective_user, referrer_id)

    missing = await find_missing_channels(context.bot, update.effective_user.id)
    if missing:
        await update.message.reply_text(
            "👋 Welcome to ROCKS GUILD BOT STORE!\n\nJoin all required channels to unlock the store.",
            reply_markup=channels_keyboard(missing)
        )
        return

    await complete_referral_if_eligible(update.effective_user.id)
    await update.message.reply_text(
        "🏆 Welcome to ROCKS GUILD BOT STORE!\n\nChoose an option:",
        reply_markup=main_keyboard()
    )


async def verify_callback(query, context):
    missing = await find_missing_channels(context.bot, query.from_user.id)
    if missing:
        await query.message.reply_text(
            "Membership is not complete yet. Join the channels below and verify again.",
            reply_markup=channels_keyboard(missing)
        )
        return
    await complete_referral_if_eligible(query.from_user.id)
    await query.message.reply_text(
        "✅ Membership verified successfully!",
        reply_markup=main_keyboard()
    )


async def free_menu(query, context):
    user = get_user(query.from_user.id)
    if not user:
        await query.message.reply_text("Please send /start first.")
        return
    missing = await find_missing_channels(context.bot, query.from_user.id)
    if missing:
        await query.message.reply_text(
            "Please join all required channels first.",
            reply_markup=channels_keyboard(missing)
        )
        return

    count = referral_total(query.from_user.id)
    link = f"https://t.me/{context.bot.username}?start=ref_{query.from_user.id}"
    text = (
        "🎁 FREE GUILD BOT\n\n"
        f"Verified Referrals: {count}/{REFERRAL_TARGET}\n"
        f"Available Free Bot Slots: {user['free_slots']}\n\n"
        f"Invite {REFERRAL_TARGET} new users using your referral link. Each invited user must "
        "start the bot and complete all required channel joins.\n\n"
        f"Your Referral Link:\n{link}\n\n"
        f"Every {REFERRAL_TARGET} verified referrals = 1 credit = {BOTS_PER_CREDIT} free bot slots."
    )
    await query.message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔗 SHARE REFERRAL LINK", url=f"https://t.me/share/url?url={link}")],
            [InlineKeyboardButton("🎁 CLAIM FREE CREDIT", callback_data="claim_free")],
            [InlineKeyboardButton("⬅️ BACK TO MENU", callback_data="home")]
        ])
    )


async def claim_free_credit(query):
    user_id = query.from_user.id
    total = referral_total(user_id)
    completed_batches = total // REFERRAL_TARGET
    if completed_batches < 1:
        await query.message.reply_text(
            f"You need {REFERRAL_TARGET - total} more verified referral(s). Progress: {total}/{REFERRAL_TARGET}"
        )
        return

    with connect_db() as conn:
        already_claimed = conn.execute(
            "SELECT COUNT(*) AS total FROM referral_claims WHERE user_id=?",
            (user_id,)
        ).fetchone()["total"]
        next_batch = int(already_claimed) + 1
        if next_batch > completed_batches:
            await query.message.reply_text("All completed referral credits have already been claimed.")
            return
        conn.execute(
            "INSERT INTO referral_claims(user_id, batch_number, claimed_at) VALUES (?, ?, ?)",
            (user_id, next_batch, now_iso())
        )
        conn.execute(
            "UPDATE users SET free_slots=free_slots+? WHERE user_id=?",
            (BOTS_PER_CREDIT, user_id)
        )
    await query.message.reply_text(
        f"🎉 Credit added successfully!\nYou received {BOTS_PER_CREDIT} free Guild Bot slots."
    )


async def paid_menu(query):
    missing = await find_missing_channels(query.get_bot(), query.from_user.id)
    if missing:
        await query.message.reply_text(
            "Please join all required channels before continuing.",
            reply_markup=channels_keyboard(missing)
        )
        return
    if not UPI_VPA:
        await query.message.reply_text("Payment is temporarily unavailable. Please contact the owner.")
        return
    qr = create_payment_qr(BOT_PRICE)
    await query.message.reply_photo(
        photo=InputFile(qr),
        caption=(
            f"💎 PAID GUILD BOT\n\nAmount: ₹{BOT_PRICE}\n"
            "Scan the QR code to pay. The payment address is not printed in this message.\n\n"
            "After payment, send your UTR / Transaction Reference Number here. "
            "Your request will remain PENDING until admin approval."
        )
    )
    set_user_state(query.from_user.id, "WAIT_UTR")


async def history_menu(query):
    user_id = query.from_user.id
    user = get_user(user_id)
    with connect_db() as conn:
        payments = conn.execute(
            "SELECT amount, utr, status FROM payments WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (user_id,)
        ).fetchall()
        guilds = conn.execute(
            "SELECT server, guild_id, status FROM guild_requests WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (user_id,)
        ).fetchall()

    lines = [
        "📜 YOUR HISTORY",
        "",
        f"Available Free Bot Slots: {user['free_slots'] if user else 0}",
        f"Available Paid Bot Slots: {user['paid_slots'] if user else 0}",
        "",
        "PAYMENTS:"
    ]
    lines.extend(
        [f"• ₹{p['amount']} | UTR: {p['utr']} | {p['status']}" for p in payments]
        or ["• No payment records."]
    )
    lines.extend(["", "GUILD REQUESTS:"])
    lines.extend(
        [f"• {g['server']} | Guild ID: {g['guild_id']} | {g['status']}" for g in guilds]
        or ["• No guild requests."]
    )
    await query.message.reply_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ BACK", callback_data="home")]])
    )


async def admin_panel(query):
    if not is_admin(query.from_user.id):
        await query.answer("Not authorized.", show_alert=True)
        return
    await query.message.reply_text(
        "🛠 ADMIN PANEL\n\n"
        "Commands:\n"
        "/addchannel CHAT_ID | TITLE | INVITE_URL | public/private\n"
        "/removechannel CHAT_ID\n"
        "/setprice AMOUNT\n"
        "/setowner @username\n"
        "/stats\n"
        "/pending\n\n"
        "The bot must be an administrator in each required channel."
    )


async def add_channel_command(update, context):
    if not is_admin(update.effective_user.id):
        return
    raw = update.message.text.partition(" ")[2]
    parts = [part.strip() for part in raw.split("|")]
    if len(parts) < 3 or not all(parts[:3]):
        await update.message.reply_text(
            "Format:\n/addchannel CHAT_ID | TITLE | INVITE_URL | public/private"
        )
        return
    chat_id, title, invite_url = parts[:3]
    channel_type = parts[3].lower() if len(parts) > 3 else "public"
    if channel_type not in ("public", "private"):
        await update.message.reply_text("Channel type must be public or private.")
        return
    with connect_db() as conn:
        exists = conn.execute("SELECT id FROM channels WHERE chat_id=?", (chat_id,)).fetchone()
        count = conn.execute("SELECT COUNT(*) AS total FROM channels").fetchone()["total"]
        if not exists and count >= 7:
            await update.message.reply_text("Maximum 7 required channels are allowed.")
            return
        conn.execute(
            """INSERT INTO channels(chat_id,title,invite_url,channel_type) VALUES(?,?,?,?)
               ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title,
               invite_url=excluded.invite_url, channel_type=excluded.channel_type""",
            (chat_id, title, invite_url, channel_type)
        )
    await update.message.reply_text(
        "✅ Channel saved. Confirm the bot is an administrator in that channel."
    )


async def remove_channel_command(update, context):
    if not is_admin(update.effective_user.id):
        return
    chat_id = update.message.text.partition(" ")[2].strip()
    if not chat_id:
        await update.message.reply_text("Usage: /removechannel CHAT_ID")
        return
    with connect_db() as conn:
        conn.execute("DELETE FROM channels WHERE chat_id=?", (chat_id,))
    await update.message.reply_text("✅ Channel removed if it existed.")


async def set_price_command(update, context):
    if not is_admin(update.effective_user.id):
        return
    await update.message.reply_text(
        "Update BOT_PRICE in the hosting .env file and restart the bot to change the price."
    )


async def set_owner_command(update, context):
    if not is_admin(update.effective_user.id):
        return
    await update.message.reply_text(
        "Update OWNER_CONTACT in the hosting .env file and restart the bot to change Owner Contact."
    )


async def stats_command(update, context):
    if not is_admin(update.effective_user.id):
        return
    with connect_db() as conn:
        users = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        channel_count = conn.execute("SELECT COUNT(*) AS n FROM channels").fetchone()["n"]
        pending = conn.execute("SELECT COUNT(*) AS n FROM payments WHERE status='PENDING'").fetchone()["n"]
        requests = conn.execute("SELECT COUNT(*) AS n FROM guild_requests").fetchone()["n"]
    await update.message.reply_text(
        f"📊 STATISTICS\n\nUsers: {users}\nRequired Channels: {channel_count}/7\n"
        f"Pending Payments: {pending}\nGuild Requests: {requests}"
    )


async def pending_command(update, context):
    if not is_admin(update.effective_user.id):
        return
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT id, user_id, amount, utr FROM payments WHERE status='PENDING' ORDER BY id LIMIT 20"
        ).fetchall()
    if not rows:
        await update.message.reply_text("There are no pending payments.")
        return
    for row in rows:
        await update.message.reply_text(
            f"💳 PAYMENT #{row['id']}\nUser ID: {row['user_id']}\n"
            f"Amount: ₹{row['amount']}\nUTR: {row['utr']}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ APPROVE", callback_data=f"approve:{row['id']}"),
                InlineKeyboardButton("❌ REJECT", callback_data=f"reject:{row['id']}")
            ]])
        )


async def review_payment(query, context, payment_id, approve):
    if not is_admin(query.from_user.id):
        await query.answer("Not authorized.", show_alert=True)
        return
    with connect_db() as conn:
        payment = conn.execute("SELECT * FROM payments WHERE id=?", (payment_id,)).fetchone()
        if not payment or payment["status"] != "PENDING":
            await query.answer("This payment has already been reviewed.", show_alert=True)
            return
        new_status = "APPROVED" if approve else "REJECTED"
        conn.execute(
            "UPDATE payments SET status=?, reviewed_at=? WHERE id=?",
            (new_status, now_iso(), payment_id)
        )
        if approve:
            conn.execute(
                "UPDATE users SET paid_slots=paid_slots+1 WHERE user_id=?",
                (payment["user_id"],)
            )
    await query.edit_message_text(f"Payment #{payment_id}: {new_status}")
    try:
        notice = (
            "✅ Your payment is approved. Your paid Guild Bot slot is now available."
            if approve else
            "❌ Your payment was rejected. Please contact the owner if you need help."
        )
        await context.bot.send_message(payment["user_id"], notice)
    except Exception:
        logger.exception("Could not notify user about payment review")


async def handle_text(update, context):
    state = get_user_state(update.effective_user.id)
    if not state:
        return

    if state["state"] == "WAIT_UTR":
        utr = update.message.text.strip()
        if not (6 <= len(utr) <= 40) or not utr.replace("-", "").isalnum():
            await update.message.reply_text("Please send a valid UTR / Transaction Reference Number.")
            return
        try:
            with connect_db() as conn:
                cursor = conn.execute(
                    """INSERT INTO payments(user_id, amount, utr, status, created_at)
                       VALUES (?, ?, ?, 'PENDING', ?)""",
                    (update.effective_user.id, BOT_PRICE, utr, now_iso())
                )
                payment_id = cursor.lastrowid
        except sqlite3.IntegrityError:
            await update.message.reply_text("This UTR has already been submitted.")
            return
        clear_user_state(update.effective_user.id)
        await update.message.reply_text(
            f"⏳ Payment submitted.\nRequest ID: #{payment_id}\nStatus: PENDING\n"
            "Please wait for admin review."
        )
        try:
            await context.bot.send_message(
                ADMIN_ID,
                f"💳 NEW PAYMENT #{payment_id}\nUser ID: {update.effective_user.id}\n"
                f"Amount: ₹{BOT_PRICE}\nUTR: {utr}",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ APPROVE", callback_data=f"approve:{payment_id}"),
                    InlineKeyboardButton("❌ REJECT", callback_data=f"reject:{payment_id}")
                ]])
            )
        except Exception:
            logger.exception("Could not send payment request to admin")
        return

    if state["state"] == "WAIT_GUILD_ID":
        guild_id = update.message.text.strip()
        if not guild_id.isdigit():
            await update.message.reply_text("Please enter a numeric Guild ID.")
            return
        set_user_state(update.effective_user.id, "WAIT_GUILD_SCREENSHOT", guild_id)
        await update.message.reply_text("📸 Please upload the Guild screenshot.")
        return


async def handle_photo(update, context):
    state = get_user_state(update.effective_user.id)
    if not state or state["state"] != "WAIT_GUILD_SCREENSHOT":
        return
    guild_id = state["payload"]
    file_id = update.message.photo[-1].file_id
    with connect_db() as conn:
        cursor = conn.execute(
            """INSERT INTO guild_requests
               (user_id, server, guild_id, screenshot_file_id, status, created_at)
               VALUES (?, 'India', ?, ?, 'PENDING_ADMIN', ?)""",
            (update.effective_user.id, guild_id, file_id, now_iso())
        )
        request_id = cursor.lastrowid
    clear_user_state(update.effective_user.id)
    await update.message.reply_text(
        f"✅ Guild details received.\nServer: India\nGuild ID: {guild_id}\n"
        "Your launch request has been sent to the admin for processing."
    )
    try:
        await context.bot.send_photo(
            ADMIN_ID,
            photo=file_id,
            caption=(
                f"🆕 GUILD REQUEST #{request_id}\nUser ID: {update.effective_user.id}\n"
                f"Server: India\nGuild ID: {guild_id}\n"
                "Status: PENDING ADMIN REVIEW"
            )
        )
    except Exception:
        logger.exception("Could not forward guild screenshot to admin")


async def begin_guild_setup(query):
    user_id = query.from_user.id
    missing = await find_missing_channels(query.get_bot(), user_id)
    if missing:
        await query.message.reply_text(
            "Please complete channel membership verification first.",
            reply_markup=channels_keyboard(missing)
        )
        return
    user = get_user(user_id)
    if not user or user["free_slots"] + user["paid_slots"] < 1:
        await query.message.reply_text(
            "You have no available Guild Bot slots. Earn a free credit or purchase a Paid Guild Bot."
        )
        return
    set_user_state(user_id, "WAIT_GUILD_ID")
    await query.message.reply_text(
        "🌍 SERVER: INDIA\n\nPlease enter your Guild ID."
    )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "verify":
        await verify_callback(query, context)
    elif data == "home":
        await query.message.reply_text("🏆 ROCKS GUILD BOT STORE", reply_markup=main_keyboard())
    elif data == "free":
        await free_menu(query, context)
    elif data == "claim_free":
        await claim_free_credit(query)
    elif data == "paid":
        await paid_menu(query)
    elif data == "history":
        await history_menu(query)
    elif data == "owner":
        await query.message.reply_text(
            f"👑 OWNER CONTACT\n{OWNER_CONTACT}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ BACK", callback_data="home")]])
        )
    elif data == "admin":
        await admin_panel(query)
    elif data.startswith("approve:") or data.startswith("reject:"):
        action, payment_id = data.split(":", 1)
        await review_payment(query, context, int(payment_id), action == "approve")
    elif data == "guild_setup":
        await begin_guild_setup(query)


async def guild_command(update, context):
    user = get_user(update.effective_user.id)
    if not user:
        await update.message.reply_text("Please send /start first.")
        return
    if user["free_slots"] + user["paid_slots"] < 1:
        await update.message.reply_text("No available bot slots. Choose FREE GUILD BOT or PAID GUILD BOT.")
        return
    await update.message.reply_text(
        "🌍 SELECT YOUR SERVER",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🇮🇳 INDIA SERVER", callback_data="guild_setup")]
        ])
    )


async def error_handler(update, context):
    logger.exception("Unhandled Telegram update error", exc_info=context.error)


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Add your Telegram bot token to the .env file.")
    initialize_database()
    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("admin", admin_panel_command))
    application.add_handler(CommandHandler("addchannel", add_channel_command))
    application.add_handler(CommandHandler("removechannel", remove_channel_command))
    application.add_handler(CommandHandler("setprice", set_price_command))
    application.add_handler(CommandHandler("setowner", set_owner_command))
    application.add_handler(CommandHandler("stats", stats_command))
    application.add_handler(CommandHandler("pending", pending_command))
    application.add_handler(CommandHandler("guild", guild_command))
    application.add_handler(CallbackQueryHandler(callback_handler))
    application.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    application.add_error_handler(error_handler)
    logger.info("ROCKS GUILD BOT STORE starting...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


async def admin_panel_command(update, context):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Not authorized.")
        return
    await update.message.reply_text(
        "🛠 ADMIN PANEL\n\n/addchannel CHAT_ID | TITLE | INVITE_URL | public/private\n"
        "/removechannel CHAT_ID\n/setprice AMOUNT\n/setowner @username\n/stats\n/pending"
    )


if __name__ == "__main__":
    main()
