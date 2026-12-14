import calendar
import json
from datetime import date, timedelta
from decimal import Decimal

from . import tasks
from .store import (
    CHARGES, CURRENCIES, UTILITIES, FormError, add, as_text, calendar_date,
    choice, clean, decimal_value, encode, integer, many, minor_units, one,
    payload, require, rounded_minor, save_photo, today, utc_now,
)

DEFAULT_FLOOR_RENTS = {
    "ground": {"rate": "50", "currency": "USD"},
    "upper": {"rate": "40", "currency": "USD"},
}


def floor_rents_on(db, on):
    sheet = one(db, """
        SELECT rents FROM floor_rent_sheets WHERE effective_on<=? ORDER BY effective_on DESC LIMIT 1
    """, (on,))
    return json.loads(sheet["rents"]) if sheet else DEFAULT_FLOOR_RENTS


def save_floor_rents(db, data):
    when = calendar_date(data.get("effective_on"), "Effective date", future=True)
    rents = {}
    for floor, title in (("ground", "Ground floor"), ("upper", "First floor")):
        entry = payload(data.get(floor))
        currency = choice(entry.get("currency"), CURRENCIES, "Rent currency")
        amount = minor_units(entry.get("rate"), currency, f"{title} monthly rent")
        rents[floor] = {"rate": as_text(Decimal(amount) / CURRENCIES[currency]), "currency": currency}
    db.execute("""
        INSERT INTO floor_rent_sheets(effective_on,rents) VALUES (?,?)
        ON CONFLICT(effective_on) DO UPDATE SET rents=excluded.rents
    """, (when.isoformat(), encode(rents)))


def owner_actions(db, day, overdue):
    missing_readings = []
    for item in many(db, """
        SELECT i.id,i.lease,i.period_end,l.room,l.end_on FROM invoices i JOIN leases l ON l.id=i.lease
        WHERE i.status='draft' AND i.period_end<=? ORDER BY i.period_end,l.room
    """, (day,)):
        missing = [kind for kind in UTILITIES if not (
            handover(db, item["lease"], kind, "move_out") if item["period_end"] == item["end_on"]
            else daily_boundary(db, item["room"], kind, item["period_end"])
        )]
        if missing:
            missing_readings.append({key: item[key] for key in ("id", "room", "period_end")} | {"missing": missing})
    deposits = many(db, """
        SELECT l.id,l.room,l.deposit_currency AS currency,
               l.deposit-COALESCE((SELECT SUM(amount) FROM settlements WHERE lease=l.id),0) AS amount
        FROM leases l WHERE l.state IN ('closed','cancelled') AND l.deposit>0 ORDER BY l.room,l.id
    """)
    refunds = [item | {"kind": "deposit"} for item in deposits if item["amount"] > 0]
    for bill in many(db, """
        SELECT m.*,l.room,l.rent_currency AS currency FROM move_in_bills m JOIN leases l ON l.id=m.lease
        WHERE l.state='closed' AND m.advance>m.refund
        AND NOT EXISTS (SELECT 1 FROM invoices WHERE lease=l.id AND status='draft') ORDER BY l.room,l.id
    """):
        amount = advance_remaining(db, bill)
        if amount > 0:
            refunds.append({"id": bill["lease"], "room": bill["room"], "currency": bill["currency"],
                            "amount": amount, "kind": "rent"})
    staff = many(db, """
        SELECT t.id,t.room,t.kind,t.assignee,t.instructions,t.due_on,
               CASE WHEN r.task IS NULL THEN NULL WHEN r.invoice IS NULL THEN 'opening' ELSE 'cutoff' END AS meter_request
        FROM staff_tasks t LEFT JOIN meter_requests r ON r.task=t.id
        WHERE t.state='open' AND t.due_on<? ORDER BY t.due_on,t.id
    """, (day,))
    return {"overdue": overdue, "readings": missing_readings, "refunds": refunds, "staff": staff}


def room_list(db, room_id=None):
    return many(db, """
        SELECT r.id, r.floor, COALESCE(l.state, 'vacant') AS state,
               l.id AS lease, l.start_on, l.billing_day, l.rent, l.rent_currency,
               t.name AS tenant, rg.tenant AS registered_tenant, rt.name AS registered_name,
               rg.reported_move_in, rg.reported_deposit, rg.reported_currency, rg.reported_deposit_on,
               (l.id IS NULL AND rg.tenant IS NOT NULL) AS needs_setup
        FROM rooms r LEFT JOIN leases l ON l.room=r.id AND l.state IN ('active','reserved')
        LEFT JOIN tenants t ON l.tenant=t.id LEFT JOIN room_registrations rg ON rg.room=r.id
        LEFT JOIN tenants rt ON rg.tenant=rt.id
        WHERE (? IS NULL OR r.id=?) ORDER BY r.id
    """, (room_id, room_id))


def set_floors(db, data):
    data = payload(data)
    ground = data.get("ground")
    rooms = {row["id"] for row in room_list(db)}
    if not isinstance(ground, list) or not all(isinstance(room, str) for room in ground):
        raise FormError("Select the 11 ground-floor rooms.")
    ground = set(ground)
    if len(ground) != 11 or not ground <= rooms:
        raise FormError("Select exactly 11 ground-floor rooms.")
    db.executemany("UPDATE rooms SET floor=? WHERE id=?",
                   [("ground" if room in ground else "upper", room) for room in sorted(rooms)])


def tenant_fields(data, require_phone):
    return tuple(clean(data.get(key), label, limit, required) for key, label, limit, required in (
        ("name", "Full name", 120, True), ("phone", "Phone number", 50, require_phone),
        ("telegram", "Telegram", 100, False), ("identity_number", "ID number", 60, False),
        ("bank", "Bank name", 60, False), ("bank_holder", "Account holder", 120, False),
        ("bank_account", "Account number", 60, False),
    ))


