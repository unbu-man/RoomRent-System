import base64
import binascii
import io
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

from . import postgres

from PIL import Image, ImageOps, UnidentifiedImageError

CAMBODIA = ZoneInfo("Asia/Phnom_Penh")
UTILITIES = ("electricity", "water")
CURRENCIES = {"USD": 100, "KHR": 1}
CHARGES = (*UTILITIES, "wifi", "trash")
MAX_PHOTO_BYTES = 6 * 1024 * 1024


class FormError(ValueError):
    pass


def today():
    return datetime.now(CAMBODIA).date()


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_path():
    return Path(os.environ.get("ROOMRENT_DB", "data/roomrent.sqlite3"))


@contextmanager
def database(write=False):
    if postgres.enabled():
        with postgres.database(write=write) as db:
            yield db
        return
    path = db_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def migrate_accounts(db):
    account_schema = "SELECT sql FROM sqlite_schema WHERE name='accounts' AND type='table'"
    required = ("'developer'", "AUTOINCREMENT")
    definition = db.execute(account_schema).fetchone()["sql"]
    if all(term in definition for term in required):
        return
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        definition = db.execute(account_schema).fetchone()["sql"]
        if not all(term in definition for term in required):
            db.execute("""
                CREATE TABLE accounts_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('owner', 'staff', 'developer')),
                    password_salt BLOB,
                    password_hash BLOB,
                    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                    recovery_hash TEXT,
                    recovery_expires INTEGER
                )
            """)
            db.execute("""
                INSERT INTO accounts_new(id,username,name,role,password_salt,password_hash,active,recovery_hash,recovery_expires)
                SELECT id,username,name,role,password_salt,password_hash,active,recovery_hash,recovery_expires FROM accounts
            """)
            db.execute("DROP TABLE accounts")
            db.execute("ALTER TABLE accounts_new RENAME TO accounts")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.IntegrityError("Account migration failed the foreign key check.")
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.execute("PRAGMA foreign_keys = ON")


def initialize():
    if postgres.enabled():
        postgres.initialize()
        return
    with database() as db:
        os.chmod(db_path(), 0o600)
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(Path(__file__).with_name("schema.sql").read_text())
        migrate_accounts(db)
        db.execute("BEGIN IMMEDIATE")
        columns = {column["name"] for column in db.execute("PRAGMA table_info(room_registrations)")}
        for field, kind in (("reported_deposit", "INTEGER"), ("reported_currency", "TEXT"), ("reported_deposit_on", "TEXT")):
            if field not in columns:
                db.execute(f"ALTER TABLE room_registrations ADD COLUMN {field} {kind}")
        if "gender" not in {column["name"] for column in db.execute("PRAGMA table_info(tenants)")}:
            db.execute("ALTER TABLE tenants ADD COLUMN gender TEXT NOT NULL DEFAULT ''")
        if "payment_qr_label" not in {column["name"] for column in db.execute("PRAGMA table_info(configuration)")}:
            db.execute("ALTER TABLE configuration ADD COLUMN payment_qr_label TEXT NOT NULL DEFAULT ''")
        if "number" not in {column["name"] for column in db.execute("PRAGMA table_info(invoices)")}:
            db.execute("ALTER TABLE invoices ADD COLUMN number INTEGER CHECK (number > 0)")
            db.execute("UPDATE invoices SET number=id WHERE status IN ('issued','void')")
        if "account_id" not in {column["name"] for column in db.execute("PRAGMA table_info(sessions)")}:
            db.execute("DELETE FROM sessions")
            db.execute("ALTER TABLE sessions ADD COLUMN account_id INTEGER REFERENCES accounts")
        db.execute("CREATE INDEX IF NOT EXISTS sessions_by_account ON sessions(account_id)")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS issued_invoice_number ON invoices(number)")
        db.executemany(
            "INSERT OR IGNORE INTO rooms(id) VALUES (?)",
            [(f"{number:03}",) for number in range(1, 22)],
        )
        db.executemany(
            "INSERT OR IGNORE INTO meters(room,kind,location) VALUES (?,?,'')",
            [(f"{number:03}", kind) for number in range(1, 22) for kind in UTILITIES],
        )


