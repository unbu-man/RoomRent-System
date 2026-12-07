import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import mkstemp

from .store import database


def snapshot(db, destination_dir=None):
    descriptor, filename = mkstemp(prefix="roomrent-", suffix=".sqlite3", dir=destination_dir)
    os.close(descriptor)
    path = Path(filename)
    try:
        with closing(sqlite3.connect(path)) as target:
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
            target.commit()
            target.execute("VACUUM")
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def create_backup():
    with database() as db:
        return snapshot(db)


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
            copy = snapshot(db, destination.parent)
            try:
                os.link(copy, destination)
            finally:
                copy.unlink()


def main():
    parser = argparse.ArgumentParser(description="Verify or restore a downloaded RoomRent backup.")
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("verify").add_argument("backup", type=Path)
    restore_command = commands.add_parser("restore")
    restore_command.add_argument("backup", type=Path)
    restore_command.add_argument("new_database", type=Path)
    args = parser.parse_args()
    try:
        restore(args.backup, getattr(args, "new_database", None))
    except FileExistsError:
        parser.exit(1, "Choose a new destination database file. The existing file was preserved.\n")
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Backup operation failed: {error}\n")
    print("Backup verified." if args.operation == "verify" else f"Backup restored to {args.new_database}")


if __name__ == "__main__":
    main()
