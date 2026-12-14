"""PostgreSQL adapter for the existing SQLite-oriented ledger.

Writes use one transaction-scoped advisory lock, preserving BEGIN IMMEDIATE
semantics (including sequential invoice numbering) across Cloud Run instances.
"""
import os
import re
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

WRITE_LOCK = 174025310
BOT_LOCK = 174025311
GENERATED = ("photos", "tenants", "leases", "meters", "readings", "invoices",
             "payments", "settlements", "accounts", "reading_corrections",
             "staff_tasks", "task_notices", "expenses")


def enabled():
    return bool(os.getenv("ROOMRENT_DATABASE_URL"))


def connect():
    return psycopg.connect(os.environ["ROOMRENT_DATABASE_URL"], row_factory=dict_row,
                           connect_timeout=10, prepare_threshold=None)


def translate(sql):
    # These are the only SQLite-specific constructs used in the ledger.
    sql = sql.replace("name COLLATE NOCASE", "LOWER(name)")
    sql = sql.replace("group_concat(room,', ')", "string_agg(room,', ' ORDER BY room)")
    sql = re.sub(r"\boffset\b", '"offset"', sql)  # reserved PostgreSQL keyword (column, not uppercase OFFSET)
    sql = sql.replace("r.invoice IS ?", "r.invoice IS NOT DISTINCT FROM ?")
    sql = sql.replace("? IS NULL", "?::text IS NULL")
    sql = sql.replace("json_extract(snapshot,'$.advance_credit.amount')",
                      "(snapshot::jsonb #>> '{advance_credit,amount}')::bigint")
    sql = sql.replace("json_each(i.snapshot,'$.lines') AS line",
                      "jsonb_array_elements(i.snapshot::jsonb -> 'lines') AS line(value)")
    for key in ("opening_reading", "closing_reading"):
        sql = sql.replace(f"json_extract(line.value,'$.{key}')", f"(line.value ->> '{key}')::bigint")
    sql = sql.replace("LIMIT ? OFFSET ?", "LIMIT NULLIF(?, -1) OFFSET ?")
    # PostgreSQL SUM(bigint) returns Decimal; ledger amounts must stay integers.
    sql = re.sub(r"SUM\(((?:s\.)?amount)\)", r"SUM(\1)::bigint", sql)
    sql = sql.replace("SUM((snapshot::jsonb #>> '{advance_credit,amount}')::bigint)",
                      "SUM((snapshot::jsonb #>> '{advance_credit,amount}')::bigint)::bigint")
    if re.match(r"\s*INSERT OR IGNORE INTO ", sql, re.I):
        sql = re.sub(r"INSERT OR IGNORE INTO ", "INSERT INTO ", sql, count=1, flags=re.I)
        sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    return sql.replace("?", "%s")


class Cursor:
    def __init__(self, cursor, lastrowid=None):
        self.cursor = cursor
        self.lastrowid = lastrowid

    @property
    def rowcount(self):
        return self.cursor.rowcount

    def fetchone(self):
        return self.cursor.fetchone()

    def fetchall(self):
        return self.cursor.fetchall()

    def __iter__(self):
        return iter(self.cursor)


class Connection:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, args=()):
        if sql.strip().upper() == "BEGIN":
            # database() already started the transaction.
            return None
        converted = translate(sql)
        generated = re.match(r"\s*INSERT(?: OR IGNORE)? INTO (\w+)\s*\(", sql, re.I)
        returning = generated and generated[1].lower() in GENERATED and "RETURNING" not in converted.upper()
        if returning:
            converted = converted.rstrip().rstrip(";") + " RETURNING id"
        # SQLite binds Python booleans as integers; the shared schema retains that convention.
        args = tuple(int(value) if isinstance(value, bool) else value for value in args)
        cursor = self.conn.execute(converted, args)
        row = cursor.fetchone() if returning else None
        return Cursor(cursor, row["id"] if row else None)

    def executemany(self, sql, args):
        with self.conn.cursor() as cursor:
            cursor.executemany(translate(sql), (tuple(int(value) if isinstance(value, bool) else value for value in row)
                                               for row in args))


@contextmanager
def database(write=False):
    with connect() as conn:
        if write:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (WRITE_LOCK,))
        else:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        yield Connection(conn)


def initialize():
    with database(write=True) as db:
        # No supplied values; split the checked-in static DDL into statements.
        for statement in Path(__file__).with_name("schema_postgres.sql").read_text().split(";"):
            if statement.strip():
                db.conn.execute(statement)
        db.executemany("INSERT OR IGNORE INTO rooms(id) VALUES (?)",
                       [(f"{i:03}",) for i in range(1, 22)])
        db.executemany("INSERT OR IGNORE INTO meters(room,kind,location) VALUES (?,?,'')",
                       [(f"{i:03}", kind) for i in range(1, 22) for kind in ("electricity", "water")])


@contextmanager
def bot_lock():
    # Transaction-level lock works with transaction-pooled PostgreSQL too.
    # A separate connection allows process_update() to commit ledger writes.
    with connect() as conn:
        result = conn.execute("SELECT pg_try_advisory_xact_lock(%s) AS locked", (BOT_LOCK,)).fetchone()
        yield result["locked"]
