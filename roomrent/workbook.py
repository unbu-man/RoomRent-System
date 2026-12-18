import base64
import binascii
import hashlib
import io
import json
import zipfile
from datetime import date, datetime

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .business import create_booking, daily_boundary, lease_meter, move_in, record_reading, room_list, save_tenant, set_floors
from .store import (CURRENCIES, UTILITIES, FormError, calendar_date, choice, clean, decimal_value,
                    integer, many, minor_units, money_text, one, require)

ROOM_HEADERS = ("room_number", "floor")
TENANT_TEMPLATE_HEADERS = (
    "room_number", "name", "gender", "phone", "telegram", "identity_number", "status",
    "move_in_date", "rent", "rent_currency", "deposit", "deposit_currency", "deposit_date",
    "billing_start_on", "booking_date",
)
TENANT_HEADERS = (*TENANT_TEMPLATE_HEADERS, "bank", "bank_holder", "bank_account", "billing_day",
                  "opening_electricity", "opening_water")
METER_COLUMNS = {"water_m3": "water", "electricity_kwh": "electricity"}
METER_HEADERS = ("room_number", "reading_date", *METER_COLUMNS)
CONTACT_HEADERS = ("room_number", "name", "gender", "phone", "telegram", "identity_number", "move_in_date",
                   "tenant_id", "deposit", "deposit_currency", "deposit_date")
CONTACT_FIELDS = {"name": ("Full name", 120), "gender": ("Gender", 40), "phone": ("Phone number", 50),
                  "telegram": ("Telegram", 100), "identity_number": ("ID number", 60)}


def style(sheet):
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.fill = PatternFill("solid", fgColor="173C38")
        cell.font = Font(color="FFFFFF", bold=True)
    for column in sheet.columns:
        width = max(len(str(cell.value or "")) for cell in column)
        sheet.column_dimensions[get_column_letter(column[0].column)].width = max(14, min(38, width + 4))


def append(sheet, fields):
    sheet.append(fields)
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def bytes_of(book):
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def meter_history_template():
    book = Workbook()
    readings = book.active
    readings.title = "Meter Readings"
    append(readings, METER_HEADERS)
    example = book.create_sheet("Example")
    append(example, METER_HEADERS)
    append(example, (1, date(2026, 11, 3), 20, 100))
    append(example, (1, date(2026, 12, 3), 26, 200))
    readings.column_dimensions["A"].number_format = "000"
    for cell in example["A"][1:]:
        cell.number_format = "000"
    for cell in example["B"][1:]:
        cell.number_format = "yyyy-mm-dd"
    guide = book.create_sheet("Instructions")
    for row in (
        ("Field or step", "What to enter"),
        ("Meter Readings", "Fill this worksheet with actual readings. The Example worksheet is for reference."),
        ("room_number", "Use the room code, for example 001."),
        ("reading_date", "Use the day the reading was taken. Enter an Excel date or YYYY-MM-DD."),
        ("water_m3", "Enter the full number shown on the water meter in m³."),
        ("electricity_kwh", "Enter the full number shown on the electricity meter in kWh."),
        ("Only one reading", "Leave the other meter cell blank if you have no reading for that meter."),
        ("Billing dates", "Enter readings for the billing cutoff dates. RoomRent subtracts opening from closing readings."),
        ("Import", "In RoomRent, open Excel records → Import meter history. Preview the file and resolve any conflicts before saving."),
    ):
        append(guide, row)
    for sheet in book:
        style(sheet)
    guide.column_dimensions["B"].width = 82
    for cell in guide["B"][1:]:
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        guide.row_dimensions[cell.row].height = 29
    return bytes_of(book)