def save_tenant(db, data, tenant_id=None, *, require_phone=True):
    prior = (require(one(db, "SELECT phone,identity_photo FROM tenants WHERE id=?", (tenant_id,)), "Tenant not found.")
             if tenant_id is not None else None)
    fields = tenant_fields(data, require_phone and (prior is None or bool(prior["phone"])))
    gender = clean(data["gender"], "Gender", 40) if "gender" in data else None
    match = one(db, "SELECT id FROM tenants WHERE identity_number=? AND identity_number<>''", (fields[3],))
    if match and match["id"] != tenant_id:
        raise FormError("A tenant already has this ID number. Open the existing tenant record.")
    picture = save_photo(db, data.get("photo"), "identity")
    if tenant_id is None:
        return add(db, """
            INSERT INTO tenants(name,phone,telegram,identity_number,bank,bank_holder,bank_account,identity_photo,gender)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, (*fields, picture, gender or ""))
    photo = picture or (None if data.get("remove_photo") is True else prior["identity_photo"])
    db.execute("""
        UPDATE tenants SET name=?,phone=?,telegram=?,identity_number=?,bank=?,bank_holder=?,
        bank_account=?,identity_photo=?,gender=COALESCE(?,gender) WHERE id=?
    """, (*fields, photo, gender, tenant_id))
    if prior["identity_photo"] and prior["identity_photo"] != photo:
        db.execute("DELETE FROM photos WHERE id=?", (prior["identity_photo"],))
    return tenant_id


def meter_list(db):
    return many(db, """
        SELECT m.*, r.floor, latest.value AS last_value, latest.on_date AS last_date
        FROM meters m JOIN rooms r ON r.id=m.room
        LEFT JOIN readings latest ON latest.id=(
            SELECT id FROM readings WHERE meter=m.id ORDER BY on_date DESC,id DESC LIMIT 1
        )
        WHERE m.retired_on IS NULL ORDER BY m.room, m.kind
    """)


def monthly_meter_report(db, month):
    first = calendar_date(f"{month}-01", "Reading month", future=True)
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    rows = many(db, """
        WITH room_meters AS (
            SELECT DISTINCT room,kind FROM meters
            WHERE (installed_on IS NULL OR installed_on<=?) AND (retired_on IS NULL OR retired_on>=?)
        ), monthly_readings AS (
            SELECT m.room,m.kind,r.value,r.on_date,
                   ROW_NUMBER() OVER (PARTITION BY m.room,m.kind ORDER BY r.on_date DESC,r.id DESC) AS newest
            FROM readings r JOIN meters m ON m.id=r.meter WHERE r.on_date BETWEEN ? AND ?
        )
        SELECT m.room,m.kind,r.value,r.on_date
        FROM room_meters m LEFT JOIN monthly_readings r ON r.room=m.room AND r.kind=m.kind AND r.newest=1
        ORDER BY m.room,m.kind
    """, (last.isoformat(), first.isoformat(), first.isoformat(), last.isoformat()))
    rooms = {}
    for row in rows:
        rooms.setdefault(row["room"], {})[row["kind"]] = {"value": row["value"], "on_date": row["on_date"]}
    return {"month": month, "recorded": sum(row["on_date"] is not None for row in rows),
            "total": len(rows), "rooms": rooms}


def record_reading(db, meter_id, reading_date, value, user, purpose="daily", lease=None, photo=None):
    meter = require(one(db, "SELECT * FROM meters WHERE id=?", (meter_id,)), "Meter not found.")
    raw = decimal_value(value, "Meter reading")
    on = reading_date.isoformat()
    if (meter["installed_on"] and meter["installed_on"] > on) or (
        meter["retired_on"] and meter["retired_on"] <= on and purpose != "removed"
    ):
        raise FormError("This meter was not in service on the selected date.")
    earlier = one(db, """
        SELECT value FROM readings WHERE meter=? AND on_date<=?
        ORDER BY on_date DESC,id DESC LIMIT 1
    """, (meter_id, on))
    later = one(db, """
        SELECT value FROM readings WHERE meter=? AND on_date>?
        ORDER BY on_date,id LIMIT 1
    """, (meter_id, on))
    if earlier and Decimal(earlier["value"]) > raw:
        raise FormError("This reading is below an earlier reading. Check the photo or record a meter replacement.")
    if later and Decimal(later["value"]) < raw:
        raise FormError("This reading exceeds a later saved reading. Check the date and value.")
    reading = add(db, """
        INSERT INTO readings(meter,on_date,value,cumulative,purpose,lease,photo,recorded_by,saved_at)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (meter_id, on, as_text(raw), as_text(raw + Decimal(meter["offset"])),
          purpose, lease, photo, user, utc_now()))
    if purpose == "daily":
        complete_reading_tasks(db, meter["room"], on, user)
    return reading


def save_daily(db, data, user):
    meter_id = integer(data.get("meter"), "Meter", 1, 10**9)
    day = calendar_date(data.get("on_date"), "Reading date")
    photo = save_photo(db, data.get("photo"), "meter")
    return record_reading(db, meter_id, day, data.get("value"), user, photo=photo)


def change_meter(db, meter_id, data, user):
    meter = require(one(db, "SELECT * FROM meters WHERE id=? AND retired_on IS NULL", (meter_id,)),
                    "The meter is no longer active.")
    day = calendar_date(data.get("on_date"), "Replacement date")
    if one(db, "SELECT id FROM readings WHERE meter=? AND on_date>?", (meter_id, day.isoformat())):
        raise FormError("The old meter has readings after the replacement date.")
    final = decimal_value(data.get("final"), "Old meter closing reading")
    initial = decimal_value(data.get("initial"), "New meter opening reading")
    location = clean(data.get("location"), "Meter location", 100, True)
    record_reading(db, meter_id, day, final, user, purpose="removed")
    db.execute("UPDATE meters SET retired_on=? WHERE id=?", (day.isoformat(), meter_id))
    offset = Decimal(meter["offset"]) + final - initial
    new_id = add(db, "INSERT INTO meters(room,kind,location,offset,installed_on) VALUES (?,?,?,?,?)",
                 (meter["room"], meter["kind"], location, as_text(offset), day.isoformat()))
    record_reading(db, new_id, day, initial, user, purpose="installed")
    return new_id


def lease_by_id(db, lease_id):
    return require(one(db, """
        SELECT l.*, r.floor, t.name AS tenant_name FROM leases l
        JOIN rooms r ON l.room=r.id JOIN tenants t ON t.id=l.tenant WHERE l.id=?
    """, (lease_id,)), "Agreement not found.")


def create_booking(db, data):
    room = clean(data.get("room"), "Room number", 16, True)
    require(one(db, "SELECT id FROM rooms WHERE id=?", (room,)), "Room not found.")
    tenant = integer(data.get("tenant"), "Tenant", 1, 10**9)
    require(one(db, "SELECT id FROM tenants WHERE id=?", (tenant,)), "Tenant not found.")
    if one(db, "SELECT id FROM leases WHERE room=? AND state IN ('reserved','active')", (room,)):
        raise FormError("This room already has a current agreement.")
    booked = calendar_date(data.get("booked_on"), "Booking date")
    currency = choice(data.get("deposit_currency"), CURRENCIES, "Deposit currency")
    deposit = minor_units(data.get("deposit") or "0", currency, "Deposit")
    deposit_on = calendar_date(data.get("deposit_on"), "Deposit date", optional=True)
    if deposit and deposit_on is None:
        raise FormError("Enter the date the deposit was received.")
    agreement = add(db, """
        INSERT INTO leases(room,tenant,state,booked_on,deposit,deposit_currency,deposit_on)
        VALUES (?,?,'reserved',?,?,?,?)
    """, (room, tenant, booked.isoformat(), deposit, currency, deposit_on.isoformat() if deposit_on else None))
    db.execute("DELETE FROM room_registrations WHERE room=?", (room,))
    return agreement


