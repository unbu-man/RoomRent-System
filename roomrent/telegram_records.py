"""Collect and confirm one room's Telegram photos before recording readings."""

import io
import json
import re
from datetime import date

from PIL import Image, ImageOps

from . import business, media, tasks, telegram_meters
from .meter_digits import digit_predictions, digit_votes
from .store import FormError, UTILITIES, database, decimal_value, encode, one, photo_bytes, today

RECORD_BUTTON = "Quick room record"
PHOTO_ORDER = ("room", *UTILITIES)
ROOM_NUMBER = re.compile(r"[0-9]{3}")
CONFIRM = re.compile(r"(?:/confirm |Confirm room )([0-9]{3})")
RECORD_COMMANDS = {"/record", "/cancelrecord", "/room", "/electricity", "/water", "/confirm", "/retryinvoice"}
START_GUIDE = "Send /record to see the rooms due today and start a three-photo record."
CHECK_PROMPT = "Check the room and both readings against the photos."
UPLOAD_PROMPT = {
    "room": "Send photo 1 of 3 — the room number sign.",
    "electricity": "Send photo 2 of 3 — the electricity meter.",
    "water": "Send photo 3 of 3 — the water meter.",
}


def record_command(text):
    return text == RECORD_BUTTON or text.partition(" ")[0] in RECORD_COMMANDS or CONFIRM.fullmatch(text)


def due_today(db, day):
    return [row for row in business.monthly_readings(db, day[:7])["rooms"]
            if row["on_date"] == day and any(meter["value"] is None for meter in row["meters"])]


def queue_text(rows):
    count = len({row["room"] for row in rows})
    if not count:
        return "No rooms are waiting for monthly readings today."
    rooms = ", ".join(sorted({row["room"] for row in rows}))
    return f"{count} room{'s' if count != 1 else ''} to record today: {rooms}."


def linked_worker(db, bot_key, chat_id):
    return one(db, """
        SELECT a.id, a.username, a.role FROM telegram_account_links l JOIN accounts a ON a.id=l.account_id
        WHERE l.bot_key=? AND l.chat_id=? AND a.active=1 AND a.password_hash IS NOT NULL
        AND a.role IN ('owner','staff')
    """, (bot_key, chat_id))


def progress_for(db, account_id):
    row = one(db, "SELECT progress FROM telegram_room_records WHERE account_id=?", (account_id,))
    return json.loads(row["progress"]) if row else None


def update_progress(db, account_id, state, message_id):
    state["last_message"] = message_id
    db.execute("""
        INSERT INTO telegram_room_records(account_id,progress) VALUES (?,?)
        ON CONFLICT(account_id) DO UPDATE SET progress=excluded.progress
    """, (account_id, encode(state)))


def room_from_photo(photo):
    image = Image.open(io.BytesIO(photo_bytes(photo, lossless=True)))
    image.thumbnail((1100, 1100))
    try:
        import cv2
        import numpy as np

        hsv = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2HSV)
        mask = cv2.inRange(hsv, (32, 48, 32), (104, 255, 255))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        regions = [(image.convert("RGB"), False)]
        if contours:
            board = max(contours, key=cv2.contourArea)
            if cv2.contourArea(board) > .03 * image.width * image.height:
                x, y, width, height = cv2.boundingRect(board)
                board = image.crop((x, y, x + width, y + height)).convert("RGB")
                # Ignore the high-contrast outer border and JPEG edge noise.
                inset = int(min(width, height) * .11)
                regions[:0] = [(board, True), (board.crop((inset, inset, width - inset, height - inset)), True)]
        board_votes = set()
        for region, is_board in regions:
            clean = ImageOps.autocontrast(ImageOps.grayscale(region), cutoff=4).convert("RGB")
            predictions = list(digit_predictions(clean))
            votes = digit_votes(predictions, ROOM_NUMBER, .85)
            if is_board:
                board_votes.update(votes)
            if len(board_votes) > 1:
                return None
            if len(votes) == 1:
                number, count = votes.most_common(1)[0]
                if board_votes and number not in board_votes:
                    return None
                # Stretching a green sign to the meter aspect ratio can distort
                # the digits. Require all three native views to agree instead.
                native = digit_votes(predictions[::2], ROOM_NUMBER, .90)
                if count >= 4 or (is_board and native[number] == 3):
                    return number
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    return None