def export_register(db, filters, full=False, template=False):
    book = Workbook()
    rooms = book.active
    rooms.title = "Rooms"
    append(rooms, ROOM_HEADERS)
    register = book.create_sheet("Tenants")
    public = ("room_number", "floor", "name", "phone", "telegram", "status", "booking_date",
              "move_in_date", "billing_start_on", "move_out_date", "rent", "rent_currency", "billing_day",
              "deposit", "deposit_currency", "deposit_date", "deposit_returned",
              "deposit_deducted", "deposit_remaining", "deposit_status", "gender")
    private = ("identity_number", "bank", "bank_holder", "bank_account")
    headers = TENANT_TEMPLATE_HEADERS if template else (*public, *(private if full else ()))
    append(register, headers)
    for room in room_list(db):
        if template or not filters.get("floor") or room["floor"] == filters["floor"]:
            if template or not filters.get("status") or room["state"] == filters["status"] or filters["status"] in ("closed", "cancelled"):
                append(rooms, (room["id"], room["floor"] or ""))
    if template:
        meter_sheet = book.create_sheet("Meter Readings")
        append(meter_sheet, METER_HEADERS)
        meter_sheet.column_dimensions["A"].number_format = "@"
        style(meter_sheet)
        guide = book.create_sheet("Instructions")
        for row in (
            ("Step", "Instruction"),
            ("Rooms", "Enter the correct floor for each room using ground or upper. Confirm 11 ground and 10 upper."),
            ("Tenants", "Copy tenant rows into this sheet. Enter reserved or active in status. Leave vacant rooms on Rooms only."),
            ("Dates", "Use YYYY-MM-DD. Active agreements require a verified move-in date. Reservations require a booking date."),
            ("Meter Readings", "Import this tab in Import meter history before importing Tenants. Enter both opening readings for each active room."),
            ("Existing tenants", "If billing starts later than move-in, enter billing_start_on. Use that same date for the opening meter readings."),
            ("Text values", "Format room, phone, and ID columns as Text before pasting."),
            ("Amounts", "Enter numbers without currency symbols and select USD or KHR in currency columns."),
            ("Privacy", "Keep this workbook private. The blank template has no tenant data."),
        ):
            append(guide, row)
        style(guide)
    else:
        rows = many(db, """
            SELECT l.*, r.floor, t.name, t.phone, t.telegram, t.gender,
                   t.identity_number,t.bank,t.bank_holder,t.bank_account,
                   COALESCE((SELECT SUM(s.amount) FROM settlements s WHERE s.lease=l.id AND s.kind='refund'),0) AS refunded,
                   COALESCE((SELECT SUM(s.amount) FROM settlements s WHERE s.lease=l.id AND s.kind='deduction'),0) AS deducted
            FROM leases l JOIN rooms r ON r.id=l.room JOIN tenants t ON t.id=l.tenant
            ORDER BY l.room,l.id
        """)
        for row in rows:
            if (filters.get("floor") and row["floor"] != filters["floor"]) or (
                filters.get("status") and row["state"] != filters["status"]
            ) or (filters.get("moved_after") and (not row["end_on"] or row["end_on"] < filters["moved_after"])):
                continue
            def display(value, currency):
                return value / 100 if value is not None and currency == "USD" else value
            currency = row["deposit_currency"]
            remainder = row["deposit"] - row["refunded"] - row["deducted"]
            state = "No deposit" if not row["deposit"] else "Settled" if not remainder else (
                "Held" if row["state"] in ("reserved", "active") else "Refund or deduction pending"
            )
            fields = [
                row["room"], row["floor"], row["name"], row["phone"], row["telegram"],
                row["state"], row["booked_on"], row["start_on"], row["billing_start_on"], row["end_on"],
                display(row["rent"], row["rent_currency"]), row["rent_currency"], row["billing_day"],
                display(row["deposit"], currency), currency, row["deposit_on"], display(row["refunded"], currency),
                display(row["deducted"], currency), display(remainder, currency), state, row["gender"],
            ]
            if full:
                fields.extend(row[key] for key in private)
            append(register, fields)
    style(rooms)
    style(register)
    return bytes_of(book)


