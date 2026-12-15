"""One daily staff-group round. Only numeric OCR suggestions enter the draft."""
import hashlib
import json
import re
import secrets
import time

from . import business, tasks, telegram_group as group, telegram_records
from .store import FormError, database, decimal_value, encode, many, one, today

ACTION = re.compile(r"rr:batch:(start|test|confirm|edit|cancel):([\w-]{12,20})")
BUSY = "សូមបញ្ចប់ ឬបោះបង់ការកត់ត្រាដែលកំពុងដំណើរការជាមុន។"
HELP = ("ឆ្លើយតបសារនេះ៖ លេខបន្ទប់ និងលេខដែលខ្វះ (ឧ. 009 1396) "
        "ឬ លេខបន្ទប់ ទឹក ភ្លើង (ឧ. 009 54 1396)។")
WINDOW = 1800


def key(text, action, token):
    return {"text": text, "callback_data": f"rr:batch:{action}:{token}"}


def fingerprint(rooms):
    data = encode([today().isoformat(), sorted(rooms.items())])
    return hashlib.sha256(data.encode()).hexdigest()[:20]


def start_button(rooms):
    return key("▶️ ចាប់ផ្ដើមកត់ត្រាទាំងអស់", "start", fingerprint(rooms))


def load(db, bot, chat):
    row = one(db, "SELECT progress FROM telegram_meter_batches WHERE bot_key=? AND chat_id=? AND day=?",
              (bot, chat, today().isoformat()))
    return json.loads(row["progress"]) if row else None


def save(db, bot, chat, state):
    db.execute("""INSERT INTO telegram_meter_batches(bot_key,chat_id,day,collector,progress)
                  VALUES (?,?,?,?,?) ON CONFLICT(bot_key,chat_id) DO UPDATE SET
                  day=excluded.day, collector=excluded.collector, progress=excluded.progress""",
               (bot, chat, state["day"], state.get("collector"), encode(state)))


def invite(db, bot, chat, numbers):
    rooms = sorted({s.zfill(3) for s in numbers if re.fullmatch("[0-9]{1,3}", s)})
    if not 2 <= len(rooms) <= 21 or len(rooms) != len(numbers) or any(
            not one(db, "SELECT id FROM rooms WHERE id=?", (r,)) for r in rooms):
        raise FormError("Choose 2–21 distinct existing rooms. Nothing sent.")
    old = load(db, bot, chat)
    if old and old["stage"] != "invite":
        raise FormError("Finish or cancel the active batch first. Nothing sent.")
    token = secrets.token_urlsafe(12)
    state = {"stage": "invite", "day": today().isoformat(), "invite": token, "testing": True,
             "rooms": {r: {"values": {"room": r}} for r in rooms}}
    save(db, bot, chat, state)
    return {"text": "🧪 សាកល្បងប៉ុណ្ណោះ · មិនចេញវិក្កយបត្រពិតទេ។\n🏠 " + group.kh(", ".join(rooms)),
            "reply_markup": {"inline_keyboard": [[key("▶️ សាកល្បងទាំងអស់", "test", token)]]}}


def access(db, bot, sender, state, owner=False):
    if state["testing"]:
        return state.get("editor") == group.test_participant(bot, sender, state)
    worker = telegram_records.linked_worker(db, bot, sender)
    return worker and (worker["id"] == state["collector"] or (owner and worker["role"] == "owner"))


def reserved(db, bot, chat, task, sender):
    state = load(db, bot, chat)
    return state and state["stage"] == "collect" and (
        access(db, bot, sender, state) or any(item.get("task") == task for item in state["rooms"].values()))


def live_start(db, worker, token):
    day = today().isoformat()
    rows = many(db, group.OPEN_TASKS + " ORDER BY t.room", (day,))
    # A scheduled reminder may include just one assignee; /record lists all.
    sets = [rows] + [[r for r in rows if r["assignee"] == name] for name in {r["assignee"] for r in rows}]
    selected = next((items for items in sets if len(items) > 1 and
                     fingerprint({r["room"]: r["task_id"] for r in items}) == token), None)
    if not selected:
        return group.STALE
    tasks.invoice_target()
    rooms = {}
    for row in selected:
        room = row["room"]
        if room in rooms or one(db, "SELECT task FROM telegram_meter_drafts WHERE task=?", (row["task_id"],)):
            return BUSY
        values = {"room": room}
        for kind in group.LABELS:
            existing = business.daily_boundary(db, room, kind, day)
            if existing:
                values[kind] = existing["value"]
        rooms[room] = {"task": row["task_id"], "invoice": row["invoice"], "values": values,
                       "day": day, "reviewed_agreement": [row["lease"], row["start_on"]]}
    return {"testing": False, "day": day, "collector": worker["id"], "rooms": rooms, "invite": token}


