import re
import secrets
import time

from . import accounts, tasks
from .store import FormError, database, one

CODE_SECONDS = 10 * 60
REQUEST_WAIT = 60
RECOVER_BUTTON = "Recover RoomRent password"


def bot_username():
    if not tasks.bot_token():
        raise FormError("Telegram recovery is unavailable. Ask your RoomRent administrator.")
    try:
        bot = tasks.telegram_call("getMe", {})
    except tasks.TelegramError:
        raise FormError("RoomRent could not reach Telegram. Try again later.") from None
    name = bot.get("username", "")
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", name):
        raise FormError("Telegram recovery is unavailable. Ask your RoomRent administrator.")
    return name


def start_pairing(db, account_id, name):
    token = secrets.token_urlsafe(24)
    now = int(time.time())
    db.execute("DELETE FROM telegram_account_pairings WHERE expires_at<=?", (now,))
    db.execute("""
        INSERT INTO telegram_account_pairings(account_id,bot_key,token_hash,expires_at) VALUES (?,?,?,?)
        ON CONFLICT(account_id) DO UPDATE SET
            bot_key=excluded.bot_key,token_hash=excluded.token_hash,expires_at=excluded.expires_at
    """, (account_id, tasks.telegram_bot_key(), accounts.digest(token), now + CODE_SECONDS))
    return {"link": f"https://t.me/{name}?start=rr_{token}"}


def unlink(db, account_id):
    db.execute("DELETE FROM telegram_account_pairings WHERE account_id=?", (account_id,))
    db.execute("DELETE FROM telegram_account_links WHERE account_id=?", (account_id,))


def pair(db, bot_key, chat_id, token, now):
    account = one(db, """
        SELECT p.account_id FROM telegram_account_pairings p JOIN accounts a ON a.id=p.account_id
        WHERE p.bot_key=? AND p.token_hash=? AND p.expires_at>? AND a.active=1
    """, (bot_key, accounts.digest(token), now))
    if not account:
        return "This RoomRent link is unavailable. Get a new link from My account in RoomRent."
    account_id = account["account_id"]
    if one(db, "SELECT account_id FROM telegram_account_links WHERE bot_key=? AND chat_id=? AND account_id<>?",
           (bot_key, chat_id, account_id)):
        return "This Telegram chat is already linked to another RoomRent account."
    db.execute("""
        INSERT INTO telegram_account_links(account_id,bot_key,chat_id) VALUES (?,?,?)
        ON CONFLICT(account_id) DO UPDATE SET bot_key=excluded.bot_key,chat_id=excluded.chat_id,
            code_hash=NULL,expires_at=NULL,last_requested=0
    """, (account_id, bot_key, chat_id))
    db.execute("DELETE FROM telegram_account_pairings WHERE account_id=?", (account_id,))
    return "Telegram recovery is linked. Send /recover here if you forget your RoomRent password."


def recovery_reply(db, bot_key, chat_id, now):
    account = one(db, """
        SELECT l.account_id,l.expires_at,l.last_requested,a.username
        FROM telegram_account_links l JOIN accounts a ON a.id=l.account_id
        WHERE l.bot_key=? AND l.chat_id=? AND a.active=1 AND a.password_hash IS NOT NULL
    """, (bot_key, chat_id))
    if not account:
        return None, None
    if account["last_requested"] + REQUEST_WAIT > now:
        return None, None
    db.execute("UPDATE telegram_account_links SET last_requested=? WHERE account_id=?",
               (now, account["account_id"]))
    if account["expires_at"] and account["expires_at"] > now:
        return "Your previous RoomRent code is still valid. Use it on the Forgot password screen.", None
    code = secrets.token_urlsafe(24)
    code_hash = accounts.digest(code)
    db.execute("UPDATE telegram_account_links SET code_hash=?,expires_at=? WHERE account_id=?",
               (code_hash, now + CODE_SECONDS, account["account_id"]))
    return (f"RoomRent username: {account['username']}\n\nPassword recovery code:\n{code}\n\n"
            "Use it once on the RoomRent Forgot password screen within 10 minutes.", code_hash)


def process_update(bot_key, update):
    entry = update.get("message") or update.get("my_chat_member") or {}
    chat = entry.get("chat", {})
    chat_id = chat.get("id")
    if type(chat_id) is not int or not 0 < abs(chat_id) < 2**52:
        return
    if chat.get("type") in ("group", "supergroup") and chat_id < 0:
        with database(write=True) as db:
            db.execute("""
                INSERT INTO telegram_staff_groups(bot_key,chat_id,title) VALUES (?,?,?)
                ON CONFLICT(bot_key,chat_id) DO UPDATE SET title=excluded.title
            """, (bot_key, chat_id, chat.get("title", "")))
        return
    if chat.get("type") != "private" or chat_id <= 0 or entry.get("from", {}).get("id") != chat_id:
        return
    text = entry.get("text", "")
    date = entry.get("date")
    now = int(time.time())
    if not isinstance(text, str) or type(date) is not int or not 0 <= now - date < CODE_SECONDS:
        return
    match = re.fullmatch(r"/start rr_(" + accounts.CODE_PATTERN + r")", text)
    if not match and text not in ("/recover", RECOVER_BUTTON):
        return
    with database(write=True) as db:
        if match:
            reply, code_hash = pair(db, bot_key, chat_id, match[1], now), None
        else:
            reply, code_hash = recovery_reply(db, bot_key, chat_id, now)
    if not reply:
        return
    payload = {"chat_id": chat_id, "text": reply}
    if match and reply.startswith("Telegram recovery is linked."):
        payload["reply_markup"] = {"keyboard": [[{"text": RECOVER_BUTTON}]], "resize_keyboard": True}
    try:
        tasks.telegram_call("sendMessage", payload)
    except tasks.TelegramError:
        if code_hash:
            with database(write=True) as db:
                db.execute("""
                    UPDATE telegram_account_links SET code_hash=NULL,expires_at=NULL
                    WHERE bot_key=? AND chat_id=? AND code_hash=?
                """, (bot_key, chat_id, code_hash))


def poll(bot_key, offset):
    with database() as db:
        enabled = one(db, """
            SELECT 1 FROM telegram_account_links WHERE bot_key=?
            UNION ALL SELECT 1 FROM telegram_account_pairings WHERE bot_key=? AND expires_at>? LIMIT 1
        """, (bot_key, bot_key, int(time.time())))
    if not enabled:
        return None, False
    options = {"allowed_updates": ["message", "my_chat_member"], "timeout": 4}
    if offset is not None:
        options["offset"] = offset
    updates = tasks.telegram_call("getUpdates", options)
    for update in updates:
        process_update(bot_key, update)
        offset = update["update_id"] + 1
    return offset, bool(updates)
