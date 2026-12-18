import argparse
import hashlib
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, time as hour
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .store import CAMBODIA, FormError, add, calendar_date, choice, clean, database, db_path, many, one, require, today, utc_now

LOGGER = logging.getLogger("uvicorn.error")

TASK_KINDS = {
    "handover": "Hand over keys and check room",
    "clean": "Clean room",
    "inspect": "Inspect room",
    "repair": "Repair",
    "meter": "Record meter readings",
    "other": "Other staff task",
}


class TelegramError(Exception):
    def __init__(self, message, retry_after=None, status_code=None, network_error=None):
        super().__init__(message)
        self.retry_after = retry_after
        self.status_code = status_code
        self.network_error = network_error

    @property
    def diagnostic(self):
        # Do not log exception strings, request URLs or message payloads.
        return f"HTTP {self.status_code}" if self.status_code else self.network_error or "invalid response"


def bot_token():
    token = os.environ.get("ROOMRENT_TELEGRAM_TOKEN", "").strip()
    return token if re.fullmatch(r"\d{4,20}:[A-Za-z0-9_-]{20,100}", token) else ""


def telegram_bot_key():
    token = bot_token()
    return hashlib.sha256(token.encode()).hexdigest() if token else None


def telegram_task_alerts_enabled():
    return os.getenv("ROOMRENT_TELEGRAM_TASK_ALERTS") == "1"


def telegram_target():
    if not telegram_task_alerts_enabled():
        return ""
    room = os.environ.get("ROOMRENT_TELEGRAM_CHAT_ID", "").strip()
    if bot_token() and re.fullmatch(r"-?[1-9][0-9]{0,19}", room):
        return room
    return ""


def invoice_target():
    """Resolve only final group invoices. Never fall back on a malformed override."""
    staff = telegram_target()
    main = os.getenv("ROOMRENT_TELEGRAM_INVOICE_CHAT_ID", "").strip()
    if not staff.startswith("-") or (main and (not re.fullmatch(r"-[1-9][0-9]{0,15}", main)
                                                or main == staff or abs(int(main)) >= 2**52)):
        raise FormError("Check ROOMRENT_TELEGRAM_INVOICE_CHAT_ID: use a different negative group ID.")
    return int(main or staff)


def telegram_http_error(error, token):
    try:
        with error:
            reply = json.loads(error.read(8192))
    except (OSError, ValueError):
        reply = {}
    if not isinstance(reply, dict):
        reply = {}
    parameters = reply.get("parameters")
    if not isinstance(parameters, dict):
        parameters = {}

    message = f"Telegram returned HTTP {error.code}."
    description = reply.get("description")
    if isinstance(description, str) and description.strip():
        if token:
            description = description.replace(token, "[redacted]")
        description = "".join(character if character.isprintable() else " " for character in description)
        message += " " + " ".join(description.split())[:240]
    replacement = parameters.get("migrate_to_chat_id")
    if type(replacement) is int and replacement < 0:
        message += f" Set ROOMRENT_TELEGRAM_CHAT_ID={replacement} in .env and recreate the container."

    delay = None
    if error.code == 429:
        delay = parameters.get("retry_after")
        if type(delay) is not int or delay < 0:
            delay = 60
    elif error.code >= 500:
        delay = 60
    return TelegramError(message, retry_after=delay, status_code=error.code)


def telegram_call(method, fields, *, document=None, photo=None):
    token = bot_token()
    url = f"https://api.telegram.org/bot{token}/{method}"
    content_type = "application/json"
    body = json.dumps(fields).encode()
    if attachment := document or photo:
        filename, content = attachment
        field, mime = ("document", "application/pdf") if document else ("photo", "image/jpeg")
        boundary = secrets.token_hex(24)
        content_type = f"multipart/form-data; boundary={boundary}"
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
                 f'{json.dumps(value) if isinstance(value, (dict, list, bool)) else value}\r\n'.encode()
                 for key, value in fields.items()]
        parts.extend((f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
                      f'Content-Type: {mime}\r\n\r\n'.encode(), content, f"\r\n--{boundary}--\r\n".encode()))
        body = b"".join(parts)
    request = Request(url, body, {"Content-Type": content_type}, method="POST")
    timeout = 20 if attachment else 8
    if method == "getUpdates":
        # Telegram intentionally holds a long poll open. Leave a separate network margin.
        timeout = fields.get("timeout", 0) + 10
    try:
        with urlopen(request, timeout=timeout) as response:
            reply = json.load(response)
    except HTTPError as error:
        raise telegram_http_error(error, token) from None
    except (OSError, HTTPException) as error:
        cause = error.reason if isinstance(error, URLError) else error
        kind = type(cause).__name__ if isinstance(cause, BaseException) else "connection failure"
        raise TelegramError(f"RoomRent could not reach Telegram ({kind}).",
                            retry_after=None if method == "getUpdates" else 60, network_error=kind) from None
    except ValueError:
        raise TelegramError("Telegram returned an unreadable response.",
                            retry_after=None if method == "getUpdates" else 60) from None
    if not isinstance(reply, dict) or not reply.get("ok") or "result" not in reply:
        raise TelegramError("Telegram returned an unexpected response.")
    return reply["result"]


