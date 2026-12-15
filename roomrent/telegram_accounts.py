"""Private Telegram account administration. Never accept group account actions."""
import re
import secrets
import time

from . import accounts, tasks, telegram_meters, telegram_records
from .store import FormError, database, one

CODE_SECONDS = 10 * 60
RECOVER_BUTTON = "Recover RoomRent password"
DELETE_BUTTON = "🗑 លុបគណនី"
COUNT_BUTTON = "Account count"
USERS_BUTTON = "Show users"
USER_PAGE_SIZE = 10
CREATE_BUTTONS = {"Create staff account": "staff", "Create owner account": "owner"}
CONFIRM_BUTTON = "Confirm account"
CANCEL_BUTTON = "Cancel"


def linked_account(db, bot_key, chat_id):
    return one(db, """
        SELECT l.account_id,l.expires_at,l.last_requested,a.username,a.role,
            a.password_hash IS NOT NULL AS password_set
        FROM telegram_account_links l JOIN accounts a ON a.id=l.account_id
        WHERE l.bot_key=? AND l.chat_id=? AND a.active=1
    """, (bot_key, chat_id))


def keyboard(rows):
    return {"keyboard": [[{"text": button} for button in row] for row in rows], "resize_keyboard": True}


def account_keyboard(role):
    if role == accounts.DEVELOPER:
        return keyboard([list(CREATE_BUTTONS), [USERS_BUTTON, COUNT_BUTTON], [RECOVER_BUTTON], [DELETE_BUTTON]])
    return keyboard([[RECOVER_BUTTON], [telegram_records.RECORD_BUTTON], [telegram_meters.SCAN_BUTTON]])


def account_count_reply(db):
    counts = one(db, """
        SELECT COUNT(*) AS total,
               COUNT(CASE WHEN role='developer' THEN 1 END) AS developers,
               COUNT(CASE WHEN role='owner' THEN 1 END) AS owners,
               COUNT(CASE WHEN role='staff' THEN 1 END) AS staff,
               COUNT(CASE WHEN active=1 AND password_hash IS NOT NULL THEN 1 END) AS ready,
               COUNT(CASE WHEN active=1 AND password_hash IS NULL THEN 1 END) AS pending,
               COUNT(CASE WHEN active=0 THEN 1 END) AS disabled
        FROM accounts
    """)
    return ("RoomRent accounts: {total}\nDeveloper: {developers}\nOwner: {owners}\nStaff: {staff}\n\n"
            "Active: {ready}\nSetup pending: {pending}\nDisabled: {disabled}").format(**counts)


def user_list_reply(db, text):
    match = re.fullmatch(r"/users(?: ([1-9][0-9]{0,8}))?", text)
    if text != USERS_BUTTON and not match:
        return "Use /users or send a page number, for example /users 2."
    page = int(match[1]) if match and match[1] else 1
    rows = accounts.list_accounts(db, limit=USER_PAGE_SIZE + 1, offset=(page - 1) * USER_PAGE_SIZE)
    if not rows:
        return "That page has no users. Send /users to return to the first page."
    lines = [f"RoomRent users · Page {page}", ""]
    for account in rows[:USER_PAGE_SIZE]:
        status = "Disabled" if not account["active"] else "Active" if account["password_set"] else "Setup pending"
        lines.append(f"{account['username']} · {account['role'].title()} · {status}")
    pages = []
    if page > 1:
        pages.append(f"Previous page · send /users {page - 1}")
    if len(rows) > USER_PAGE_SIZE:
        pages.append(f"Next page · send /users {page + 1}")
    if pages:
        lines.extend(["", *pages])
    return "\n".join(lines)


def creation_reply(db, account, text, now, bot_name):
    create_command = text.partition(" ")[0] == "/create"
    if account["role"] != accounts.DEVELOPER:
        if create_command or text in (*CREATE_BUTTONS, CONFIRM_BUTTON, CANCEL_BUTTON):
            return "Only the RoomRent Developer can create accounts.", account_keyboard(account["role"])
        return None, None
    account_id = account["account_id"]
    if create_command:
        role = text.partition(" ")[2].strip().lower()
        if role not in accounts.ROLES:
            return "Use /create staff or /create owner.", account_keyboard(account["role"])
        text = f"Create {role} account"
    if text in CREATE_BUTTONS or text in ("/cancel", CANCEL_BUTTON):
        db.execute("DELETE FROM telegram_account_deletion WHERE account_id=?", (account_id,))
    if text in CREATE_BUTTONS:
        role = CREATE_BUTTONS[text]
        db.execute("""
            INSERT INTO telegram_account_creation(account_id,role,expires_at) VALUES (?,?,?)
            ON CONFLICT(account_id) DO UPDATE SET role=excluded.role,expires_at=excluded.expires_at,
                username=NULL,name=NULL
        """, (account_id, role, now + CODE_SECONDS))
        return (f"New {role} account. Send the username and full name in one message.\n\nExample: sokha Sokha Chan",
                keyboard([[CANCEL_BUTTON]]))
    if text in ("/cancel", CANCEL_BUTTON):
        db.execute("DELETE FROM telegram_account_creation WHERE account_id=?", (account_id,))
        return "Account action cancelled.", account_keyboard(account["role"])
    if text.startswith("/"):
        return None, None
    draft = one(db, """
        SELECT role,expires_at,username,name FROM telegram_account_creation WHERE account_id=?
    """, (account_id,))
    if not draft:
        return None, None
    if draft["expires_at"] <= now:
        db.execute("DELETE FROM telegram_account_creation WHERE account_id=?", (account_id,))
        return "The setup prompt expired. Tap a create account button to start again.", account_keyboard(account["role"])
    if text != CONFIRM_BUTTON:
        parts = text.split(maxsplit=1)
        if len(parts) != 2:
            return "Send both the username and full name. Example: sokha Sokha Chan", None
        handle, name = parts
        if not accounts.username(handle) or len(name) > 80:
            return "Use a username of 3 to 40 letters, numbers, periods, hyphens or underscores and a name up to 80 characters.", None
        db.execute("UPDATE telegram_account_creation SET username=?,name=? WHERE account_id=?", (handle, name, account_id))
        return (f"Create {draft['role']} account for {name} with username {accounts.username(handle)}?",
                keyboard([[CONFIRM_BUTTON, CANCEL_BUTTON]]))
    if not draft["username"]:
        return "Send the username and full name first. Example: sokha Sokha Chan", None
    try:
        result = accounts.create_account(db, draft)
    except FormError as error:
        return f"{error} Send the username and name again, or tap Cancel.", keyboard([[CANCEL_BUTTON]])
    db.execute("DELETE FROM telegram_account_creation WHERE account_id=?", (account_id,))
    code = result["code"]
    reply = (f"RoomRent {draft['role']} account created.\n\nUsername: {result['username']}\nSetup code:\n"
             f"{code}\n\n")
    if bot_name:
        reply += f"Share this invite privately with the new user:\nhttps://t.me/{bot_name}?start=setup_{code}\n\n"
    reply += ("The invite expires in 24 hours. The new user opens it, taps Start, then taps Set RoomRent password "
              "to choose and confirm their first password.\n\n"
              f"They can also send /setup {code} in their private chat with this bot, or choose "
              "Set up new account on RoomRent’s sign-in page and use the setup code there.")
    return reply, account_keyboard(account["role"])


