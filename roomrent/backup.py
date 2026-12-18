import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import mkstemp

from .store import database


def snapshot(db, destination_dir=None, *, include_accounts=True):
    descriptor, filename = mkstemp(prefix="roomrent-", suffix=".sqlite3", dir=destination_dir)
    os.close(descriptor)
    path = Path(filename)
    try:
        with closing(sqlite3.connect(path)) as target:
            if hasattr(db, "conn"):
                # Export a portable SQLite snapshot from the consistent PostgreSQL read transaction.
                from .migrate import TABLES
                target.executescript(Path(__file__).with_name("schema.sql").read_text())
                target.execute("PRAGMA foreign_keys=OFF")
                target.execute("DELETE FROM configuration")
                target.execute("DELETE FROM invoice_template")
                for table in TABLES:
                    for row in db.execute(f'SELECT * FROM "{table}"'):
                        columns = ",".join(f'"{name}"' for name in row)
                        placeholders = ",".join("?" for _ in row)
                        target.execute(f'INSERT INTO "{table}" ({columns}) VALUES ({placeholders})',
                                       tuple(row.values()))
                target.commit()
                target.execute("CREATE UNIQUE INDEX IF NOT EXISTS issued_invoice_number ON invoices(number)")
                target.execute("CREATE INDEX IF NOT EXISTS sessions_by_account ON sessions(account_id)")
            else:
                db.backup(target)
            target.execute("PRAGMA journal_mode = DELETE").fetchone()
            target.execute("PRAGMA secure_delete = ON")
            target.execute("DELETE FROM sessions")
            tables = {name for name, in target.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            if "telegram_account_pairings" in tables:
                target.execute("DELETE FROM telegram_account_pairings")
                target.execute("UPDATE telegram_account_links SET code_hash=NULL,expires_at=NULL,last_requested=0")
            if "telegram_account_creation" in tables:
                target.execute("DELETE FROM telegram_account_creation")
            if "telegram_room_records" in tables:
                target.execute("DELETE FROM telegram_room_records")
            for name in ("telegram_updates", "account_attempts", "telegram_meter_drafts",
                         "telegram_meter_tests", "telegram_meter_batches", "telegram_account_deletion"):
                if name in tables:
                    target.execute(f"DELETE FROM {name}")
            if not include_accounts:
                for table in ("telegram_account_pairings", "telegram_account_links", "accounts"):
                    if table in tables:
                        target.execute(f"DELETE FROM {table}")
            target.commit()
            target.execute("VACUUM")
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def create_backup(*, include_accounts):
    with database() as db:
        return snapshot(db, include_accounts=include_accounts)


def install_snapshot(copy, destination):
    try:
        os.link(copy, destination)
    finally:
        copy.unlink()


def verify(db):
    db.execute("PRAGMA trusted_schema = OFF")
    tables = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if not {"configuration", "rooms", "tenants", "leases", "invoices", "payments", "photos", "sessions"} <= tables:
        raise ValueError("The file is not a RoomRent database.")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("The database failed its integrity check.")


def restore(source, destination=None):
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro&immutable=1", uri=True)) as db:
        verify(db)
        if destination is not None:
            install_snapshot(snapshot(db, destination.parent), destination)


def main():
    parser = argparse.ArgumentParser(description="Create, verify, or restore a RoomRent backup.")
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("create").add_argument("destination", type=Path)
    commands.add_parser("verify").add_argument("backup", type=Path)
    restore_command = commands.add_parser("restore")
    restore_command.add_argument("backup", type=Path)
    restore_command.add_argument("new_database", type=Path)
    args = parser.parse_args()
    try:
        if args.operation == "create":
            with database() as db:
                install_snapshot(snapshot(db, args.destination.parent), args.destination)
        else:
            restore(args.backup, getattr(args, "new_database", None))
    except FileExistsError:
        parser.exit(1, "Choose a new destination database file. The existing file was preserved.\n")
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Backup operation failed: {error}\n")
    if args.operation == "create":
        print(f"Full backup saved to {args.destination}")
    else:
        print("Backup verified." if args.operation == "verify" else f"Backup restored to {args.new_database}")


if __name__ == "__main__":
    main()
