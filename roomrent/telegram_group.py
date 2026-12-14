"""Khmer monthly meter workflow, scoped to one configured staff group."""
import json
import re
import secrets

from . import business, media, tasks, telegram_meters, telegram_records
from .store import FormError, database, decimal_value, encode, many, one, today

DIGITS = "០១២៣៤៥៦៧៨៩"
MONTHS = ("មករា", "កុម្ភៈ", "មីនា", "មេសា", "ឧសភា", "មិថុនា", "កក្កដា", "សីហា",
          "កញ្ញា", "តុលា", "វិច្ឆិកា", "ធ្នូ")
LABELS = {"water": "💧 ទឹក", "electricity": "⚡ ភ្លើង"}
STALE = "សូមប្រើប៊ូតុងក្នុងសារចុងក្រោយ ឬជ្រើសបន្ទប់ម្ដងទៀត។"
DENIED = "សម្រាប់តែម្ចាស់ផ្ទះ ឬបុគ្គលិកដែលបានភ្ជាប់គណនីប៉ុណ្ណោះ។"
OTHER = "មានបុគ្គលិកផ្សេងកំពុងកត់ត្រាបន្ទប់នេះ។"
ACTION = re.compile(r"rr:([1-9][0-9]{0,17}):(start|water|electricity|edit|back|confirm|cancel|retry):([\w-]{0,16})")
OPEN_TASKS = """
    SELECT t.id AS task_id,t.room,r.lease,r.invoice,l.start_on
    FROM staff_tasks t JOIN meter_requests r ON r.task=t.id
    JOIN invoices i ON i.id=r.invoice AND i.lease=r.lease
    JOIN leases l ON l.id=r.lease AND l.room=t.room
    WHERE t.state='open' AND t.due_on=? AND i.period_end=t.due_on
    AND i.status='draft' AND l.state='active'
"""


def kh(value):
    return str(value).translate(str.maketrans("0123456789", DIGITS))


def button(label, task, action, revision=""):
    return {"text": label, "callback_data": f"rr:{task}:{action}:{revision}"}


TODAY_MENU = {"inline_keyboard": [[{"text": "📋 បន្ទប់ត្រូវកត់ថ្ងៃនេះ", "callback_data": "rr:today"}]]}


def reminder(rows):
    rooms = {row["room"]: row["task_id"] for row in rows}
    if not rooms:
        return {"text": "ថ្ងៃនេះគ្មានបន្ទប់ដែលត្រូវកត់លេខកុងទ័រទៀតទេ។"}
    numbers = sorted(rooms)
    names = " និង ".join(filter(None, (", ".join(numbers[:-1]), numbers[-1])))
    keys = [button(f"🏠 {kh(room)}", rooms[room], "start") for room in numbers]
    return {
        "text": f"សួស្ដីក្រុមការងារ Room For Rent ថ្ងៃនេះពេលទំនេរជួយចុះអាននាឡិកាទឹក ភ្លើងបន្ទប់លេខ {names} ផង។"
                "\n\nអរគុណ។\nសូមចុចលេខបន្ទប់ដើម្បីចាប់ផ្ដើម។",
        "reply_markup": {"inline_keyboard": [keys[i:i+3] for i in range(0, len(keys), 3)]},
    }


def send(chat, **fields):
    try:
        return tasks.telegram_call("sendMessage", {"chat_id": chat, **fields})
    except tasks.TelegramError:
        return None


