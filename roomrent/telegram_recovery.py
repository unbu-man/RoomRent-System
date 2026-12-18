import os
import re
import secrets
import time
from ipaddress import IPv4Address, IPv4Network
from urllib.parse import urlencode, urlsplit

from . import accounts, tasks, telegram_group, telegram_meters, telegram_records
from .telegram_accounts import (
    CODE_SECONDS, CONFIRM_BUTTON, COUNT_BUTTON, CREATE_BUTTONS, DELETE_BUTTON, RECOVER_BUTTON, USERS_BUTTON,
    account_count_reply, account_keyboard, creation_reply, deletion_callback, deletion_reply, keyboard,
    linked_account, user_list_reply,
)
from .store import FormError, database, one

REQUEST_WAIT = 60
SET_PASSWORD_BUTTON = "Set RoomRent password"
LAN_NETWORKS = tuple(IPv4Network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
PAIR_SUCCESS = "Telegram is linked to your RoomRent account."
SETUP_GUIDE = (
    "Set up a new account\n"
    "1. Get a setup code from the RoomRent Developer.\n"
    "2. Send /setup CODE in this private chat. Replace CODE with the code you received.\n"
    "3. Tap Set RoomRent password, choose and confirm your password, then tap Save new password.\n"
    "4. Sign in to RoomRent with your username and new password.\n\n"
    "If the form button is unavailable, choose Set up new account on the RoomRent sign-in page "
    "and enter the code from the bot’s latest setup message."
)
RECOVERY_GUIDE = (
    "Reset a forgotten password\n"
    "1. Send /recover or tap Recover RoomRent password.\n"
    "2. Tap Reset RoomRent password, choose and confirm your new password, then tap Save new password.\n"
    "3. Sign in to RoomRent with your new password.\n\n"
    "If the form button is unavailable, choose Forgot password? on the RoomRent sign-in page "
    "and enter the code from this chat within 10 minutes."
)
DEVELOPER_GUIDE = (
    "Create an Owner or Staff account\n"
    "1. Tap Create staff account or Create owner account, or send /create staff or /create owner.\n"
    "2. Send the username and full name in one message, for example sokha Sokha Chan.\n"
    "3. Tap Confirm account and share the invite or setup code privately with the new user. "
    "They can send /setup CODE here to set their first password.\n\n"
    "For an existing Owner or Staff account, send /recover followed by the username, for example /recover owner.\n"
    "To delete an Owner or Staff account, check /users, send /delete USERNAME, then confirm in this private chat.\n"
    "Send /boturl to check the address used in password reset links."
)
DEVELOPER_RECOVERY_GUIDE = (
    "This chat is linked to a RoomRent Developer account.\n\n"
    "To recover an Owner or Staff account, send /recover and their username. Example: /recover owner\n"
    "For the Developer password, use your saved recovery code or request one from the RoomRent server terminal."
)


def bot_username():
    if not tasks.bot_token():
        raise FormError("Telegram recovery is unavailable. Ask your RoomRent administrator.")
    try:
        bot = tasks.telegram_call("getMe", {})
    except tasks.TelegramError:
        raise FormError("RoomRent could not reach Telegram. Try again later.") from None
    name = bot.get("username") if isinstance(bot, dict) else None
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]{5,32}", name):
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
    db.execute("DELETE FROM telegram_account_creation WHERE account_id=?", (account_id,))
    db.execute("DELETE FROM telegram_account_deletion WHERE account_id=?", (account_id,))
    db.execute("DELETE FROM telegram_account_pairings WHERE account_id=?", (account_id,))
    return PAIR_SUCCESS