def register_move_in(db, room, data, user):
    """Create the tenant (if needed), occupancy and bill in one write transaction."""
    current = require(next(iter(room_list(db, room)), None), "Room not found.")
    if current["state"] != "vacant" or current["needs_setup"]:
        raise FormError("This room is no longer vacant. Refresh the room list.")
    tenant = data.get("tenant")
    profile = data.get("new_tenant")
    if tenant not in (None, "") and profile is not None:
        raise FormError("Choose an existing tenant or enter a new tenant, not both.")
    if tenant in (None, ""):
        tenant = save_tenant(db, payload(profile))
    start = calendar_date(data.get("start_on"), "Move-in date").isoformat()
    # Reuse the lease and deposit checks. The intermediate state is never
    # committed: even an invalid opening reading rolls back the whole visit.
    lease_id = create_booking(db, {
        **data, "room": room, "tenant": tenant, "booked_on": start,
    })
    move_in(db, lease_id, {**data, "billing_start_on": start, "use_staff_readings": True}, user)
    return lease_id


def lease_meter(db, room, kind, day, *, required=True):
    on = day.isoformat()
    meter = one(db, """
        SELECT * FROM meters WHERE room=? AND kind=?
        AND (installed_on IS NULL OR installed_on<=?) AND (retired_on IS NULL OR retired_on>?)
        ORDER BY id DESC LIMIT 1
    """, (room, kind, on, on))
    return require(meter, f"No {kind} meter was assigned on that date.") if required else meter


def record_boundary(db, lease, day, purpose, values, user, *, use_daily=False):
    values = payload(values)
    for utility in UTILITIES:
        item = payload(values.get(utility) or {})
        meter = lease_meter(db, lease["room"], utility, day)
        if use_daily and item.get("value") in ("", None):
            saved = require(daily_boundary(db, lease["room"], utility, day.isoformat()),
                            f"Missing {utility} opening reading on {day}.")
            record_reading(db, meter["id"], day, saved["value"], saved["recorded_by"], purpose, lease["id"], saved["photo"])
        else:
            picture = save_photo(db, item.get("photo"), "meter")
            record_reading(db, meter["id"], day, item.get("value"), user, purpose, lease["id"], picture)


def move_in(db, lease_id, data, user):
    lease = lease_by_id(db, lease_id)
    if lease["state"] != "reserved":
        raise FormError("Only a reserved agreement can be checked in.")
    start = calendar_date(data.get("start_on"), "Move-in date")
    if start.isoformat() < lease["booked_on"]:
        raise FormError("The move-in date cannot precede the booking date.")
    if one(db, "SELECT id FROM leases WHERE room=? AND state='closed' AND end_on>?", (lease["room"], start.isoformat())):
        raise FormError("The move-in date overlaps a previous agreement.")
    default = floor_rents_on(db, start.isoformat()).get(lease["floor"], {})
    rent, currency = data.get("rent"), data.get("rent_currency")
    if rent in ("", None) and default:
        rent, currency = default["rate"], default["currency"]
    currency = choice(currency or default.get("currency", ""), CURRENCIES, "Rent currency")
    rent = minor_units(rent, currency, "Monthly rent")
    config = one(db, "SELECT billing_day FROM configuration WHERE id=1")
    billing = integer(data.get("billing_day"), "Billing day", 1, 31, optional=True)
    billing_start = calendar_date(data.get("billing_start_on"), "Start billing on", optional=True) or start
    if billing_start < start:
        raise FormError("Billing cannot start before move-in.")
    record_boundary(db, lease, billing_start, "move_in", data.get("readings") or {}, user,
                    use_daily=data.get("use_staff_readings") is True)
    db.execute("""
        UPDATE leases SET state='active',start_on=?,billing_start_on=?,rent=?,rent_currency=?,billing_day=? WHERE id=?
    """, (start.isoformat(), billing_start.isoformat(), rent, currency, billing or config["billing_day"] or start.day, lease_id))
    record_move_in_bill(db, lease_id, data)
    tasks.close_meter_requests(db, lease_id, "done", user, day=billing_start.isoformat(), opening=True)
    if data.get("staff_handover") is True:
        tasks.create_task(db, {"kind": "handover", "room": lease["room"], "due_on": today().isoformat()})


def move_in_snapshot(db, lease):
    tenant = one(db, "SELECT name,phone FROM tenants WHERE id=?", (lease["tenant"],))
    business = one(db, """
        SELECT business_name,address,phone,payment_qr FROM configuration WHERE id=1
    """)
    readings = {kind: handover(db, lease["id"], kind, "move_in") for kind in UTILITIES}
    billing_start = date.fromisoformat(lease["billing_start_on"])
    return {
        "room": lease["room"], "tenant_name": tenant["name"], "tenant_phone": tenant["phone"],
        "start_on": lease["start_on"], "billing_start_on": lease["billing_start_on"],
        "period_end": cutoff_after(billing_start, lease["billing_day"]).isoformat(),
        "rent": lease["rent"], "rent_currency": lease["rent_currency"], "deposit": lease["deposit"],
        "deposit_currency": lease["deposit_currency"], "deposit_on": lease["deposit_on"],
        "business": business, "template": invoice_template(db),
        "readings": {kind: reading["value"] for kind, reading in readings.items() if reading},
    }


