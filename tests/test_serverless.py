"""Serverless regression tests. Set ROOMRENT_TEST_POSTGRES_URL for real PG tests.

The PostgreSQL tests create/drop a random, dedicated schema in the supplied
TEST database. Never point this variable at a production database.
"""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg import sql
from fastapi.testclient import TestClient

from roomrent import accounts, backup, migrate, postgres, serverless, tasks
from roomrent.app import app
from roomrent.store import database, initialize, save_photo, today

TOKEN = "12345678:" + "x" * 30
SECRET = "w" * 40
JOB = "j" * 40
BASE_ENV = {"ROOMRENT_OWNER_PASSWORD": "test-owner-password",
            "ROOMRENT_STAFF_PASSWORD": "test-staff-password",
            "ROOMRENT_TELEGRAM_TOKEN": TOKEN,
            "ROOMRENT_TELEGRAM_TASK_ALERTS": "0"}


class LocalInboxTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {**BASE_ENV, "ROOMRENT_DATABASE_URL": "",
                                                   "ROOMRENT_DB": str(Path(temp) / "test.sqlite3")}))
        initialize()

    def test_inbox_idempotence_and_retry(self):
        key = tasks.telegram_bot_key()
        update = {"update_id": 7, "message": {"text": "/record"}}
        self.assertTrue(serverless.enqueue(key, update))
        self.assertTrue(serverless.enqueue(key, update))
        self.assertFalse(serverless.enqueue(key, {"update_id": True}))
        with patch("roomrent.telegram_recovery.process_update", side_effect=RuntimeError):
            serverless.drain(key)
        with database() as db:
            self.assertEqual(db.execute("SELECT attempts FROM telegram_updates").fetchone()[0], 1)
        with patch("roomrent.telegram_recovery.process_update") as handle:
            serverless.drain(key)
            serverless.enqueue(key, update)
            serverless.drain(key)
            handle.assert_called_once_with(key, update)
        with database() as db:
            self.assertIsNone(db.execute("SELECT payload FROM telegram_updates").fetchone()[0])

    def test_cloud_cannot_start_with_sqlite(self):
        with patch.dict(os.environ, {"ROOMRENT_SERVERLESS": "1"}):
            with self.assertRaisesRegex(RuntimeError, "DATABASE_URL"):
                serverless.validate()