def claim_setup(db, bot_key, chat_id, code, now):
    account = one(db, """
        SELECT id FROM accounts WHERE recovery_hash=? AND recovery_expires>? AND active=1
            AND password_hash IS NULL AND role IN ('owner','staff')
    """, (accounts.digest(code), now))
    if not account:
        return ("This RoomRent invite is invalid, expired, or already used. Send /start to check for a pending setup, "
                "or ask the Developer for a fresh code and send /setup with that code.")
    if one(db, "SELECT 1 FROM telegram_account_links WHERE bot_key=? AND chat_id=?", (bot_key, chat_id)):
        return "This Telegram chat is already linked to a RoomRent account. Open the invite from the new account holder's Telegram."
    db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) VALUES (?,?,?)",
               (account["id"], bot_key, chat_id))
    db.execute("UPDATE accounts SET recovery_hash=NULL,recovery_expires=NULL WHERE id=?", (account["id"],))
    return None


def app_origin(value):
    if any(char.isspace() or char == "\\" for char in value):
        return None
    try:
        origin = urlsplit(value)
        if (origin.scheme not in ("http", "https") or not origin.hostname or origin.username is not None
                or origin.path not in ("", "/") or origin.query or origin.fragment or origin.port == 0):
            return None
    except ValueError:
        return None
    return f"{origin.scheme}://{origin.netloc}"


def bot_app_origin(db, bot_key):
    setting = one(db, "SELECT app_origin FROM telegram_bot_settings WHERE bot_key=?", (bot_key,))
    return setting["app_origin"] if setting else app_origin(os.getenv("ROOMRENT_APP_URL", "").strip())


def bot_url_reply(db, bot_key, account, value):
    if not account or account["role"] != accounts.DEVELOPER or not account["password_set"]:
        return "Only the linked RoomRent Developer can change the bot address."
    if not value:
        current = bot_app_origin(db, bot_key) or "No address set"
        return (f"RoomRent address in this bot: {current}\n\n"
                "To use your Mac's Wi-Fi address, send /boturl followed by the address and port.")
    if value == "default":
        db.execute("DELETE FROM telegram_bot_settings WHERE bot_key=?", (bot_key,))
        current = bot_app_origin(db, bot_key) or "No address set"
        return f"Bot is using the server's configured RoomRent address.\n{current}"
    origin = app_origin(value)
    try:
        address = IPv4Address(urlsplit(origin).hostname) if origin else None
        allowed = address is not None and any(address in network for network in LAN_NETWORKS)
    except ValueError:
        allowed = False
    if not allowed:
        return "Send your Mac's local RoomRent address. Example: /boturl http://192.168.1.20:8000"
    db.execute("""
        INSERT INTO telegram_bot_settings(bot_key,app_origin) VALUES (?,?)
        ON CONFLICT(bot_key) DO UPDATE SET app_origin=excluded.app_origin
    """, (bot_key, origin))
    return f"RoomRent password links now open {origin}/. Send /recover owner for a new code."


def password_reply(db, bot_key, account, now):
    role = account["role"]
    setup = not account["password_set"]
    buttons = keyboard([[SET_PASSWORD_BUTTON]]) if setup else account_keyboard(role)
    if role == accounts.DEVELOPER:
        return DEVELOPER_RECOVERY_GUIDE, None, buttons
    if account["expires_at"] and account["expires_at"] > now:
        return "Your previous RoomRent code is still valid. Use its message to finish setting your password.", None, buttons
    if account["last_requested"] + REQUEST_WAIT > now:
        return "Wait one minute before requesting another code.", None, buttons
    code = secrets.token_urlsafe(24)
    code_hash = accounts.digest(code)
    db.execute("UPDATE telegram_account_links SET last_requested=?,code_hash=?,expires_at=? WHERE account_id=?",
               (now, code_hash, now + CODE_SECONDS, account["account_id"]))
    return code_reply(account["username"], code, code_hash, bot_app_origin(db, bot_key), setup=setup)