def create_task(db, data):
    room = clean(data.get("room"), "Room", 16)
    if room:
        require(one(db, "SELECT id FROM rooms WHERE id=?", (room,)), "Room not found.")
    kind = choice(data.get("kind"), TASK_KINDS, "Task type")
    due = calendar_date(data.get("due_on"), "Due date", future=True)
    assignee = clean(data.get("assignee"), "Staff name", 80)
    instructions = clean(data.get("instructions"), "Instructions", 400)
    task_id = add(db, """
        INSERT INTO staff_tasks(room,kind,assignee,instructions,due_on,created_at)
        VALUES (?,?,?,?,?,?)
    """, (room or None, kind, assignee, instructions, due.isoformat(), utc_now()))
    if data.get("notify") is not False:
        queue_notices(db, task_id, due)
    return task_id


def queue_notices(db, task_id, due):
    if not telegram_target():
        return
    db.execute("INSERT OR IGNORE INTO task_notices(task,kind,next_attempt) VALUES (?,'assigned',?)",
               (task_id, int(time.time())))
    if due > today():
        reminder = datetime.combine(due, hour(8), tzinfo=CAMBODIA)
        db.execute("INSERT OR IGNORE INTO task_notices(task,kind,next_attempt) VALUES (?,'due',?)",
                   (task_id, int(reminder.timestamp())))


def request_meter_readings(db, lease, room, day, invoice=None):
    existing = one(db, """
        SELECT t.id,t.state FROM meter_requests r JOIN staff_tasks t ON t.id=r.task
        WHERE r.lease=? AND r.invoice IS ? AND t.due_on=? AND t.state<>'cancelled'
        ORDER BY t.id DESC LIMIT 1
    """, (lease, invoice, day))
    if existing:
        if existing["state"] == "open":
            queue_notices(db, existing["id"], calendar_date(day, future=True))
        return existing["id"]
    if invoice is None:
        close_meter_requests(db, lease, "cancelled", "owner", opening=True)
    identifier = create_task(db, {"room": room, "kind": "meter", "due_on": day})
    db.execute("INSERT INTO meter_requests(task,lease,invoice) VALUES (?,?,?)", (identifier, lease, invoice))
    return identifier


def close_meter_requests(db, lease, state, role, *, day=None, opening=False, after=None, invoice=None):
    rows = many(db, """
        SELECT t.id,t.due_on,r.invoice FROM meter_requests r JOIN staff_tasks t ON t.id=r.task
        WHERE r.lease=? AND t.state='open'
    """, (lease,))
    for row in rows:
        if opening and row["invoice"] is None:
            finish_task(db, row["id"], "cancelled" if day and day != row["due_on"] else state, role)
        elif row["invoice"] is not None and (row["invoice"] == invoice or (after and row["due_on"] > after)):
            finish_task(db, row["id"], state, role)


def list_tasks(db, include_delivery=False):
    results = many(db, """
        SELECT t.*, CASE WHEN r.task IS NULL THEN NULL
                         WHEN r.invoice IS NULL THEN 'opening' ELSE 'cutoff' END AS meter_request
        FROM staff_tasks t LEFT JOIN meter_requests r ON r.task=t.id
        ORDER BY t.state <> 'open', t.due_on, t.id DESC LIMIT 200
    """)
    if include_delivery:
        notices = {}
        for notice in many(db, "SELECT task,kind,state FROM task_notices"):
            notices.setdefault(notice["task"], {})[notice["kind"]] = notice["state"]
        for task in results:
            task["telegram"] = notices.get(task["id"], {})
    return results