def album_reading(entry):
    """Return only an unambiguous numeric suggestion. Never infer from album order."""
    try:
        file_id = telegram_meters.photo_file_id(entry)
        if not file_id:
            return {}
        photo = telegram_meters.fetch_photo(file_id)
        guesses = {}
        if number := room_from_photo(photo):
            guesses["room"] = number
        for kind in UTILITIES:
            value, _ = telegram_meters.scan_reading(photo, kind, confident_only=False)
            if value:
                guesses[kind] = format(decimal_value(value, kind), "f")
        return guesses if len(guesses) == 1 else {}
    except (tasks.TelegramError, FormError, OSError, RuntimeError):
        return {}


def review(db, state):
    values = state["values"]
    room_id = values.get("room")
    room = next(iter(business.room_list(db, room_id)), None) if room_id else None
    lines = [f"Room: {room_id or 'Check and enter'}"]
    if room:
        name = room["registered_name"] if room["needs_setup"] else room["tenant"]
        move_in = room["reported_move_in"] if room["needs_setup"] else room["start_on"]
        if name:
            lines.append(f"Tenant: {name}")
        if move_in:
            label = "Reported move-in" if room["needs_setup"] else "Move-in date"
            lines.append(f"{label}: {date.fromisoformat(move_in):%d-%m-%Y}")
    if pending := next((kind for kind in PHOTO_ORDER if kind not in state["files"]), None):
        return "\n".join([*lines, "", UPLOAD_PROMPT[pending]]) if room else UPLOAD_PROMPT[pending], None
    for label, key in (("Electricity", "electricity"), ("Water", "water")):
        lines.append(f"{label}: {values.get(key) or 'Check and enter'}")
    lines.extend(("", CHECK_PROMPT, "To correct a value, send /room 003, /electricity 00576, or /water 0056."))
    state["reviewed_agreement"] = None
    buttons = None
    if room and room["state"] != "active":
        lines.append("An active rental agreement is required to confirm readings in Telegram.")
        buttons = {"remove_keyboard": True}
    elif room and all(values.get(key) for key in PHOTO_ORDER):
        state["reviewed_agreement"] = [room["lease"], room["start_on"]]
        button = f"Confirm room {values['room']}"
        lines.append(f"Tap {button} to save the readings and issue the invoice if it is due and ready.")
        buttons = {"keyboard": [[{"text": button}], [{"text": RECORD_BUTTON}]], "resize_keyboard": True}
    return "\n".join(lines), buttons


def send_message(chat_id, text, buttons=None, reply_to=None, preview=None):
    fields = {"chat_id": chat_id}
    if buttons:
        fields["reply_markup"] = buttons
    if reply_to:
        fields["reply_parameters"] = {"message_id": reply_to}
    if preview and len(text) <= 1024:
        try:
            tasks.telegram_call("sendPhoto", {**fields, "caption": text}, photo=("meter-digits.jpg", preview))
            return
        except tasks.TelegramError:
            pass
    try:
        tasks.telegram_call("sendMessage", {**fields, "text": text})
    except tasks.TelegramError:
        pass