@unittest.skipUnless(os.getenv("ROOMRENT_TEST_POSTGRES_URL"), "No PostgreSQL test database configured")
class PostgresTests(unittest.TestCase):
    def setUp(self):
        self.root_url = os.environ["ROOMRENT_TEST_POSTGRES_URL"]
        self.schema = "rr_test_" + uuid4().hex
        with psycopg.connect(self.root_url, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.drop_schema)
        self.url = make_conninfo(self.root_url, options=f"-csearch_path={self.schema}")
        self.enterContext(patch.dict(os.environ, {**BASE_ENV, "ROOMRENT_DATABASE_URL": self.url,
                                                   "ROOMRENT_SERVERLESS": "1",
                                                   "ROOMRENT_SECURE_COOKIE": "1",
                                                   "ROOMRENT_WEBHOOK_SECRET": SECRET,
                                                   "ROOMRENT_JOB_SECRET": JOB}))

    def drop_schema(self):
        with psycopg.connect(self.root_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    def test_cloud_webhooks_permissions_and_records(self):
        with TestClient(app, base_url="https://testserver") as client:
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(client.get("/api/overview").status_code, 401)
            owner = client.post("/api/login", json={"username": "owner", "password": BASE_ENV["ROOMRENT_OWNER_PASSWORD"]})
            self.assertEqual(owner.status_code, 200, owner.text)
            self.assertEqual(client.get("/api/overview").status_code, 200)
            self.assertEqual(client.get("/api/accounts").status_code, 403)
            self.assertEqual(client.get("/api/accounting").status_code, 200)
            update = {"update_id": 5, "message": {"text": "/record"}}
            endpoint = "/api/telegram/webhook"
            headers = {"X-Telegram-Bot-Api-Secret-Token": SECRET}
            self.assertEqual(client.post(endpoint, json=update).status_code, 403)
            with patch("roomrent.telegram_recovery.process_update") as handle:
                self.assertEqual(client.post(endpoint, headers=headers, json=update).status_code, 200)
                self.assertEqual(client.post(endpoint, headers=headers, json=update).status_code, 200)
                handle.assert_called_once()
            self.assertEqual(client.post("/api/internal/tick", json={}).status_code, 403)
            self.assertEqual(client.post("/api/internal/tick", json={}, headers={"X-RoomRent-Job-Secret": JOB}).status_code, 200)
            with database() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM rooms").fetchone()["n"], 21)
                self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM meters").fetchone()["n"], 42)
                self.assertIsNone(db.execute("SELECT payload FROM telegram_updates").fetchone()["payload"])

    def test_migrate_and_restore_with_private_documents(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.sqlite3"
            with patch.dict(os.environ, {"ROOMRENT_DATABASE_URL": "", "ROOMRENT_DB": str(path)}):
                initialize()
                accounts.bootstrap()
                with database(write=True) as db:
                    identity = db.execute("INSERT INTO photos(kind,jpg) VALUES ('identity',?)", (b"private-id",)).lastrowid
                    meter_photo = db.execute("INSERT INTO photos(kind,jpg) VALUES ('meter',?)", (b"meter-image",)).lastrowid
                    qr = db.execute("INSERT INTO photos(kind,jpg) VALUES ('payment_qr',?)", (b"qr-image",)).lastrowid
                    tenant = db.execute("INSERT INTO tenants(name,phone,identity_photo) VALUES ('Test','0123',?)", (identity,)).lastrowid
                    lease = db.execute("INSERT INTO leases(room,tenant,state,booked_on) VALUES ('001',?,'reserved','2026-01-01')", (tenant,)).lastrowid
                    db.execute("INSERT INTO agreement_documents(lease,mime,content,uploaded_on) VALUES (?,'application/pdf',?,'2026-01-01')",
                               (lease, b"private-agreement"))
                    db.execute("UPDATE configuration SET payment_qr=? WHERE id=1", (qr,))
                    db.execute("INSERT INTO readings(meter,on_date,value,cumulative,purpose,photo,recorded_by,saved_at) "
                               "VALUES (1,'2026-01-01','123','123','daily',?,'staff','2026-01-01')", (meter_photo,))
                original = backup.create_backup(include_accounts=True)
            try:
                counts = migrate.migrate(original)
                self.assertEqual(counts["photos"], 2)
                self.assertEqual(counts["readings"], 1)
                with self.assertRaisesRegex(ValueError, "already"):
                    migrate.migrate(original)
                with database() as db:
                    self.assertEqual(db.execute("SELECT jpg FROM photos WHERE id=?", (identity,)).fetchone()["jpg"], b"private-id")
                    self.assertEqual(db.execute("SELECT content FROM agreement_documents").fetchone()["content"], b"private-agreement")
                    self.assertIsNone(db.execute("SELECT photo FROM readings").fetchone()["photo"])
                    self.assertEqual(db.execute("SELECT payment_qr FROM configuration").fetchone()["payment_qr"], qr)
                with database(write=True) as db:
                    self.assertIsNone(save_photo(db, "not stored", "meter"))
                    new = db.execute("INSERT INTO photos(kind,jpg) VALUES ('identity',?)", (b"new-id",)).lastrowid
                    self.assertGreater(new, qr)
                exported = backup.create_backup(include_accounts=True)
                try:
                    with sqlite3.connect(exported) as db:
                        backup.verify(db)
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM photos").fetchone()[0], 3)
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 2)
                finally:
                    exported.unlink()
                with sqlite3.connect(original) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM photos").fetchone()[0], 3)
            finally:
                original.unlink()