def transition(db, bot, chat, sender, action, token):
    state = load(db, bot, chat)
    if action in ("start", "test"):
        if state and state["stage"] == "collect":
            if state["invite"] != token or state["testing"] != (action == "test"):
                return BUSY
            if not access(db, bot, sender, state):
                return group.OTHER
        elif action == "test":
            if not state or state["invite"] != token:
                return group.STALE
            state["editor"] = group.test_participant(bot, sender, state)
        else:
            worker = telegram_records.linked_worker(db, bot, sender)
            if not worker:
                return group.DENIED
            state = live_start(db, worker, token)
            if isinstance(state, str):
                return state
        # Don't steal an album from another active single-room prompt.
        if group.album_target(db, bot, chat, sender, None, 2**53, "", any_candidate=True):
            return BUSY
        state.update(stage="collect", until=int(time.time()) + WINDOW, revision=secrets.token_urlsafe(9))
        state.pop("prompt", None)
        state["albums"] = {}
        save(db, bot, chat, state)
        return state
    if not state or state.get("revision") != token or state["stage"] != "collect":
        return group.STALE
    if not access(db, bot, sender, state, owner=True):
        return group.DENIED
    if action == "edit":
        return {**state, "stage": "edit"}
    if action == "confirm":
        if any(group.next_stage(item["values"]) != "review" for item in state["rooms"].values()):
            return "សូមបំពេញលេខកុងទ័រដែលខ្វះ មុនពេលបញ្ជាក់ទាំងអស់។"
        # Validation, all readings, issuance and retry records commit or roll back together.
        state["deliveries"] = finalize(db, bot, chat, sender, state)
    db.execute("DELETE FROM telegram_meter_batches WHERE bot_key=? AND chat_id=?", (bot, chat))
    state["stage"] = action
    return state


def finalize(db, bot, chat, sender, state):
    deliveries = []
    worker = None if state["testing"] else telegram_records.linked_worker(db, bot, sender)
    for room, item in state["rooms"].items():
        if state["testing"]:
            # Isolated test keys cannot overwrite a single-room invitation.
            task = "tb" + secrets.token_hex(8)
            saved = {"stage": "saved", "day": state["day"], "values": item["values"], "room": room,
                     "invite": state["invite"], "editor": state["editor"]}
            db.execute("""INSERT INTO telegram_meter_tests(task,bot_key,chat_id,test_day,progress)
                          VALUES (?,?,?,?,?)""", (task, bot, chat, state["day"], encode(saved)))
        else:
            task = item["task"]
            request = one(db, group.OPEN_TASKS + " AND t.id=?", (today().isoformat(), task))
            if (not request or request["invoice"] != item["invoice"] or request["room"] != room or
                    one(db, "SELECT task FROM telegram_meter_drafts WHERE task=?", (task,))):
                raise FormError("Room changed.")
            saved = group.issue_live(db, item, worker, request)
        group.store(db, bot, chat, task, state.get("collector"), saved)
        deliveries.append((task, saved))
    return deliveries


def dashboard(state, warning):
    lines = ["🧪 សាកល្បងប៉ុណ្ណោះ" if state["testing"] else "📋 កត់ត្រាប្រចាំថ្ងៃ · " + group.kh(state["day"]),
             "🏠 បន្ទប់  ·  💧 ទឹក  ·  ⚡ ភ្លើង"]
    count = 0
    for room, item in state["rooms"].items():
        values = item["values"]
        ready = group.next_stage(values) == "review"
        count += ready
        status = "✅" if ready else ("⚠️" if item.get("verified") else "⏳")
        lines.append(status + " " + group.kh("  ·  ".join([room] + [values.get(k, "—") for k in group.LABELS])))
    total = len(state["rooms"])
    lines.append(f"\nបានបំពេញ {group.kh(count)}/{group.kh(total)}")
    if warning:
        lines.append(warning)
    if count < total:
        lines.append("ផ្ញើរូប ៣ សន្លឹកជាក្រុមក្នុងមួយបន្ទប់៖ ស្លាកបន្ទប់ ទឹក និងភ្លើង។")
    if any(item.get("verified") for item in state["rooms"].values()):
        lines.append(HELP)
    if not state["testing"]:
        lines.append("⚠️ បញ្ជាក់ទាំងអស់នឹងចេញវិក្កយបត្រពិត។")
    rev = state["revision"]
    return {"text": "\n".join(lines), "reply_markup": {"inline_keyboard": [
        [key("✅ បញ្ជាក់ទាំងអស់", "confirm", rev)],
        [key("✏️ កែប្រែ", "edit", rev), key("❌ បោះបង់", "cancel", rev)]]}}


