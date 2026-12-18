"""Khmer monthly meter workflow, scoped to one configured staff group."""
import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import date
from html import escape

from . import business, media, tasks, telegram_meters, telegram_records
from .store import FormError, database, decimal_value, encode, many, one, today

DIGITS = "០១២៣៤៥៦៧៨៩"
MONTHS = ("មករា", "កុម្ភៈ", "មីនា", "មេសា", "ឧសភា", "មិថុនា", "កក្កដា", "សីហា",
          "កញ្ញា", "តុលា", "វិច្ឆិកា", "ធ្នូ")
LABELS = {"water": "💧 ទឹក", "electricity": "⚡ ភ្លើង"}
STALE = "សូមប្រើប៊ូតុងក្នុងសារចុងក្រោយ ឬជ្រើសបន្ទប់ម្ដងទៀត។"
DENIED = "សម្រាប់តែម្ចាស់ផ្ទះ ឬបុគ្គលិកដែលបានភ្ជាប់គណនីប៉ុណ្ណោះ។"
OTHER = "មានអ្នកផ្សេងកំពុងកត់ត្រាបន្ទប់នេះ។"
WRONG_GROUP = "សូមចុចប៊ូតុងក្នុងក្រុមដែលទទួលបានសារសាកល្បងដើម។"
ACTION = re.compile(r"rr:(t[0-9]{3}|tb[0-9a-f]{16}|[1-9][0-9]{0,17}):(start|water|electricity|edit|back|confirm|cancel|retry):([\w-]{0,16})")
OPEN_TASKS = """
    SELECT t.id AS task_id,t.room,t.assignee,r.lease,r.invoice,l.start_on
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


def draft_table(task):
    # Live task IDs are integers; test keys start with t (single) or tb (batch).
    return "telegram_meter_tests" if isinstance(task, str) else "telegram_meter_drafts"


def invite_test(db, bot, chat, room):
    if not one(db, "SELECT id FROM rooms WHERE id=?", (room,)):
        raise FormError("Unknown room. Nothing sent.")
    day = today().isoformat()
    task = "t" + room
    revision = secrets.token_urlsafe(9)
    state = {"day": day, "stage": "invite", "values": {"room": room}, "invite": revision}
    db.execute("DELETE FROM telegram_meter_tests WHERE test_day<>?", (day,))
    db.execute("""
        INSERT INTO telegram_meter_tests(task,bot_key,chat_id,test_day,progress) VALUES (?,?,?,?,?)
        ON CONFLICT(task) DO UPDATE SET bot_key=excluded.bot_key,chat_id=excluded.chat_id,
            test_day=excluded.test_day,collector=NULL,prompt=NULL,progress=excluded.progress
    """, (task, bot, chat, day, encode(state)))
    start = button(f"🧪 សាកល្បងបន្ទប់ {kh(room)}", task, "start", revision)
    return {"text": f"🧪 សាកល្បងការចូលស្នាក់នៅ · បន្ទប់លេខ {kh(room)}\n"
                    "សមាជិកក្រុមណាក៏អាចចុចសាកល្បងបាន។ អ្នកចុចមុនគេជាអ្នកបន្តរហូតដល់ចប់។"
                    "\nបន្ទាប់ពីចុច សូមផ្ញើរូប ៣ សន្លឹកជាក្រុម៖ ស្លាកបន្ទប់ កុងទ័រទឹក និងកុងទ័រភ្លើង។"
                    "\nមិនប៉ះពាល់ទិន្នន័យពិត ឬចេញវិក្កយបត្រពិតទេ។",
            "reply_markup": {"inline_keyboard": [[start]]}}


def test_document(db, state):
    # Use only the test readings. Never include actual contacts, balances or payment QR.
    day = date.fromisoformat(state["day"])
    values = state["values"]
    return media.move_in_document(db, {
        "test_print": True, "room": values["room"], "tenant_name": "អ្នកជួលគំរូ",
        "business": {"business_name": "សាកល្បងប៉ុណ្ណោះ", "address": "", "phone": ""},
        "start_on": state["day"], "billing_start_on": state["day"],
        "period_end": business.cutoff_after(day, day.day).isoformat(),
        "rent": 0, "rent_currency": "USD", "deposit": 0, "deposit_currency": "USD",
        "advance": 0, "received_on": None, "readings": {kind: values[kind] for kind in LABELS},
    })


def reminder(rows):
    from . import telegram_batch
    rooms = {row["room"]: row["task_id"] for row in rows}
    if not rooms:
        return {"text": "ថ្ងៃនេះគ្មានបន្ទប់ដែលត្រូវកត់លេខកុងទ័រទៀតទេ។"}
    numbers = sorted(rooms)
    names = " និង ".join(filter(None, (", ".join(numbers[:-1]), numbers[-1])))
    keys = [button(f"🏠 {kh(room)}", rooms[room], "start") for room in numbers]
    keyboard = [keys[i:i+3] for i in range(0, len(keys), 3)]
    if len(rooms) > 1:
        keyboard.insert(0, [telegram_batch.start_button(rooms)])
    return {
        "text": f"សួស្ដីក្រុមការងារ Room For Rent ថ្ងៃនេះពេលទំនេរជួយចុះអាននាឡិកាទឹក ភ្លើងបន្ទប់លេខ {names} ផង។"
                "\n\nអរគុណ។\nសូមចុចប៊ូតុងខាងក្រោមដើម្បីចាប់ផ្ដើម។",
        "reply_markup": {"inline_keyboard": keyboard},
    }


def send(chat, **fields):
    try:
        return tasks.telegram_call("sendMessage", {"chat_id": chat, **fields})
    except tasks.TelegramError as error:
        tasks.LOGGER.warning("Telegram group prompt failed (%s).", error.diagnostic)
        return None


def album_ready(state):
    return state["stage"] == "water" and not state.get("editing") and set(state["values"]) == {"room"}


def next_stage(values):
    return next((kind for kind in LABELS if kind not in values), "review")


def can_review(state):
    # Keep the missing meter as the reply target, even with review buttons.
    stage, values = state["stage"], state["values"]
    return stage == "review" or (
        stage in LABELS and stage not in values and not state.get("editing")
        and (state.get("album_verified") or any(kind in values for kind in LABELS))
    )


def screen(task, state):
    day = today()
    values = state["values"]
    lines = [f"🏠 បន្ទប់លេខ {kh(values['room'])}",
             f"📅 ថ្ងៃទី {kh(day.day)} ខែ{MONTHS[day.month-1]} ឆ្នាំ{kh(day.year)}", ""]
    if isinstance(task, str):
        lines.insert(0, "🧪 សាកល្បងប៉ុណ្ណោះ · មិនរក្សាទុកក្នុងបញ្ជីពិតទេ")
    review = can_review(state)
    for kind, label in LABELS.items():
        if kind in values:
            lines.append(f"{label}៖ {kh(values[kind])}")
        elif review:
            lines.append(f"{label}៖ មិនទាន់មានលេខ")

    def key(label, action):
        return button(label, task, action, state["revision"])

    cancel = key("❌ បោះបង់", "cancel")
    stage = state["stage"]
    if review:
        if stage == "review":
            lines.extend(["", "សូមពិនិត្យលេខកុងទ័រ មុនពេលបញ្ជាក់។"])
        else:
            meter = LABELS[stage].split()[-1]
            lines.extend(["", f"សូមឆ្លើយតបសារនេះដោយផ្ញើរូប ឬវាយលេខកុងទ័រ{meter}។ "
                          "ចុច «កែប្រែ» ដើម្បីជ្រើសរើសកុងទ័រ។"])
        rows = [[key("✅ បញ្ជាក់", "confirm"), key("✏️ កែប្រែ", "edit"), cancel]]
    elif stage == "edit":
        lines.extend(["", "តើចង់កែប្រែលេខកុងទ័រមួយណា?"])
        lines.append("បើខុសបន្ទប់ សូមចុចបោះបង់ រួចជ្រើសបន្ទប់ត្រឹមត្រូវ។")
        rows = [[key(label, kind) for kind, label in LABELS.items()], [key("↩️ ត្រឡប់", "back"), cancel]]
    else:
        if album_ready(state):
            lines.append("📷 ផ្ញើ ឬបញ្ជូនបន្តរូប ៣ សន្លឹកជាក្រុមក្នុងរយៈពេល ១០ នាទី៖ "
                         "ស្លាកបន្ទប់ កុងទ័រទឹក និងកុងទ័រភ្លើង។")
            lines.append("ឬផ្ញើម្ដងមួយ៖")
        meter = LABELS[stage].split()[-1]
        if state.get("editing"):
            lines.extend(["", f"សូមវាយលេខកុងទ័រ{meter} រួចចុចផ្ញើ ឬផ្ញើរូបថតកុងទ័រ។",
                          "បើប្រអប់ឆ្លើយតបមិនបើក សូមអូសសារនេះទៅឆ្វេង។"])
        else:
            lines.append(f"សូមឆ្លើយតបសារនេះ ដោយផ្ញើរូបថតកុងទ័រ{meter} ឬវាយលេខកុងទ័រ។")
        if state.get("issue_on_number"):
            lines.append("បើវាយលេខដោយផ្ទាល់ បូតនឹងផ្ញើវិក្កយបត្រសាកល្បងភ្លាមៗ។" if isinstance(task, str) else
                         "⚠️ បើវាយលេខដោយផ្ទាល់ ប្រព័ន្ធនឹងរក្សាទុកលេខទាំងពីរ និងចេញវិក្កយបត្រពិតផ្ញើទៅក្រុមភ្លាមៗ។")
        rows = [[cancel]]
        if state.get("editing") or stage in values:
            rows[0].insert(0, key("↩️ ត្រឡប់", "back"))
    return {"text": "\n".join(lines), "reply_markup": {"inline_keyboard": rows}}


def edit_prompt(chat, state, fields, actor, menu_id):
    # Keep navigation on the selector. A separate selective ForceReply opens
    # the composer only for the editor, not everyone in the staff group.
    label = LABELS[state["stage"]]
    room = kh(state["values"]["room"])
    controls = {"text": f"✏️ បន្ទប់លេខ {room} · {label}", "reply_markup": fields["reply_markup"]}
    if menu_id:
        try:
            tasks.telegram_call("editMessageText", {"chat_id": chat, "message_id": menu_id, **controls})
        except tasks.TelegramError:
            menu_id = None
    if not menu_id:
        send(chat, **controls, disable_notification=True)
    name = escape(actor.get("first_name") or "អ្នកកត់ត្រា")
    mention = f'<a href="tg://user?id={actor["id"]}">{name}</a>'
    prompt = send(chat, text=f"{mention} · {label}\n{escape(fields['text'])}", parse_mode="HTML",
                  reply_markup={"force_reply": True, "selective": True,
                                "input_field_placeholder": f"វាយលេខកុងទ័រ{label.split()[-1]} · {room}"})
    # Keep manual Reply usable if Telegram rejects the mention or markup.
    return prompt or send(chat, **fields)


def publish(bot, chat, task, state, warning="", *, actor=None, menu_id=None):
    fields = screen(task, state)
    if warning:
        fields["text"] = warning + "\n\n" + fields["text"]
    if state.get("editing") and actor:
        sent = edit_prompt(chat, state, fields, actor, menu_id)
    else:
        sent = send(chat, **fields)
    if isinstance(sent, dict) and state["stage"] in LABELS:
        # Match a reply to the exact bot prompt, not just the most recent
        # photo in the group. No file IDs or original images enter the draft.
        with database(write=True) as db:
            db.execute(f"""UPDATE {draft_table(task)} SET prompt=?
                          WHERE task=? AND bot_key=? AND chat_id=? AND progress=?""",
                       (sent["message_id"], task, bot, chat, encode(state)))


def store(db, bot, chat, task, collector, state):
    # A new prompt, edit or single reply supersedes an unfinished album.
    state.pop("album", None)
    state.pop("album_until", None)
    if album_ready(state):
        state["album_until"] = int(time.time()) + 600
    state["revision"] = secrets.token_urlsafe(9)
    if isinstance(task, str):
        # Tests belong to an invite-specific Telegram participant, never a RoomRent account.
        db.execute("""UPDATE telegram_meter_tests SET prompt=NULL,collector=NULL,progress=?
                      WHERE task=? AND bot_key=? AND chat_id=?""", (encode(state), task, bot, chat))
        return
    db.execute("""
        INSERT INTO telegram_meter_drafts(task,collector,bot_key,chat_id,progress) VALUES (?,?,?,?,?)
        ON CONFLICT(task) DO UPDATE SET collector=excluded.collector, bot_key=excluded.bot_key,
          chat_id=excluded.chat_id, prompt=NULL, progress=excluded.progress
    """, (task, collector, bot, chat, encode(state)))


def permitted(worker, draft):
    return worker and (worker["role"] == "owner" or worker["id"] == draft["collector"])


def test_participant(bot, sender, state):
    # Scope the participant to one invitation without storing a raw Telegram ID.
    return hmac.digest(bot.encode(), f"{state['invite']}:{sender}".encode(), "sha256").hex()


def can_edit(db, bot, sender, draft, state):
    if isinstance(draft["task"], str):
        return state.get("editor") == test_participant(bot, sender, state)
    worker = telegram_records.linked_worker(db, bot, sender)
    return permitted(worker, draft) and state["editor"] == worker["id"]


def issue_live(db, state, worker, request):
    destination = tasks.invoice_target()
    if state["reviewed_agreement"] != [request["lease"], request["start_on"]]:
        raise FormError("Rental agreement changed.")
    invoice = telegram_records.save_record(db, state, worker["username"])
    if not invoice or invoice != request["invoice"]:
        raise FormError("Cutoff changed.")
    business.issue_invoice(db, invoice, worker["username"])
    return {"stage": "saved", "invoice": invoice, "destination": destination,
            "room": request["room"], "editor": worker["id"]}


def transition(db, bot, chat, sender, task, action, revision):
    from . import telegram_batch
    if action == "start" and telegram_batch.reserved(db, bot, chat, task, sender):
        return telegram_batch.BUSY
    testing = isinstance(task, str)
    if not testing:
        # The live menu and all real tasks still require an active linked worker.
        worker = telegram_records.linked_worker(db, bot, sender)
        if not worker:
            return DENIED
        if action in ("today", "start"):
            db.execute("DELETE FROM telegram_meter_tests WHERE test_day<?", (today().isoformat(),))
            db.execute("DELETE FROM telegram_meter_drafts WHERE task IN (SELECT id FROM staff_tasks WHERE due_on<? AND state='open')",
                       (today().isoformat(),))
        if action == "today":
            return daily_menu(db, bot, chat, worker)
    table = draft_table(task)
    draft = one(db, f"SELECT * FROM {table} WHERE task=? AND bot_key=? AND chat_id=?", (task, bot, chat))
    state = json.loads(draft["progress"]) if draft else None
    if testing:
        if not draft or draft["test_day"] != today().isoformat() or draft["collector"] is not None:
            return STALE
        if action == "start" and revision != state["invite"]:
            return STALE
        editor = test_participant(bot, sender, state)
        if state["stage"] == "invite":
            if action != "start":
                return STALE
            # The write transaction serializes simultaneous taps on the same invite.
            state.update(stage="water", editor=editor)
            store(db, bot, chat, task, None, state)
            return state
        if state.get("editor") != editor:
            return OTHER
    else:
        if draft and not permitted(worker, draft):
            return OTHER
        editor = worker["id"]
    if action != "start" and (not state or state["revision"] != revision):
        return STALE
    if state and state["stage"] == "saved":
        if action != "retry":
            return STALE
        store(db, bot, chat, task, draft["collector"], state)
        return state
    if not testing:
        request = one(db, OPEN_TASKS + " AND t.id=?", (today().isoformat(), task))
        if not request:
            return STALE
        if draft and action != "cancel" and state["reviewed_agreement"] != [request["lease"], request["start_on"]]:
            return "កិច្ចសន្យាបានផ្លាស់ប្ដូរ។ សូមបោះបង់ ហើយចាប់ផ្ដើមម្ដងទៀត។"
    if action == "start":
        if not testing and not state:
            values = {"room": request["room"]}
            for kind in LABELS:
                existing = business.daily_boundary(db, request["room"], kind, today().isoformat())
                if existing:
                    values[kind] = existing["value"]
            state = {"day": today().isoformat(), "values": values,
                     "reviewed_agreement": [request["lease"], request["start_on"]],
                     "stage": next_stage(values)}
    elif action == "cancel":
        db.execute(f"DELETE FROM {table} WHERE task=?", (task,))
        return "cancelled"
    elif action == "edit" and can_review(state):
        state["stage"] = "edit"
    elif action in LABELS and state["stage"] == "edit":
        state["stage"] = action
        state["editing"] = True
        # Only a new prompt explicitly warning of immediate issuance can do this.
        state["issue_on_number"] = [kind for kind in LABELS if kind not in state["values"]] == [action]
    elif action == "back" and (state["stage"] == "edit" or state.get("editing") or state["stage"] in state["values"]):
        state.pop("editing", None)
        state.pop("issue_on_number", None)
        state["stage"] = next_stage(state["values"])
    elif action == "confirm" and can_review(state):
        missing = [label.split()[-1] for kind, label in LABELS.items() if kind not in state["values"]]
        if missing:
            return "សូមបញ្ចូលលេខកុងទ័រ" + " និង".join(missing) + " មុនពេលបញ្ជាក់។"
        if testing:
            state["stage"] = "saved"
        else:
            state = issue_live(db, state, worker, request)
    else:
        return STALE
    state["editor"] = editor
    store(db, bot, chat, task, draft["collector"] if draft else editor, state)
    return state


def daily_menu(db, bot, chat, worker):
    fields = reminder(many(db, OPEN_TASKS, (today().isoformat(),)))
    pending = many(db, "SELECT * FROM telegram_meter_drafts WHERE bot_key=? AND chat_id=?", (bot, chat))
    for draft in pending:
        state = json.loads(draft["progress"])
        if state["stage"] == "saved" and permitted(worker, draft):
            label = "🔄 ផ្ញើម្ដងទៀត " + kh(state.get("room", ""))
            fields.setdefault("reply_markup", {"inline_keyboard": []})["inline_keyboard"].append(
                [button(label, draft["task"], "retry", state["revision"])])
    return fields


def callback(bot, query):
    from . import telegram_batch
    batch = telegram_batch.ACTION.fullmatch(query.get("data") or "")
    match = ACTION.fullmatch(query.get("data") or "")
    entry = query.get("message") or {}
    group = entry.get("chat") or {}
    chat = group.get("id")
    actor = query.get("from") or {}
    sender = actor.get("id")
    if not query.get("id") or actor.get("is_bot") or type(sender) is not int or not 0 < sender < 2**52:
        return
    if query.get("data") == "rr:today":
        task, action, revision = None, "today", None
    elif batch:
        task, action, revision = None, batch[1], batch[2]
    elif match:
        task = match[1] if match[1].startswith("t") else int(match[1])
        action, revision = match[2], match[3]
    else:
        return
    result = WRONG_GROUP if isinstance(task, str) else DENIED
    if (group.get("type") in ("group", "supergroup") and type(chat) is int and chat < 0
            and str(chat) == tasks.telegram_target() and bot == tasks.telegram_bot_key()):
        try:
            with database(write=True) as db:
                if batch:
                    result = telegram_batch.transition(db, bot, chat, sender, action, revision)
                else:
                    result = transition(db, bot, chat, sender, task, action, revision)
        except FormError:
            result = "មិនអាចរក្សាទុកបានទេ។ សូមពិនិត្យលេខកុងទ័រ កិច្ចសន្យា និងតម្លៃសេវា រួចព្យាយាមម្ដងទៀត។"
    # Log only the validated action and outcome, never a person, reading or callback payload.
    if result == WRONG_GROUP:
        outcome = "denied: use the configured test group"
    elif result == DENIED:
        outcome = "denied: check group and linked Owner/Staff account"
    elif result == STALE:
        outcome = "expired: use the latest button"
    elif result == OTHER:
        outcome = "another collector is active"
    elif isinstance(result, dict):
        outcome = result.get("stage", "menu")
    else:
        outcome = "cancelled" if result == "cancelled" else "validation failed"
    tasks.LOGGER.info("Telegram group button %s: %s.", action, outcome)
    answer = {"callback_query_id": query["id"]}
    if isinstance(result, str) and result != "cancelled":
        answer.update(text=result, show_alert=True)
    try:
        tasks.telegram_call("answerCallbackQuery", answer)
    except tasks.TelegramError as error:
        tasks.LOGGER.warning("Telegram button acknowledgement failed (%s).", error.diagnostic)
    if batch:
        if isinstance(result, dict):
            telegram_batch.publish(bot, chat, sender, result)
        return
    if result == "cancelled" and isinstance(task, str):
        send(chat, text="បានបោះបង់ការសាកល្បង។ ទិន្នន័យពិតមិនបានផ្លាស់ប្ដូរទេ។")
    elif result == "cancelled":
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
            publish(bot, chat, task, result, actor=actor,
                    menu_id=entry.get("message_id") if action in LABELS else None)


def completion(chat, sent, total):
    with database() as db:
        remaining = len(many(db, OPEN_TASKS, (today().isoformat(),)))
    send(chat, text=f"📋 បានផ្ញើវិក្កយបត្រ {kh(sent)}/{kh(total)}។ "
                    f"ថ្ងៃនេះនៅសល់ {kh(remaining)} បន្ទប់ត្រូវកត់ត្រា។", reply_markup=TODAY_MENU)


def deliver(bot, chat, sender, task, state, *, batch=False):
    testing = isinstance(task, str)
    table = draft_table(task)

    def allowed(db):
        draft = one(db, f"""SELECT collector FROM {table}
                            WHERE task=? AND bot_key=? AND chat_id=? AND progress=?""",
                    (task, bot, chat, encode(state)))
        if not draft or tasks.telegram_target() != str(chat) or bot != tasks.telegram_bot_key():
            return False
        if testing:
            return state["day"] == today().isoformat() and state["editor"] == test_participant(bot, sender, state)
        return (permitted(telegram_records.linked_worker(db, bot, sender), draft) and
                business.invoice_by_id(db, state["invoice"])["status"] == "issued")

    try:
        destination = chat if testing else tasks.invoice_target()
        if destination != state.get("destination", chat):
            raise FormError("Delivery group changed.")
        with database() as db:
            if not allowed(db):
                return
            if testing:
                room = state["values"]["room"]
                html = test_document(db, state)
                filename = f"TEST-move-in-{room}.pdf"
                fields = {"caption": f"🧪 សាកល្បងបន្ទប់ {kh(room)} បានជោគជ័យ។ មិនមែនជាវិក្កយបត្រពិតទេ។"}
            else:
                invoice = business.invoice_by_id(db, state["invoice"])
                html = media.invoice_document(db, business.invoice_detail(db, invoice))
                number = f"{invoice['number']:03}"
                filename = f"invoice-{number}.pdf"
                fields = {"caption": f"🏠 បន្ទប់លេខ {kh(invoice['room'])} · វិក្កយបត្រលេខ {kh(number)}"}
                if destination == chat and not batch:
                    fields["reply_markup"] = TODAY_MENU
        pdf = media.pdf_bytes(html)
        with database() as db:
            if not allowed(db):
                return
        tasks.telegram_call("sendDocument", {"chat_id": destination, **fields}, document=(filename, pdf))
    except (tasks.TelegramError, FormError):
        retry = button("🔄 ផ្ញើម្ដងទៀត", task, "retry", state["revision"])
        text = ("មិនអាចផ្ញើឯកសារសាកល្បងបានទេ។" if testing else
                "បានរក្សាទុកវិក្កយបត្រហើយ ប៉ុន្តែមិនអាចផ្ញើឯកសារបានទេ។")
        send(chat, text=text + " " + kh(state.get("room", "")), reply_markup={"inline_keyboard": [[retry]]})
        return
    with database(write=True) as db:
        db.execute(f"DELETE FROM {table} WHERE task=? AND progress=?", (task, encode(state)))
    if not testing and not batch and destination != chat:
        completion(chat, 1, 1)
    return True


def album_target(db, bot, chat, sender, parent, message_id, key, *, any_candidate=False):
    """Bind an album to one active prompt. No guess between concurrent rooms."""
    candidates = []
    day = today().isoformat()
    for table in ("telegram_meter_tests", "telegram_meter_drafts"):
        for draft in many(db, f"""SELECT * FROM {table}
                              WHERE bot_key=? AND chat_id=? AND prompt IS NOT NULL AND prompt<?""",
                          (bot, chat, message_id)):
            state = json.loads(draft["progress"])
            if (not album_ready(state) or state["day"] != day or state.get("album_until", 0) < time.time()
                    or not can_edit(db, bot, sender, draft, state)):
                continue
            if state.get("last_album") == key:
                continue
            if parent is not None and parent != draft["prompt"]:
                continue
            if not isinstance(draft["task"], str) and not one(db, OPEN_TASKS + " AND t.id=?", (day, draft["task"])):
                continue
            if state.get("album", {}).get("key") == key:
                return draft, state
            candidates.append((draft, state))
    if len(candidates) == 1 or (candidates and any_candidate):
        return candidates[0]
    return None


def apply_album(state, parts):
    """Only propose readings after independently verifying the sign."""
    state.pop("album_verified", None)
    rooms = [part["room"] for part in parts if "room" in part]
    selected = state["values"]["room"]
    if len(rooms) != 1:
        return "⚠️ មិនអាចកំណត់លេខបន្ទប់បានច្បាស់ទេ។ សូមផ្ញើរូបទាំង ៣ ម្ដងទៀត ឬកត់ម្ដងមួយ។"
    if rooms[0] != selected:
        return (f"⚠️ ស្លាកបន្ទប់លេខ {kh(rooms[0])} មិនត្រូវនឹងបន្ទប់លេខ {kh(selected)} ទេ។ "
                "មិនបានរក្សាទុកទេ។ សូមផ្ញើរូបបន្ទប់ត្រឹមត្រូវ ឬបោះបង់ហើយជ្រើសបន្ទប់ម្ដងទៀត។")
    state["album_verified"] = True
    for kind in LABELS:
        readings = [part[kind] for part in parts if kind in part]
        if len(readings) == 1:
            state["values"][kind] = readings[0]
    state["stage"] = next_stage(state["values"])
    if state["stage"] != "review":
        return "⚠️ អានលេខកុងទ័រមិនបានគ្រប់ទេ។"
    return ""


def album_photo(bot, chat, sender, entry, parent):
    # Telegram sends one update per photo, possibly in separate webhook requests.
    # Persist only an album fingerprint, message numbers and OCR suggestions.
    media_id, message_id = entry["media_group_id"], entry.get("message_id")
    if (not isinstance(media_id, str) or not media_id or type(message_id) is not int
            or not isinstance(entry.get("photo"), list) or not entry["photo"]):
        return
    key = hashlib.sha256(media_id.encode()).hexdigest()
    with database() as db:
        target = album_target(db, bot, chat, sender, parent, message_id, key)
    if not target:
        return
    draft, state = target
    task = draft["task"]
    album = state.get("album")
    if album and (album["key"] != key or str(message_id) in album["parts"]):
        return
    if not album:
        send(chat, text=f"🔎 កំពុងអានរូបបន្ទប់ {kh(state['values']['room'])}។ "
             "បើរូបមិនគ្រប់ ៣ សន្លឹក សូមចុចប៊ូតុងបន្ទប់ម្ដងទៀត។")
    result = telegram_records.album_reading(entry)
    with database(write=True) as db:
        # Recheck after OCR: cancellation, manual input and access changes win.
        current = album_target(db, bot, chat, sender, parent, message_id, key)
        if not current or current[0]["task"] != task or current[1]["revision"] != state["revision"]:
            return
        draft, state = current
        album = state.setdefault("album", {"key": key, "parts": {}})
        if album["key"] != key or str(message_id) in album["parts"]:
            return
        album["parts"][str(message_id)] = result
        if len(album["parts"]) < 3:
            # Leave the existing prompt and cancel button active.
            db.execute(f"UPDATE {draft_table(task)} SET progress=? WHERE task=?", (encode(state), task))
            return
        state["last_album"] = key
        warning = apply_album(state, album["parts"].values())
        store(db, bot, chat, task, draft["collector"], state)
    publish(bot, chat, task, state, warning)


def message(bot, chat, entry):
    from . import telegram_batch
    sender = entry.get("from") or {}
    if (sender.get("is_bot") or entry.get("sender_chat") or type(sender.get("id")) is not int
            or not 0 < sender["id"] < 2**52 or bot != tasks.telegram_bot_key() or str(chat) != tasks.telegram_target()):
        return
    text = (entry.get("text") or "").strip()
    parent = (entry.get("reply_to_message") or {}).get("message_id")
    if telegram_batch.message(bot, chat, sender["id"], entry, parent):
        return
    if "media_group_id" in entry:
        album_photo(bot, chat, sender["id"], entry, parent)
        return
    menu = text in ("កត់ត្រា", "/record")
    if not menu and (type(parent) is not int or not (text or entry.get("photo"))):
        return
    with database() as db:
        if menu:
            worker = telegram_records.linked_worker(db, bot, sender["id"])
            if not worker:
                return
            fields = daily_menu(db, bot, chat, worker)
        else:
            draft = one(db, """SELECT * FROM telegram_meter_drafts
                               WHERE bot_key=? AND chat_id=? AND prompt=?""", (bot, chat, parent))
            if not draft:
                draft = one(db, """SELECT * FROM telegram_meter_tests
                                   WHERE bot_key=? AND chat_id=? AND prompt=? AND test_day=?""",
                            (bot, chat, parent, today().isoformat()))
            if not draft:
                return
            state = json.loads(draft["progress"])
            if state["day"] != today().isoformat() or not can_edit(db, bot, sender["id"], draft, state):
                return
    if menu:
        send(chat, **fields)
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
    warning = "" if value is not None else "មិនអាចអានលេខបានទេ។ សូមផ្ញើរូបថ្មី ឬវាយលេខដោយផ្ទាល់។"
    issue = False
    with database(write=True) as db:
        if (not can_edit(db, bot, sender["id"], draft, state) or
                one(db, f"SELECT * FROM {draft_table(task)} WHERE task=?", (task,)) != draft or
                state["day"] != today().isoformat() or
                (not isinstance(task, str) and not one(db, OPEN_TASKS + " AND t.id=?", (today().isoformat(), task)))):
            return
        if value is not None:
            issue = (state.pop("issue_on_number", False) and not entry.get("photo")
                     and not entry.get("forward_origin"))
            state["values"][kind] = value
            state.pop("editing", None)
            state["stage"] = next_stage(state["values"])
        store(db, bot, chat, task, draft["collector"], state)
        if issue and state["stage"] == "review":
            # Use the same permission, lease, and invoice checks as the Confirm
            # button. Keep the editable draft but roll back both readings on error.
            db.execute("SAVEPOINT manual_issue")
            try:
                result = transition(db, bot, chat, sender["id"], task, "confirm", state["revision"])
            except FormError:
                db.execute("ROLLBACK TO manual_issue")
                warning = "⚠️ មិនបានចេញវិក្កយបត្រទេ។ សូមពិនិត្យលេខកុងទ័រ កិច្ចសន្យា និងតម្លៃសេវា។"
            else:
                if isinstance(result, str):
                    warning = result
                else:
                    state = result
            db.execute("RELEASE manual_issue")
    if state["stage"] == "saved":
        deliver(bot, chat, sender["id"], task, state)
        return
    publish(bot, chat, task, state, warning, actor=sender)