def record_move_in_bill(db, lease_id, data):
    lease = lease_by_id(db, lease_id)
    amount = minor_units(data.get("rent_received") or "0", lease["rent_currency"], "Rent received")
    method = received = None
    reference = ""
    if amount:
        if amount > lease["rent"]:
            raise FormError("Rent received at move-in cannot exceed one month of rent.")
        received = calendar_date(data.get("rent_received_on") or lease["start_on"], "Date rent was received")
        if received.isoformat() < lease["booked_on"]:
            raise FormError("Rent receipt date cannot precede the reservation.")
        method = choice(data.get("rent_method"), ("cash", "bank"), "Rent payment method")
        reference = clean(data.get("rent_reference"), "Transfer reference", 100, method == "bank") if method == "bank" else ""
        if reference and one(db, "SELECT id FROM payments WHERE method='bank' AND reference=? AND reversed_reason IS NULL", (reference,)):
            raise FormError("This bank transfer is already recorded as a payment.")
    db.execute("""
        INSERT INTO move_in_bills(lease,issued_on,snapshot,advance,received_on,method,reference)
        VALUES (?,?,?,?,?,?,?)
    """, (lease_id, today().isoformat(), encode(move_in_snapshot(db, lease)), amount,
          received.isoformat() if received else None, method, reference))


def move_in_bill(db, lease):
    if not lease["start_on"]:
        raise FormError("Complete move-in before printing this bill.")
    bill = one(db, "SELECT * FROM move_in_bills WHERE lease=?", (lease["id"],))
    if bill:
        return {**json.loads(bill["snapshot"]), **bill, "remaining": advance_remaining(db, bill)}
    return {
        **move_in_snapshot(db, lease), "lease": lease["id"], "issued_on": None,
        "advance": 0, "remaining": 0, "refund": 0, "method": None, "received_on": None,
    }


def advance_remaining(db, bill):
    applied = one(db, """
        SELECT COALESCE(SUM(json_extract(snapshot,'$.advance_credit.amount')),0) AS paid
        FROM invoices WHERE lease=? AND status='issued'
    """, (bill["lease"],))["paid"]
    return bill["advance"] - bill["refund"] - applied


def refund_rent_advance(db, lease_id, data):
    lease = lease_by_id(db, lease_id)
    if lease["state"] != "closed":
        raise FormError("Close the agreement before returning unused rent.")
    if one(db, "SELECT id FROM invoices WHERE lease=? AND status='draft'", (lease_id,)):
        raise FormError("Issue all final bills before returning unused rent.")
    bill = require(one(db, "SELECT * FROM move_in_bills WHERE lease=?", (lease_id,)), "Move-in bill not found.")
    remaining = advance_remaining(db, bill)
    if remaining <= 0:
        raise FormError("There is no unused rent to return.")
    method = choice(data.get("method"), ("cash", "bank"), "Refund method")
    reference = clean(data.get("reference"), "Transfer reference", 100, method == "bank") if method == "bank" else ""
    db.execute("""
        UPDATE move_in_bills SET refund=?,refunded_on=?,refund_method=?,refund_reference=? WHERE lease=?
    """, (remaining, today().isoformat(), method, reference, lease_id))


def cutoff_after(start, bill_day):
    last_day = calendar.monthrange(start.year, start.month)[1]
    cutoff = start.replace(day=min(bill_day, last_day))
    if cutoff > start:
        return cutoff
    next_month = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
    return next_month.replace(day=min(bill_day, calendar.monthrange(next_month.year, next_month.month)[1]))


def periods(lease, through):
    start = date.fromisoformat(lease["billing_start_on"])
    end = date.fromisoformat(lease["end_on"]) if lease["end_on"] else None
    if start == end and end <= through:
        yield start, end
        return
    while start < through:
        next_date = cutoff_after(start, lease["billing_day"])
        stop = min(next_date, end) if end else next_date
        if stop > through or stop <= start:
            break
        yield start, stop
        if stop == end:
            break
        start = stop


def monthly_readings(db, month):
    first = calendar_date(f"{month}-01", "Reading month", future=True)
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    month_bounds = (first.isoformat(), last.isoformat())
    open_tasks = {(item["lease"], item["due_on"]): item["id"] for item in many(db, """
        SELECT t.id,t.due_on,r.lease FROM staff_tasks t JOIN meter_requests r ON r.task=t.id
        JOIN invoices i ON i.id=r.invoice
        WHERE t.state='open' AND i.status='draft' AND t.due_on BETWEEN ? AND ?
    """, month_bounds)}
    result = []
    for lease in many(db, """
        SELECT l.id,l.room,l.start_on,l.billing_day,l.billing_start_on,l.end_on,r.floor,t.name AS tenant
        FROM leases l JOIN rooms r ON r.id=l.room JOIN tenants t ON t.id=l.tenant
        WHERE l.state IN ('active','closed')
        AND l.billing_start_on<=? AND (l.end_on IS NULL OR l.end_on>?)
        ORDER BY l.room,l.id
    """, (month_bounds[1], month_bounds[0])):
        for _, end in periods(lease, last):
            day = end.isoformat()
            if end < first or day == lease["end_on"]:
                continue
            meters = []
            for kind in UTILITIES:
                saved = daily_boundary(db, lease["room"], kind, day)
                if saved:
                    meters.append({"id": saved["meter"], "kind": kind, "value": saved["value"]})
                else:
                    meter = lease_meter(db, lease["room"], kind, end, required=False)
                    meters.append({"id": meter["id"] if meter else None, "kind": kind, "value": None})
            result.append({"lease": lease["id"], "room": lease["room"], "floor": lease["floor"], "on_date": day,
                           "tenant": lease["tenant"], "start_on": lease["start_on"],
                           "task": open_tasks.get((lease["id"], day)), "meters": meters})
    return {"month": month, "rooms": sorted(result, key=lambda item: (item["on_date"], item["room"]))}


def cancel_booking(db, lease_id):
    lease = lease_by_id(db, lease_id)
    if lease["state"] != "reserved":
        raise FormError("Only a reservation can be cancelled.")
    db.execute("UPDATE leases SET state='cancelled' WHERE id=?", (lease_id,))
    tasks.close_meter_requests(db, lease_id, "cancelled", "owner", opening=True)


def move_out(db, lease_id, data, user):
    lease = lease_by_id(db, lease_id)
    if lease["state"] != "active":
        raise FormError("Only an active agreement can be checked out.")
    end = calendar_date(data.get("end_on"), "Move-out date")
    if end.isoformat() < lease["billing_start_on"]:
        raise FormError("The move-out date precedes the first billing date.")
    if one(db, "SELECT id FROM invoices WHERE lease=? AND status='issued' AND period_end>?",
           (lease_id, end.isoformat())):
        raise FormError("An issued invoice extends beyond this move-out date. Correct that invoice first.")
    record_boundary(db, lease, end, "move_out", data.get("readings"), user)
    issued = one(db, "SELECT snapshot FROM invoices WHERE lease=? AND status='issued' AND period_end=?",
                 (lease_id, end.isoformat()))
    if issued:
        for line in json.loads(issued["snapshot"])["lines"]:
            if line["kind"] in UTILITIES:
                actual = handover(db, lease_id, line["kind"], "move_out")
                if Decimal(actual["cumulative"]) != Decimal(line["closing_cumulative"]):
                    raise FormError("The closing readings differ from an invoice issued for this date. Correct that invoice first.")
    db.execute("""
        UPDATE invoices SET status='void',void_reason='Period superseded by move-out'
        WHERE lease=? AND status='draft' AND period_end>?
    """, (lease_id, end.isoformat()))
    db.execute("UPDATE leases SET state='closed',end_on=? WHERE id=?", (end.isoformat(), lease_id))
    tasks.close_meter_requests(db, lease_id, "cancelled", user, after=end.isoformat())
    create_drafts(db, today(), lease_id)