def export_tenant_contacts(db):
    book = Workbook()
    contacts = book.active
    contacts.title = "Tenants"
    append(contacts, CONTACT_HEADERS)
    for row in many(db, """
        WITH assignments AS (
            SELECT room,tenant,start_on AS move_in_date,deposit,deposit_currency,deposit_on AS deposit_date
            FROM leases WHERE state IN ('reserved','active')
            UNION ALL
            SELECT room,tenant,reported_move_in,reported_deposit,reported_currency,reported_deposit_on
            FROM room_registrations
        )
        SELECT a.room AS room_number,t.name,t.gender,t.phone,t.telegram,t.identity_number,
               a.move_in_date,t.id AS tenant_id,a.deposit,a.deposit_currency,a.deposit_date
        FROM tenants t LEFT JOIN assignments a ON a.tenant=t.id
        ORDER BY a.room IS NULL,a.room,t.name,t.id
    """):
        if row["deposit_currency"] == "USD" and row["deposit"] is not None:
            row["deposit"] /= 100
        append(contacts, [row[key] for key in CONTACT_HEADERS])
    rooms = book.create_sheet("Rooms")
    append(rooms, ROOM_HEADERS)
    known = room_list(db)
    for room in known:
        append(rooms, (room["id"], room["floor"] or ""))
    codes = ",".join(room["id"] for room in known)
    dropdown = DataValidation(type="list", formula1=f'"{codes}"', allow_blank=True,
                              showErrorMessage=True, errorTitle="Unknown room", error="Select a room number from the list.")
    contacts.add_data_validation(dropdown)
    dropdown.add("A2:A350")
    for name in ("A", "D", "F"):
        contacts.column_dimensions[name].number_format = "@"
    instructions = book.create_sheet("Instructions")
    for row in (
        ("Step", "What to do"),
        ("Edit tenants", "Edit the Tenants tab and keep the column names and existing tenant IDs."),
        ("New tenant", "Add a row and leave tenant_id blank. Use another row for each additional room."),
        ("Preserve details", "Blank contact fields keep saved values. Correct an existing ID number in the tenant profile."),
        ("Import", "Open Tenants > Excel import in RoomRent, upload the workbook, then preview and apply."),
        ("Deposit", "Use the amount per room (USD or KHR). Blank keeps the saved amount. Existing agreements are read-only."),
        ("Deposit date", "Enter the actual receipt date (YYYY-MM-DD) if known. Confirm before billing."),
        ("Room assignment", "Adding a room links the tenant for agreement setup. Set up billing in RoomRent."),
    ):
        append(instructions, row)
    for sheet in book:
        style(sheet)
    instructions.column_dimensions["B"].width = 105
    return bytes_of(book)


def open_upload(value):
    if not isinstance(value, str) or len(value) > 8_400_000:
        raise FormError("Choose an Excel .xlsx workbook up to 6 MB.")
    try:
        raw = base64.b64decode(value.split(",", 1)[1], validate=True)
        stream = io.BytesIO(raw)
        with zipfile.ZipFile(stream) as archive:
            entries = archive.infolist()
            if len(entries) > 500 or sum(item.file_size for item in entries) > 24_000_000:
                raise FormError("This workbook is too large. Use the tenant import template.")
        stream.seek(0)
        return load_workbook(stream, read_only=True, data_only=False, keep_links=False)
    except FormError:
        raise
    except (IndexError, OSError, binascii.Error, zipfile.BadZipFile, KeyError, ValueError) as error:
        raise FormError("Open the import template in Excel and save it as .xlsx.") from error


def clean_cell(cell):
    if cell.data_type == "f":
        raise FormError("Paste formulas as values before importing.")
    value = cell.value
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return "" if value is None else str(value).strip()


def sheet_rows(sheet, allowed, required, row_limit=350):
    if (sheet.max_row and sheet.max_row > row_limit) or (sheet.max_column and sheet.max_column > 40):
        raise FormError("The worksheet is too large. Copy the records into the import template.")
    cells = sheet.iter_rows(max_row=min(sheet.max_row or row_limit, row_limit), max_col=min(sheet.max_column or 40, 40))
    headings = [clean_cell(cell).lower() for cell in next(cells, ())]
    if not set(required) <= set(headings) or any(headings.count(key) > 1 for key in required):
        raise FormError(f"The {sheet.title} worksheet needs the template column names.")
    for number, row in enumerate(cells, 2):
        values = {heading: clean_cell(cell) for heading, cell in zip(headings, row)
                  if heading in allowed}
        if any(values.values()):
            yield number, values


def room_code(value):
    return value.zfill(3) if value.isascii() and value.isdecimal() and len(value) <= 3 else value


