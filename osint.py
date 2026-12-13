import os
import json
import sqlite3
import threading
import time
import requests
from http.server import HTTPServer, BaseHTTPRequestHandler
import telebot

# ============ CONFIGURATION ============
BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN")
ADMIN_ID = 5989928539  # Aapki Admin ID
APP_URL = "https://osint-kblt.onrender.com"  # Aapka Render App URL

DB_FILE = "users.db"
BACKUP_FILE = "users_backup.json"
FIFTEEN_DAYS_SECONDS = 15 * 24 * 60 * 60
MAX_APPROVE_TRIES = 5

bot = telebot.TeleBot(BOT_TOKEN)


# ============ DATABASE SETUP ============
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    # status column add kiya hai active/blocked track karne ke liye
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        first_name TEXT,
        status TEXT DEFAULT 'active'
    )''')
    conn.commit()
    conn.close()


def add_user(user_id, first_name):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO users (user_id, first_name, status) VALUES (?, ?, 'active')", (user_id, first_name))
    # Agar user pehle se hai aur dobara start kiya ya block khol diya, toh active kar do
    c.execute("UPDATE users SET status = 'active', first_name = ? WHERE user_id = ?", (first_name, user_id))
    conn.commit()
    conn.close()


def get_all_users():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT user_id FROM users WHERE status = 'active'")
    users = c.fetchall()
    conn.close()
    return [user[0] for user in users]


def mark_user_blocked(user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("UPDATE users SET status = 'blocked' WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def export_users_json():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT user_id, first_name, status FROM users")
    rows = c.fetchall()
    conn.close()

    data = [
        {"user_id": r[0], "first_name": r[1], "status": r[2]}
        for r in rows
    ]
    with open(BACKUP_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return len(data)


def import_users_from_json(file_path):
    with open(file_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        return 0

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    saved = 0
    for item in data:
        uid = item.get("user_id")
        if uid is None:
            continue
        fname = item.get("first_name") or "User"
        status = item.get("status") if item.get("status") in ("active", "blocked") else "active"
        c.execute(
            """INSERT INTO users (user_id, first_name, status)
               VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                   first_name = excluded.first_name,
                   status = excluded.status""",
            (int(uid), fname, status)
        )
        saved += 1
    conn.commit()
    conn.close()
    return saved


def send_json_to_admin(chat_id=ADMIN_ID, title="15-Day Auto JSON Backup"):
    total = export_users_json()
    try:
        with open(BACKUP_FILE, "rb") as doc:
            bot.send_document(
                chat_id=chat_id,
                document=doc,
                caption=f"💾 **{title}**\n👥 Total Users: `{total}`",
                parse_mode="Markdown"
            )
    except Exception as e:
        print(f"JSON send error: {e}")


# ============ KEEPALIVE SERVER (Render ke liye) ============
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Bot is running successfully!")

    def log_message(self, format, *args):
        pass


def start_keepalive_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()


def run_keepalive_in_thread():
    server_thread = threading.Thread(target=start_keepalive_server, daemon=True)
    server_thread.start()


# ============ SELF-PING & 15-DAY AUTO BACKUP WORKER ============
def self_ping():
    while True:
        try:
            time.sleep(300)  # Har 5 minute (300 seconds) baad khud ko ping karega
            response = requests.get(APP_URL)
            print(f"Self-ping sent successfully! Status Code: {response.status_code}")
        except Exception as e:
            print(f"Self-ping error: {e}")


def auto_15_day_backup():
    while True:
        try:
            time.sleep(FIFTEEN_DAYS_SECONDS)  # Har 15 din baad
            conn = sqlite3.connect(DB_FILE)
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM users")
            count = c.fetchone()[0]
            conn.close()
            if count > 0:
                send_json_to_admin(chat_id=ADMIN_ID, title="15-Day Auto JSON Backup")
        except Exception as e:
            print(f"15-day backup error: {e}")


def run_self_ping_in_thread():
    ping_thread = threading.Thread(target=self_ping, daemon=True)
    ping_thread.start()
    backup_thread = threading.Thread(target=auto_15_day_backup, daemon=True)
    backup_thread.start()


# ============ JOIN REQUEST HANDLER (ACCEPT ONLY, NO REJECT) ============
@bot.chat_join_request_handler()
def accept_join_request(message):
    user_id = message.from_user.id
    first_name = message.from_user.first_name or "User"
    chat_id = message.chat.id

    approved = False
    for attempt in range(1, MAX_APPROVE_TRIES + 1):
        try:
            bot.approve_chat_join_request(chat_id=chat_id, user_id=user_id)
            approved = True
            break
        except Exception as e:
            err_str = str(e).lower()
            if "user_already_participant" in err_str or "already a member" in err_str:
                approved = True
                break
            print(f"Approve attempt {attempt}/{MAX_APPROVE_TRIES} failed for user {user_id}: {e}")
            if attempt < MAX_APPROVE_TRIES:
                time.sleep(1.5)

    if approved:
        try:
            add_user(user_id, first_name)
            welcome_text = f"Hello {first_name}! 👋\n\nYour join request has been accepted. Welcome! /start"
            bot.send_message(chat_id=user_id, text=welcome_text)
            print(f"Approved join request for user {user_id}")
        except Exception as e:
            print(f"Post-approve error for user {user_id}: {e}")


# ============ START COMMAND ============
@bot.message_handler(commands=['start'])
def send_welcome(message):
    user_id = message.from_user.id
    first_name = message.from_user.first_name or "User"
    add_user(user_id, first_name)

    if user_id == ADMIN_ID:
        bot.reply_to(
            message,
            "Hello Admin! ✅\n\nCommands available:\n"
            "👉 `/broadcast` - Sabhi ko message bhejne ke liye\n"
            "👉 `/status` - Database & Storage stats dekhne ke liye\n"
            "👉 `/json` - Abhi ke users ka JSON lene ke liye\n"
            "👉 `/backup` - JSON file par reply karke DB me wapas save karne ke liye",
            parse_mode='Markdown'
        )
    else:
        bot.reply_to(message, "👋 Hey! Add me to your group & channel to accept join request automatically! 😊")


# ============ JSON EXPORT COMMAND (Admin Only) ============
@bot.message_handler(commands=['json'])
def json_command(message):
    if message.from_user.id != ADMIN_ID:
        return
    send_json_to_admin(chat_id=message.chat.id, title="Current Users JSON")


# ============ BACKUP RESTORE ON REPLY (Admin Only) ============
@bot.message_handler(commands=['backup'])
def backup_command(message):
    if message.from_user.id != ADMIN_ID:
        return

    doc = None
    if message.reply_to_message and message.reply_to_message.document:
        doc = message.reply_to_message.document
    elif message.document:
        doc = message.document

    if not doc:
        bot.reply_to(message, "⚠️ JSON file bhejein aur us file par reply karke `/backup` likhein taaki data database me save ho jaye.")
        return

    try:
        file_info = bot.get_file(doc.file_id)
        downloaded = bot.download_file(file_info.file_path)
        temp_json = "restore_input.json"
        with open(temp_json, "wb") as f:
            f.write(downloaded)

        saved_count = import_users_from_json(temp_json)
        if os.path.exists(temp_json):
            os.remove(temp_json)

        bot.reply_to(message, f"✅ `{saved_count}` users ka data database (`users.db`) me save ho gaya!", parse_mode='Markdown')
    except Exception as e:
        bot.reply_to(message, f"❌ Backup save error: {e}")


# ============ STATUS / STORAGE COMMAND (Admin Only) ============
@bot.message_handler(commands=['status', 'stats'])
def status_command(message):
    if message.from_user.id != ADMIN_ID:
        return

    try:
        # Database file size check karein
        if os.path.exists(DB_FILE):
            file_size_bytes = os.path.getsize(DB_FILE)
            file_size_kb = file_size_bytes / 1024
        else:
            file_size_kb = 0

        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()

        # Total users count
        c.execute("SELECT COUNT(*) FROM users")
        total_users = c.fetchone()[0]

        # Active users count
        c.execute("SELECT COUNT(*) FROM users WHERE status = 'active'")
        active_users = c.fetchone()[0]

        # Blocked users count
        c.execute("SELECT COUNT(*) FROM users WHERE status = 'blocked'")
        blocked_users = c.fetchone()[0]

        conn.close()

        status_text = (
            f"📊 **Bot & Database Status:**\n\n"
            f"👥 Total Users: `{total_users}`\n"
            f"🟢 Active Users: `{active_users}`\n"
            f"❌ Blocked Bot: `{blocked_users}`\n"
            f"💾 Database Size: `{file_size_kb:.2f} KB`\n"
            f"📁 File: `{DB_FILE}`"
        )
        bot.reply_to(message, status_text, parse_mode='Markdown')
    except Exception as e:
        bot.reply_to(message, f"Error getting status: {e}")


# ============ ADVANCED BROADCAST SYSTEM (Admin Only) ============
@bot.message_handler(commands=['broadcast'])
def broadcast_command(message):
    if message.from_user.id != ADMIN_ID:
        return

    msg = bot.reply_to(message, "📢 **Broadcast Mode On!**\n\nAb aap jo bhi bhejna chahte hain (Text, Image + Caption, Video, Link), wo yahan forward ya send karein:")
    bot.register_next_step_handler(msg, process_broadcast)


def process_broadcast(message):
    if message.from_user.id != ADMIN_ID:
        return

    users = get_all_users()
    success = 0
    failed = 0

    status_msg = bot.reply_to(message, f"📢 Broadcasting to {len(users)} active users... Please wait ⏳")

    for user_id in users:
        try:
            bot.copy_message(chat_id=user_id, from_chat_id=message.chat.id, message_id=message.message_id)
            success += 1
        except Exception as e:
            failed += 1
            mark_user_blocked(user_id)  # Agar user ne block kiya toh database me status 'blocked' kar do
            print(f"Failed to send broadcast to {user_id}: {e}")

    bot.edit_message_text(
        chat_id=message.chat.id,
        message_id=status_msg.message_id,
        text=f"✅ **Broadcast Completed!**\n\nSuccessfully sent: `{success}`\nFailed / Blocked: `{failed}`",
        parse_mode='Markdown'
    )


if __name__ == "__main__":
    init_db()
    run_keepalive_in_thread()
    run_self_ping_in_thread()  # 24/7 active rakhne ke liye self-ping thread start kiya
    print("Bot is starting with Self-Ping, Advanced Broadcast, Status & Keepalive system...")
    bot.infinity_polling()
            