def create_drafts(db, through, lease_id=None):
    query = "SELECT * FROM leases WHERE state IN ('active','closed')"
    args = ()
    if lease_id is not None:
        query += " AND id=?"
        args = (lease_id,)
    count = 0
    for lease in many(db, query, args):
        for start, end in periods(lease, through):
            row = db.execute("""
                INSERT OR IGNORE INTO invoices(lease,period_start,period_end) VALUES (?,?,?)
            """, (lease["id"], start.isoformat(), end.isoformat()))
            count += row.rowcount
            if row.rowcount and end == through and lease["state"] == "active":
                request_invoice_readings(db, invoice_by_id(db, row.lastrowid))
    return count


def request_invoice_readings(db, invoice):
    if invoice["status"] != "draft" or invoice["period_end"] == invoice["end_on"]:
        return None
    end = invoice["period_end"]
    if all(daily_boundary(db, invoice["room"], kind, end) for kind in UTILITIES):
        return None
    return tasks.request_meter_readings(db, invoice["lease"], invoice["room"], end, invoice=invoice["id"])


def invoice_template(db):
    return one(db, "SELECT monthly_title,move_in_title,payment_note FROM invoice_template WHERE id=1")


def save_invoice_template(db, data):
    monthly = clean(data.get("monthly_title"), "Monthly invoice title", 50, True)
    move_in_title = clean(data.get("move_in_title"), "Move-in invoice title", 50, True)
    note = clean(data.get("payment_note"), "Payment reminder text", 200)
    db.execute("UPDATE invoice_template SET monthly_title=?,move_in_title=?,payment_note=? WHERE id=1",
               (monthly, move_in_title, note))


def save_configuration(db, data):
    name = clean(data.get("business_name"), "Property name", 100, True)
    address = clean(data.get("address"), "Property address", 280)
    phone = clean(data.get("phone"), "Property phone", 50)
    due = integer(data.get("due_days"), "Days until payment is due", 0, 60, optional=True)
    day = integer(data.get("billing_day"), "Shared billing day", 1, 31, optional=True)
    policy = data.get("proration") or None
    if policy:
        choice(policy, ("daily", "full"), "Partial-month rule")
    image = save_photo(db, data.get("photo"), "payment_qr")
    existing = one(db, "SELECT payment_qr, payment_qr_label FROM configuration WHERE id=1")
    qr = image or (None if data.get("remove_qr") is True else existing["payment_qr"])
    qr_label = clean(data.get("payment_qr_label", existing["payment_qr_label"]), "QR bank and account holder", 100)
    db.execute("""
        UPDATE configuration SET business_name=?,address=?,phone=?,due_days=?,billing_day=?,
        proration=?,payment_qr=?,payment_qr_label=? WHERE id=1
    """, (name, address, phone, due, day, policy, qr, qr_label))


def save_rates(db, data):
    when = calendar_date(data.get("effective_on"), "Effective date", future=True)
    sheet = {}
    for key in CHARGES:
        entry = payload(data.get(key))
        currency = choice(entry.get("currency"), CURRENCIES, f"{key} currency")
        if key in UTILITIES:
            amount = decimal_value(entry.get("rate"), f"{key} unit rate")
        else:
            amount = Decimal(minor_units(entry.get("rate"), currency, f"{key} monthly fee")) / CURRENCIES[currency]
        sheet[key] = {"rate": as_text(amount), "currency": currency}
    db.execute("""
        INSERT INTO rate_sheets(effective_on,rates) VALUES (?,?)
        ON CONFLICT(effective_on) DO UPDATE SET rates=excluded.rates
    """, (when.isoformat(), encode(sheet)))


def fixed_fee_rules(db, lease_id, effective_on):
    entry = one(db, """
        SELECT fees FROM agreement_fixed_fees WHERE lease=? AND effective_on<=?
        ORDER BY effective_on DESC LIMIT 1
    """, (lease_id, effective_on))
    return json.loads(entry["fees"]) if entry else {kind: {"mode": "standard"} for kind in ("wifi", "trash")}


def fixed_fees_view(db, lease_id, effective_on=None):
    lease = lease_by_id(db, lease_id)
    last_issued = one(db, """
        SELECT MAX(period_end) AS cutoff FROM invoices WHERE lease=? AND status='issued'
    """, (lease_id,))["cutoff"]
    earliest = last_issued or lease["billing_start_on"] or lease["booked_on"]
    on = calendar_date(effective_on, "Effective date", future=True).isoformat() if effective_on else earliest
    standard = one(db, "SELECT rates FROM rate_sheets WHERE effective_on<=? ORDER BY effective_on DESC LIMIT 1", (on,))
    rates = json.loads(standard["rates"]) if standard else {}
    return {
        "effective_on": on, "earliest": earliest, "room": lease["room"],
        "rules": fixed_fee_rules(db, lease_id, on),
        "standard": {kind: rates.get(kind) for kind in ("wifi", "trash")},
    }


def save_fixed_fees(db, lease_id, data):
    on = calendar_date(data.get("effective_on"), "Effective date", future=True).isoformat()
    view = fixed_fees_view(db, lease_id, on)
    if on < view["earliest"]:
        raise FormError(f"Choose {view['earliest']} or later so the change starts after issued bills.")
    rules = {}
    for kind in ("wifi", "trash"):
        entry = payload(data.get(kind))
        mode = choice(entry.get("mode"), ("standard", "fixed", "off"), f"{kind} billing option")
        rule = {"mode": mode}
        if mode == "fixed":
            currency = choice(entry.get("currency"), CURRENCIES, f"{kind} currency")
            fee = Decimal(minor_units(entry.get("rate"), currency, f"{kind} monthly fee")) / CURRENCIES[currency]
            rule.update(rate=as_text(fee), currency=currency)
        rules[kind] = rule
    db.execute("""
        INSERT INTO agreement_fixed_fees(lease,effective_on,fees) VALUES (?,?,?)
        ON CONFLICT(lease,effective_on) DO UPDATE SET fees=excluded.fees
    """, (lease_id, on, encode(rules)))