def code_reply(username, code, code_hash, origin, *, setup=False):
    title = "Password setup code" if setup else "Password recovery code"
    page = "Set up new account" if setup else "Forgot password?"
    reply = (f"RoomRent username: {username}\n\n{title}:\n{code}\n\n"
             f"On the RoomRent sign-in page, choose {page}, enter the code, "
             "and choose and confirm your password within 10 minutes.")
    copy_label = "Copy setup code" if setup else "Copy recovery code"
    rows = [[{"text": copy_label, "copy_text": {"text": code}}]]
    if origin:
        fields = {"username": username, "code": code}
        if setup:
            fields["setup"] = "1"
        link = f"{origin}/#set-password?{urlencode(fields)}"
        button = SET_PASSWORD_BUTTON if setup else "Reset RoomRent password"
        reply += f"\n\nRoomRent address: {origin}/\n\nTap {button} to open the form and enter your new password."
        rows.insert(0, [{"text": button, "url": link}])
    return reply, code_hash, {"inline_keyboard": rows}


def recovery_reply(db, bot_key, account, username, now):
    if not username:
        return password_reply(db, bot_key, account, now)
    handle = accounts.username(username)
    if account["role"] != accounts.DEVELOPER:
        if handle != account["username"]:
            return "This chat can recover only the RoomRent account linked to it. Send /recover.", None, None
        return password_reply(db, bot_key, account, now)
    buttons = account_keyboard(account["role"])
    target = one(db, """
        SELECT id FROM accounts WHERE username=? AND active=1 AND password_hash IS NOT NULL
        AND role IN ('owner','staff')
    """, (handle,))
    if not target:
        return "Choose an active Owner or Staff account with a password. Send /users to see usernames.", None, buttons
    result = accounts.issue_code(db, target["id"], CODE_SECONDS)
    return code_reply(result["username"], result["code"], accounts.digest(result["code"]), bot_app_origin(db, bot_key))