def change_task(db, task_id, action, role):
    task = require(one(db, "SELECT state FROM staff_tasks WHERE id=?", (task_id,)), "Task not found.")
    state = "done" if action == "complete" else "cancelled"
    if task["state"] == state:
        return
    if task["state"] != "open":
        raise FormError("This task is already closed.")
    finish_task(db, task_id, state, role)


def finish_task(db, task_id, state, role):
    db.execute("UPDATE staff_tasks SET state=?,completed_at=?,completed_by=? WHERE id=?",
               (state, utc_now(), role, task_id))
    db.execute("UPDATE task_notices SET state='skipped' WHERE task=? AND state='pending'", (task_id,))


def claim_notice():
    current = int(time.time())
    with database(write=True) as db:
        row = one(db, """
            SELECT n.id, n.kind AS notice_kind, n.attempts, t.id AS task_id, t.kind, t.room, t.due_on, t.assignee,
                   CASE WHEN r.task IS NULL THEN NULL
                        WHEN r.invoice IS NULL THEN 'opening' ELSE 'cutoff' END AS meter_request
            FROM task_notices n JOIN staff_tasks t ON t.id=n.task
            LEFT JOIN meter_requests r ON r.task=t.id
            WHERE n.state='pending' AND n.next_attempt<=? AND t.state='open'
            ORDER BY n.next_attempt,n.id LIMIT 1
        """, (current,))
        if not row:
            return []
        notices = [row]
        # Claim today's monthly requests together, under the same database lock.
        if row["meter_request"] == "cutoff" and row["due_on"] == today().isoformat() and telegram_target().startswith("-"):
            notices += many(db, """
                SELECT n.id,n.attempts,t.id AS task_id,t.room FROM task_notices n
                JOIN staff_tasks t ON t.id=n.task JOIN meter_requests r ON r.task=t.id
                WHERE n.state='pending' AND n.next_attempt<=? AND n.id<>? AND t.state='open'
                AND t.due_on=? AND r.invoice IS NOT NULL AND t.assignee=? ORDER BY t.room
            """, (current, row["id"], row["due_on"], row["assignee"]))
        db.executemany("UPDATE task_notices SET next_attempt=? WHERE id=?",
                       [(current + 60, notice["id"]) for notice in notices])
    return notices


def notice_message(notices, target):
    notice = notices[0]
    if notice["meter_request"] == "cutoff" and target.startswith("-"):
        if notice["due_on"] == today().isoformat():
            from .telegram_group import reminder
            return reminder(notices)
        return {"text": (f"សូមពិនិត្យលេខកុងទ័រទឹក និងភ្លើងសម្រាប់វិក្កយបត្រប្រចាំខែ "
                         f"បន្ទប់លេខ {notice['room']} ថ្ងៃទី {notice['due_on']} ក្នុង RoomRent។")}
    if target.startswith("-") and os.getenv("ROOMRENT_TELEGRAM_INVOICE_CHAT_ID", "").strip():
        from .telegram_group import kh
        title = "រំលឹកការងារ" if notice["notice_kind"] == "due" else "ការងារថ្មី"
        location = f" · បន្ទប់លេខ {kh(notice['room'])}" if notice["room"] else ""
        instruction = {"handover": "ប្រគល់កូនសោ និងពិនិត្យបន្ទប់", "clean": "សម្អាតបន្ទប់",
                       "inspect": "ពិនិត្យបន្ទប់", "repair": "ជួសជុល", "other": "ពិនិត្យការងារ",
                       "meter": "កត់លេខកុងទ័រទឹក និងភ្លើង"}[notice["kind"]]
        return {"text": f"📋 {title}{location}\n{instruction}\n📅 {kh(notice['due_on'])}"}
    header = "Task reminder" if notice["notice_kind"] == "due" else "New staff task"
    location = f"Room {notice['room']}\n" if notice["room"] else ""
    instruction = TASK_KINDS[notice["kind"]]
    if notice["kind"] == "meter":
        instructions = {"opening": "Please record the opening water and electricity readings for move-in.",
                        "cutoff": "Please record the water and electricity readings for the monthly invoice."}
        instruction = instructions.get(notice["meter_request"], "Please record the water and electricity readings.")
    return {"text": (f"RoomRent · {header} #{notice['task_id']}\n"
                     f"{location}{instruction}\nDue: {notice['due_on']}\nOpen Tasks in RoomRent.")}