def screen(task, state):
    day = today()
    values = state["values"]
    lines = [f"🏠 បន្ទប់លេខ {kh(values['room'])}",
             f"📅 ថ្ងៃទី {kh(day.day)} ខែ{MONTHS[day.month-1]} ឆ្នាំ{kh(day.year)}", ""]
    for kind, label in LABELS.items():
        if kind in values:
            lines.append(f"{label}៖ {kh(values[kind])}")

    def key(label, action):
        return button(label, task, action, state["revision"])

    cancel = key("❌ បោះបង់", "cancel")
    stage = state["stage"]
    if stage == "review":
        lines.extend(["", "សូមពិនិត្យលេខកុងទ័រ មុនពេលបញ្ជាក់។"])
        rows = [[key("✅ បញ្ជាក់", "confirm"), key("✏️ កែប្រែ", "edit"), cancel]]
    elif stage == "edit":
        lines.extend(["", "តើចង់កែប្រែលេខកុងទ័រមួយណា?"])
        lines.append("បើខុសបន្ទប់ សូមចុចបោះបង់ រួចជ្រើសបន្ទប់ត្រឹមត្រូវ។")
        rows = [[key(label, kind) for kind, label in LABELS.items()], [key("↩️ ត្រឡប់", "back"), cancel]]
    else:
        lines.append(f"សូមឆ្លើយតបសារនេះ ដោយផ្ញើរូបថតកុងទ័រ{LABELS[stage].split()[-1]} ឬវាយលេខកុងទ័រ។")
        rows = [[cancel]]
        if stage in values:
            rows[0].insert(0, key("↩️ ត្រឡប់", "back"))
    return {"text": "\n".join(lines), "reply_markup": {"inline_keyboard": rows}}


def publish(bot, chat, task, state, warning=""):
    fields = screen(task, state)
    if warning:
        fields["text"] = warning + "\n\n" + fields["text"]
    sent = send(chat, **fields)
    if isinstance(sent, dict) and state["stage"] in LABELS:
        # Match a reply to the exact bot prompt, not just the most recent
        # photo in the group. No file IDs or original images enter the draft.
        with database(write=True) as db:
            db.execute("""UPDATE telegram_meter_drafts SET prompt=?
                          WHERE task=? AND bot_key=? AND chat_id=? AND progress=?""",
                       (sent["message_id"], task, bot, chat, encode(state)))


def store(db, bot, chat, task, collector, state):
    state["revision"] = secrets.token_urlsafe(9)
    db.execute("""
        INSERT INTO telegram_meter_drafts(task,collector,bot_key,chat_id,progress) VALUES (?,?,?,?,?)
        ON CONFLICT(task) DO UPDATE SET collector=excluded.collector, bot_key=excluded.bot_key,
          chat_id=excluded.chat_id, prompt=NULL, progress=excluded.progress
    """, (task, collector, bot, chat, encode(state)))


def permitted(worker, draft):
    return worker and (worker["role"] == "owner" or worker["id"] == draft["collector"])


def transition(db, bot, chat, sender, task, action, revision):
    worker = telegram_records.linked_worker(db, bot, sender)
    if not worker:
        return DENIED
    if action in ("today", "start"):
        # Abandoned sessions must not carry over to the next Cambodian day.
        db.execute("DELETE FROM telegram_meter_drafts WHERE task IN (SELECT id FROM staff_tasks WHERE due_on<?)",
                   (today().isoformat(),))
    if action == "today":
        return reminder(many(db, OPEN_TASKS, (today().isoformat(),)))
    draft = one(db, "SELECT * FROM telegram_meter_drafts WHERE task=? AND bot_key=? AND chat_id=?", (task, bot, chat))
    if draft and not permitted(worker, draft):
        return OTHER
    state = json.loads(draft["progress"]) if draft else None
    if action != "start" and (not state or state["revision"] != revision):
        return STALE
    if state and state["stage"] == "saved":
        if action != "retry":
            return STALE
        store(db, bot, chat, task, draft["collector"], state)
        return state
    request = one(db, OPEN_TASKS + " AND t.id=?", (today().isoformat(), task))
    if not request:
        return STALE
    if draft and action != "cancel" and state["reviewed_agreement"] != [request["lease"], request["start_on"]]:
        return "កិច្ចសន្យាបានផ្លាស់ប្ដូរ។ សូមបោះបង់ ហើយចាប់ផ្ដើមម្ដងទៀត។"
    if action == "start":
        if not state:
            values = {"room": request["room"]}
            for kind in LABELS:
                existing = business.daily_boundary(db, request["room"], kind, today().isoformat())
                if existing:
                    values[kind] = existing["value"]
            state = {"day": today().isoformat(), "values": values,
                     "reviewed_agreement": [request["lease"], request["start_on"]],
                     "stage": next((key for key in LABELS if key not in values), "review")}
    elif action == "cancel":
        db.execute("DELETE FROM telegram_meter_drafts WHERE task=?", (task,))
        return "cancelled"
    elif action == "edit" and state["stage"] == "review":
        state["stage"] = "edit"
    elif action in LABELS and state["stage"] == "edit":
        state["stage"] = action
    elif action == "back" and all(kind in state["values"] for kind in LABELS):
        state["stage"] = "review"
    elif action == "confirm" and state["stage"] == "review":
        invoice = telegram_records.save_record(db, state, worker["username"])
        if not invoice or invoice != request["invoice"]:
            raise FormError("Cutoff changed.")
        business.issue_invoice(db, invoice, worker["username"])
        state = {"stage": "saved", "invoice": invoice}
    else:
        return STALE
    state["editor"] = worker["id"]
    store(db, bot, chat, task, draft["collector"] if draft else worker["id"], state)
    return state