def private_reply(db, bot_key, chat_id, text, now, bot_name=""):
    match = re.fullmatch(r"/start rr_(" + accounts.CODE_PATTERN + r")", text)
    if match:
        reply = pair(db, bot_key, chat_id, match[1], now)
        if reply != PAIR_SUCCESS:
            return reply, None, None
    invite = re.fullmatch(r"(?:/start setup_|/setup )(" + accounts.CODE_PATTERN + r")", text)
    if invite:
        if error := claim_setup(db, bot_key, chat_id, invite[1], now):
            return error, None, None
        text = SET_PASSWORD_BUTTON
    command = text.partition(" ")[0]
    if command == "/setup":
        return SETUP_GUIDE, None, None
    listing = text == USERS_BUTTON or command == "/users"
    account = linked_account(db, bot_key, chat_id)
    if command == "/boturl":
        return bot_url_reply(db, bot_key, account, text.partition(" ")[2].strip()), None, None
    if not account:
        if telegram_meters.scan_command(text):
            return "Sign in to RoomRent and choose My account → Link Telegram to scan meter photos here.", None, None
        if command == "/recover" or text == RECOVER_BUTTON:
            return ("This chat has no linked RoomRent account. Ask the RoomRent Developer for a recovery code, "
                    "then use Forgot password? on the sign-in page. To enable future recovery, open My account → Link Telegram.",
                    None, None)
        reply = (SETUP_GUIDE + "\n\n"
                 "Forgot your password? Ask the RoomRent Developer for a recovery code and use it under Forgot password? "
                 "on the RoomRent sign-in page. "
                 "For future Telegram recovery, sign in to RoomRent and choose My account → Link Telegram."
                 if listing or command in ("/create", "/delete") or text in (
                     DELETE_BUTTON, "/start", "/help", "/recover", RECOVER_BUTTON, "/count", COUNT_BUTTON, *CREATE_BUTTONS
                 ) else None)
        return reply, None, None
    if not account["password_set"]:
        if text == "/help":
            return ("Continue setting up your RoomRent account. Open Set RoomRent password in the latest setup message. "
                    "Choose and confirm your password, then sign in to RoomRent. Send /start if you need another setup message.",
                    None, keyboard([[SET_PASSWORD_BUTTON]]))
        if text in ("/start", SET_PASSWORD_BUTTON, "/recover", RECOVER_BUTTON):
            return password_reply(db, bot_key, account, now)
        return "Finish setting your RoomRent password first.", None, keyboard([[SET_PASSWORD_BUTTON]])
    if match or text in ("/start", "/help"):
        if text != "/help":
            db.execute("DELETE FROM telegram_account_creation WHERE account_id=?", (account["account_id"],))
            db.execute("DELETE FROM telegram_account_deletion WHERE account_id=?", (account["account_id"],))
        guide = DEVELOPER_GUIDE if account["role"] == accounts.DEVELOPER else RECOVERY_GUIDE
        return PAIR_SUCCESS + "\n\n" + guide, None, account_keyboard(account["role"])
    if telegram_meters.scan_command(text):
        if account["role"] not in ("owner", "staff"):
            return "Meter photo scanning is available to linked Owner and Staff accounts.", None, None
        reply, markup = telegram_meters.photo_prompt(db, text)
        return reply, None, markup
    if text in ("/count", COUNT_BUTTON):
        if account["role"] != accounts.DEVELOPER:
            return "Only the RoomRent Developer can view account counts.", None, account_keyboard(account["role"])
        return account_count_reply(db), None, None
    if listing:
        if account["role"] != accounts.DEVELOPER:
            return "Only the RoomRent Developer can view the user list.", None, account_keyboard(account["role"])
        return user_list_reply(db, text), None, None
    if command == "/recover" or text == RECOVER_BUTTON:
        db.execute("DELETE FROM telegram_account_creation WHERE account_id=?", (account["account_id"],))
        db.execute("DELETE FROM telegram_account_deletion WHERE account_id=?", (account["account_id"],))
        return recovery_reply(db, bot_key, account, text.partition(" ")[2].strip() if command == "/recover" else "", now)
    if command == "/delete" or text == DELETE_BUTTON:
        reply, buttons = deletion_reply(db, account, text, now)
        return reply, None, buttons
    reply, reply_keyboard = creation_reply(db, account, text, now, bot_name)
    return reply, None, reply_keyboard


def process_meter_photo(bot_key, chat_id, entry):
    message_id = entry.get("message_id")
    if type(message_id) is not int or message_id <= 0:
        return
    with database() as db:
        account = linked_account(db, bot_key, chat_id)
        if not account or not account["password_set"] or account["role"] not in ("owner", "staff"):
            return
        selection = telegram_meters.photo_meter(entry)
        meter = telegram_meters.active_meter(db, *selection) if selection else None
    preview = None
    if not selection:
        reply = telegram_meters.SCAN_GUIDE
    elif not meter:
        room, kind = selection
        reply = f"Room {room} has no active {kind} meter."
    else:
        reply, preview = telegram_meters.read_photo(entry, selection[1])
    telegram_records.send_message(chat_id, reply, reply_to=message_id, preview=preview)


