import base64
import binascii
import io
import zipfile
from datetime import date, datetime

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .business import create_booking, daily_boundary, lease_meter, move_in, record_reading, room_list, save_tenant, set_floors
from .store import UTILITIES, FormError, calendar_date, clean, decimal_value, many, one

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


def import_contact(db, fields):
    room = room_code(fields.get("room_number", ""))
    if not one(db, "SELECT id FROM rooms WHERE id=?", (room,)):
        raise FormError("Enter a known room number.")
    reported = calendar_date(fields.get("move_in_date"), "Reported move-in date", optional=True, future=True)
    identifier = tenant_from_workbook(db, fields, require_phone=False)
    current = one(db, "SELECT tenant FROM leases WHERE room=? AND state IN ('active','reserved')", (room,))
    registered = one(db, "SELECT tenant FROM room_registrations WHERE room=?", (room,))
    if any(record and record["tenant"] != identifier for record in (current, registered)):
        raise FormError("This room is already linked to a different tenant. Verify the records first.")
    if not current:
        db.execute("INSERT OR IGNORE INTO room_registrations(room,tenant,reported_move_in) VALUES (?,?,?)",
                   (room, identifier, reported.isoformat() if reported else None))
    return {"room": room, "name": fields["name"], "status": "setup"}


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


def import_register(db, value, user, apply=False, *, contacts_only=False):
    workbook = open_upload(value)
    issues = []
    preview = []
    db.execute("SAVEPOINT workbook")
    try:
        if "Rooms" in workbook.sheetnames:
            room_rows = list(sheet_rows(workbook["Rooms"], ROOM_HEADERS, ROOM_HEADERS))
            if any(fields.get("floor") for _, fields in room_rows):
                mapped = {}
                known = {room["id"] for room in room_list(db)}
                for number, fields in room_rows:
                    room = room_code(fields["room_number"])
                    floor = fields["floor"].lower()
                    if room not in known or room in mapped or floor not in ("ground", "upper"):
                        issues.append(f"Rooms row {number}: check the room number, duplicate, and floor.")
                    mapped[room] = floor
                if not issues:
                    if mapped.keys() != known:
                        issues.append("Rooms: assign a floor to all 21 room numbers.")
                    else:
                        set_floors(db, {"ground": [room for room, floor in mapped.items() if floor == "ground"]})
        if "Tenants" in workbook.sheetnames:
            required = ("room_number", "name") if contacts_only else ("room_number", "name", "phone", "status")
            for number, fields in sheet_rows(workbook["Tenants"], TENANT_HEADERS,
                                              required):
                db.execute("SAVEPOINT tenant_row")
                try:
                    preview.append(import_contact(db, fields) if contacts_only else import_tenant(db, fields, user))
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
    return {"issues": issues, "preview": preview, "applied": apply and not issues}