def collect_photo(bot_key, chat_id, entry):
    message_id = entry["message_id"]
    with database() as db:
        account = linked_worker(db, bot_key, chat_id)
        state = progress_for(db, account["id"]) if account else None
    if not state or state.get("recorded") or state.get("cancelled"):
        return False
    if message_id <= state["last_message"]:
        return True
    if state["day"] != today().isoformat():
        send_message(chat_id, "The date changed. Send /record to start today's room record.", reply_to=message_id)
        return True
    kind = next((key for key in PHOTO_ORDER if key not in state["files"]), None)
    if not kind:
        send_message(chat_id, "Review the three photos above or send /record to start another room.", reply_to=message_id)
        return True
    if not (file_id := telegram_meters.photo_file_id(entry)):
        send_message(chat_id, "Send a smaller photo to retry.", reply_to=message_id)
        return True
    try:
        photo = telegram_meters.fetch_photo(file_id)
        value, preview = (room_from_photo(photo), None) if kind == "room" else telegram_meters.scan_reading(
            photo, kind, confident_only=False)
    except (tasks.TelegramError, FormError, OSError):
        send_message(chat_id, f"I could not open that photo. {UPLOAD_PROMPT[kind]}", reply_to=message_id)
        return True
    with database(write=True) as db:
        linked = linked_worker(db, bot_key, chat_id)
        if not linked or linked["id"] != account["id"] or progress_for(db, linked["id"]) != state:
            return True
        if kind == "room" and value and not one(db, "SELECT 1 FROM rooms WHERE id=?", (value,)):
            value = None
        state["files"][kind] = True
        state["values"][kind] = value
        text, buttons = review(db, state)
        update_progress(db, linked["id"], state, message_id)
    if kind in UTILITIES:
        reading = f"Suggested reading: {value}" if value else "Reading unclear"
        text = (f"{kind.title()} · {reading}\nTap the photo to zoom in. "
                f"To enter manually, send /{kind} followed by the reading.\n\n{text}")
    send_message(chat_id, text, buttons, reply_to=message_id, preview=preview)
    return True


def save_record(db, state, username):
    day = today()
    on = day.isoformat()
    if state["day"] != on:
        raise FormError("The date changed. Start a new room record with /record.")
    room = state["values"]["room"]
    lease = one(db, "SELECT * FROM leases WHERE room=? AND state='active' AND billing_start_on<=?", (room, on))
    if not lease:
        raise FormError(f"Room {room} has no active rental agreement today. Check the room number.")
    if state.get("reviewed_agreement") != [lease["id"], lease["start_on"]]:
        raise FormError(f"The rental agreement changed. Send /room {room} to review it before confirming.")
    for kind in UTILITIES:
        value = state["values"][kind]
        existing = business.daily_boundary(db, room, kind, on)
        if existing:
            if decimal_value(existing["value"], kind) != decimal_value(value, kind):
                raise FormError(f"Room {room} already has a different {kind} reading today. Ask the owner to check it in RoomRent.")
            continue
        meter = business.lease_meter(db, room, kind, day)
        business.save_daily(db, {"meter": meter["id"], "on_date": on, "value": value}, username)
    business.complete_reading_tasks(db, room, on, username)
    billing_period = next(((start, end) for start, end in business.periods(lease, day) if end == day), None)
    if not billing_period:
        return None
    business.create_drafts(db, day, lease["id"])
    start, _ = billing_period
    invoice = one(db, """
        SELECT id FROM invoices WHERE lease=? AND period_start=? AND period_end=? AND status<>'void'
    """, (lease["id"], start.isoformat(), on))
    return invoice["id"]


def deliver_invoice(bot_key, chat_id, invoice_id):
    try:
        with database(write=True) as db:
            if not (account := linked_worker(db, bot_key, chat_id)):
                return
            invoice = business.invoice_by_id(db, invoice_id)
            if invoice["status"] == "draft":
                business.issue_invoice(db, invoice_id, account["username"])
            elif invoice["status"] != "issued":
                raise FormError("This invoice was voided. Check it in RoomRent.")
        with database() as db:
            invoice = business.invoice_by_id(db, invoice_id)
            if invoice["status"] != "issued" or not linked_worker(db, bot_key, chat_id):
                return
            html = media.invoice_document(db, business.invoice_detail(db, invoice))
            room = invoice["room"]
            number = invoice["number"]
            remaining = queue_text(due_today(db, today().isoformat()))
    except FormError as error:
        send_message(chat_id, f"Readings saved. Invoice needs attention: {error}\nSend /retryinvoice after it is ready.")
        return
    try:
        pdf = media.pdf_bytes(html)
        with database() as db:
            if not linked_worker(db, bot_key, chat_id) or business.invoice_by_id(db, invoice_id)["status"] != "issued":
                return
        tasks.telegram_call("sendDocument", {
            "chat_id": chat_id, "caption": f"Room {room} · Invoice {number:03}\n{remaining}\nSend /record for the next room.",
        }, document=(f"invoice-{number:03}.pdf", pdf))
    except (FormError, tasks.TelegramError):
        send_message(chat_id, f"Room {room} readings and invoice saved. Send /retryinvoice to try sending the PDF again.")