def handover(db, lease_id, kind, purpose):
    return one(db, """
        SELECT r.* FROM readings r JOIN meters m ON r.meter=m.id
        WHERE r.lease=? AND m.kind=? AND r.purpose=? ORDER BY r.id DESC LIMIT 1
    """, (lease_id, kind, purpose))


def daily_boundary(db, room, kind, day):
    return one(db, """
        SELECT r.* FROM readings r JOIN meters m ON r.meter=m.id
        WHERE m.room=? AND m.kind=? AND r.on_date=? AND r.purpose IN ('daily','installed')
        ORDER BY r.id DESC LIMIT 1
    """, (room, kind, day))


def complete_reading_tasks(db, room, day, user):
    open_tasks = many(db, """
        SELECT id FROM staff_tasks WHERE state='open' AND due_on=? AND room=? AND kind='meter'
    """, (day, room))
    if open_tasks and all(daily_boundary(db, room, kind, day) for kind in UTILITIES):
        for task in open_tasks:
            tasks.finish_task(db, task["id"], "done", user)


def current_services(db, lease):
    on = today()
    start = date.fromisoformat(lease["billing_start_on"])
    for _, cutoff in periods(lease, on):
        start = cutoff
    start_on = start.isoformat()
    previous = one(db, """
        SELECT snapshot FROM invoices WHERE lease=? AND period_end=? AND period_start<? AND status='issued'
    """, (lease["id"], start_on, start_on))
    billed = {line["kind"]: line for line in json.loads(previous["snapshot"])["lines"]} if previous else {}
    metered = {}
    for kind in UTILITIES:
        if start_on == lease["billing_start_on"]:
            opening = handover(db, lease["id"], kind, "move_in")
        elif kind in billed:
            opening = one(db, "SELECT * FROM readings WHERE id=?", (billed[kind]["closing_reading"],))
        else:
            opening = daily_boundary(db, lease["room"], kind, start_on)
        latest = one(db, """
            SELECT r.on_date,r.value,r.cumulative FROM readings r JOIN meters m ON m.id=r.meter
            WHERE m.room=? AND m.kind=? AND r.on_date BETWEEN ? AND ?
            AND (r.lease IS NULL OR r.lease=?)
            ORDER BY r.on_date DESC,r.id DESC LIMIT 1
        """, (lease["room"], kind, start_on, on.isoformat(), lease["id"]))
        usage = None
        if opening and latest:
            delta = Decimal(latest["cumulative"]) - Decimal(opening["cumulative"])
            if delta >= 0:
                usage = as_text(delta)
        metered[kind] = {"usage": usage, "last_reading": latest["value"] if latest else None,
                         "as_of": latest["on_date"] if latest else None}
    settings = fixed_fees_view(db, lease["id"], start_on)
    fixed = {}
    for kind, rule in settings["rules"].items():
        enabled = rule["mode"] != "off"
        price = rule if rule["mode"] == "fixed" else settings["standard"][kind]
        fixed[kind] = {"enabled": enabled, "price": price if enabled else None}
    return {"period_start": start_on, "metered": metered, "fixed": fixed}


def invoice_by_id(db, invoice_id):
    return require(one(db, """
        SELECT i.*, l.room, l.rent, l.rent_currency, l.start_on, l.billing_start_on, l.end_on, l.billing_day,
               t.name AS tenant_name, t.phone AS tenant_phone, t.gender AS tenant_gender
        FROM invoices i JOIN leases l ON i.lease=l.id JOIN tenants t ON l.tenant=t.id
        WHERE i.id=?
    """, (invoice_id,)), "Invoice not found.")


