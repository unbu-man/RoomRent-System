import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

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