def many(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def one(db, sql, args=()):
    row = db.execute(sql, args).fetchone()
    return dict(row) if row is not None else None


def require(row, message):
    if row is None:
        raise FormError(message)
    return row


def add(db, sql, args=()):
    return db.execute(sql, args).lastrowid


def clean(value, label, limit=100, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise FormError(f"{label} must be text.")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise FormError(f"Enter {label.lower()} using up to {limit} characters.")
    return value


def choice(value, options, label):
    if not isinstance(value, str) or value not in options:
        raise FormError(f"Select a valid {label.lower()}.")
    return value


def payload(value):
    if not isinstance(value, dict):
        raise FormError("Enter the fields on the form.")
    return value


def integer(value, label, minimum, maximum, optional=False):
    if (value is None or value == "") and optional:
        return None
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise FormError(f"Enter {label.lower()} as a whole number.")
    try:
        result = int(value)
    except ValueError as error:
        raise FormError(f"Enter {label.lower()} as a whole number.") from error
    if not minimum <= result <= maximum:
        raise FormError(f"{label} must be between {minimum} and {maximum}.")
    return result


def calendar_date(value, label="Date", optional=False, future=False):
    if (value is None or value == "") and optional:
        return None
    if not isinstance(value, str):
        raise FormError(f"Enter a valid {label.lower()}.")
    try:
        result = date.fromisoformat(value)
    except ValueError as error:
        raise FormError(f"Enter a valid {label.lower()}.") from error
    if result.isoformat() != value or not date(2000, 1, 1) <= result <= date(2100, 12, 31):
        raise FormError(f"Enter a valid {label.lower()} using YYYY-MM-DD.")
    if not future and result > today():
        raise FormError(f"{label} cannot be in the future.")
    return result


def decimal_value(value, label, places=6):
    if not isinstance(value, (int, str, float, Decimal)) or isinstance(value, bool):
        raise FormError(f"Enter a number for {label.lower()}.")
    if len(str(value)) > 32:
        raise FormError(f"Enter a valid value for {label.lower()}.")
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise FormError(f"Enter a number for {label.lower()}.") from error
    if not number.is_finite() or number < 0 or number > Decimal("999999999999"):
        raise FormError(f"{label} must be a non-negative number within range.")
    if number.as_tuple().exponent < -places:
        raise FormError(f"{label} allows up to {places} decimal places.")
    return number


def as_text(number):
    return format(number, "f")


def minor_units(value, currency, label):
    places = 2 if currency == "USD" else 0
    return int(decimal_value(value, label, places) * CURRENCIES[currency])


def rounded_minor(value, currency):
    return int((value * CURRENCIES[currency]).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def money_text(amount, currency):
    if currency == "USD":
        return f"${Decimal(amount) / 100:,.2f}"
    return f"{amount:,} ៛"


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def photo_bytes(value, *, lossless=False):
    if not isinstance(value, str) or len(value) > MAX_PHOTO_BYTES * 4 // 3 + 100:
        raise FormError("Choose a JPEG, PNG, or WebP photo up to 6 MB.")
    header, separator, body = value.partition(",")
    if not separator or header not in {
        "data:image/jpeg;base64", "data:image/png;base64", "data:image/webp;base64",
    }:
        raise FormError("Choose a JPEG, PNG, or WebP photo.")
    try:
        raw = base64.b64decode(body, validate=True)
        if len(raw) > MAX_PHOTO_BYTES:
            raise FormError("Choose a photo up to 6 MB.")
        with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 32_000_000:
                raise FormError("Choose a photo with fewer than 32 megapixels.")
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((2200, 2200))
            output = io.BytesIO()
            if lossless:
                image.save(output, format="PNG")
            else:
                image.save(output, format="JPEG", quality=90)
            return output.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, binascii.Error) as error:
        raise FormError("This photo could not be read.") from error


def save_photo(db, value, kind):
    if not value or kind == "meter":
        return None
    return add(db, "INSERT INTO photos(kind, jpg) VALUES (?, ?)",
               (kind, photo_bytes(value, lossless=kind == "payment_qr")))


def photo_mime_type(data):
    return "image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