def import_meter_history(db, value, user, apply=False):
    workbook = open_upload(value)
    readings = []
    issues = []
    try:
        if "Meter Readings" not in workbook.sheetnames:
            raise FormError("Use the Meter Readings worksheet from the meter history template.")
        for number, row in sheet_rows(workbook["Meter Readings"], METER_HEADERS, METER_HEADERS, row_limit=5001):
            try:
                if not any(row.get(column) for column in METER_COLUMNS):
                    raise FormError("Enter at least one water or electricity reading.")
                room = room_code(row["room_number"])
                day = calendar_date(row["reading_date"], "Reading date")
                readings.append((day, number, room, row))
            except FormError as error:
                issues.append(f"Row {number}: {error}")
    finally:
        workbook.close()
    if not readings and not issues:
        raise FormError("Add at least one reading to the Meter Readings worksheet.")

    preview = []
    counts = {"new": 0, "existing": 0}
    db.execute("SAVEPOINT meter_history")
    try:
        for day, number, room, row in sorted(readings):
            for column, kind in METER_COLUMNS.items():
                if not row.get(column):
                    continue
                try:
                    meter = lease_meter(db, room, kind, day)
                    numeric = decimal_value(row[column], f"{kind} reading")
                    prior = one(db, """
                        SELECT value FROM readings WHERE meter=? AND on_date=? AND purpose='daily'
                    """, (meter["id"], day.isoformat()))
                    if prior:
                        if decimal_value(prior["value"], f"{kind} reading") != numeric:
                            raise FormError("A different reading is already saved for this date.")
                        status = "existing"
                    else:
                        record_reading(db, meter["id"], day, numeric, user)
                        status = "new"
                    counts[status] += 1
                    if len(preview) < 30:
                        preview.append({"room": room, "reading_date": day.isoformat(), "meter": kind,
                                        "value": format(numeric, "f"), "status": status})
                except FormError as error:
                    issues.append(f"Row {number} · Room {room or '?'} · {kind}: {error}")
    finally:
        if issues or not apply:
            db.execute("ROLLBACK TO meter_history")
        db.execute("RELEASE meter_history")
    return {"preview": preview, "counts": counts, "issues": issues[:50], "issue_count": len(issues),
            "applied": apply and not issues}


def tenant_from_workbook(db, fields, *, require_phone=True):
    name = fields.get("name", "")
    phone = fields.get("phone", "")
    identity = fields.get("identity_number", "")
    gender = clean(fields.get("gender"), "Gender", 40)
    tenant = one(db, "SELECT id,name,phone,gender FROM tenants WHERE identity_number=? AND identity_number<>''", (identity,))
    if tenant and (tenant["name"], tenant["phone"]) != (name, phone):
        raise FormError("This ID matches a tenant with different contact details. Verify the records first.")
    if not tenant:
        tenant = one(db, "SELECT id,gender FROM tenants WHERE name=? AND phone=? AND identity_number=?",
                     (name, phone, identity))
    identifier = tenant["id"] if tenant else save_tenant(db, fields, require_phone=require_phone)
    if tenant and gender and not tenant["gender"]:
        db.execute("UPDATE tenants SET gender=? WHERE id=?", (gender, identifier))
    return identifier


def stage_registration(db, room, identifier, fields, changes):
    """Keep unconfirmed amounts per room, never as a receipt or tenant balance."""
    current = one(db, "SELECT tenant FROM leases WHERE room=? AND state IN ('active','reserved')", (room,))
    saved = one(db, "SELECT * FROM room_registrations WHERE room=?", (room,))
    if any(row and row["tenant"] != identifier for row in (current, saved)):
        raise FormError("This room is already linked to a different tenant. Verify the records first.")
    if current:
        return {"agreement_locked": True}

    old = saved or {}
    day = calendar_date(fields.get("move_in_date"), "Reported move-in date", optional=True, future=True)
    move_in_date = day.isoformat() if day else old.get("reported_move_in")
    deposit, currency = old.get("reported_deposit"), old.get("reported_currency")
    if fields.get("deposit"):
        currency = choice(fields.get("deposit_currency") or currency or "USD", CURRENCIES, "Deposit currency")
        deposit = minor_units(fields["deposit"], currency, "Deposit")
    elif fields.get("deposit_currency") and currency and fields["deposit_currency"] != currency:
        raise FormError("Enter the deposit amount when changing currency.")
    received = calendar_date(fields.get("deposit_date"), "Deposit date", optional=True)
    if received and not deposit:
        raise FormError("Enter a positive deposit for the receipt date.")
    deposit_on = received.isoformat() if received else old.get("reported_deposit_on") if deposit else None
    formatted = money_text(deposit, currency) if deposit is not None else None
    if saved:
        before = money_text(saved["reported_deposit"], saved["reported_currency"]) if saved["reported_deposit"] is not None else None
        for key, previous, value in (("move_in_date", saved["reported_move_in"], move_in_date),
                                     ("deposit", before, formatted), ("deposit_date", saved["reported_deposit_on"], deposit_on)):
            if previous != value:
                changes.append({"field": key, "before": previous, "after": value})
    db.execute("""
        INSERT INTO room_registrations(room,tenant,reported_move_in,reported_deposit,reported_currency,reported_deposit_on)
        VALUES (?,?,?,?,?,?)
        ON CONFLICT(room) DO UPDATE SET reported_move_in=excluded.reported_move_in,
            reported_deposit=excluded.reported_deposit,reported_currency=excluded.reported_currency,
            reported_deposit_on=excluded.reported_deposit_on
    """, (room, identifier, move_in_date, deposit, currency, deposit_on))
    return {"linked": not saved, "deposit": formatted, "deposit_date": deposit_on, "move_in_date": move_in_date}


