"""Offline migration from a verified SQLite backup into a NEW PostgreSQL schema.

Never changes the SQLite source; run before starting the production container.
"""
import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from psycopg import sql

from . import backup, postgres

# Schema declaration order is also foreign-key dependency order.
TABLES = (
    "rooms", "photos", "tenants", "leases", "agreement_documents", "room_registrations",
    "meters", "readings", "rate_sheets", "floor_rent_sheets", "agreement_fixed_fees",
    "configuration", "invoices", "payments", "settlements", "accounts",
    "telegram_account_pairings", "telegram_account_links", "telegram_staff_groups",
    "telegram_bot_settings", "telegram_room_records", "telegram_account_creation",
    "sessions", "reading_corrections", "move_in_bills", "staff_tasks", "task_notices",
    "meter_requests", "invoice_template", "expenses",
)


def migrate(source):
    if not postgres.enabled():
        raise ValueError("Set ROOMRENT_DATABASE_URL to a new database.")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as old:
        backup.verify(old)
        old.row_factory = sqlite3.Row
        old.execute("BEGIN")
        tables = {row[0] for row in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(TABLES) <= tables:
            raise ValueError("Update the source locally to the latest SQLite schema and create a fresh backup.")
        with postgres.database(write=True) as target:
            if target.conn.execute("SELECT to_regclass('rooms') AS existing").fetchone()["existing"]:
                raise ValueError("Target already contains RoomRent tables. Use a new database/schema.")
            for statement in Path(__file__).with_name("schema_postgres.sql").read_text().split(";"):
                if statement.strip():
                    target.conn.execute(statement)
            target.conn.execute("DELETE FROM configuration")
            target.conn.execute("DELETE FROM invoice_template")
            counts = {}
            for table in TABLES:
                # Login sessions/codes and unfinished chat flows are ephemeral.
                if table in ("sessions", "telegram_account_pairings", "telegram_room_records", "telegram_account_creation"):
                    continue
                rows = old.execute(f'SELECT * FROM "{table}"').fetchall()
                count = 0
                for original in rows:
                    row = dict(original)
                    if table == "photos" and row["kind"] == "meter":
                        continue
                    if table == "readings":
                        row["photo"] = None
                    if table == "reading_corrections":
                        row["old_photo"] = None
                    if table == "accounts":
                        row.update(recovery_hash=None, recovery_expires=None)
                    if table == "telegram_account_links":
                        row.update(code_hash=None, expires_at=None, last_requested=0)
                    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                        sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, row)),
                        sql.SQL(",").join(sql.Placeholder() for _ in row))
                    target.conn.execute(query, tuple(row.values()))
                    count += 1
                counts[table] = count
            for table in postgres.GENERATED:
                query = sql.SQL("SELECT setval(pg_get_serial_sequence(%s,'id'), "
                                "COALESCE(MAX(id),1), COUNT(*)>0) FROM {}").format(sql.Identifier(table))
                target.conn.execute(query, (table,))
            for table, expected in counts.items():
                got = target.conn.execute(sql.SQL("SELECT COUNT(*) AS n FROM {}").format(sql.Identifier(table))).fetchone()["n"]
                if got != expected:
                    raise ValueError("Row count mismatch: " + table)
            return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    for table, count in migrate(args.source).items():
        print(f"{table}: {count}")


if __name__ == "__main__":
    main()