def deliver_notifications():
    target = telegram_target()
    if not target:
        return
    default_staff = os.getenv("ROOMRENT_TELEGRAM_STAFF_USERNAME", "").strip()
    for _ in range(5):
        notices = claim_notice()
        if not notices:
            return
        payload = {"chat_id": target, **notice_message(notices, target)}
        assignee = notices[0]["assignee"] or default_staff
        if re.fullmatch(r"@[A-Za-z0-9_]{1,32}", assignee):
            payload["text"] = f"{assignee}\n{payload['text']}"
            payload["entities"] = [{"type": "mention", "offset": 0, "length": len(assignee)}]
        failure = None
        try:
            telegram_call("sendMessage", payload)
        except TelegramError as error:
            failure = error
        with database(write=True) as db:
            for item in notices:
                attempts = item["attempts"] + 1
                next_attempt = int(time.time())
                state = "sent"
                if failure:
                    if failure.retry_after is not None and attempts < 5:
                        state = "pending"
                        next_attempt += max(failure.retry_after, 2 ** attempts * 30)
                    else:
                        state = "failed"
                        LOGGER.warning("Telegram alert for task #%s failed. %s", item["task_id"], failure)
                db.execute("""
                    UPDATE task_notices SET state=?, attempts=?, next_attempt=?
                    WHERE id=? AND state='pending'
                """, (state, attempts, next_attempt, item["id"]))


def _check_lookup(method, **fields):
    # Retry only read-only diagnostics, never sends, callbacks or getUpdates.
    if method not in ("getMe", "getWebhookInfo", "getChat"):
        raise ValueError("Not a diagnostic lookup.")
    for attempt in range(3):
        try:
            return telegram_call(method, fields)
        except TelegramError as error:
            if attempt == 2 or error.network_error not in (
                "SSLEOFError", "TimeoutError", "ConnectionResetError", "RemoteDisconnected", "IncompleteRead"
            ):
                raise
            delay = 2 ** attempt
            print(f"{method}: {error.diagnostic}; retrying in {delay}s.", flush=True)
            time.sleep(delay)


def check_bot():
    from . import postgres

    dest = None
    if telegram_target().startswith("-"):
        try:
            dest = invoice_target()
        except FormError as error:
            raise SystemExit(str(error)) from None
        print(f"Staff and tests: {telegram_target()} | Issued group PDFs: {dest}")

    # A failed Telegram connection must not hide the local permissions check.
    if not telegram_target().startswith("-"):
        print("Group alerts not configured. Check ROOMRENT_TELEGRAM_TASK_ALERTS and ROOMRENT_TELEGRAM_CHAT_ID.")
    elif not postgres.enabled() and not db_path().is_file():
        print("Linked accounts unknown: RoomRent database not found.")
    else:
        with database() as db:
            count = one(db, """SELECT COUNT(*) AS n FROM telegram_account_links l
                JOIN accounts a ON a.id=l.account_id WHERE l.bot_key=? AND a.active=1
                AND a.password_hash IS NOT NULL AND a.role IN ('owner','staff')""", (telegram_bot_key(),))["n"]
        print(f"Linked Owner/Staff accounts for this bot: {count}", flush=True)
        if not count:
            print("Group members can use 🧪 tests. Live readings require My account → Link Telegram as Owner or Staff.")

    try:
        bot = _check_lookup("getMe")
    except TelegramError as error:
        raise SystemExit(f"Bot identity unknown (getMe: {error.diagnostic}).") from None
    print(f"Connected as @{bot['username']}", flush=True)
    if dest is not None and str(dest) != telegram_target():
        for role, chat in (("Staff", int(telegram_target())), ("Invoices", dest)):
            try:
                details = _check_lookup("getChat", chat_id=chat)
            except TelegramError as error:
                raise SystemExit(f"{role} group lookup failed ({error.diagnostic}). No messages sent.") from None
            if details.get("id") != chat or details.get("type") not in ("group", "supergroup"):
                raise SystemExit(f"Check the {role} group ID. No messages sent.")
            print(f"{role} group: {details.get('title', '')} ({chat})")
    # Don't unset a webhook, reveal its URL or compete with the receiver.
    try:
        info = _check_lookup("getWebhookInfo")
    except TelegramError as error:
        raise SystemExit(f"Webhook status unknown (getWebhookInfo: {error.diagnostic}). "
                         "No webhook settings changed.") from None
    webhook = bool(info.get("url"))
    print("Webhook:", "active" if webhook else "off", "| Pending updates:", info.get("pending_update_count", 0))
    if webhook and os.getenv("ROOMRENT_SERVERLESS") != "1":
        print("Conflict: local polling cannot receive updates while a webhook is active.")