def deletion_reply(db, account, text, now):
    if account["role"] != accounts.DEVELOPER:
        return "Only the RoomRent Developer can delete accounts.", account_keyboard(account["role"])
    actor = account["account_id"]
    db.execute("DELETE FROM telegram_account_creation WHERE account_id=?", (actor,))
    db.execute("DELETE FROM telegram_account_deletion WHERE account_id=?", (actor,))
    handle = accounts.username(text.partition(" ")[2]) if text != DELETE_BUTTON else ""
    if not handle:
        return "សូមមើល /users រួចវាយ /delete USERNAME ឧទាហរណ៍ /delete teststaff", account_keyboard(account["role"])
    target = one(db, "SELECT id,role FROM accounts WHERE username=?", (handle,))
    if not target or target["role"] not in accounts.ROLES:
        return "Only existing Owner and Staff accounts can be deleted.", account_keyboard(account["role"])
    # Bind this one-use prompt to both account IDs, not just a reusable username.
    nonce = secrets.token_urlsafe(16)
    db.execute("""INSERT INTO telegram_account_deletion(account_id,target_id,nonce,expires_at)
                  VALUES (?,?,?,?)""", (actor, target["id"], nonce, now + CODE_SECONDS))
    role = "ម្ចាស់ផ្ទះ" if target["role"] == "owner" else "បុគ្គលិក"
    return (f"តើអ្នកចង់លុបគណនី {handle} ({role}) មែនទេ?\n"
            "ការលុបនេះមិនអាចត្រឡប់វិញបានទេ។ ប្រវត្តិជួល និងវិក្កយបត្រនៅដដែល។",
            {"inline_keyboard": [[
                {"text": "🗑 បញ្ជាក់ការលុប", "callback_data": f"acct:delete:{nonce}"},
                {"text": "❌ បោះបង់", "callback_data": f"acct:cancel:{nonce}"},
            ]]})


def deletion_callback(bot_key, query):
    match = re.fullmatch(r"acct:(delete|cancel):([a-zA-Z0-9_-]{22})", str(query.get("data", "")))
    message = query.get("message") or {}
    chat = message.get("chat") or {}
    sender = (query.get("from") or {}).get("id")
    if (not match or not query.get("id") or bot_key != tasks.telegram_bot_key() or
            chat.get("type") != "private" or type(sender) is not int or sender <= 0 or
            chat.get("id") != sender or type(message.get("message_id")) is not int):
        return
    result = None
    with database(write=True) as db:
        actor = linked_account(db, bot_key, sender)
        if actor and actor["role"] == accounts.DEVELOPER and actor["password_set"]:
            pending = one(db, """
                SELECT d.target_id,a.username,a.role FROM telegram_account_deletion d
                JOIN accounts a ON a.id=d.target_id
                WHERE d.account_id=? AND d.nonce=? AND d.expires_at>?
            """, (actor["account_id"], match[2], int(time.time())))
            if pending and pending["role"] in accounts.ROLES:
                db.execute("DELETE FROM telegram_account_deletion WHERE account_id=?", (actor["account_id"],))
                if match[1] == "delete":
                    accounts.delete_account(db, pending["target_id"], pending["username"])
                    result = f"បានលុបគណនី {pending['username']} រួចរាល់។"
                else:
                    result = "បានបោះបង់ការលុបគណនី។"
    # Never retry a destructive action to recover from a failed Telegram response.
    try:
        tasks.telegram_call("answerCallbackQuery", {
            "callback_query_id": query["id"], "text": result or "សំណើនេះផុតកំណត់ ឬអ្នកគ្មានសិទ្ធិ។",
            "show_alert": not result,
        })
    except tasks.TelegramError:
        pass
    if result:
        try:
            tasks.telegram_call("editMessageText", {
                "chat_id": sender, "message_id": message["message_id"], "text": result,
                "reply_markup": {"inline_keyboard": []},
            })
        except tasks.TelegramError:
            pass