def draft_breakdown(db, invoice):
    start = date.fromisoformat(invoice["period_start"])
    end = date.fromisoformat(invoice["period_end"])
    front = one(db, "SELECT * FROM configuration WHERE id=1")
    rate_sheet = one(db, "SELECT * FROM rate_sheets WHERE effective_on<=? ORDER BY effective_on DESC LIMIT 1",
                     (start.isoformat(),))
    issues = []
    if not rate_sheet:
        issues.append(f"No utility prices take effect on or before {start}.")
    rates = json.loads(rate_sheet["rates"]) if rate_sheet else {}
    for kind, rule in fixed_fee_rules(db, invoice["lease"], start.isoformat()).items():
        if rule["mode"] == "off":
            rates.pop(kind, None)
        elif rule["mode"] == "fixed":
            rates[kind] = rule
    if front["due_days"] is None:
        issues.append("Set the payment due days in Settings.")
    prev = one(db, """
        SELECT status,snapshot FROM invoices WHERE lease=? AND period_end=? AND period_start<?
        AND status<>'void'
    """, (invoice["lease"], start.isoformat(), start.isoformat()))
    previous_issued = start.isoformat() == invoice["billing_start_on"] or (prev and prev["status"] == "issued")
    if not previous_issued:
        issues.append("Issue the previous billing period first.")
    previous = {line["kind"]: line for line in json.loads(prev["snapshot"])["lines"]} if prev and prev["snapshot"] else {}
    final = end.isoformat() == invoice["end_on"]
    lines = []
    meter_readings = {}
    nominal_days = (
        cutoff_after(start, invoice["billing_day"]) - start
        if start.day == min(invoice["billing_day"], calendar.monthrange(start.year, start.month)[1])
        else end_of_start_cycle(start, invoice["billing_day"])
    ).days
    days = (end - start).days
    if days < nominal_days and front["proration"] is None:
        issues.append("Set a partial-month rule in Settings.")
    fraction = Decimal(days) / nominal_days if front["proration"] == "daily" and days < nominal_days else Decimal(1)
    for fee in ("rent", "wifi", "trash"):
        if fee == "rent":
            currency = invoice["rent_currency"]
            rate = Decimal(invoice["rent"]) / CURRENCIES[currency]
        elif fee in rates:
            currency = rates[fee]["currency"]
            rate = Decimal(rates[fee]["rate"])
        else:
            continue
        lines.append({"kind": fee, "currency": currency, "rate": as_text(rate),
                      "amount": rounded_minor(rate * fraction, currency),
                      "days": days, "nominal_days": nominal_days, "prorated": fraction != 1})
    for kind in UTILITIES:
        if start.isoformat() == invoice["billing_start_on"]:
            opening = handover(db, invoice["lease"], kind, "move_in")
        elif kind in previous:
            opening = one(db, "SELECT * FROM readings WHERE id=?", (previous[kind]["closing_reading"],))
        else:
            opening = daily_boundary(db, invoice["room"], kind, start.isoformat())
        closing = (handover(db, invoice["lease"], kind, "move_out") if final
                   else daily_boundary(db, invoice["room"], kind, end.isoformat()))
        cutoff_meter = lease_meter(db, invoice["room"], kind, end, required=False) if not closing and not final else None
        meter_readings[kind] = {
            "opening": opening["value"] if opening else None,
            "closing": closing["value"] if closing else None,
            "cutoff_meter_id": cutoff_meter["id"] if cutoff_meter else None,
        }
        if not opening:
            issues.append(f"Missing {kind} opening reading on {start}.")
        if not closing:
            issues.append(f"Missing {kind} closing reading on {end}.")
        if not (opening and closing and kind in rates):
            continue
        usage = Decimal(closing["cumulative"]) - Decimal(opening["cumulative"])
        if usage < 0:
            issues.append(f"Review the {kind} readings because usage would be negative.")
            continue
        price = rates[kind]
        currency = price["currency"]
        lines.append({
            "kind": kind, "currency": currency, "rate": price["rate"],
            "amount": rounded_minor(usage * Decimal(price["rate"]), currency),
            "opening": opening["value"], "closing": closing["value"], "usage": as_text(usage),
            "opening_meter": opening["meter"], "closing_meter": closing["meter"],
            "opening_reading": opening["id"], "closing_reading": closing["id"],
            "closing_cumulative": closing["cumulative"],
        })
    sums = {currency: sum(line["amount"] for line in lines if line["currency"] == currency)
            for currency in CURRENCIES}
    if any(value > 10**14 for value in sums.values()):
        issues.append("Check the unit prices and readings. The amount exceeds the supported range.")
    order = ("rent", *CHARGES)
    bill = one(db, "SELECT * FROM move_in_bills WHERE lease=? AND advance>0", (invoice["lease"],))
    credit = None
    if bill and previous_issued:
        rent_line = next(line for line in lines if line["kind"] == "rent")
        applied = min(rent_line["amount"], advance_remaining(db, bill))
        if applied > 0:
            currency = rent_line["currency"]
            sums[currency] -= applied
            credit = {"amount": applied, "currency": currency}
    return {
        "lines": sorted(lines, key=lambda line: order.index(line["kind"])),
        "meter_readings": meter_readings,
        "advance_credit": credit,
        "totals": sums, "issues": issues, "final": final,
        "template": invoice_template(db),
        "business": {key: front[key] for key in ("business_name", "address", "phone", "payment_qr", "payment_qr_label")},
        "tenant_name": invoice["tenant_name"], "tenant_phone": invoice["tenant_phone"],
        "tenant_gender": invoice["tenant_gender"],
        "room": invoice["room"],
    }


def end_of_start_cycle(start, billing_day):
    cutoff = cutoff_after(start, billing_day)
    previous_month = cutoff.replace(day=1) - timedelta(days=1)
    previous_cutoff = previous_month.replace(day=min(billing_day, previous_month.day))
    return cutoff - previous_cutoff


def payment_summary(db, invoice_id, totals):
    payments = many(db, "SELECT * FROM payments WHERE invoice=? ORDER BY id", (invoice_id,))
    due = {key: value - sum(row["amount"] for row in payments
                           if row["currency"] == key and not row["reversed_reason"])
           for key, value in totals.items()}
    return payments, due


def invoice_detail(db, invoice):
    detail = draft_breakdown(db, invoice) if invoice["status"] == "draft" else (
        json.loads(invoice["snapshot"]) if invoice["snapshot"] else None
    )
    answer = {key: value for key, value in invoice.items() if key != "snapshot"}
    if detail:
        payments, due = payment_summary(db, invoice["id"], detail["totals"])
        answer.update(detail, payments=payments, balance=due)
        if invoice["status"] != "draft":
            answer["tenant_phone"] = detail.get("tenant_phone", "")
            answer["tenant_gender"] = detail.get("tenant_gender", "")
    return answer


def issue_invoice(db, invoice_id, actor="owner"):
    invoice = invoice_by_id(db, invoice_id)
    if invoice["status"] != "draft":
        raise FormError("Only a draft invoice can be issued.")
    built = draft_breakdown(db, invoice)
    if built["issues"]:
        raise FormError(" ".join(built["issues"]))
    built.pop("meter_readings")
    front = one(db, "SELECT due_days FROM configuration WHERE id=1")
    issued = today()
    due = issued + timedelta(days=front["due_days"])
    # Number invoices in issue order. Voided bills keep their number.
    db.execute("""
        UPDATE invoices SET status='issued',issued_on=?,due_on=?,snapshot=?,
            number=(SELECT COALESCE(MAX(number),0)+1 FROM invoices) WHERE id=?
    """, (issued.isoformat(), due.isoformat(), encode(built), invoice_id))
    tasks.close_meter_requests(db, invoice["lease"], "done", actor, invoice=invoice_id)


def void_invoice(db, invoice_id, data):
    invoice = invoice_by_id(db, invoice_id)
    if invoice["status"] != "issued":
        raise FormError("Only an issued invoice can be voided for correction.")
    reason = clean(data.get("reason"), "Correction reason", 300, True)
    if json.loads(invoice["snapshot"]).get("advance_credit") and one(
        db, "SELECT lease FROM move_in_bills WHERE lease=? AND refund>0", (invoice["lease"],)
    ):
        raise FormError("This bill used a rent advance and its unused balance has already been refunded.")
    if one(db, "SELECT id FROM payments WHERE invoice=? AND reversed_reason IS NULL", (invoice_id,)):
        raise FormError("Reverse or correct the recorded payments before voiding this invoice.")
    if one(db, "SELECT id FROM invoices WHERE lease=? AND status='issued' AND period_start>=?",
           (invoice["lease"], invoice["period_end"] if invoice["period_end"] > invoice["period_start"] else "9999-12-31")):
        raise FormError("Correct later issued periods first so their balances and readings stay consistent.")
    db.execute("UPDATE invoices SET status='void',void_reason=? WHERE id=?", (reason, invoice_id))
    return add(db, "INSERT INTO invoices(lease,period_start,period_end) VALUES (?,?,?)",
               (invoice["lease"], invoice["period_start"], invoice["period_end"]))