def import_contact(db, fields, used_rooms):
    room = room_code(fields.get("room_number", ""))
    if not one(db, "SELECT id FROM rooms WHERE id=?", (room,)):
        raise FormError("Enter a known room number.")
    if room in used_rooms:
        raise FormError("This room is listed more than once in the workbook.")
    identifier = tenant_from_workbook(db, fields, require_phone=False)
    details = stage_registration(db, room, identifier, fields, [])
    used_rooms.add(room)
    return {"room": room, "name": fields["name"], "status": "setup", **details}


def edit_contact_row(db, fields, profiles, used_rooms):
    room = room_code(fields.get("room_number", ""))
    identifier = integer(fields.get("tenant_id"), "Tenant ID", 1, 10**9, optional=True)
    if not room and identifier is None:
        raise FormError("Enter a room number for a new tenant.")
    if room and not one(db, "SELECT id FROM rooms WHERE id=?", (room,)):
        raise FormError("Enter a known room number.")
    if room and room in used_rooms:
        raise FormError("This room is listed more than once in the workbook.")
    entered = {key: clean(fields.get(key), title, limit) for key, (title, limit) in CONTACT_FIELDS.items()}
    if identifier is not None:
        tenant = require(one(db, "SELECT * FROM tenants WHERE id=?", (identifier,)),
                         "This tenant ID was not found. Download a fresh workbook from this property.")
    elif entered["identity_number"]:
        tenant = one(db, "SELECT * FROM tenants WHERE identity_number=?", (entered["identity_number"],))
    else:
        tenant = one(db, "SELECT * FROM tenants WHERE name=? AND phone=? AND identity_number=''",
                     (entered["name"], entered["phone"]))

    profile = {key: entered[key] or (tenant[key] if tenant else "") for key in CONTACT_FIELDS}
    if tenant and tenant["identity_number"] and profile["identity_number"] != tenant["identity_number"]:
        raise FormError("Correct an existing ID number in the tenant profile first.")
    changes = [{"field": key, "before": tenant[key], "after": profile[key]}
               for key in CONTACT_FIELDS if tenant and tenant[key] != profile[key]]
    if tenant:
        identifier = tenant["id"]
        if identifier in profiles and profiles[identifier] != profile:
            raise FormError("Use the same contact details on every row for this tenant.")
        if changes:
            save_tenant(db, {**tenant, **profile}, identifier, require_phone=False)
    else:
        identifier = save_tenant(db, profile, require_phone=False)

    details = {}
    if room:
        details = stage_registration(db, room, identifier, fields, changes)
        used_rooms.add(room)
    elif fields.get("deposit") or fields.get("deposit_date"):
        raise FormError("Enter a room number for the deposit.")
    profiles[identifier] = profile
    return {"room": room, "name": profile["name"], "tenant_id": identifier, "changes": changes, **details,
            "status": "new" if not tenant else "updated" if changes else "linked" if details.get("linked") else "unchanged"}


def import_tenant(db, fields, user):
    room = room_code(fields.get("room_number", ""))
    if not room:
        raise FormError("Enter a room number.")
    identifier = tenant_from_workbook(db, fields)
    start = fields.get("move_in_date")
    status = fields.get("status")
    if status not in ("active", "reserved"):
        raise FormError("Enter active or reserved in the status column.")
    agreement = create_booking(db, {
        "room": room, "tenant": identifier, "booked_on": fields.get("booking_date") or start,
        "deposit": fields.get("deposit"), "deposit_currency": fields.get("deposit_currency") or "USD",
        "deposit_on": fields.get("deposit_date"),
    })
    if status == "active":
        billing_start = calendar_date(fields.get("billing_start_on") or start, "Start billing on")
        readings = {}
        for kind in UTILITIES:
            value = fields.get(f"opening_{kind}")
            if not value:
                reading = daily_boundary(db, room, kind, billing_start.isoformat())
                if reading is None:
                    raise FormError(f"Missing {kind} opening reading on {billing_start}. Import meter history first.")
                value = reading["value"]
            readings[kind] = {"value": value}
        move_in(db, agreement, {
            "start_on": start, "billing_start_on": fields.get("billing_start_on"), "rent": fields.get("rent"), "rent_currency": fields.get("rent_currency"),
            "billing_day": fields.get("billing_day"),
            "readings": readings,
        }, user)
    return {"room": room, "name": fields["name"], "status": status}