def process_text(bot_key, chat_id, text, message_id):
    with database() as db:
        account = linked_worker(db, bot_key, chat_id)
        state = progress_for(db, account["id"]) if account else None
    if not account:
        send_message(chat_id, "Quick room records are for linked Owner and Staff accounts. Link Telegram from My account in RoomRent.")
        return
    if state and message_id <= state["last_message"]:
        return
    if text == "/retryinvoice":
        if state and state.get("invoice"):
            with database(write=True) as db:
                if linked_worker(db, bot_key, chat_id) != account or progress_for(db, account["id"]) != state:
                    return
                update_progress(db, account["id"], state, message_id)
            deliver_invoice(bot_key, chat_id, state["invoice"])
        else:
            send_message(chat_id, "There is no invoice from your latest room record to send.")
        return
    if text == "/record" or text == RECORD_BUTTON:
        day = today().isoformat()
        with database(write=True) as db:
            if linked_worker(db, bot_key, chat_id) != account or progress_for(db, account["id"]) != state:
                return
            rows = due_today(db, day)
            state = {"day": day, "files": {}, "values": {}, "invoice": state.get("invoice") if state else None}
            update_progress(db, account["id"], state, message_id)
        send_message(chat_id, f"{queue_text(rows)}\n{UPLOAD_PROMPT['room']}\nSend the electricity and water photos next, in that order.")
        return
    if not state or state.get("cancelled") or state.get("recorded"):
        send_message(chat_id, START_GUIDE)
        return
    if confirm := CONFIRM.fullmatch(text):
        if set(state["files"]) != set(PHOTO_ORDER) or not all(state["values"].get(key) for key in PHOTO_ORDER):
            send_message(chat_id, "Send all three photos and check the room and readings before confirming.")
            return
        if confirm[1] != state["values"]["room"]:
            send_message(chat_id, "That confirmation is for a different room. Check the latest room review.")
            return
        if not state.get("reviewed_agreement"):
            with database(write=True) as db:
                if linked_worker(db, bot_key, chat_id) != account or progress_for(db, account["id"]) != state:
                    return
                reply = review(db, state)
                update_progress(db, account["id"], state, message_id)
            send_message(chat_id, *reply)
            return
        try:
            with database(write=True) as db:
                if linked_worker(db, bot_key, chat_id) != account or progress_for(db, account["id"]) != state:
                    return
                invoice = save_record(db, state, account["username"])
                state["recorded"] = True
                if invoice:
                    state["invoice"] = invoice
                update_progress(db, account["id"], state, message_id)
        except (FormError, tasks.TelegramError) as error:
            send_message(chat_id, f"Room record could not be saved. {error}")
            return
        if invoice:
            deliver_invoice(bot_key, chat_id, invoice)
        else:
            send_message(chat_id, f"Room {confirm[1]} readings saved. No monthly invoice is due for that room today.")
        return
    with database(write=True) as db:
        if linked_worker(db, bot_key, chat_id) != account or progress_for(db, account["id"]) != state:
            return
        if text == "/cancelrecord":
            state["cancelled"] = True
        else:
            command, _, value = text.partition(" ")
            kind = command[1:]
            if kind not in PHOTO_ORDER or kind not in state["files"]:
                value = ""
            elif kind == "room":
                value = value.strip().zfill(3)
                if not ROOM_NUMBER.fullmatch(value) or not one(db, "SELECT 1 FROM rooms WHERE id=?", (value,)):
                    value = ""
            else:
                value = value.strip()
                try:
                    decimal_value(value, kind)
                except FormError:
                    value = ""
            if not value:
                error = "Enter a room or reading from the photos using /room 003, /electricity 00576, or /water 0056."
            else:
                state["values"][kind] = value
                error = None
                reply = review(db, state)
        update_progress(db, account["id"], state, message_id)
    if state.get("cancelled"):
        send_message(chat_id, "Room record cancelled. Send /record to start again.")
    elif error:
        send_message(chat_id, error)
    else:
        send_message(chat_id, *reply)