def process_update(bot_key, update):
    if isinstance(update.get("callback_query"), dict):
        query = update["callback_query"]
        if str(query.get("data", "")).startswith("acct:"):
            deletion_callback(bot_key, query)
        else:
            telegram_group.callback(bot_key, query)
        return
    entry = update.get("message") or update.get("my_chat_member") or {}
    chat = entry.get("chat", {})
    chat_id = chat.get("id")
    if type(chat_id) is not int or not 0 < abs(chat_id) < 2**52:
        return
    if chat.get("type") in ("group", "supergroup") and chat_id < 0:
        if tasks.telegram_task_alerts_enabled():
            with database(write=True) as db:
                db.execute("""
                    INSERT INTO telegram_staff_groups(bot_key,chat_id,title) VALUES (?,?,?)
                    ON CONFLICT(bot_key,chat_id) DO UPDATE SET title=excluded.title
                """, (bot_key, chat_id, chat.get("title", "")))
            if ("message" in update and str(chat_id) == tasks.telegram_target()
                    and type(entry.get("date")) is int and 0 <= time.time() - entry["date"] < CODE_SECONDS):
                telegram_group.message(bot_key, chat_id, entry)
        return
    if chat.get("type") != "private" or chat_id <= 0 or entry.get("from", {}).get("id") != chat_id:
        return
    date = entry.get("date")
    now = int(time.time())
    if type(date) is not int or not 0 <= now - date < CODE_SECONDS:
        return
    if isinstance(entry.get("photo"), list) and entry["photo"]:
        message_id = entry.get("message_id")
        if (type(message_id) is int and message_id > 0 and not telegram_meters.photo_meter(entry)
                and telegram_records.collect_photo(bot_key, chat_id, entry)):
            return
        process_meter_photo(bot_key, chat_id, entry)
        return
    text = entry.get("text", "")
    if not isinstance(text, str) or not (text := text.strip()):
        return
    if telegram_records.record_command(text):
        message_id = entry.get("message_id")
        if type(message_id) is int and message_id > 0:
            telegram_records.process_text(bot_key, chat_id, text, message_id)
        return
    bot_name = ""
    if text == CONFIRM_BUTTON:
        with database() as db:
            account = linked_account(db, bot_key, chat_id)
        if account and account["role"] == accounts.DEVELOPER:
            try:
                bot_name = bot_username()
            except FormError:
                pass
    with database(write=True) as db:
        reply, code_hash, buttons = private_reply(db, bot_key, chat_id, text, now, bot_name)
    if not reply:
        return
    payload = {"chat_id": chat_id, "text": reply, "link_preview_options": {"is_disabled": True}}
    if buttons:
        payload["reply_markup"] = buttons
    if code_hash:
        payload["protect_content"] = True
    try:
        tasks.telegram_call("sendMessage", payload)
    except tasks.TelegramError as error:
        if buttons and (rows := buttons.get("inline_keyboard")) and error.status_code == 400:
            # Keep the copy button if Telegram rejects a local URL. Plain text
            # still delivers the protected code if the copy button is rejected.
            payload["text"] = reply.split("\n\nTap ", 1)[0]
            copy_rows = [row for row in rows if all("copy_text" in button for button in row)]
            alternatives = [{"inline_keyboard": copy_rows}, None] if copy_rows and copy_rows != rows else [None]
            for markup in alternatives:
                if markup:
                    payload["reply_markup"] = markup
                else:
                    payload.pop("reply_markup", None)
                try:
                    tasks.telegram_call("sendMessage", payload)
                    return
                except tasks.TelegramError as retry_error:
                    if retry_error.status_code != 400:
                        break
        if code_hash:
            with database(write=True) as db:
                db.execute("""
                    UPDATE telegram_account_links SET code_hash=NULL,expires_at=NULL,last_requested=0
                    WHERE bot_key=? AND chat_id=? AND code_hash=?
                """, (bot_key, chat_id, code_hash))
                db.execute("""
                    UPDATE accounts SET recovery_hash=NULL,recovery_expires=NULL WHERE recovery_hash=?
                    AND role IN ('owner','staff')
                """, (code_hash,))


def poll(bot_key, offset, *, timeout=5):
    # Private account confirmations also need callbacks when staff alerts are off.
    allowed = ["message", "callback_query"]
    if tasks.telegram_task_alerts_enabled():
        allowed.append("my_chat_member")
    options = {"allowed_updates": allowed, "timeout": timeout}
    if offset is not None:
        options["offset"] = offset
    updates = tasks.telegram_call("getUpdates", options)
    if not isinstance(updates, list):
        raise tasks.TelegramError("Invalid Telegram update list.")
    for update in updates:
        process_update(bot_key, update)
        offset = update["update_id"] + 1
    return offset, bool(updates)
