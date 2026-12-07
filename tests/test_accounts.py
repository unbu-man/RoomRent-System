import os
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from roomrent import tasks, telegram_recovery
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

    def test_owner_and_staff_setup_recovery_permissions_and_disabling(self):
        owner = self.enterContext(TestClient(app))
        staff = TestClient(app)
        new_owner = TestClient(app)
        self.addCleanup(staff.close)
        self.addCleanup(new_owner.close)
        owner_csrf = self.sign_in(owner, "owner", self.password)
        create = {"name": "Meter reader", "username": "MeTer.Reader", "role": "staff",
                  "current_password": self.password}
        self.assertEqual(owner.post("/api/accounts", headers=owner_csrf, json={
            **create, "current_password": "wrong",
        }).status_code, 422)
        response = owner.post("/api/accounts", headers=owner_csrf, json=create)
        self.assertEqual(response.status_code, 200, response.text)
        setup = response.json()
        rows = owner.get("/api/accounts").json()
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

        response = owner.post("/api/accounts", headers=owner_csrf, json={
            **create, "name": "Second owner", "username": "second.owner", "role": "owner",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.reset(new_owner, "second.owner", response.json()["code"], self.password)
        self.sign_in(new_owner, "second.owner", self.password)
        self.assertEqual(new_owner.get("/api/settings").status_code, 200)

        path = f"/api/accounts/{target['id']}/recovery-code"
        authorization = {"current_password": self.password}
        response = owner.post(path, headers=owner_csrf, json=authorization)
        self.assertEqual(response.status_code, 200, response.text)
        old_code = response.json()["code"]
        with database(write=True) as db:
            db.execute("UPDATE accounts SET recovery_expires=0 WHERE id=?", (target["id"],))
        self.reset(staff, "meter.reader", old_code, self.password, 422)
        response = owner.post(path, headers=owner_csrf, json=authorization)
        self.assertEqual(response.status_code, 200, response.text)
        new_password = secrets.token_urlsafe()
        self.reset(staff, "meter.reader", response.json()["code"], new_password)
        self.assertEqual(staff.get("/api/session").status_code, 401)
        self.sign_in(staff, "meter.reader", self.password, 401)
        self.sign_in(staff, "meter.reader", new_password)
        response = owner.put(f"/api/accounts/{target['id']}/status", headers=owner_csrf, json={
            **authorization, "active": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(staff.get("/api/session").status_code, 401)
        self.sign_in(staff, "meter.reader", new_password, 401)
        owner_id = owner.get("/api/session").json()["account_id"]
        response = owner.put(f"/api/accounts/{owner_id}/status", headers=owner_csrf, json={
            **authorization, "active": False,
        })
        self.assertEqual(response.status_code, 422, response.text)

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
            self.assertEqual(db.execute("SELECT code_hash FROM telegram_account_links").fetchone()[0], digest(code))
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

    def test_linked_owner_can_create_staff_and_owner_accounts_in_the_bot(self):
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
            for name, chat_id in (("owner", 12345), ("staff", 12346)):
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
        buttons = telegram.call_args.args[1]["reply_markup"]["keyboard"]
        self.assertEqual([entry["text"] for entry in buttons[1]], list(telegram_recovery.CREATE_BUTTONS))
        receive("/start", 12346)
        self.assertEqual(telegram.call_args.args[1]["reply_markup"]["keyboard"],
                         [[{"text": telegram_recovery.RECOVER_BUTTON}]])
        receive("Create owner account", 12346)
        self.assertIn("Only RoomRent owners", telegram.call_args.args[1]["text"])
        telegram.reset_mock()
        receive("rogue.staff No creation", 12346)
        receive("Create owner account", -98765, "group")
        telegram.assert_not_called()

        new_password = secrets.token_urlsafe()
        for role in ("staff", "owner"):
            handle = f"test.{role}"
            receive(f"Create {role} account")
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
            self.reset(client, handle, setup_code, new_password)
            self.sign_in(client, handle, new_password)
            self.assertEqual(client.get("/api/session").json()["role"], role)

        with database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM telegram_staff_groups").fetchone()[0], 0)