def callback(bot, query):
    match = ACTION.fullmatch(query.get("data") or "")
    entry = query.get("message") or {}
    group = entry.get("chat") or {}
    chat = group.get("id")
    sender = (query.get("from") or {}).get("id")
    if not query.get("id") or type(sender) is not int:
        return
    if query.get("data") == "rr:today":
        task, action, revision = None, "today", None
    elif match:
        task, action, revision = int(match[1]), match[2], match[3]
    else:
        return
    result = DENIED
    if (group.get("type") in ("group", "supergroup") and type(chat) is int and chat < 0
            and str(chat) == tasks.telegram_target() and bot == tasks.telegram_bot_key()):
        try:
            with database(write=True) as db:
                result = transition(db, bot, chat, sender, task, action, revision)
        except FormError:
            result = "មិនអាចរក្សាទុកបានទេ។ សូមពិនិត្យលេខកុងទ័រ កិច្ចសន្យា និងតម្លៃសេវា រួចព្យាយាមម្ដងទៀត។"
    answer = {"callback_query_id": query["id"]}
    if isinstance(result, str) and result != "cancelled":
        answer.update(text=result, show_alert=True)
    try:
        tasks.telegram_call("answerCallbackQuery", answer)
    except tasks.TelegramError:
        pass
    if result == "cancelled":
        fields = {"chat_id": chat, "text": "បានលុបការកត់ត្រាដែលមិនទាន់បញ្ជាក់។ សូមជ្រើសបន្ទប់ដើម្បីចាប់ផ្ដើមម្ដងទៀត។",
                  "reply_markup": TODAY_MENU}
        # Replace only the bot's own cancelled prompt, never a staff photo.
        if entry.get("message_id"):
            try:
                tasks.telegram_call("editMessageText", {**fields, "message_id": entry["message_id"]})
                return
            except tasks.TelegramError:
                pass
        send(chat, text=fields["text"], reply_markup=TODAY_MENU)
    elif isinstance(result, dict):
        if action == "today":
            send(chat, **result)
        elif result["stage"] == "saved":
            deliver(bot, chat, sender, task, result)
        else:
            publish(bot, chat, task, result)