def publish(bot, chat, sender, state, warning="", *, fresh=False):
    if state["stage"] == "edit":
        sent = group.send(chat, text=f'<a href="tg://user?id={sender}">✏️ កែប្រែ</a>\n{HELP}',
                          parse_mode="HTML", reply_markup={"force_reply": True, "selective": True,
                                                         "input_field_placeholder": "បន្ទប់ ទឹក ភ្លើង"})
        if isinstance(sent, dict):
            with database(write=True) as db:
                current = load(db, bot, chat)
                if current and current.get("revision") == state["revision"]:
                    current["edit_prompt"] = sent["message_id"]
                    save(db, bot, chat, current)
        return
    if state["stage"] == "collect":
        fields = dashboard(state, warning)
        if state.get("prompt") and not fresh:
            try:
                tasks.telegram_call("editMessageText", {"chat_id": chat, "message_id": state["prompt"], **fields})
                return
            except tasks.TelegramError:
                pass
        sent = group.send(chat, **fields)
        if isinstance(sent, dict):
            with database(write=True) as db:
                current = load(db, bot, chat)
                if current and current.get("revision") == state["revision"]:
                    current["prompt"] = sent["message_id"]
                    save(db, bot, chat, current)
        return
    if state["stage"] == "cancel":
        group.send(chat, text="បានបោះបង់ការកត់ត្រាទាំងអស់។")
        return
    sent = sum(bool(group.deliver(bot, chat, sender, task, saved, batch=True))
               for task, saved in state["deliveries"])
    total = len(state["deliveries"])
    if state["testing"]:
        group.send(chat, text=f"🧪 បានផ្ញើវិក្កយបត្រសាកល្បង {group.kh(sent)}/{group.kh(total)}។")
    else:
        group.completion(chat, sent, total)


def apply_album(state, parts):
    signs = [part["room"] for part in parts if "room" in part]
    if len(signs) != 1 or signs[0] not in state["rooms"]:
        return "⚠️ ស្លាកបន្ទប់មិនច្បាស់ ឬមិនមានក្នុងបញ្ជី។ សូមផ្ញើរូបត្រឹមត្រូវម្ដងទៀត។"
    item = state["rooms"][signs[0]]
    # Re-sending an album can fill gaps but never overwrite a manual edit.
    proposal = {"values": {"room": signs[0]}}
    group.apply_album(proposal, parts)
    item["verified"] = True
    for kind, value in proposal["values"].items():
        item["values"].setdefault(kind, value)
    return ""


def correct(state, text):
    fields = text.translate(str.maketrans(group.DIGITS, "0123456789")).split()
    if not fields or fields[0] not in state["rooms"]:
        return HELP
    item = state["rooms"][fields[0]]
    if not item.get("verified"):
        return "⚠️ សូមផ្ញើរូបស្លាកបន្ទប់ និងកុងទ័រទាំងពីរជាក្រុមជាមុន។"
    values = item["values"]
    missing = [k for k in group.LABELS if k not in values]
    keys = list(group.LABELS) if len(fields) == 3 else missing
    if not keys or len(fields) != len(keys) + 1 or not all(
            re.fullmatch(r"[0-9]+(?:\.[0-9]{1,6})?", v) for v in fields[1:]):
        return HELP
    try:
        changes = {k: format(decimal_value(v, k), "f") for k, v in zip(keys, fields[1:])}
    except FormError:
        return HELP
    values.update(changes)
    return ""


def message(bot, chat, sender, entry, parent):
    album = entry.get("media_group_id")
    mid = entry.get("message_id")
    text = (entry.get("text") or "").strip()
    if type(mid) is not int or (not album and not text):
        return False
    with database() as db:
        state = load(db, bot, chat)
        if not state or not state.get("prompt") or mid <= state["prompt"]:
            return False
        if parent is not None and parent != state["prompt"] and (album or parent != state.get("edit_prompt")):
            return False
        if not access(db, bot, sender, state, owner=not album and parent is not None):
            return False
        if album:
            if not isinstance(album, str) or not entry.get("photo"):
                return False
            key = hashlib.sha256(album.encode()).hexdigest()
            if key in state.get("done", []) or str(mid) in state["albums"].get(key, {}):
                return True
            if len(state["albums"]) >= 2 * len(state["rooms"]) and key not in state["albums"]:
                return True
        elif (entry.get("forward_origin") or (parent is None and
                not re.fullmatch(r"[0-9០-៩]{3}(?:\s+[0-9០-៩.]+){1,2}", text))):
            return False
    if time.time() > state["until"]:
        group.send(chat, text="សូមចុចប៊ូតុងចាប់ផ្ដើមម្ដងទៀត ដើម្បីបន្តការកត់ត្រា។")
        return True
    # Download and OCR outside locks. Never retain file IDs, photo bytes or captions.
    result = telegram_records.album_reading(entry) if album else None
    with database(write=True) as db:
        current = load(db, bot, chat)
        if (not current or current.get("revision") != state["revision"]
                or not access(db, bot, sender, current, owner=not album and parent is not None)):
            return True
        fresh = False
        if album:
            parts = current["albums"].setdefault(key, {})
            parts[str(mid)] = result
            if len(parts) < 3:
                save(db, bot, chat, current)
                return True
            del current["albums"][key]
            current["done"] = (current.get("done", []) + [key])[-100:]
            warning = apply_album(current, list(parts.values()))
            if not current.get("review_sent") and all(item.get("verified") for item in current["rooms"].values()):
                # Bring the review below the photos once the last room arrives.
                current["review_sent"] = fresh = True
        else:
            warning = correct(current, text)
            fresh = parent is not None and parent == current.get("edit_prompt")
        current.pop("edit_prompt", None)
        current["revision"] = secrets.token_urlsafe(9)
        save(db, bot, chat, current)
    publish(bot, chat, sender, current, warning, fresh=fresh)
    return True
