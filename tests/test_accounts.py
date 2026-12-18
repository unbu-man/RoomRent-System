import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from roomrent import accounts, backup, tasks, telegram_meters, telegram_records, telegram_recovery
from roomrent.accounts import digest
from roomrent.app import app
from roomrent.store import database


class AccountWorkflows(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.password = secrets.token_urlsafe()
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_DB": str(Path(directory) / "accounts.sqlite3"),
            "ROOMRENT_OWNER_PASSWORD": self.password,
            "ROOMRENT_STAFF_PASSWORD": self.password,
            "ROOMRENT_TELEGRAM_TOKEN": "",
            "ROOMRENT_APP_URL": "",
            "ROOMRENT_SECURE_COOKIE": "0",
        }))

    def sign_in(self, client, username, password, expected=200):
        response = client.post("/api/login", json={"username": username, "password": password})
        self.assertEqual(response.status_code, expected, response.text)
        return {"X-CSRF-Token": response.json().get("csrf", "")}

    def reset(self, client, username, code, password, expected=200):
        response = client.post("/api/password/reset", json={
            "username": username, "code": code, "new_password": password, "confirm_password": password,
        })
        self.assertEqual(response.status_code, expected, response.text)

    def test_developer_manages_accounts_and_owners_and_staff_keep_property_permissions(self):
        owner = self.enterContext(TestClient(app))
        developer = TestClient(app)
        staff = TestClient(app)
        new_owner = TestClient(app)
        self.addCleanup(developer.close)
        self.addCleanup(staff.close)
        self.addCleanup(new_owner.close)
        owner_csrf = self.sign_in(owner, "owner", self.password)
        developer_password = secrets.token_urlsafe()
        with database(write=True) as db:
            accounts.setup_developer(db, "project.dev", developer_password)
        developer_csrf = self.sign_in(developer, "project.dev", developer_password)
        self.assertEqual(owner.get("/api/accounts").status_code, 403)
        self.assertEqual(owner.get("/api/session").json()["username"], "owner")
        for path in ("/api/overview", "/api/tasks", "/api/tenants", "/api/settings",
                     "/api/backup", "/api/monthly-readings", "/api/photos/1", "/api/meters/1/history"):
            self.assertEqual(developer.get(path).status_code, 403, path)
        self.assertEqual(developer.post("/api/readings", headers=developer_csrf, json={}).status_code, 403)
        create = {"name": "Meter reader", "username": "MeTer.Reader", "role": "staff",
                  "current_password": developer_password}
        self.assertEqual(owner.post("/api/accounts", headers=owner_csrf, json={
            **create, "current_password": self.password,
        }).status_code, 403)
        self.assertEqual(developer.post("/api/accounts", headers=developer_csrf, json={
            **create, "current_password": "wrong",
        }).status_code, 422)
        self.assertEqual(developer.post("/api/accounts", headers=developer_csrf, json={
            **create, "role": "developer",
        }).status_code, 422)
        response = developer.post("/api/accounts", headers=developer_csrf, json=create)
        self.assertEqual(response.status_code, 200, response.text)
        setup = response.json()
        rows = developer.get("/api/accounts").json()
        self.assertNotIn(setup["code"], str(rows))
        self.assertNotIn("password_hash", str(rows))
        target = next(account for account in rows if account["username"] == setup["username"])
        self.assertEqual(target["password_set"], 0)
        self.sign_in(staff, "meter.reader", self.password, 401)
        self.reset(staff, "meter.reader", setup["code"], self.password)
        self.reset(staff, "meter.reader", setup["code"], self.password, 422)
        staff_csrf = self.sign_in(staff, "meter.reader", self.password)
        self.assertEqual(staff.get("/api/accounts").status_code, 403)
        self.assertEqual(staff.get("/api/settings").status_code, 403)
        self.assertEqual(staff.post("/api/accounts", headers=staff_csrf, json=create).status_code, 403)

        response = developer.post("/api/accounts", headers=developer_csrf, json={
            **create, "name": "Second owner", "username": "second.owner", "role": "owner",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.reset(new_owner, "second.owner", response.json()["code"], self.password)
        self.sign_in(new_owner, "second.owner", self.password)
        self.assertEqual(new_owner.get("/api/settings").status_code, 200)

        path = f"/api/accounts/{target['id']}/recovery-code"
        authorization = {"current_password": developer_password}
        self.assertEqual(owner.post(path, headers=owner_csrf, json={"current_password": self.password}).status_code, 403)
        self.assertEqual(owner.put(f"/api/accounts/{target['id']}/status", headers=owner_csrf, json={
            "current_password": self.password, "active": False,
        }).status_code, 403)
        response = developer.post(path, headers=developer_csrf, json=authorization)
        self.assertEqual(response.status_code, 200, response.text)
        old_code = response.json()["code"]
        with database(write=True) as db:
            db.execute("UPDATE accounts SET recovery_expires=0 WHERE id=?", (target["id"],))
        self.reset(staff, "meter.reader", old_code, self.password, 422)
        response = developer.post(path, headers=developer_csrf, json=authorization)
        self.assertEqual(response.status_code, 200, response.text)
        new_password = secrets.token_urlsafe()
        self.reset(staff, "meter.reader", response.json()["code"], new_password)
        self.assertEqual(staff.get("/api/session").status_code, 401)
        self.sign_in(staff, "meter.reader", self.password, 401)
        self.sign_in(staff, "meter.reader", new_password)
        response = developer.put(f"/api/accounts/{target['id']}/status", headers=developer_csrf, json={
            **authorization, "active": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(staff.get("/api/session").status_code, 401)
        self.sign_in(staff, "meter.reader", new_password, 401)
        developer_id = developer.get("/api/session").json()["account_id"]
        response = developer.put(f"/api/accounts/{developer_id}/status", headers=developer_csrf, json={
            **authorization, "active": False,
        })
        self.assertEqual(response.status_code, 422, response.text)
        response = owner.get("/api/backup")
        self.assertEqual(response.status_code, 200, response.text[:200] if response.status_code != 200 else "")
        path = Path(os.environ["ROOMRENT_DB"]).with_name("property-backup.sqlite3")
        path.write_bytes(response.content)
        backup.restore(path)
        with sqlite3.connect(path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM accounts").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM telegram_account_links").fetchone()[0], 0)
        self.assertNotIn(b"project.dev", response.content)

    def test_developer_migration_preserves_existing_accounts_and_links(self):
        schema = (Path(__file__).resolve().parents[1] / "roomrent" / "schema.sql").read_text()
        schema = schema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "INTEGER PRIMARY KEY")
        with database() as db:
            db.executescript(schema.replace("('owner', 'staff', 'developer')", "('owner', 'staff')", 1))
        accounts.bootstrap()
        old_session = secrets.token_urlsafe()
        with database(write=True) as db:
            account_id = db.execute("SELECT id FROM accounts WHERE username='owner'").fetchone()["id"]
            db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) VALUES (?, 'configured', 12345)",
                       (account_id,))
            db.execute("INSERT INTO sessions(token,role,csrf,expires_at,account_id) VALUES (?,?,?,?,?)",
                       (digest(old_session), "owner", "old-csrf", int(time.time()) + 60, account_id))
        client = self.enterContext(TestClient(app))
        client.cookies.set("roomrent_session", old_session)
        self.assertEqual(client.get("/api/session").json()["account_id"], account_id)
        with database(write=True) as db:
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
            self.assertEqual(db.execute("SELECT account_id FROM telegram_account_links").fetchone()["account_id"], account_id)
            accounts.setup_developer(db, "developer", self.password)
            with self.assertRaisesRegex(accounts.FormError, "already exists"):
                accounts.setup_developer(db, "other.developer", self.password)
        self.sign_in(client, "developer", self.password)
        self.assertEqual(client.get("/api/accounts").status_code, 200)

    def test_delete_account_removes_sign_in_access_and_preserves_property_history(self):
        schema = (Path(__file__).resolve().parents[1] / "roomrent" / "schema.sql").read_text()
        with database() as db:
            db.executescript(schema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "INTEGER PRIMARY KEY"))
        developer = self.enterContext(TestClient(app))
        owner = TestClient(app)
        staff = TestClient(app)
        self.addCleanup(owner.close)
        self.addCleanup(staff.close)
        with database(write=True) as db:
            accounts.setup_developer(db, "developer", self.password)
        developer_csrf = self.sign_in(developer, "developer", self.password)
        owner_csrf = self.sign_in(owner, "owner", self.password)
        handle = "temporary.staff"
        details = {"username": handle, "name": "Temporary Staff", "role": "staff", "current_password": self.password}
        setup = developer.post("/api/accounts", headers=developer_csrf, json=details)
        self.assertEqual(setup.status_code, 200, setup.text)
        self.reset(staff, handle, setup.json()["code"], self.password)
        staff_csrf = self.sign_in(staff, handle, self.password)
        account_id = staff.get("/api/session").json()["account_id"]
        path = f"/api/accounts/{account_id}"
        confirmation = {"username": handle, "current_password": self.password}

        with database(write=True) as db:
            old_code = accounts.issue_code(db, account_id, accounts.RESET_SECONDS)["code"]
            db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) VALUES (?, 'configured', 12345)",
                       (account_id,))
            db.execute("""
                INSERT INTO telegram_account_pairings(account_id,bot_key,token_hash,expires_at)
                VALUES (?, 'configured', 'test-token', ?)
            """, (account_id, int(time.time()) + 60))
            db.execute("""
                INSERT INTO readings(meter,on_date,value,cumulative,purpose,recorded_by,saved_at)
                VALUES (1,'2025-01-01','20','20','daily',?,'2025-01-01T00:00:00+00:00')
            """, (handle,))
        self.assertEqual(owner.request("DELETE", path, headers=owner_csrf, json=confirmation).status_code, 403)
        self.assertEqual(staff.request("DELETE", path, headers=staff_csrf, json=confirmation).status_code, 403)
        self.assertEqual(developer.request("DELETE", path, headers=developer_csrf, json={
            **confirmation, "username": "wrong.user",
        }).status_code, 422)
        self.assertEqual(developer.request("DELETE", path, headers=developer_csrf, json={
            **confirmation, "current_password": "wrong passphrase",
        }).status_code, 422)
        own_id = developer.get("/api/session").json()["account_id"]
        self.assertEqual(developer.request("DELETE", f"/api/accounts/{own_id}", headers=developer_csrf, json={
            **confirmation, "username": "developer",
        }).status_code, 422)

        result = developer.request("DELETE", path, headers=developer_csrf, json=confirmation)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(staff.get("/api/session").status_code, 401)
        self.sign_in(staff, handle, self.password, 401)
        self.reset(staff, handle, old_code, self.password, 422)
        with database() as db:
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
            self.assertIsNone(db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone())
            self.assertIsNone(db.execute("SELECT account_id FROM telegram_account_links WHERE account_id=?", (account_id,)).fetchone())
            self.assertIsNone(db.execute("SELECT account_id FROM telegram_account_pairings WHERE account_id=?", (account_id,)).fetchone())
            self.assertEqual(db.execute("SELECT recorded_by FROM readings WHERE meter=1").fetchone()["recorded_by"], handle)

        result = developer.post("/api/accounts", headers=developer_csrf, json={**details, "role": "owner"})
        self.assertEqual(result.status_code, 200, result.text)
        new_account = next(row for row in developer.get("/api/accounts").json() if row["username"] == handle)
        self.assertGreater(new_account["id"], account_id)
        self.assertEqual(developer.request("DELETE", path, headers=developer_csrf, json=confirmation).status_code, 422)
        new_path = f"/api/accounts/{new_account['id']}"
        self.assertEqual(developer.request("DELETE", new_path, headers=developer_csrf, json=confirmation).status_code, 200)

    def test_existing_database_migrates_and_owner_can_recover_using_saved_code_or_cli(self):
        legacy_cookie = secrets.token_urlsafe()
        with database(write=True) as db:
            db.execute("CREATE TABLE sessions(token TEXT PRIMARY KEY, role TEXT, csrf TEXT, expires_at INTEGER)")
            db.execute("INSERT INTO sessions VALUES (?, 'owner', 'legacy-csrf', 4000000000)", (digest(legacy_cookie),))
        with TestClient(app) as client:
            client.cookies.set("roomrent_session", legacy_cookie)
            self.assertEqual(client.get("/api/session").status_code, 401)
            csrf = self.sign_in(client, "owner", self.password)
            response = client.post("/api/account/recovery-code", headers=csrf, json={"current_password": self.password})
            self.assertEqual(response.status_code, 200, response.text)
            saved = response.json()["code"]
        new_password = secrets.token_urlsafe()
        with patch.dict(os.environ, {"ROOMRENT_OWNER_PASSWORD": "", "ROOMRENT_STAFF_PASSWORD": ""}), TestClient(app) as client:
            self.reset(client, "owner", saved, new_password)
            self.sign_in(client, "owner", self.password, 401)
            csrf = self.sign_in(client, "owner", new_password)
            final_password = secrets.token_urlsafe()
            response = client.post("/api/account/password", headers=csrf, json={
                "current_password": new_password, "new_password": final_password, "confirm_password": final_password,
            })
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(client.get("/api/session").status_code, 401)
            recovery = subprocess.check_output(
                [sys.executable, "-m", "roomrent.accounts", "recovery-code", "owner"], text=True,
            ).strip().rsplit(" ", 1)[-1]
            self.reset(client, "owner", recovery, self.password)
            self.sign_in(client, "owner", self.password)
            self.sign_in(client, "staff", self.password)

    def test_telegram_meter_scan_replies_to_the_photo_without_saving(self):
        client = self.enterContext(TestClient(app))
        self.sign_in(client, "staff", self.password)
        self.enterContext(patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": "12345678:" + "x" * 30}))
        telegram = self.enterContext(patch.object(tasks, "telegram_call"))
        download = self.enterContext(patch.object(telegram_meters, "fetch_photo", return_value="meter photo"))
        ocr = self.enterContext(patch.object(telegram_meters.media, "ocr", return_value={
            "confident": True, "suggestions": ["0056"],
        }))
        bot_key = tasks.telegram_bot_key()
        chat_id = 12345

        def receive(**fields):
            telegram_recovery.process_update(bot_key, {"message": {
                "chat": {"id": chat_id, "type": "private"}, "from": {"id": chat_id},
                "date": int(time.time()), **fields,
            }})

        photo = [{"file_id": "thumb", "width": 90, "height": 90}, {"file_id": "largest", "width": 960, "height": 1280}]
        receive(message_id=12, photo=photo, caption="/scan 003 water")
        download.assert_not_called()
        telegram.assert_not_called()
        with database(write=True) as db:
            db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) "
                       "SELECT id,?,? FROM accounts WHERE username='staff'", (bot_key, chat_id))
        receive(text="/scan 3 water")
        prompt = telegram.call_args.args[1]
        self.assertTrue(prompt["text"].startswith("Room 003 · Water\n"))
        self.assertEqual(prompt["reply_markup"], {"force_reply": True})
        receive(message_id=13, photo=photo, reply_to_message={
            "text": prompt["text"], "from": {"id": 12345678, "is_bot": True},
        })
        download.assert_called_once_with("largest")
        ocr.assert_called_once_with("meter photo", "meter", find_window=True, meter_kind="water")
        self.assertEqual(telegram.call_args.args, ("sendMessage", {
            "chat_id": chat_id, "text": "0056", "reply_parameters": {"message_id": 13},
        }))
        ocr.return_value = {"confident": False, "suggestions": ["00597"]}
        receive(message_id=14, photo=photo, caption="/scan 003 electricity")
        self.assertIn("could not read the digits clearly", telegram.call_args.args[1]["text"])
        with database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM readings").fetchone()["n"], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM photos").fetchone()["n"], 0)

    def test_developer_bot_recovers_existing_owner_even_if_owner_has_no_telegram_link(self):
        client = self.enterContext(TestClient(app))
        self.sign_in(client, "owner", self.password)
        self.enterContext(patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": "12345678:" + "x" * 30}))
        telegram = self.enterContext(patch.object(tasks, "telegram_call"))
        bot_key = tasks.telegram_bot_key()
        with database(write=True) as db:
            accounts.setup_developer(db, "developer", self.password)
            for handle, chat_id in (("developer", 12345), ("staff", 12346)):
                db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) "
                           "SELECT id,?,? FROM accounts WHERE username=?", (bot_key, chat_id, handle))

        def recover(text, chat_id=12345):
            telegram_recovery.process_update(bot_key, {"message": {
                "chat": {"id": chat_id, "type": "private"}, "from": {"id": chat_id},
                "date": int(time.time()), "text": text,
            }})
            return telegram.call_args.args[1]

        self.assertIn("Choose an active Owner or Staff account", recover("/recover developer")["text"])
        self.assertIn("only the RoomRent account linked", recover("/recover owner", 12346)["text"])
        self.assertIn("no linked RoomRent account", recover("/recover owner", 12347)["text"])
        telegram.side_effect = tasks.TelegramError("Failed to deliver message.")
        failed = recover("/recover owner")["text"].splitlines()[3]
        new_password = secrets.token_urlsafe()
        self.reset(client, "owner", failed, new_password, 422)
        telegram.side_effect = None
        payload = recover("/recover owner")
        self.assertTrue(payload["protect_content"])
        self.assertIn("RoomRent username: owner", payload["text"])
        code = payload["text"].splitlines()[3]
        self.assertEqual(payload["reply_markup"]["inline_keyboard"], [
            [{"text": "Copy recovery code", "copy_text": {"text": code}}],
        ])
        self.reset(client, "staff", code, new_password, 422)
        self.reset(client, "owner", code, new_password)
        self.reset(client, "owner", code, new_password, 422)
        self.sign_in(client, "owner", new_password)

    def test_telegram_recovery_is_private_single_use_and_unlink_revokes_codes(self):
        client = self.enterContext(TestClient(app))
        csrf = self.sign_in(client, "owner", self.password)
        self.enterContext(patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": "12345678:" + "x" * 30}))
        telegram = self.enterContext(patch.object(tasks, "telegram_call", return_value={"username": "RoomRentTestBot"}))
        self.assertEqual(client.get("/api/account/telegram").json(), {"available": True, "linked": False})
        self.assertEqual(client.post("/api/account/telegram/link", json={
            "current_password": self.password,
        }).status_code, 403)
        link = client.post("/api/account/telegram/link", headers=csrf, json={"current_password": self.password})
        self.assertEqual(link.status_code, 200, link.text)
        self.assertTrue(link.json()["link"].startswith("https://t.me/RoomRentTestBot?start=rr_"))
        command = "/start " + link.json()["link"].split("start=", 1)[1]
        bot_key = tasks.telegram_bot_key()

        def receive(text, chat_id=12345, kind="private", sender=12345):
            telegram_recovery.process_update(bot_key, {"message": {
                "chat": {"id": chat_id, "type": kind}, "from": {"id": sender},
                "date": int(time.time()), "text": text,
            }})

        telegram.reset_mock()
        receive(command, -45678, "supergroup")
        receive(command, 12345, sender=12346)
        telegram.assert_not_called()
        self.assertFalse(client.get("/api/account/telegram").json()["linked"])
        receive(command)
        self.assertTrue(client.get("/api/account/telegram").json()["linked"])
        self.assertEqual(telegram.call_args.args[1]["reply_markup"]["keyboard"][0][0]["text"],
                         telegram_recovery.RECOVER_BUTTON)
        telegram.reset_mock()
        receive("/recover", -45678, "supergroup")
        telegram.assert_not_called()
        receive("/recover", 12346, sender=12346)
        self.assertIn("Link Telegram", telegram.call_args.args[1]["text"])
        telegram.reset_mock()
        receive(telegram_recovery.RECOVER_BUTTON)
        method, payload = telegram.call_args.args
        self.assertEqual((method, payload["chat_id"]), ("sendMessage", 12345))
        code = payload["text"].splitlines()[3]
        receive("/recover")
        self.assertIn("previous RoomRent code", telegram.call_args.args[1]["text"])
        with database() as db:
            self.assertEqual(db.execute("SELECT code_hash FROM telegram_account_links").fetchone()["code_hash"], digest(code))
        new_password = secrets.token_urlsafe()
        self.reset(client, "staff", code, new_password, 422)
        self.reset(client, "owner", code, new_password)
        self.assertEqual(client.get("/api/session").status_code, 401)
        self.reset(client, "owner", code, new_password, 422)
        csrf = self.sign_in(client, "owner", new_password)

        with database(write=True) as db:
            db.execute("UPDATE telegram_account_links SET last_requested=0")
        receive("/recover")
        code = telegram.call_args.args[1]["text"].splitlines()[3]
        response = client.post("/api/account/telegram/unlink", headers=csrf, json={"current_password": new_password})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(client.get("/api/account/telegram").json()["linked"])
        self.reset(client, "owner", code, self.password, 422)

    def test_linked_developer_can_change_password_link_address_from_telegram(self):
        self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": "12345678:" + "x" * 30, "ROOMRENT_APP_URL": "http://172.20.10.2:8000",
        }))
        bot_key = tasks.telegram_bot_key()
        telegram = self.enterContext(patch.object(tasks, "telegram_call"))
        with database(write=True) as db:
            accounts.setup_developer(db, "developer", self.password)
            for username, chat_id in (("developer", 12345), ("owner", 12346)):
                db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) "
                           "SELECT id,?,? FROM accounts WHERE username=?", (bot_key, chat_id, username))

        def receive(text, chat_id=12345):
            telegram_recovery.process_update(bot_key, {"message": {
                "chat": {"id": chat_id, "type": "private"}, "from": {"id": chat_id},
                "date": int(time.time()), "text": text,
            }})
            return telegram.call_args.args[1]

        new_origin = "http://192.168.100.75:8000"
        self.assertIn("Only the linked RoomRent Developer", receive(f"/boturl {new_origin}", 12346)["text"])
        self.assertIn("local RoomRent address", receive("/boturl https://example.org")["text"])
        self.assertIn("172.20.10.2:8000", receive("/boturl")["text"])
        self.assertIn(new_origin, receive(f"/boturl {new_origin}/")["text"])
        recovered = receive("/recover owner")
        link = recovered["reply_markup"]["inline_keyboard"][0][0]["url"]
        self.assertTrue(link.startswith(new_origin + "/#set-password?"))
        self.assertIn(new_origin, recovered["text"])
        self.assertNotIn("172.20.10.2", recovered["text"])
        telegram.side_effect = [tasks.TelegramError("Button rejected", status_code=400), {}]
        fallback = receive("/recover owner")
        self.assertEqual(fallback["reply_markup"]["inline_keyboard"], [[{
            "text": "Copy recovery code", "copy_text": {"text": fallback["text"].splitlines()[3]},
        }]])
        self.assertIn(new_origin, fallback["text"])
        self.assertIn("Password recovery code", fallback["text"])
        telegram.side_effect = [tasks.TelegramError("Button rejected", status_code=400)] * 2 + [{}]
        fallback = receive("/recover owner")
        self.assertNotIn("reply_markup", fallback)
        self.assertTrue(fallback["protect_content"])
        telegram.side_effect = None
        self.assertIn("172.20.10.2:8000", receive("/boturl default")["text"])

    def test_telegram_invite_and_recovery_open_the_same_password_form(self):
        client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": "12345678:" + "x" * 30,
            "ROOMRENT_APP_URL": "http://172.20.10.2:8000",
        }))
        bot_key = tasks.telegram_bot_key()
        telegram = self.enterContext(patch.object(tasks, "telegram_call", return_value={"username": "RoomRentTestBot"}))
        with database(write=True) as db:
            accounts.setup_developer(db, "developer", self.password)
            db.execute("""
                INSERT INTO telegram_account_links(account_id,bot_key,chat_id)
                SELECT id,?,12345 FROM accounts WHERE username='developer'
            """, (bot_key,))

        def receive(text, chat_id, kind="private"):
            telegram.reset_mock()
            telegram_recovery.process_update(bot_key, {"message": {
                "chat": {"id": chat_id, "type": kind}, "from": {"id": abs(chat_id)},
                "date": int(time.time()), "text": text,
            }})
            calls = [call.args[1] for call in telegram.call_args_list if call.args[0] == "sendMessage"]
            return calls[-1] if calls else None

        def check_form(payload, button_title, *, setup=False):
            button = payload["reply_markup"]["inline_keyboard"][0][0]
            self.assertTrue(payload["protect_content"])
            self.assertEqual(button["text"], button_title)
            url = urlsplit(button["url"])
            self.assertEqual((url.scheme, url.netloc, url.path, url.query), ("http", "172.20.10.2:8000", "/", ""))
            route, _, params = url.fragment.partition("?")
            self.assertEqual(route, "set-password")
            code = payload["text"].splitlines()[3]
            copy_label = "Copy setup code" if setup else "Copy recovery code"
            self.assertEqual(payload["reply_markup"]["inline_keyboard"][1], [
                {"text": copy_label, "copy_text": {"text": code}},
            ])
            expected = {"username": ["new.staff"], "code": [code]}
            if setup:
                expected["setup"] = ["1"]
            self.assertEqual(parse_qs(params), expected)
            self.assertIn("choose and confirm your password", payload["text"])
            return code

        receive("Create staff account", 12345)
        receive("new.staff Meter Reader", 12345)
        created = receive("Confirm account", 12345)
        invite_code = created["text"].splitlines()[4]
        command = "/start setup_" + invite_code
        self.assertIn("https://t.me/RoomRentTestBot?start=setup_" + invite_code, created["text"])
        self.assertIn("choose and confirm their first password", created["text"])
        self.assertIsNone(receive(command, -9876, "supergroup"))
        self.assertIn("already linked", receive(command, 12345)["text"])
        setup_code = check_form(receive(command, 12346), "Set RoomRent password", setup=True)
        pending_help = receive("/help", 12346)
        self.assertIn("Continue setting up", pending_help["text"])
        self.assertNotIn(setup_code, pending_help["text"])
        self.assertIn("already used", receive(command, 12347)["text"])
        self.assertIn("Finish setting", receive("/users", 12346)["text"])
        self.reset(client, "new.staff", invite_code, self.password, 422)

        first_password = secrets.token_urlsafe()
        self.reset(client, "new.staff", setup_code, first_password)
        self.reset(client, "new.staff", setup_code, self.password, 422)
        self.sign_in(client, "new.staff", first_password)
        self.assertEqual(client.get("/api/account/telegram").json(), {"available": True, "linked": True})
        start = receive("/start", 12346)
        self.assertIn("Reset a forgotten password", start["text"])
        self.assertIn("tap Recover RoomRent password", start["text"])
        self.assertEqual(receive("/help", 12346)["text"], start["text"])
        recovery_code = check_form(receive("Recover RoomRent password", 12346), "Reset RoomRent password")
        self.reset(client, "new.staff", recovery_code, self.password)
        self.assertEqual(client.get("/api/session").status_code, 401)
        self.sign_in(client, "new.staff", first_password, 401)
        self.sign_in(client, "new.staff", self.password)

    def test_reissuing_pending_setup_code_revokes_the_previous_telegram_claim(self):
        client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": "12345678:" + "x" * 30}))
        bot_key = tasks.telegram_bot_key()
        now = int(time.time())
        with database(write=True) as db:
            result = accounts.create_account(db, {"username": "pending.staff", "name": "Pending", "role": "staff"})
            account_id = db.execute("SELECT id FROM accounts WHERE username='pending.staff'").fetchone()["id"]
            text, _, _ = telegram_recovery.private_reply(db, bot_key, 12345, "/setup " + result["code"], now)
            self.assertIn("Password setup code", text)
            stale_code = text.splitlines()[3]
            new_invite = accounts.issue_code(db, account_id, accounts.RESET_SECONDS)["code"]
            self.assertIsNone(telegram_recovery.linked_account(db, bot_key, 12345))
            text, _, _ = telegram_recovery.private_reply(db, bot_key, 12346, "/setup " + new_invite, now)
            self.assertIn("Password setup code", text)
            setup_code = text.splitlines()[3]
        self.reset(client, "pending.staff", stale_code, self.password, 422)
        self.reset(client, "pending.staff", setup_code, self.password)
        self.sign_in(client, "pending.staff", self.password)

    def test_bot_replies_to_start_before_any_account_is_linked(self):
        self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": "12345678:" + "x" * 30}))
        bot_key = tasks.telegram_bot_key()
        update = {"update_id": 10, "message": {
            "chat": {"id": 12345, "type": "private"}, "from": {"id": 12345},
            "date": int(time.time()), "text": "/start",
        }}
        with patch.object(tasks, "telegram_call", side_effect=[[update], {}]) as telegram:
            self.assertEqual(telegram_recovery.poll(bot_key, None), (11, True))
            self.assertIn("callback_query", telegram.call_args_list[0].args[1]["allowed_updates"])
        method, payload = telegram.call_args.args
        self.assertEqual((method, payload["chat_id"]), ("sendMessage", 12345))
        self.assertIn("Link Telegram", payload["text"])
        self.assertIn("/setup CODE", payload["text"])
        self.assertIn("Tap Set RoomRent password", payload["text"])
        self.assertNotIn("reply_markup", payload)
        for command in ("/help", "/setup", "/setup CODE"):
            with database() as db:
                reply, code_hash, _ = telegram_recovery.private_reply(db, bot_key, 12345, command, int(time.time()))
            self.assertIn("Replace CODE with the code you received", reply)
            self.assertIsNone(code_hash)

    def test_telegram_delete_requires_private_developer_and_current_confirmation(self):
        client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": "12345678:" + secrets.token_urlsafe(24)}))
        call = self.enterContext(patch.object(tasks, "telegram_call"))
        key = tasks.telegram_bot_key()
        dev, staff, owner = 5001, 5002, 5003
        with database(write=True) as db:
            accounts.setup_developer(db, "developer", self.password)
            for name, chat in (("developer", dev), ("staff", staff), ("owner", owner)):
                db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) "
                           "SELECT id,?,? FROM accounts WHERE username=?", (key, chat, name))
        self.sign_in(client, "staff", self.password)

        def receive(text, user=dev, kind="private"):
            call.reset_mock()
            telegram_recovery.process_update(key, {"message": {
                "chat": {"type": kind, "id": user}, "from": {"id": abs(user)},
                "date": int(time.time()), "text": text,
            }})
            return call.call_args.args[1] if call.called else None

        def prompt():
            payload = receive("/delete staff")
            self.assertIn("staff", payload["text"])
            return [button["callback_data"] for button in payload["reply_markup"]["inline_keyboard"][0]]

        def tap(data, user=dev, kind="private"):
            telegram_recovery.process_update(key, {"callback_query": {
                "id": "query", "data": data, "from": {"id": user},
                "message": {"message_id": 40, "chat": {"type": kind, "id": user}},
            }})

        def exists():
            with database() as db:
                return db.execute("SELECT id FROM accounts WHERE username='staff'").fetchone() is not None

        self.assertIsNone(receive("/delete staff", -90001, "group"))
        self.assertIsNone(receive("/create staff", -90001, "group"))
        self.assertIn("Only the RoomRent Developer", receive("/create owner", staff)["text"])
        self.assertIn("New staff account", receive("/create staff")["text"])
        receive("/cancel")
        self.assertIn("New owner account", receive("/create owner")["text"])
        receive("/cancel")
        for user in (owner, staff):
            self.assertIn("Only the RoomRent Developer", receive("/delete staff", user)["text"])
        self.assertNotIn("inline_keyboard", receive("/delete developer")["reply_markup"])
        self.assertIn("/delete", receive("🗑 លុបគណនី")["text"])
        confirm, cancel = prompt()
        tap(confirm, staff)
        tap(confirm, owner)
        tap(confirm, dev, "group")
        tap(cancel)
        tap(confirm)
        self.assertTrue(exists())
        expired, _ = prompt()
        with database(write=True) as db:
            db.execute("UPDATE telegram_account_deletion SET expires_at=1")
        tap(expired)
        self.assertTrue(exists())
        old, _ = prompt()
        current, _ = prompt()
        tap(old)
        self.assertTrue(exists())
        tap(current)
        self.assertFalse(exists())
        self.assertNotEqual(client.get("/api/session").json().get("role"), "staff")
        with database(write=True) as db:
            self.assertIsNone(db.execute("SELECT * FROM telegram_account_links WHERE chat_id=?", (staff,)).fetchone())
            accounts.create_account(db, {"username": "staff", "role": "staff", "name": "Replacement"})
        tap(current)
        self.assertTrue(exists())

    def test_only_the_linked_developer_can_manage_accounts_in_the_bot(self):
        client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": "12345678:" + "x" * 30,
            "ROOMRENT_TELEGRAM_CHAT_ID": "-900001",
            "ROOMRENT_TELEGRAM_TASK_ALERTS": "0",
        }))
        self.assertIsNotNone(tasks.bot_token())
        self.assertEqual(tasks.telegram_target(), "")
        telegram = self.enterContext(patch.object(tasks, "telegram_call"))
        bot_key = tasks.telegram_bot_key()
        with database(write=True) as db:
            accounts.setup_developer(db, "developer", self.password)
            for name, chat_id in (("developer", 12345), ("staff", 12346), ("owner", 12347)):
                db.execute("""
                    INSERT INTO telegram_account_links (account_id,bot_key,chat_id)
                    SELECT id,?,? FROM accounts WHERE username=?
                """, (bot_key, chat_id, name))

        def receive(text, chat_id=12345, kind="private"):
            telegram_recovery.process_update(bot_key, {"message": {
                "chat": {"id": chat_id, "type": kind}, "from": {"id": abs(chat_id)},
                "date": int(time.time()), "text": text,
            }})

        receive("/start")
        self.assertIn("Create an Owner or Staff account", telegram.call_args.args[1]["text"])
        buttons = telegram.call_args.args[1]["reply_markup"]["keyboard"]
        self.assertEqual([entry["text"] for entry in buttons[0]], list(telegram_recovery.CREATE_BUTTONS))
        self.assertEqual(buttons[1], [{"text": "Show users"}, {"text": "Account count"}])
        self.assertEqual(buttons[2], [{"text": telegram_recovery.RECOVER_BUTTON}])
        receive("Show users")
        self.assertIn("developer · Developer · Active", telegram.call_args.args[1]["text"])
        receive("Account count")
        self.assertEqual(telegram.call_args.args[1]["text"],
                         "RoomRent accounts: 3\nDeveloper: 1\nOwner: 1\nStaff: 1\n\nActive: 3\nSetup pending: 0\nDisabled: 0")
        receive("/recover")
        self.assertIn("/recover owner", telegram.call_args.args[1]["text"])
        self.assertIn("RoomRent server terminal", telegram.call_args.args[1]["text"])
        with database() as db:
            self.assertIsNone(db.execute("SELECT code_hash FROM telegram_account_links WHERE chat_id=12345").fetchone()["code_hash"])
        for chat_id in (12346, 12347):
            receive("/start", chat_id)
            self.assertEqual(telegram.call_args.args[1]["reply_markup"]["keyboard"],
                             [[{"text": telegram_recovery.RECOVER_BUTTON}], [{"text": telegram_records.RECORD_BUTTON}],
                              [{"text": telegram_meters.SCAN_BUTTON}]])
            receive("Create owner account", chat_id)
            self.assertIn("Only the RoomRent Developer", telegram.call_args.args[1]["text"])
            receive("/count", chat_id)
            self.assertEqual(telegram.call_args.args[1]["text"], "Only the RoomRent Developer can view account counts.")
            receive("/users", chat_id)
            self.assertEqual(telegram.call_args.args[1]["text"], "Only the RoomRent Developer can view the user list.")
        telegram.reset_mock()
        receive("rogue.staff No creation", 12346)
        receive("Create owner account", -98765, "group")
        receive("/count", -98765, "group")
        receive("/users", -98765, "group")
        telegram.assert_not_called()

        new_password = secrets.token_urlsafe()
        for role in ("staff", "owner"):
            handle = f"test.{role}"
            receive(f"Create {role} account")
            receive("/help")
            self.assertIn("Confirm account", telegram.call_args.args[1]["text"])
            receive(handle)
            self.assertIn("Send both", telegram.call_args.args[1]["text"])
            receive(f"{handle} A Test User")
            self.assertIn(f"Create {role} account", telegram.call_args.args[1]["text"])
            self.sign_in(client, handle, new_password, 401)
            receive(telegram_recovery.CONFIRM_BUTTON)
            method, payload = telegram.call_args.args
            self.assertEqual((method, payload["chat_id"]), ("sendMessage", 12345))
            self.assertIn(f"{role} account created", payload["text"])
            setup_code = payload["text"].splitlines()[4]
            receive("/count")
            self.assertIn("Setup pending: 1", telegram.call_args.args[1]["text"])
            receive("/users")
            self.assertIn(f"{handle} · {role.title()} · Setup pending", telegram.call_args.args[1]["text"])
            self.assertNotIn(setup_code, telegram.call_args.args[1]["text"])
            self.assertNotIn("A Test User", telegram.call_args.args[1]["text"])
            self.reset(client, handle, setup_code, new_password)
            self.sign_in(client, handle, new_password)
            self.assertEqual(client.get("/api/session").json()["role"], role)

        with database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM accounts").fetchone()["n"], 5)
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM telegram_staff_groups").fetchone()["n"], 0)
        receive("/count")
        self.assertEqual(telegram.call_args.args[1]["text"],
                         "RoomRent accounts: 5\nDeveloper: 1\nOwner: 2\nStaff: 2\n\nActive: 5\nSetup pending: 0\nDisabled: 0")
        with database(write=True) as db:
            for number in range(7):
                accounts.create_account(db, {"username": f"zz.staff{number}", "name": f"ZZ Test {number}", "role": "staff"})
        receive("/users")
        self.assertIn("Next page · send /users 2", telegram.call_args.args[1]["text"])
        self.assertNotIn("zz.staff6", telegram.call_args.args[1]["text"])
        receive("/users 2")
        self.assertIn("zz.staff6 · Staff · Setup pending", telegram.call_args.args[1]["text"])