def deliver(bot, chat, sender, task, state):
    def allowed(db):
        draft = one(db, """SELECT collector FROM telegram_meter_drafts
                           WHERE task=? AND bot_key=? AND chat_id=? AND progress=?""",
                    (task, bot, chat, encode(state)))
        return (draft and tasks.telegram_target() == str(chat) and
                permitted(telegram_records.linked_worker(db, bot, sender), draft) and
                business.invoice_by_id(db, state["invoice"])["status"] == "issued")

    try:
        with database() as db:
            if not allowed(db):
                return
            invoice = business.invoice_by_id(db, state["invoice"])
            html = media.invoice_document(db, business.invoice_detail(db, invoice))
        pdf = media.pdf_bytes(html)
        with database() as db:
            if not allowed(db):
                return
        number = f"{invoice['number']:03}"
        tasks.telegram_call("sendDocument", {
            "chat_id": chat, "reply_markup": TODAY_MENU,
            "caption": f"✅ បានបញ្ជាក់រួចរាល់។\n🏠 បន្ទប់លេខ {kh(invoice['room'])} · វិក្កយបត្រលេខ {kh(number)}",
        }, document=(f"invoice-{number}.pdf", pdf))
    except (tasks.TelegramError, FormError):
        retry = button("🔄 ផ្ញើម្ដងទៀត", task, "retry", state["revision"])
        send(chat, text="បានរក្សាទុកវិក្កយបត្រហើយ ប៉ុន្តែមិនអាចផ្ញើឯកសារបានទេ។",
             reply_markup={"inline_keyboard": [[retry]]})
        return
    with database(write=True) as db:
        db.execute("DELETE FROM telegram_meter_drafts WHERE task=? AND progress=?", (task, encode(state)))


def message(bot, chat, entry):
    sender = entry.get("from") or {}
    if sender.get("is_bot") or type(sender.get("id")) is not int or bot != tasks.telegram_bot_key():
        return
    text = (entry.get("text") or "").strip()
    parent = (entry.get("reply_to_message") or {}).get("message_id")
    menu = text in ("កត់ត្រា", "/record")
    if not menu and (type(parent) is not int or not (text or entry.get("photo"))):
        return
    with database() as db:
        worker = telegram_records.linked_worker(db, bot, sender["id"])
        if not worker:
            return
        if menu:
            rows = many(db, OPEN_TASKS, (today().isoformat(),))
        else:
            draft = one(db, """SELECT * FROM telegram_meter_drafts
                               WHERE bot_key=? AND chat_id=? AND prompt=?""", (bot, chat, parent))
            if not draft or not permitted(worker, draft):
                return
            state = json.loads(draft["progress"])
            if state["editor"] != worker["id"] or state["day"] != today().isoformat():
                return
    if menu:
        send(chat, **reminder(rows))
        return
    kind = state["stage"]
    try:
        if entry.get("photo"):
            file_id = telegram_meters.photo_file_id(entry)
            if not file_id:
                raise FormError("Invalid photo.")
            photo = telegram_meters.fetch_photo(file_id)
            value, _ = telegram_meters.scan_reading(photo, kind, confident_only=False)
        else:
            value = text.translate(str.maketrans(DIGITS, "0123456789"))
        if not value or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,6})?", value):
            raise FormError("Invalid reading.")
        value = format(decimal_value(value, kind), "f")
    except (FormError, tasks.TelegramError, OSError):
        value = None
    # OCR runs outside the transaction. A later edit, cancellation or
    # account unlink must win over an in-flight photo.
    task = draft["task"]
    with database(write=True) as db:
        if (telegram_records.linked_worker(db, bot, sender["id"]) != worker or
                one(db, "SELECT * FROM telegram_meter_drafts WHERE task=?", (task,)) != draft or
                not one(db, OPEN_TASKS + " AND t.id=?", (today().isoformat(), task))):
            return
        if value is not None:
            state["values"][kind] = value
            state["stage"] = next((key for key in LABELS if key not in state["values"]), "review")
        store(db, bot, chat, task, draft["collector"], state)
    warning = "" if value is not None else "មិនអាចអានលេខបានទេ។ សូមផ្ញើរូបថ្មី ឬវាយលេខដោយផ្ទាល់។"
    publish(bot, chat, task, state, warning)