def main():
    parser = argparse.ArgumentParser(description="List Telegram staff groups or test the bot and group connection.")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--check", action="store_true", help="Check the bot, update mode and group account links.")
    options.add_argument("--test-message", action="store_true", help="Send a test message to the configured staff group.")
    options.add_argument("--test-room", metavar="ROOM", help="Run a move-in meter rehearsal without posting any charges.")
    options.add_argument("--test-batch", nargs="+", metavar="ROOM", help="Rehearse multiple rooms in the staff group only.")
    parser.add_argument("--expect-chat", help="Required group ID for --test-room; must match the configured group.")
    args = parser.parse_args()
    if not bot_token():
        raise SystemExit("ROOMRENT_TELEGRAM_TOKEN is missing or has the wrong format. Check your .env file.")
    try:
        if args.check:
            check_bot()
            return
        if args.test_room is not None or args.test_batch:
            chat_id = telegram_target()
            if not chat_id.startswith("-") or args.expect_chat != chat_id:
                raise SystemExit("Check --expect-chat, ROOMRENT_TELEGRAM_CHAT_ID and ROOMRENT_TELEGRAM_TASK_ALERTS. Nothing sent.")
            if args.test_batch:
                from .telegram_batch import invite
                try:
                    with database(write=True) as db:
                        fields = invite(db, telegram_bot_key(), int(chat_id), args.test_batch)
                except FormError as error:
                    raise SystemExit(str(error)) from None
                telegram_call("sendMessage", {"chat_id": chat_id, **fields})
                print(f"Batch test sent to {chat_id}. No real invoices will be issued.")
                return
            if not re.fullmatch(r"[0-9]{1,3}", args.test_room):
                raise SystemExit("Enter a room number, for example 006.")
            from .telegram_group import invite_test
            room = args.test_room.zfill(3)
            with database(write=True) as db:
                fields = invite_test(db, telegram_bot_key(), int(chat_id), room)
            telegram_call("sendMessage", {"chat_id": chat_id, **fields})
            print(f"Move-in test sent to {chat_id} for room {room}. No real invoice will be issued.")
            return
        if args.test_message:
            chat_id = telegram_target()
            if not chat_id:
                raise SystemExit("Enable ROOMRENT_TELEGRAM_TASK_ALERTS=1 and set ROOMRENT_TELEGRAM_CHAT_ID to the staff group ID.")
            print(f"Testing Telegram chat {chat_id}.")
            from .telegram_group import TODAY_MENU
            fields = {"chat_id": chat_id, "text": "សាកល្បង Room For Rent៖ ក្រុមការងារអាចទទួលការជូនដំណឹងបានហើយ។"}
            if chat_id.startswith("-"):
                fields["reply_markup"] = TODAY_MENU
            telegram_call("sendMessage", fields)
            print(f"Test message sent to Telegram chat {chat_id}.")
            return
        cached = {}
        from . import postgres
        if postgres.enabled() or db_path().is_file():
            with database() as db:
                if postgres.enabled() or one(db, "SELECT 1 FROM sqlite_master WHERE name='telegram_staff_groups' AND type='table'"):
                    cached = {group["chat_id"]: group["title"] for group in
                              many(db, "SELECT chat_id,title FROM telegram_staff_groups WHERE bot_key=?",
                                   (telegram_bot_key(),))}
        if cached:
            for identifier, title in cached.items():
                print(f"{identifier}  {title}")
            return
        if os.getenv("ROOMRENT_SERVERLESS") == "1":
            raise SystemExit("No cached groups yet. Add the bot to a group and send a message after configuring its webhook.")
        updates = telegram_call("getUpdates", {"allowed_updates": ["message", "my_chat_member", "callback_query"]})
    except (TelegramError, FormError) as error:
        raise SystemExit(str(error)) from None
    chats = {}
    for update in updates:
        entry = update.get("message") or update.get("my_chat_member") or {}
        chat = entry.get("chat", {})
        if chat.get("type") in ("group", "supergroup"):
            chats[chat["id"]] = chat.get("title", "")
    if not chats:
        raise SystemExit("Add the bot to a staff group, send it a command there, then try again.")
    for identifier, title in chats.items():
        print(f"{identifier}  {title}")


if __name__ == "__main__":
    main()