def post_payment(db, invoice_id, data, deposit=False):
    invoice = invoice_by_id(db, invoice_id)
    if invoice["status"] != "issued":
        raise FormError("Issue the invoice before recording payment.")
    currency = choice(data.get("currency"), CURRENCIES, "Currency")
    amount = minor_units(data.get("amount"), currency, "Payment")
    _, due = payment_summary(db, invoice_id, json.loads(invoice["snapshot"])["totals"])
    if not 0 < amount <= due[currency]:
        raise FormError("Enter a payment greater than zero and within the outstanding balance for that currency.")
    day = calendar_date(data.get("on_date"), "Payment date")
    if day.isoformat() < invoice["issued_on"]:
        raise FormError("The payment date cannot precede the issue date.")
    method = "deposit" if deposit else choice(data.get("method"), ("cash", "bank"), "Payment method")
    ref = clean(data.get("reference"), "Transfer reference", 100, method == "bank")
    if method == "bank" and one(db, "SELECT lease FROM move_in_bills WHERE method='bank' AND reference=?", (ref,)):
        raise FormError("This bank transfer is already recorded as rent received at move-in.")
    return add(db, "INSERT INTO payments(invoice,amount,currency,on_date,method,reference) VALUES (?,?,?,?,?,?)",
               (invoice_id, amount, currency, day.isoformat(), method, ref))


def reverse_payment(db, payment_id, data):
    payment = require(one(db, "SELECT * FROM payments WHERE id=?", (payment_id,)), "Payment not found.")
    if payment["reversed_reason"]:
        raise FormError("This payment has already been reversed.")
    if one(db, "SELECT id FROM settlements WHERE applied=?", (payment_id,)):
        raise FormError("This payment belongs to a deposit settlement.")
    reason = clean(data.get("reason"), "Reversal reason", 300, True)
    db.execute("UPDATE payments SET reversed_reason=? WHERE id=?", (reason, payment_id))


def deposit_balance(db, lease):
    settlements = many(db, "SELECT * FROM settlements WHERE lease=? ORDER BY id", (lease["id"],))
    return settlements, lease["deposit"] - sum(item["amount"] for item in settlements)


def settle_deposit(db, lease_id, data):
    lease = lease_by_id(db, lease_id)
    if lease["state"] not in ("closed", "cancelled"):
        raise FormError("Close the rental agreement or cancel the reservation before settling its deposit.")
    _, remainder = deposit_balance(db, lease)
    currency = lease["deposit_currency"]
    amount = minor_units(data.get("amount"), currency, "Settlement amount")
    if not 0 < amount <= remainder:
        raise FormError("Enter a settlement amount within the remaining deposit.")
    day = calendar_date(data.get("on_date"), "Settlement date")
    if day.isoformat() < (lease["end_on"] or lease["deposit_on"] or lease["booked_on"]):
        raise FormError("Enter a settlement date after the deposit became payable.")
    kind = choice(data.get("kind"), ("deduction", "refund"), "Settlement type")
    reason = clean(data.get("reason"), "Deduction reason", 300, kind == "deduction")
    method = choice(data.get("method"), ("cash", "bank"), "Refund method") if kind == "refund" else None
    ref = clean(data.get("reference"), "Transfer reference", 100, method == "bank")
    invoice = applied = None
    if kind == "deduction" and data.get("invoice"):
        invoice = integer(data["invoice"], "Invoice", 1, 10**9)
        if invoice_by_id(db, invoice)["lease"] != lease_id:
            raise FormError("Select an invoice belonging to this rental agreement.")
        applied = post_payment(db, invoice, {
            "amount": data["amount"], "currency": currency, "on_date": day.isoformat(),
            "reference": "",
        }, deposit=True)
    return add(db, """
        INSERT INTO settlements(lease,kind,amount,on_date,method,reference,reason,invoice,applied)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (lease_id, kind, amount, day.isoformat(), method, ref, reason, invoice, applied))


def update_reading(db, reading_id, data, user):
    reading = require(one(db, "SELECT * FROM readings WHERE id=?", (reading_id,)), "Reading not found.")
    if reading["purpose"] != "daily":
        raise FormError("Only a daily reading can be corrected here.")
    in_use = one(db, """
        SELECT i.id FROM invoices i, json_each(i.snapshot,'$.lines') AS line
        WHERE i.status='issued' AND (json_extract(line.value,'$.opening_reading')=?
        OR json_extract(line.value,'$.closing_reading')=?)
    """, (reading_id, reading_id))
    if in_use:
        raise FormError("Void the invoice that uses this reading before correcting it.")
    value = decimal_value(data.get("value"), "Reading")
    older = one(db, """
        SELECT value FROM readings WHERE meter=? AND (on_date,id)<(?,?)
        ORDER BY on_date DESC,id DESC LIMIT 1
    """, (reading["meter"], reading["on_date"], reading_id))
    newer = one(db, """
        SELECT value FROM readings WHERE meter=? AND (on_date,id)>(?,?) ORDER BY on_date,id LIMIT 1
    """, (reading["meter"], reading["on_date"], reading_id))
    if (older and value < Decimal(older["value"])) or (newer and value > Decimal(newer["value"])):
        raise FormError("The corrected value must fall between surrounding readings.")
    photo = reading["photo"]  # Keep historical evidence, never persist new meter images.
    meter = one(db, "SELECT offset FROM meters WHERE id=?", (reading["meter"],))
    db.execute("""
        INSERT INTO reading_corrections(reading,old_value,old_photo,reason,corrected_by,corrected_at)
        VALUES (?,?,?,?,?,?)
    """, (reading_id, reading["value"], reading["photo"],
          clean(data.get("reason"), "Correction reason", 300, True), user, utc_now()))
    db.execute("UPDATE readings SET value=?,cumulative=?,photo=? WHERE id=?",
               (as_text(value), as_text(value + Decimal(meter["offset"])), photo, reading_id))


def vacancy_usage(db, lease):
    if not lease["start_on"] or lease["billing_start_on"] != lease["start_on"]:
        return None
    prior = one(db, """
        SELECT id,end_on FROM leases WHERE room=? AND id<>? AND state='closed' AND end_on<=?
        ORDER BY end_on DESC,id DESC LIMIT 1
    """, (lease["room"], lease["id"], lease["start_on"]))
    if not prior:
        return None
    totals = {}
    for kind in UTILITIES:
        final = handover(db, prior["id"], kind, "move_out")
        opening = handover(db, lease["id"], kind, "move_in")
        if final and opening:
            totals[kind] = as_text(Decimal(opening["cumulative"]) - Decimal(final["cumulative"]))
    return {"from": prior["end_on"], "to": lease["start_on"], "usage": totals}