def import_register(db, value, user, apply=False, *, contacts_only=False, edit_contacts=False):
    workbook = open_upload(value)
    issues = []
    preview = []
    floor_changes = []
    profiles, used_rooms = {}, set()
    db.execute("SAVEPOINT workbook")
    try:
        if "Rooms" in workbook.sheetnames:
            room_rows = list(sheet_rows(workbook["Rooms"], ROOM_HEADERS, ROOM_HEADERS))
            if any(fields.get("floor") for _, fields in room_rows):
                mapped = {}
                known = {room["id"]: room["floor"] for room in room_list(db)}
                for number, fields in room_rows:
                    room = room_code(fields["room_number"])
                    floor = fields["floor"].lower()
                    if room not in known or room in mapped or floor not in ("ground", "upper"):
                        issues.append(f"Rooms row {number}: check the room number, duplicate, and floor.")
                    mapped[room] = floor
                if not issues:
                    if mapped.keys() != known.keys():
                        issues.append("Rooms: assign a floor to all 21 room numbers.")
                    else:
                        floor_changes = [{"room": room, "before": known[room], "after": floor}
                                         for room, floor in mapped.items() if floor != known[room]]
                        set_floors(db, {"ground": [room for room, floor in mapped.items() if floor == "ground"]})
        if "Tenants" in workbook.sheetnames:
            required = ("room_number", "name") if contacts_only else ("room_number", "name", "phone", "status")
            allowed = (*TENANT_HEADERS, "tenant_id") if edit_contacts else TENANT_HEADERS
            for number, fields in sheet_rows(workbook["Tenants"], allowed,
                                              required):
                db.execute("SAVEPOINT tenant_row")
                try:
                    if edit_contacts:
                        preview.append(edit_contact_row(db, fields, profiles, used_rooms))
                    else:
                        preview.append(import_contact(db, fields, used_rooms) if contacts_only else import_tenant(db, fields, user))
                except FormError as error:
                    db.execute("ROLLBACK TO tenant_row")
                    issues.append(f"Tenants row {number}: {error}")
                finally:
                    db.execute("RELEASE tenant_row")
        elif "Rooms" not in workbook.sheetnames:
            raise FormError("The workbook needs a Rooms or Tenants worksheet. Use the import template.")
    finally:
        workbook.close()
        if issues or not apply:
            db.execute("ROLLBACK TO workbook")
        db.execute("RELEASE workbook")
    result = {"issues": issues, "preview": preview, "applied": apply and not issues}
    if edit_contacts:
        result["floor_changes"] = floor_changes
    return result


def import_tenant_contacts(db, value, *, apply=False, token=None):
    existing = {row["id"] for row in many(db, "SELECT id FROM tenants")}
    db.execute("SAVEPOINT contact_import")
    committed = False
    try:
        result = import_register(db, value, "owner", True, contacts_only=True, edit_contacts=True)
        # PostgreSQL identity sequences do not roll back on preview. Sign stable
        # aliases for newly allocated IDs, while retaining existing tenant IDs.
        aliases = {}
        preview = []
        for row in result["preview"]:
            identifier = row.get("tenant_id")
            if identifier is not None and identifier not in existing:
                identifier = f"new-{aliases.setdefault(identifier, len(aliases) + 1)}"
            preview.append({**row, "tenant_id": identifier})
        payload = json.dumps([value, preview, result["floor_changes"]], ensure_ascii=False)
        preview_token = hashlib.sha256(payload.encode()).hexdigest()
        if apply and not result["issues"] and token != preview_token:
            raise FormError("Tenant data changed or this workbook has no preview. Preview the workbook again.")
        committed = apply and not result["issues"]
        return {**result, "applied": committed, "preview_token": preview_token if not result["issues"] else None}
    finally:
        if not committed:
            db.execute("ROLLBACK TO contact_import")
        db.execute("RELEASE contact_import")
