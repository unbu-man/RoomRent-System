import asyncio
import base64
import io
import json
import os
import secrets
import shutil
import ssl
import sqlite3
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont

from roomrent import backup, business, media, meter_digits, tasks, telegram_meters, telegram_records, telegram_recovery
from roomrent.app import app, telegram_recovery_loop
from roomrent.store import database, today


def data_url(content, mime):
    return f"data:{mime};base64," + base64.b64encode(content).decode()


def display_photo(text):
    image = Image.new("RGB", (650, 190), "white")
    font = ImageFont.truetype("DejaVuSans.ttf", 95)
    ImageDraw.Draw(image).text((32, 25), text, font=font, fill="black")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return data_url(buffer.getvalue(), "image/png")


class TelegramDiagnostics(unittest.TestCase):
    def test_poll_recovers_queued_tap_without_replaying_updates_or_logging_secrets(self):
        from http.client import IncompleteRead

        token = "12345678:" + secrets.token_urlsafe(24)
        self.enterContext(patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": token}))
        calls, delays = [], []
        responses = iter([
            [{"update_id": 9, "message": {}}],
            URLError(TimeoutError(token)), IncompleteRead(b"truncated"),
            [{"update_id": 10, "callback_query": {"id": "button"}}],
            HTTPError("", 429, "rate limit", {}, io.BytesIO(b'{"parameters":{"retry_after":23}}')),
        ])

        def request(req, timeout):
            options = json.loads(req.data)
            calls.append((options.get("offset"), options["timeout"], timeout))
            response = next(responses)
            if isinstance(response, Exception):
                raise response
            return io.BytesIO(json.dumps({"ok": True, "result": response}).encode())

        async def wait(delay):
            delays.append(delay)
            if len(delays) == 5:
                raise asyncio.CancelledError

        self.enterContext(patch.object(tasks, "urlopen", side_effect=request))
        self.enterContext(patch("roomrent.app.asyncio.sleep", side_effect=wait))
        handle = self.enterContext(patch.object(telegram_recovery, "process_update"))
        with self.assertLogs("roomrent.app", level="WARNING") as logs, self.assertRaises(asyncio.CancelledError):
            asyncio.run(telegram_recovery_loop(tasks.telegram_bot_key()))
        self.assertEqual([item.args[1]["update_id"] for item in handle.call_args_list], [9, 10])
        self.assertEqual([offset for offset, _, _ in calls], [None, 10, 10, 10, 11])
        self.assertEqual([hold for _, hold, _ in calls], [5, 5, 1, 1, 1])
        self.assertTrue(all(timeout >= hold + 10 for _, hold, timeout in calls))
        self.assertEqual(delays, [0, 1, 2, 0, 23])
        self.assertIn("TimeoutError", str(logs.output))
        self.assertIn("IncompleteRead", str(logs.output))
        self.assertNotIn(token, str(logs.output))

    def test_meter_closeup_upload_sends_jpeg_and_json_reply_parameters(self):
        closeup = media.meter_preview(Image.new("RGB", (900, 30), "white"), None, ["00576"])
        photo = telegram_meters.digit_closeup(closeup)
        with Image.open(io.BytesIO(photo)) as image:
            self.assertEqual(image.size, (900, 50))

        response = io.BytesIO(b'{"ok": true, "result": {}}')
        with patch.object(tasks, "urlopen", return_value=response) as upload:
            tasks.telegram_call("sendPhoto", {"chat_id": 12345, "caption": "Meter digits",
                                              "reply_parameters": {"message_id": 42}},
                                photo=("meter-digits.jpg", photo))
        body = upload.call_args.args[0].data
        self.assertIn(b'name="photo"; filename="meter-digits.jpg"', body)
        self.assertIn(b'Content-Type: image/jpeg', body)
        self.assertIn(b'{"message_id": 42}', body)
        self.assertIn(photo, body)

        with patch.object(tasks, "telegram_call", side_effect=[tasks.TelegramError("Cannot upload"), None]) as send:
            telegram_records.send_message(12345, "Enter the reading manually", reply_to=42, preview=photo)
        self.assertEqual(send.call_args.args, (
            "sendMessage", {"chat_id": 12345, "text": "Enter the reading manually", "reply_parameters": {"message_id": 42}},
        ))

    def test_group_upgrade_error_reports_replacement_id_and_redacts_token(self):
        token = "12345678:" + "x" * 30
        body = json.dumps({"description": f"Group upgraded. {token}",
                           "parameters": {"migrate_to_chat_id": -1001234567890}}).encode()
        error = HTTPError(f"https://api.telegram.org/bot{token}/sendMessage", 400, "Bad Request", {}, io.BytesIO(body))
        with patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": token}), patch.object(tasks, "urlopen", side_effect=error):
            with self.assertRaises(tasks.TelegramError) as raised:
                tasks.telegram_call("sendMessage", {})
        self.assertIn("HTTP 400. Group upgraded.", str(raised.exception))
        self.assertIn("ROOMRENT_TELEGRAM_CHAT_ID=-1001234567890", str(raised.exception))
        self.assertNotIn(token, str(raised.exception))

    def test_rate_limit_error_retains_retry_delay(self):
        body = b'{"description":"Too Many Requests","parameters":{"retry_after":12}}'
        error = HTTPError("", 429, "Too Many Requests", {}, io.BytesIO(body))
        with patch.object(tasks, "urlopen", side_effect=error):
            with self.assertRaises(tasks.TelegramError) as raised:
                tasks.telegram_call("sendMessage", {})
        self.assertIn("HTTP 429. Too Many Requests", str(raised.exception))
        self.assertEqual(raised.exception.retry_after, 12)


class RentWorkflow(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.passwords = {role: secrets.token_urlsafe(18) for role in ("owner", "staff")}
        self.env = patch.dict(os.environ, {
            "ROOMRENT_DB": str(Path(self.directory.name) / "test.sqlite3"),
            "ROOMRENT_OWNER_PASSWORD": self.passwords["owner"],
            "ROOMRENT_STAFF_PASSWORD": self.passwords["staff"],
            "ROOMRENT_SECURE_COOKIE": "0",
            "ROOMRENT_TELEGRAM_TOKEN": "",
            "ROOMRENT_TELEGRAM_TASK_ALERTS": "1",
            "ROOMRENT_TELEGRAM_INVOICE_CHAT_ID": "",
            "ROOMRENT_TELEGRAM_STAFF_USERNAME": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = self.enterContext(TestClient(app))
        self.login("owner")
        self.now = today().isoformat()

    def login(self, role):
        result = self.client.post("/api/login", json={"role": role, "password": self.passwords[role]})
        self.assertEqual(result.status_code, 200, result.text)
        self.csrf = {"X-CSRF-Token": result.json()["csrf"]}

    def write(self, path, value, method="POST", expected=200):
        result = self.client.request(method, path, json=value, headers=self.csrf)
        self.assertEqual(result.status_code, expected, result.text)
        return result.json()

    def read(self, path):
        result = self.client.get(path)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def setup_property(self):
        self.write("/api/floors", {"ground": [f"{i:03}" for i in range(1, 12)]}, "PUT")
        self.write("/api/settings", {
            "business_name": "ផ្ទះជួល សាកល្បង", "due_days": 5, "proration": "daily",
            "photo": data_url(media.sticker(99), "image/png"),
            "address": "Example property address", "payment_qr_label": "Example Bank & Owner",
        }, "PUT")
        rates = dict(zip(business.CHARGES, ("1000", "2000", "10000", "5000")))
        self.write("/api/rates", {"effective_on": "2025-01-01", **{
            key: {"rate": amount, "currency": "KHR"} for key, amount in rates.items()
        }}, "PUT")

    def book(self, name, room, day, deposit="50", *, gender=""):
        tenant = self.write("/api/tenants", {"name": name, "phone": "012345678", "gender": gender})["id"]
        return self.write("/api/agreements", {
            "room": room, "tenant": tenant, "booked_on": day, "deposit": deposit,
            "deposit_currency": "USD", "deposit_on": day,
        })["id"]

    def move(self, agreement, event, day, electric, water):
        return self.write(f"/api/agreements/{agreement}/{event}", {
            "start_on" if event == "move-in" else "end_on": day, "rent_currency": "USD",
            "readings": {"electricity": {"value": electric}, "water": {"value": water}},
        })

    def test_telegram_room_record_saves_after_confirmation_and_retries_its_invoice(self):
        self.setup_property()
        cutoff = date.fromisoformat(self.now)
        start = (cutoff - timedelta(days=1)).isoformat()
        lease = self.book("Telegram room example", "002", start)
        self.write(f"/api/agreements/{lease}/move-in", {
            "start_on": start, "billing_day": cutoff.day, "rent_currency": "USD",
            "readings": {"electricity": {"value": "500"}, "water": {"value": "45"}},
        })
        meter_task = self.write("/api/tasks", {"kind": "meter", "room": "002", "due_on": self.now})["id"]
        self.login("staff")
        self.enterContext(patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": "12345678:" + "x" * 30}))
        bot_key = tasks.telegram_bot_key()
        chat_id = 12345
        with database(write=True) as db:
            db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) "
                       "SELECT id,?,? FROM accounts WHERE username='staff'", (bot_key, chat_id))
        telegram = self.enterContext(patch.object(tasks, "telegram_call"))
        fetch = self.enterContext(patch.object(telegram_meters, "fetch_photo", side_effect=display_photo))
        self.enterContext(patch.object(telegram_records, "room_from_photo", return_value="002"))
        crop = b"example close-up"
        self.enterContext(patch.object(telegram_meters, "scan_reading", side_effect=[("00576", crop), (None, crop)]))
        pdf = self.enterContext(patch.object(media, "pdf_bytes", return_value=b"%PDF-test"))

        def receive(message_id, **fields):
            telegram_recovery.process_update(bot_key, {"message": {
                "chat": {"id": chat_id, "type": "private"}, "from": {"id": chat_id},
                "date": int(time.time()), "message_id": message_id, **fields,
            }})

        receive(1, text="/record")
        self.assertIn("1 room to record today: 002", telegram.call_args.args[1]["text"])
        fetch.side_effect = tasks.TelegramError("Temporary photo download failure.")
        receive(2, photo=[{"file_id": "002", "width": 650, "height": 190}])
        self.assertIn("Send photo 1 of 3", telegram.call_args.args[1]["text"])
        fetch.side_effect = display_photo
        for number, file_id in enumerate(("002", "00576", "0056"), 3):
            receive(number, photo=[{"file_id": file_id, "width": 650, "height": 190}])
            reply = telegram.call_args.args[1]
            text = reply["text"] if number == 3 else reply["caption"]
            self.assertIn("Tenant: Telegram room example", text)
            self.assertIn(f"Move-in date: {date.fromisoformat(start):%d-%m-%Y}", text)
            if number > 3:
                self.assertEqual(telegram.call_args.args[0], "sendPhoto")
                self.assertEqual(telegram.call_args.kwargs["photo"], ("meter-digits.jpg", crop))
        self.assertIn("Water: Check and enter", text)
        self.assertIn("send /water followed by the reading", text)
        receive(6, text="Confirm room 002")
        with database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM readings WHERE purpose='daily'").fetchone()["n"], 0)
        receive(7, text="/water 0056")
        receive(8, text="Confirm room 003")
        self.assertIn("different room", telegram.call_args.args[1]["text"])

        with database(write=True) as db:
            db.execute("UPDATE leases SET start_on=? WHERE id=?", ((cutoff - timedelta(days=2)).isoformat(), lease))
        receive(9, text="Confirm room 002")
        self.assertIn("The rental agreement changed", telegram.call_args.args[1]["text"])
        with database(write=True) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM readings WHERE purpose='daily'").fetchone()["n"], 0)
            db.execute("UPDATE leases SET start_on=? WHERE id=?", (start, lease))
        receive(10, text="/room 002")

        def deliver(method, fields, **kwargs):
            if method == "sendDocument":
                raise tasks.TelegramError("Temporary delivery failure")

        telegram.side_effect = deliver
        receive(11, text="Confirm room 002")
        self.assertIn("/retryinvoice", telegram.call_args.args[1]["text"])
        self.assertEqual(next(task["state"] for task in self.read("/api/tasks")["tasks"] if task["id"] == meter_task), "done")
        telegram.side_effect = None
        receive(12, text="/record")
        receive(13, text="/retryinvoice")
        self.assertEqual(telegram.call_args.args[0], "sendDocument")
        self.assertEqual(telegram.call_args.kwargs["document"], ("invoice-001.pdf", b"%PDF-test"))
        self.assertIn("Room 002", telegram.call_args.args[1]["caption"])
        self.assertIn("002", pdf.call_args.args[0])
        receive(13, text="/retryinvoice")
        self.assertEqual(sum(call.args[0] == "sendDocument" for call in telegram.call_args_list), 2)
        with database() as db:
            readings = db.execute("SELECT value,recorded_by,photo FROM readings WHERE purpose='daily' ORDER BY id").fetchall()
            self.assertEqual([(row["value"], row["recorded_by"]) for row in readings], [("576", "staff"), ("56", "staff")])
            self.assertTrue(all(row["photo"] is None for row in readings))
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM photos WHERE kind='meter'").fetchone()["n"], 0)
            self.assertEqual(fetch.call_count, 4)
            self.assertEqual([(row["number"], row["status"]) for row in db.execute("SELECT number,status FROM invoices")], [(1, "issued")])

    def group_actions(self, key, group, staff, sent, answers):
        def action(label, index=-1):
            button = next(btn for row in sent[index]["reply_markup"]["inline_keyboard"]
                          for btn in row if label in btn["text"])
            self.assertLessEqual(len(button["callback_data"].encode()), 64)
            return button["callback_data"]

        def tap(data, user=staff, chat=group, first_name=None, message_id=None):
            telegram_recovery.process_update(key, {"callback_query": {
                "id": str(len(answers) + 1), "data": data, "from": {"id": user, "first_name": first_name},
                "message": {"chat": {"type": "supergroup", "id": chat}, "message_id": message_id or len(sent)},
            }})

        def reply(text=None, user=staff, parent=None):
            entry = {"chat": {"type": "supergroup", "id": group}, "from": {"id": user},
                     "date": int(time.time()), "message_id": 500 + len(sent),
                     "reply_to_message": {"message_id": parent or len(sent)}}
            if text is None:
                entry["photo"] = [{"file_id": "sensitive-file-id", "width": 650, "height": 190}]
            else:
                entry["text"] = text
            telegram_recovery.process_update(key, {"message": entry})

        return action, tap, reply

    def test_telegram_check_reports_webhook_conflict_and_links_without_consuming_updates(self):
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": "12345678:" + secrets.token_urlsafe(24),
            "ROOMRENT_TELEGRAM_CHAT_ID": "-91000", "ROOMRENT_SERVERLESS": "0",
        }))
        self.enterContext(patch("sys.argv", ["roomrent.tasks", "--check"]))
        for linked in (0, 1):
            if linked:
                with database(write=True) as db:
                    db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) "
                               "SELECT id,?,1001 FROM accounts WHERE username='staff'", (tasks.telegram_bot_key(),))
            info = {"url": "https://example.org/secret-url" if not linked else "", "pending_update_count": 3}
            with patch.object(tasks, "telegram_call", side_effect=[{"username": "test_bot"}, info]) as call, \
                    patch("sys.stdout", new_callable=io.StringIO) as out:
                tasks.main()
            self.assertEqual([c.args[0] for c in call.call_args_list], ["getMe", "getWebhookInfo"])
            self.assertIn(f"Linked Owner/Staff accounts for this bot: {linked}", out.getvalue())
            self.assertEqual("Conflict:" in out.getvalue(), not linked)
            self.assertNotIn("secret-url", out.getvalue())

    def test_telegram_check_recovers_from_ssl_eof_and_preserves_local_results(self):
        token = "12345678:" + secrets.token_urlsafe(24)
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": token, "ROOMRENT_TELEGRAM_CHAT_ID": "-91000",
        }))
        self.enterContext(patch("sys.argv", ["roomrent.tasks", "--check"]))
        sleep = self.enterContext(patch.object(tasks.time, "sleep"))

        def identity():
            return io.BytesIO(b'{"ok":true,"result":{"username":"test_bot"}}')

        dropped = URLError(ssl.SSLEOFError(token))
        info = io.BytesIO(b'{"ok":true,"result":{"url":"","pending_update_count":0}}')
        with patch.object(tasks, "urlopen", side_effect=[identity(), dropped, info]) as request, \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            tasks.main()
        methods = [call.args[0].full_url.rsplit("/", 1)[1] for call in request.call_args_list]
        self.assertEqual(methods, ["getMe", "getWebhookInfo", "getWebhookInfo"])
        sleep.assert_called_once_with(1)
        self.assertIn("Webhook: off", out.getvalue())
        self.assertNotIn(token, out.getvalue())

        sleep.reset_mock()
        with patch.object(tasks, "urlopen", side_effect=[identity(), dropped, dropped, dropped]), \
                patch("sys.stdout", new_callable=io.StringIO) as out, self.assertRaises(SystemExit) as failed:
            tasks.main()
        self.assertIn("Linked Owner/Staff accounts for this bot: 0", out.getvalue())
        self.assertIn("Connected as @test_bot", out.getvalue())
        self.assertIn("Webhook status unknown (getWebhookInfo: SSLEOFError)", str(failed.exception))
        self.assertNotIn(token, out.getvalue() + str(failed.exception))
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

        sleep.reset_mock()
        with patch.object(tasks, "urlopen", side_effect=ssl.SSLCertVerificationError(token)) as request, \
                self.assertRaisesRegex(SystemExit, "getMe: SSLCertVerificationError"):
            tasks.main()
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()
        with patch.object(tasks, "urlopen", side_effect=dropped) as request, self.assertRaises(tasks.TelegramError):
            tasks.telegram_call("sendMessage", {"chat_id": -91000, "text": "test"})
        self.assertEqual(request.call_count, 1)

    def test_room_rehearsal_on_move_in_day_never_posts_a_bill(self):
        self.setup_property()
        self.write("/api/rooms/006/register", {
            "new_tenant": {"name": "Private newcomer", "phone": "012345678"},
            "start_on": self.now, "deposit": "10", "deposit_currency": "USD", "deposit_on": self.now,
            "readings": {"water": {"value": "76"}, "electricity": {"value": "590"}},
        })
        group, staff, member = -9000001, 1001, 8100099911
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": "12345678:" + secrets.token_urlsafe(24),
            "ROOMRENT_TELEGRAM_CHAT_ID": str(group),
        }))
        key = tasks.telegram_bot_key()
        with database(write=True) as db:
            db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) "
                       "SELECT id,?,? FROM accounts WHERE username='staff'", (key, staff))

        def records():
            with database() as db:
                return {name: [dict(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY 1")]
                        for name in ("readings", "invoices", "move_in_bills", "leases", "tenants", "photos", "staff_tasks")}

        before = records()
        sent, docs, answers = [], [], []

        def simulate(method, fields, **kwargs):
            if method == "answerCallbackQuery":
                answers.append(fields)
                return True
            self.assertEqual(int(fields["chat_id"]), group)
            if method == "editMessageText":
                sent[fields["message_id"] - 1] = fields
                return fields
            if method == "sendDocument":
                docs.append(kwargs["document"])
            else:
                self.assertEqual(method, "sendMessage")
                sent.append(fields)
            return {"message_id": len(sent)}

        call = self.enterContext(patch.object(tasks, "telegram_call", side_effect=simulate))
        fetch = self.enterContext(patch.object(telegram_meters, "fetch_photo", return_value="temporary"))
        scan = self.enterContext(patch.object(telegram_meters, "scan_reading",
                                              side_effect=[("0076", None), ("00591", None)]))
        render = self.enterContext(patch.object(media, "pdf_bytes", return_value=b"%PDF-test"))

        def invite(chat=group):
            with patch("sys.argv", ["roomrent.tasks", "--test-room", "006", f"--expect-chat={chat}"]):
                tasks.main()

        action, tap, reply = self.group_actions(key, group, staff, sent, answers)

        with self.assertRaises(SystemExit):
            invite(-999)
        call.assert_not_called()
        invite()
        stale = action("០០៦")
        invite()
        start = action("០០៦")
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            tap(stale)
            tap(start, user=member, chat=-999)
            telegram_recovery.process_update(key, {"callback_query": {
                "id": "bot", "data": start, "from": {"id": member, "is_bot": True},
                "message": {"chat": {"type": "supergroup", "id": group}, "message_id": len(sent)},
            }})
            self.assertEqual(len(sent), 2)
            tap(start)
        self.assertIn("start: expired", str(logs.output))
        self.assertIn("start: denied", str(logs.output))
        self.assertIn("start: water", str(logs.output))
        self.assertNotIn(start, str(logs.output))
        tap(action("បោះបង់"))
        invite()
        # The participant has no RoomRent account. A linked worker must not be
        # able to take over or inject a reading into the participant's test.
        action, tap, reply = self.group_actions(key, group, member, sent, answers)
        start = action("០០៦")
        tap("rr:today")
        self.assertTrue(answers[-1]["show_alert"])
        tap(start)
        self.assertIn("ទឹក", sent[-1]["text"])
        prompt = len(sent)
        tap(start, user=staff)
        self.assertTrue(answers[-1]["show_alert"])
        tap(action("បោះបង់"), user=staff)
        reply(user=staff)
        reply(parent=prompt - 1)
        reply(user=999)
        self.assertEqual(len(sent), prompt)
        fetch.assert_not_called()
        with database() as db:
            draft = db.execute("SELECT collector,progress FROM telegram_meter_tests").fetchone()
            self.assertIsNone(draft["collector"])
            self.assertNotIn(str(member), draft["progress"])
        reply()
        self.assertIn("ភ្លើង", sent[-1]["text"])
        reply()
        self.assertEqual([c.args[1] for c in scan.call_args_list], ["water", "electricity"])
        self.assertIn("៥៩១", sent[-1]["text"])
        review = len(sent)
        tap(action("កែប្រែ"), user=staff)
        tap(action("បញ្ជាក់"), user=999)
        self.assertEqual(len(sent), review)
        self.assertEqual(docs, [])
        tap(action("កែប្រែ"))
        tap(action("ភ្លើង"))
        reply("៥៩០")
        self.assertIn("៥៩០", sent[-1]["text"])
        confirm = action("បញ្ជាក់")
        tap(confirm)
        tap(confirm)
        self.assertEqual(docs, [("TEST-move-in-006.pdf", b"%PDF-test")])
        html = render.call_args.args[0]
        for value in ("DO NOT PAY", "006", ">76<", ">590<"):
            self.assertIn(value, html)
        self.assertNotIn("Private newcomer", html + str(sent))
        with database() as db:
            self.assertIsNone(db.execute("SELECT * FROM telegram_meter_tests").fetchone())
        self.assertEqual(records(), before)
        with database() as db:
            self.assertIsNone(db.execute("SELECT account_id FROM telegram_account_links WHERE chat_id=?",
                                         (member,)).fetchone())
        tap("rr:today")
        self.assertTrue(answers[-1]["show_alert"])

    def group_cutoff(self):
        self.setup_property()
        day = today()
        start = (day - timedelta(days=1)).isoformat()
        for room in ("009", "012"):
            lease = self.book("Private tenant " + room, room, start)
            self.write(f"/api/agreements/{lease}/move-in", {
                "start_on": start, "billing_day": day.day, "rent_currency": "USD",
                "readings": {"electricity": {"value": "1200"}, "water": {"value": "45"}},
            })
        group, staff, owner = -9000001, 1001, 1002
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": "12345678:" + secrets.token_urlsafe(24),
            "ROOMRENT_TELEGRAM_CHAT_ID": str(group),
        }))
        key = tasks.telegram_bot_key()
        with database(write=True) as db:
            for name, sender in (("staff", staff), ("owner", owner)):
                db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) "
                           "SELECT id,?,? FROM accounts WHERE username=?", (key, sender, name))
            business.create_drafts(db, day)
        sent, docs, answers = [], [], []

        def simulate(method, fields, **kwargs):
            if method == "answerCallbackQuery":
                answers.append(fields)
                return True
            self.assertEqual(int(fields["chat_id"]), group)
            if method == "sendDocument":
                docs.append(kwargs["document"])
                if len(docs) == 1:
                    raise tasks.TelegramError("Network failure")
            else:
                self.assertIn(method, ("sendMessage", "editMessageText"))
                sent.append(fields)
            return {"message_id": len(sent)}

        self.enterContext(patch.object(tasks, "telegram_call", side_effect=simulate))
        fetch = self.enterContext(patch.object(telegram_meters, "fetch_photo", return_value="temporary"))
        scan = self.enterContext(patch.object(telegram_meters, "scan_reading",
                                              side_effect=[(None, None), ("0054", None), ("01395", None)]))
        render = self.enterContext(patch.object(media, "pdf_bytes", return_value=b"%PDF-test"))
        tasks.deliver_notifications()
        tasks.deliver_notifications()
        self.assertEqual(len(sent), 1)
        self.assertIn("009 និង 012", sent[0]["text"])
        self.assertNotIn("Private tenant", sent[0]["text"])

        action, tap, reply = self.group_actions(key, group, staff, sent, answers)
        return action, tap, reply, sent, docs, answers, fetch, scan, render, owner

    def test_khmer_group_edit_falls_back_to_manual_reply(self):
        action, tap, reply, sent, docs, *_ = self.group_cutoff()
        tap(action("០០៩"))
        reply("54")
        tap(action("កែប្រែ"))
        transport = tasks.telegram_call

        def reject_prompt(method, fields, **kwargs):
            if method == "editMessageText" or fields.get("reply_markup", {}).get("force_reply"):
                raise tasks.TelegramError("Unsupported", status_code=400)
            return transport(method, fields, **kwargs)

        with patch.object(tasks, "telegram_call", side_effect=reject_prompt):
            tap(action("ភ្លើង"))
        self.assertIn("អូសសារនេះទៅឆ្វេង", sent[-1]["text"])
        self.assertIn("inline_keyboard", sent[-1]["reply_markup"])
        self.assertNotIn("parse_mode", sent[-1])
        reply("1396")
        self.assertEqual(docs, [("invoice-001.pdf", b"%PDF-test")])

    def test_khmer_group_manual_last_edit_issues_once_and_retries_delivery(self):
        action, tap, reply, sent, docs, _, _, _, _, owner = self.group_cutoff()
        first = action("០០៩")
        tap(first)
        reply("54")
        tap(action("កែប្រែ"))
        tap(action("ភ្លើង"), first_name="Sok & <Vith>")
        self.assertIn("វិក្កយបត្រពិត", sent[-1]["text"])
        self.assertIn('href="tg://user?id=1001">Sok &amp; &lt;Vith&gt;</a>', sent[-1]["text"])
        self.assertEqual(sent[-1]["parse_mode"], "HTML")
        self.assertEqual(sent[-1]["reply_markup"], {
            "force_reply": True, "selective": True, "input_field_placeholder": "វាយលេខកុងទ័រភ្លើង · ០០៩",
        })
        prompt = len(sent)
        reply("1396", parent=prompt - 1)  # The controls are not the numeric input.
        reply("1396", user=owner)  # Only the current editor can reply.
        self.assertEqual(len(sent), prompt)
        reply("not a number")
        self.assertIn("វិក្កយបត្រពិត", sent[-1]["text"])
        self.assertTrue(sent[-1]["reply_markup"]["force_reply"])
        reply("1396", parent=prompt)
        self.assertEqual(docs, [])
        # An error after both readings have been written must undo them too.
        from roomrent.store import FormError
        with patch.object(business, "issue_invoice", side_effect=FormError("Billing error")):
            reply("1396")
        self.assertIn("មិនបានចេញវិក្កយបត្រ", sent[-1]["text"])
        self.assertEqual(docs, [])
        with database() as db:
            self.assertIsNone(db.execute("SELECT id FROM readings WHERE purpose='daily'").fetchone())
            self.assertIsNone(db.execute("SELECT id FROM invoices WHERE status='issued'").fetchone())
        tap(action("បោះបង់"))
        tap(first)
        reply("54")
        tap(action("កែប្រែ"))
        tap(action("ភ្លើង"))
        prompt = len(sent)
        reply("១៣៩៦")
        self.assertEqual(docs, [("invoice-001.pdf", b"%PDF-test")])
        retry = action("ម្ដងទៀត")
        reply("1397", parent=prompt)
        tap(retry)
        tap(retry)
        self.assertEqual(docs, [("invoice-001.pdf", b"%PDF-test")] * 2)
        with database() as db:
            rows = db.execute("SELECT value, recorded_by FROM readings WHERE purpose='daily' ORDER BY id").fetchall()
            self.assertEqual([(r["value"], r["recorded_by"]) for r in rows], [("1396", "staff"), ("54", "staff")])
            self.assertEqual(len(db.execute("SELECT id FROM invoices WHERE status='issued'").fetchall()), 1)

    def test_khmer_group_cutoff_photos_edit_cancel_and_invoice(self):
        action, tap, reply, sent, docs, answers, fetch, scan, render, owner = self.group_cutoff()

        first, second = action("០០៩"), action("០១២")
        tap(first, user=999)
        tap(first, chat=-98765)
        self.assertEqual(len(sent), 1)
        self.assertTrue(all(item["show_alert"] for item in answers))
        tap(first)
        self.assertIn("ទឹក", sent[-1]["text"])
        reply(parent=999)
        reply(user=999)
        fetch.assert_not_called()
        reply()
        self.assertIn("មិនអាចអាន", sent[-1]["text"])
        prompt = len(sent)
        reply()
        reply(parent=prompt)
        self.assertIn("ភ្លើង", sent[-1]["text"])
        tap(action("បញ្ជាក់"))
        self.assertTrue(answers[-1]["show_alert"])
        self.assertIn("ភ្លើង", answers[-1]["text"])
        self.assertEqual(docs, [])
        with database() as db:
            self.assertIsNone(db.execute("SELECT id FROM readings WHERE purpose='daily'").fetchone())
        tap(action("កែប្រែ"))
        tap(action("ភ្លើង"))
        reply()
        self.assertEqual(docs, [])  # A new photo must still be reviewed.
        self.assertEqual([call.args[1] for call in scan.call_args_list], ["water", "water", "electricity"])
        self.assertIn("🏠 បន្ទប់លេខ ០០៩", sent[-1]["text"])
        self.assertIn("💧 ទឹក៖ ៥៤", sent[-1]["text"])
        original = action("បញ្ជាក់")
        tap(action("កែប្រែ"))
        tap(action("ភ្លើង"))
        reply("១៣៩៦")
        self.assertIn("⚡ ភ្លើង៖ ១៣៩៦", sent[-1]["text"])
        tap(original)
        self.assertTrue(answers[-1]["show_alert"])
        with database() as db:
            self.assertIsNone(db.execute("SELECT id FROM readings WHERE purpose='daily'").fetchone())
            draft = db.execute("SELECT progress FROM telegram_meter_drafts").fetchone()["progress"]
            self.assertNotIn("sensitive-file-id", draft)
        confirm = action("បញ្ជាក់")
        tap(confirm, user=owner)
        self.assertIn("មិនអាចផ្ញើ", sent[-1]["text"])
        retry = action("ម្ដងទៀត")
        tap(confirm)
        tap(retry, user=owner)
        tap(retry, user=owner)
        self.assertEqual(docs, [("invoice-001.pdf", b"%PDF-test")] * 2)
        self.assertIn("009", render.call_args.args[0])
        tap(second)
        reply("52")
        reply("1380")
        stale = action("បញ្ជាក់")
        tap(action("បោះបង់"))
        self.assertIn("បានលុប", sent[-1]["text"])
        self.assertIn("message_id", sent[-1])
        tap(stale)
        self.assertEqual(len(docs), 2)
        with database() as db:
            self.assertIsNone(db.execute("SELECT task FROM telegram_meter_drafts").fetchone())
            saved = db.execute("SELECT * FROM readings WHERE purpose='daily' ORDER BY id").fetchall()
            self.assertEqual([(r["value"], r["recorded_by"], r["photo"]) for r in saved],
                             [("1396", "owner", None), ("54", "owner", None)])
            self.assertIsNone(db.execute("SELECT id FROM photos WHERE kind='meter'").fetchone())
            invoices = db.execute("SELECT number,status FROM invoices WHERE status='issued'").fetchall()
            self.assertEqual([(i["number"], i["status"]) for i in invoices], [(1, "issued")])
        tap(action("បន្ទប់ត្រូវកត់ថ្ងៃនេះ"))
        self.assertIn("012", sent[-1]["text"])
        reply("កត់ត្រា")
        self.assertIn("012", sent[-1]["text"])
        self.assertNotIn("009", sent[-1]["text"])

    def test_forwarded_group_album_requires_matching_room_and_one_sender(self):
        from roomrent import serverless

        group, member = -9100002, 8432100001
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": "12345678:" + secrets.token_urlsafe(24),
            "ROOMRENT_TELEGRAM_CHAT_ID": str(group),
        }))
        key = tasks.telegram_bot_key()
        sent, answers, docs = [], [], []

        def simulate(method, payload, **kwargs):
            if method == "answerCallbackQuery":
                answers.append(payload)
            elif method == "editMessageText":
                sent[payload["message_id"] - 1] = payload
                return payload
            elif method == "sendDocument":
                docs.append(kwargs["document"])
            else:
                self.assertEqual(method, "sendMessage")
                sent.append(payload)
            return {"message_id": len(sent)}

        self.enterContext(patch.object(tasks, "telegram_call", side_effect=simulate))
        render = self.enterContext(patch.object(media, "pdf_bytes", return_value=b"%PDF-test"))
        fetch = self.enterContext(patch.object(telegram_meters, "fetch_photo", side_effect=lambda file_id: file_id))
        self.enterContext(patch.object(telegram_records, "room_from_photo",
                                     side_effect=lambda photo: {"sign": "006", "wrong": "002"}.get(photo)))
        self.enterContext(patch.object(telegram_meters, "scan_reading", side_effect=lambda photo, kind, **kw:
                                     ({"water": "0054", "electricity": "01396"}.get(kind)
                                      if photo == kind or photo == "ambiguous" else None, None)))
        action, tap, reply = self.group_actions(key, group, member, sent, answers)
        with patch("sys.argv", ["roomrent.tasks", "--test-room", "006", f"--expect-chat={group}"]):
            tasks.main()
        tap(action("០០៦"))

        def photo(album, mid, file_id, user=member, chat=group, parent=None, webhook=False):
            entry = {"chat": {"type": "supergroup", "id": chat}, "from": {"id": user},
                     "message_id": mid, "date": int(time.time()), "media_group_id": album,
                     "forward_origin": {"type": "user", "sender_user": {"id": 555}},
                     "photo": [{"file_id": file_id, "width": 1000, "height": 800}]}
            if parent is not None:
                entry["reply_to_message"] = {"message_id": parent}
            if webhook:
                serverless.enqueue(key, {"message": entry, "update_id": mid})
                serverless.drain(key)
            else:
                telegram_recovery.process_update(key, {"message": entry})

        photo("A", 90, "sign", user=555)
        photo("A", 91, "water", chat=-999)
        photo("A", 92, "water", parent=42)
        fetch.assert_not_called()
        photo("A", 100, "electricity")
        photo("A", 100, "electricity")
        photo("B", 101, "water")
        photo("A", 102, "water", user=555)
        self.assertEqual(fetch.call_count, 1)
        with database() as db:
            progress = db.execute("SELECT progress FROM telegram_meter_tests").fetchone()["progress"]
            self.assertNotIn("file_id", progress)
            self.assertNotIn(str(member), progress)
            self.assertEqual(json.loads(progress)["values"], {"room": "006"})
        photo("A", 103, "wrong")
        photo("A", 104, "water")
        self.assertIn("០០២", sent[-1]["text"])
        self.assertIn("០០៦", sent[-1]["text"])
        self.assertNotIn("បញ្ជាក់", str(sent[-1]["reply_markup"]))

        # A verified sign and just one reading should already allow either meter to be edited.
        photo("partial", 105, "sign")
        photo("partial", 106, "water")
        photo("partial", 107, "ambiguous")
        keyboard = sent[-1]["reply_markup"]["inline_keyboard"]
        self.assertEqual([[b["text"] for b in row] for row in keyboard],
                         [["✅ បញ្ជាក់", "✏️ កែប្រែ", "❌ បោះបង់"]])
        self.assertIn("ទឹក៖ ៥៤", sent[-1]["text"])
        self.assertIn("ភ្លើង៖ មិនទាន់មានលេខ", sent[-1]["text"])
        tap(action("បញ្ជាក់"))
        self.assertTrue(answers[-1]["show_alert"])
        self.assertIn("ភ្លើង", answers[-1]["text"])
        self.assertEqual(docs, [])
        tap(action("កែប្រែ"))
        tap(action("ទឹក"))
        self.assertTrue(sent[-1]["reply_markup"]["force_reply"])
        self.assertTrue(sent[-1]["reply_markup"]["selective"])
        self.assertIn("ទឹក", sent[-1]["reply_markup"]["input_field_placeholder"])
        self.assertIn(f"tg://user?id={member}", sent[-1]["text"])
        reply("៧៥")
        self.assertIn("ទឹក៖ ៧៥", sent[-1]["text"])
        tap(action("កែប្រែ"))
        tap(action("ភ្លើង"))
        tap(action("ត្រឡប់", -2), message_id=len(sent) - 1)
        self.assertIn("ទឹក៖ ៧៥", sent[-1]["text"])
        tap(action("កែប្រែ"))
        tap(action("ភ្លើង"))
        self.assertIn("វិក្កយបត្រសាកល្បង", sent[-1]["text"])
        self.assertEqual(docs, [])
        reply("១៣៩៦")
        reply("១៣៩៧")
        self.assertEqual(docs, [("TEST-move-in-006.pdf", b"%PDF-test")])
        for value in ("DO NOT PAY", ">75<", ">1396<"):
            self.assertIn(value, render.call_args.args[0])
        docs.clear()

        # A fresh, shuffled album across three separately drained webhook deliveries.
        with patch("sys.argv", ["roomrent.tasks", "--test-room", "006", f"--expect-chat={group}"]):
            tasks.main()
        tap(action("០០៦"))
        photo("C", 108, "water", parent=len(sent), webhook=True)
        photo("C", 109, "sign", webhook=True)
        photo("C", 110, "electricity", webhook=True)
        self.assertIn("ទឹក៖ ៥៤", sent[-1]["text"])
        self.assertIn("ភ្លើង៖ ១៣៩៦", sent[-1]["text"])
        self.assertEqual(docs, [])
        tap(action("កែប្រែ"))
        tap(action("ភ្លើង"))
        reply("១៣៩៧")
        self.assertIn("១៣៩៧", sent[-1]["text"])
        tap(action("បញ្ជាក់"))
        self.assertEqual(docs, [("TEST-move-in-006.pdf", b"%PDF-test")])
        with database() as db:
            for table in ("telegram_meter_tests", "readings", "invoices", "photos"):
                self.assertIsNone(db.execute(f"SELECT * FROM {table}").fetchone())
            self.assertIsNone(db.execute("SELECT payload FROM telegram_updates WHERE payload IS NOT NULL").fetchone())

    def batch_fixture(self, *, testing=False):
        from roomrent import serverless
        rooms = ["002", "006", "009", "012"]
        staff, main, sender = -7400001, -7400002, 92001
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": "12345678:" + secrets.token_urlsafe(24),
            "ROOMRENT_TELEGRAM_CHAT_ID": str(staff),
            "ROOMRENT_TELEGRAM_INVOICE_CHAT_ID": str(main),
        }))
        key = tasks.telegram_bot_key()
        sent, answers, docs = [], [], []
        fail = set()

        def simulate(method, fields, **kw):
            if method == "answerCallbackQuery":
                answers.append(fields)
                return True
            if method == "sendDocument":
                self.assertEqual(int(fields["chat_id"]), staff if testing else main)
                self.assertNotIn("reply_markup", fields)
                name, pdf = kw["document"]
                if name in fail:
                    fail.remove(name)
                    raise tasks.TelegramError("Delivery failed")
                docs.append((name, pdf))
                return True
            self.assertEqual(int(fields["chat_id"]), staff)
            if method == "editMessageText":
                sent[fields["message_id"] - 1] = fields
                return fields
            self.assertEqual(method, "sendMessage")
            sent.append(fields)
            return {"message_id": len(sent)}

        self.enterContext(patch.object(tasks, "telegram_call", side_effect=simulate))
        render = self.enterContext(patch.object(media, "pdf_bytes", return_value=b"%PDF-test"))
        ocr = self.enterContext(patch.object(telegram_records, "album_reading", side_effect=lambda m: m["guess"]))
        action, tap, reply = self.group_actions(key, staff, sender, sent, answers)
        if testing:
            with patch("sys.argv", ["roomrent.tasks", "--test-batch", *rooms, f"--expect-chat={staff}"]):
                tasks.main()
        else:
            self.setup_property()
            start = (today() - timedelta(days=1)).isoformat()
            for room in rooms:
                lease = self.book("Test tenant " + room, room, start)
                self.write(f"/api/agreements/{lease}/move-in", {
                    "start_on": start, "billing_day": today().day, "rent_currency": "USD",
                    "readings": {"electricity": {"value": "1200"}, "water": {"value": "45"}},
                })
            with database(write=True) as db:
                for name, user in (("staff", sender), ("owner", sender + 1)):
                    db.execute("INSERT INTO telegram_account_links(account_id,bot_key,chat_id) "
                               "SELECT id,?,? FROM accounts WHERE username=?", (key, user, name))
                business.create_drafts(db, today())
            tasks.deliver_notifications()

        def photo(album, mid, guess, user=sender, chat=staff, webhook=False):
            entry = {"chat": {"type": "group", "id": chat}, "from": {"id": user},
                     "message_id": mid, "date": int(time.time()), "media_group_id": album,
                     "photo": [{"file_id": "private-file-id"}], "guess": guess}
            if webhook:
                serverless.enqueue(key, {"message": entry, "update_id": mid})
                serverless.drain(key)
            else:
                telegram_recovery.process_update(key, {"message": entry})

        def album(room, mid, electric="1396"):
            photo(str(mid), mid, {"water": "54"})
            photo(str(mid), mid + 1, {"room": room})
            photo(str(mid), mid + 2, {"electricity": electric} if electric else {})

        return SimpleNamespace(**locals())

    def test_khmer_group_live_batch_two_groups_atomic_confirmation_and_retry(self):
        f = self.batch_fixture()
        start = f.action("ចាប់ផ្ដើមកត់ត្រាទាំងអស់")
        single = f.action("០០២")
        f.tap(start, user=999)
        f.tap(start, chat=f.main)
        self.assertEqual(len(f.sent), 1)
        f.tap(start)
        f.tap(single)
        self.assertTrue(f.answers[-1]["show_alert"])
        f.photo("A", 90, {"room": "002"}, user=999)
        f.photo("A", 91, {"room": "002"}, chat=f.main)
        f.ocr.assert_not_called()
        f.album("021", 100)
        self.assertIn("មិនមានក្នុងបញ្ជី", f.sent[-1]["text"])
        f.photo("A", 110, {"water": "55"}, webhook=True)
        f.photo("A", 110, {"water": "55"})
        f.photo("B", 111, {"electricity": "1388"}, webhook=True)
        f.photo("A", 112, {"room": "002"}, webhook=True)
        f.photo("B", 113, {"water": "64"}, webhook=True)
        f.photo("B", 114, {"room": "006"}, webhook=True)
        f.photo("A", 115, {"electricity": "1377"}, webhook=True)
        self.assertIn("០០២  ·  ៥៥  ·  ១៣៧៧", f.sent[-1]["text"])
        self.assertIn("០០៦  ·  ៦៤  ·  ១៣៨៨", f.sent[-1]["text"])
        f.album("009", 120, None)
        f.album("012", 130)
        stale = f.action("បញ្ជាក់ទាំងអស់")
        f.tap(stale)
        self.assertTrue(f.answers[-1]["show_alert"])
        f.reply("009 1396", user=999)
        self.assertIn("៣/៤", f.sent[-1]["text"])
        f.reply("០០៩ ១៣៩៦")
        self.assertIn("៤/៤", f.sent[-1]["text"])
        f.tap(stale)
        f.tap(f.action("បញ្ជាក់ទាំងអស់"), user=999)
        self.assertFalse(f.docs)
        with database() as db:
            state = db.execute("SELECT progress FROM telegram_meter_batches").fetchone()["progress"]
            self.assertNotIn("private-file-id", state)
            self.assertNotIn(str(f.sender), state)
        # Simulate a failure after earlier rooms have been saved.
        issue = business.issue_invoice
        def fail_last(db, invoice, actor):
            issue(db, invoice, actor)
            if business.invoice_by_id(db, invoice)["room"] == "012":
                raise business.FormError("Invalid bill")
        with patch.object(business, "issue_invoice", side_effect=fail_last):
            f.tap(f.action("បញ្ជាក់ទាំងអស់"))
        with database() as db:
            self.assertIsNone(db.execute("SELECT id FROM readings WHERE purpose='daily'").fetchone())
            self.assertIsNone(db.execute("SELECT id FROM invoices WHERE status='issued'").fetchone())
        f.fail.add("invoice-002.pdf")
        confirm = f.action("បញ្ជាក់ទាំងអស់")
        f.tap(confirm, user=f.sender + 1)
        self.assertEqual(len(f.docs), 3)
        self.assertIn("៣/៤", f.sent[-1]["text"])
        f.tap(confirm)
        retry = f.action("ផ្ញើម្ដងទៀត", -2)
        f.tap(retry)
        f.tap(retry)
        self.assertEqual(sorted(name for name, _ in f.docs), [f"invoice-{n:03}.pdf" for n in range(1, 5)])
        with database() as db:
            self.assertEqual(len(db.execute("SELECT id FROM readings WHERE purpose='daily'").fetchall()), 8)
            self.assertEqual(len(db.execute("SELECT id FROM invoices WHERE status='issued'").fetchall()), 4)
            self.assertIsNone(db.execute("SELECT * FROM telegram_meter_batches").fetchone())
            self.assertIsNone(db.execute("SELECT * FROM telegram_meter_drafts").fetchone())
            self.assertIsNone(db.execute("SELECT * FROM photos WHERE kind='meter'").fetchone())

    def test_khmer_group_batch_rehearsal_never_sends_to_invoice_group(self):
        f = self.batch_fixture(testing=True)
        f.tap(f.action("សាកល្បងទាំងអស់"))
        for n, room in enumerate(f.rooms):
            f.album(room, 100 + 10*n)
        f.tap(f.action("កែប្រែ"))
        self.assertTrue(f.sent[-1]["reply_markup"]["force_reply"])
        f.reply("002 75 1496")
        self.assertIn("៧៥  ·  ១៤៩៦", f.sent[-1]["text"])
        f.tap(f.action("បញ្ជាក់ទាំងអស់"), user=999)
        self.assertFalse(f.docs)
        f.fail.add("TEST-move-in-002.pdf")
        f.tap(f.action("បញ្ជាក់ទាំងអស់"))
        f.tap(f.action("ផ្ញើម្ដងទៀត", -2))
        self.assertEqual(len(f.docs), 4)
        self.assertTrue(all(name.startswith("TEST-") for name, _ in f.docs))
        self.assertTrue(all("DO NOT PAY" in call.args[0] for call in f.render.call_args_list))
        with database() as db:
            for table in ("telegram_meter_batches", "telegram_meter_tests", "readings", "invoices", "photos"):
                self.assertIsNone(db.execute(f"SELECT * FROM {table}").fetchone())

    def test_khmer_group_cancel_batch_and_single_split_routing(self):
        f = self.batch_fixture()
        single = f.action("០០២")
        f.tap(f.action("ចាប់ផ្ដើមកត់ត្រាទាំងអស់"))
        f.album("002", 110)
        f.tap(f.action("បោះបង់"))
        f.tap(single)
        f.reply("54")
        f.tap(f.action("កែប្រែ"))
        f.tap(f.action("ភ្លើង"))
        f.reply("1396")
        self.assertEqual(len(f.docs), 1)
        self.assertIn("១/១", f.sent[-1]["text"])
        with database() as db:
            self.assertEqual(len(db.execute("SELECT id FROM invoices WHERE status='issued'").fetchall()), 1)

    def test_khmer_group_invalid_invoice_target_blocks_live_issuance(self):
        f = self.batch_fixture()
        f.tap(f.action("០០២"))
        f.reply("54")
        f.reply("1396")
        confirm = f.action("បញ្ជាក់")
        for bad in ("abc", str(f.staff), "1234"):
            with patch.dict(os.environ, {"ROOMRENT_TELEGRAM_INVOICE_CHAT_ID": bad}):
                f.tap(confirm)
                self.assertTrue(f.answers[-1]["show_alert"])
        self.assertFalse(f.docs)
        with database() as db:
            self.assertIsNone(db.execute("SELECT id FROM invoices WHERE status='issued'").fetchone())

    def test_khmer_group_check_split_names_does_not_send_and_wrong_test_target_refused(self):
        self.enterContext(patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": "12345678:" + secrets.token_urlsafe(24),
            "ROOMRENT_TELEGRAM_CHAT_ID": "-71001",
            "ROOMRENT_TELEGRAM_INVOICE_CHAT_ID": "-71002",
        }))
        results = [{"username": "dummy"}, {"id": -71001, "type": "group", "title": "Team"},
                   {"id": -71002, "type": "supergroup", "title": "Owners"}, {"url": ""}]
        with patch.object(tasks, "telegram_call", side_effect=results) as call, \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            tasks.check_bot()
            with patch("sys.argv", ["roomrent.tasks", "--test-batch", "002", "006", "--expect-chat=-71002"]):
                with self.assertRaises(SystemExit):
                    tasks.main()
        self.assertIn("Staff group: Team", out.getvalue())
        self.assertIn("Invoices group: Owners", out.getvalue())
        self.assertEqual([c.args[0] for c in call.call_args_list], ["getMe", "getChat", "getChat", "getWebhookInfo"])

    def test_group_album_unclear_results_are_not_guessed(self):
        from roomrent import telegram_group

        state = {"stage": "water", "values": {"room": "006"}}
        water, electricity = {"water": "39"}, {"electricity": "1234"}
        self.assertTrue(telegram_group.apply_album(state, [{}, water, electricity]))
        self.assertEqual(state["values"], {"room": "006"})
        self.assertTrue(telegram_group.apply_album(state, [{"room": "006"}, water, water]))
        self.assertEqual(state["values"], {"room": "006"})
        self.assertTrue(telegram_group.can_review(state))
        self.assertTrue(telegram_group.apply_album(state, [{"room": "002"}, water, electricity]))
        self.assertFalse(telegram_group.can_review(state))
        self.assertTrue(telegram_group.apply_album(state, [{"room": "006"}, water, {}]))
        self.assertEqual(state["stage"], "electricity")
        self.assertEqual(state["values"], {"room": "006", "water": "39"})
        with patch.object(telegram_meters, "fetch_photo", return_value="test"), \
                patch.object(telegram_records, "room_from_photo", return_value=None), \
                patch.object(telegram_meters, "scan_reading", side_effect=[("00015", None), ("0015", None)]):
            self.assertEqual(telegram_records.album_reading({"photo": [{"file_id": "fake"}]}), {})

    def test_floor_rent_schedule_suggests_rent_by_move_in_date(self):
        self.setup_property()
        path = "/api/floor-rents"
        self.assertEqual(self.read("/api/settings")["default_floor_rents"], {
            "ground": {"rate": "50", "currency": "USD"}, "upper": {"rate": "40", "currency": "USD"},
        })
        prices = {
            "effective_on": "2025-07-01",
            "ground": {"rate": "220000", "currency": "KHR"},
            "upper": {"rate": "43.50", "currency": "USD"},
        }
        self.write(path, prices, "PUT")
        self.write(path, {**prices, "ground": {"rate": "220000.50", "currency": "KHR"}}, "PUT", expected=422)
        self.assertEqual(self.read("/api/settings")["floor_rent_sheets"], [{
            "effective_on": prices["effective_on"],
            "rents": {"ground": prices["ground"], "upper": {"rate": "43.5", "currency": "USD"}},
        }])
        for room, start, expected in (("012", "2025-06-30", (4000, "USD")),
                                      ("001", "2025-07-01", (220000, "KHR")),
                                      ("013", "2025-07-02", (4350, "USD"))):
            agreement = self.book(f"Tenant {room}", room, start)
            self.move(agreement, "move-in", start, "10", "20")
            rent = self.read(f"/api/agreements/{agreement}")
            self.assertEqual((rent["rent"], rent["rent_currency"]), expected)
        agreement = self.book("Negotiated rent", "014", "2025-07-02")
        self.write(f"/api/agreements/{agreement}/move-in", {
            "start_on": "2025-07-02", "rent": "45", "rent_currency": "USD",
            "readings": {"electricity": {"value": "1"}, "water": {"value": "2"}},
        })
        self.write(path, {**prices, "upper": {"rate": "46", "currency": "USD"}}, "PUT")
        self.assertEqual(self.read(f"/api/agreements/{agreement}")["rent"], 4500)
        self.login("staff")
        self.write(path, prices, "PUT", expected=403)

    def test_monthly_meter_progress_and_print_report_use_the_same_readings(self):
        self.setup_property()
        path = "/api/overview?include_actions=true"
        initial = self.read(path)["meter_progress"]
        self.assertEqual(initial, {"month": self.now[:7], "recorded": 0, "total": 42})
        meters = {(meter["room"], meter["kind"]): meter["id"] for meter in self.read("/api/overview")["meters"]}
        electricity = meters["001", "electricity"]
        self.write("/api/readings", {"meter": electricity, "on_date": "2025-02-01", "value": "119.69"})
        replacement = self.write(f"/api/meters/{electricity}/replace", {
            "on_date": "2025-02-19", "final": "140", "initial": "5", "location": "Cabinet",
        })["id"]
        for meter, day, value in (
            (replacement, "2025-02-28", "110.25"),
            (replacement, "2025-03-01", "200"),
            (meters["001", "water"], "2025-02-14", "0"),
            (meters["002", "electricity"], "2025-01-31", "88"),
            (meters["002", "water"], "2025-02-01", "99"),
        ):
            self.write("/api/readings", {"meter": meter, "on_date": day, "value": value})
        for month, count in (("2025-01", 1), ("2025-02", 3), ("2025-03", 1)):
            self.assertEqual(self.read(f"{path}&meter_month={month}")["meter_progress"], {
                "month": month, "recorded": count, "total": 42,
            })
        self.assertEqual(self.client.get(f"{path}&meter_month=2025-13").status_code, 422)
        report_path = "/print/meter-report/2025-02"
        self.assertEqual(TestClient(app).get(report_path).status_code, 401)
        self.login("staff")
        report = self.client.get(report_path)
        self.assertEqual(report.status_code, 200)
        self.assertIn("3 / 42", report.text)
        self.assertIn("110.25 · 28-02-2025", report.text)
        self.assertIn("0 · 14-02-2025", report.text)
        self.assertNotIn("119.69 · 01-02-2025", report.text)
        self.assertNotIn("200 · 01-03-2025", report.text)
        self.assertEqual(report.text.count('<th scope="row">'), 21)
        self.assertEqual(self.client.get("/print/meter-report/2025-13").status_code, 422)
        with patch.object(media, "pdf_bytes", return_value=b"%PDF-test"):
            pdf = self.client.get(f"{report_path}?pdf=true")
        self.assertEqual(pdf.headers["content-type"], "application/pdf")
        self.assertIn("roomrent-meter-report-2025-02.pdf", pdf.headers["content-disposition"])

    def test_staff_monthly_readings_show_cutoffs_and_saved_meter_values(self):
        path = "/api/monthly-readings?month=2025-02"
        self.setup_property()
        lease = self.book("Monthly reading example", "001", "2025-01-01")
        self.move(lease, "move-in", "2025-01-01", "10", "20")
        second = self.book("End of month example", "012", "2025-01-31")
        self.move(second, "move-in", "2025-01-31", "100", "200")
        self.book("Reserved room example", "002", "2025-01-12")
        board = self.read(path)["rooms"]
        self.assertEqual([(row["room"], row["floor"], row["on_date"]) for row in board], [
            ("001", "ground", "2025-02-01"), ("012", "upper", "2025-02-28"),
        ])
        self.assertIsNone(board[0]["task"])
        self.assertEqual(self.read("/api/monthly-readings?month=2025-01")["rooms"], [])
        self.assertEqual(self.client.get("/api/monthly-readings?month=2025-13").status_code, 422)
        self.write("/api/invoices/generate", {})
        invoices = self.read(f"/api/agreements/{lease}")["invoices"]
        invoice = next(row["id"] for row in invoices if row["period_end"] == "2025-02-01")
        task = self.write(f"/api/invoices/{invoice}/request-readings", {})["id"]
        self.login("staff")
        room = self.read(path)["rooms"][0]
        self.assertEqual(set(room), {"lease", "room", "floor", "on_date", "task", "meters", "tenant", "start_on"})
        self.assertEqual((room["tenant"], room["start_on"]), ("Monthly reading example", "2025-01-01"))
        self.assertEqual(room["task"], task)
        request = self.read(f"/api/tasks/{task}/readings")
        self.assertEqual((request["tenant"], request["start_on"]), (room["tenant"], room["start_on"]))
        for meter, value in zip(room["meters"], ("25", "35")):
            self.write(f"/api/tasks/{task}/readings", {"meter": meter["id"], "value": value})
        observed, second_room = self.read(path)["rooms"]
        self.assertEqual([meter["value"] for meter in observed["meters"]], ["25", "35"])
        self.assertIsNone(observed["task"])
        self.write("/api/readings", {"meter": second_room["meters"][0]["id"], "value": "110",
                                     "on_date": second_room["on_date"]})
        self.assertEqual([meter["value"] for meter in self.read(path)["rooms"][1]["meters"]], ["110", None])
        self.login("owner")
        self.assertFalse(self.read(f"/api/invoices/{invoice}")["issues"])

    def legacy_document(self, lease, mime, content):
        # Simulate a document from a previous release without enabling uploads.
        with database(write=True) as db:
            db.execute("INSERT INTO agreement_documents(lease,mime,content,uploaded_on) VALUES (?,?,?,?)",
                       (lease, mime, content, self.now))

    def test_signed_agreement_is_read_only_and_requires_owner(self):
        self.setup_property()
        old = self.book("Previous tenant", "001", "2025-01-01")
        path = f"/api/agreements/{old}/document"
        self.assertIsNone(self.read(f"/api/agreements/{old}")["document"])
        self.write(path, {"file": display_photo("Agreement")}, "PUT", expected=405)
        self.assertIsNone(self.read(f"/api/agreements/{old}")["document"])

        buffer = io.BytesIO()
        Image.new("RGB", (200, 300), "white").save(buffer, "PDF")
        pdf = buffer.getvalue()
        self.legacy_document(old, "application/pdf", pdf)
        self.assertEqual(self.read(f"/api/agreements/{old}")["document"]["uploaded_on"], self.now)
        self.write(path, {"file": data_url(pdf + b"\n", "application/pdf")}, "PUT", expected=405)
        downloaded = self.client.get(f"{path}?download=true")
        self.assertEqual(downloaded.headers["Content-Disposition"], f'attachment; filename="agreement-{old}.pdf"')
        self.assertEqual(downloaded.headers["Content-Type"], "application/pdf")
        self.assertEqual(downloaded.content, pdf)

        self.move(old, "move-in", "2025-01-01", "10", "20")
        self.move(old, "move-out", "2025-02-01", "11", "21")
        new = self.book("New tenant", "001", "2025-02-01")
        self.assertIsNone(self.read(f"/api/agreements/{new}")["document"])
        self.assertEqual(self.client.get(path).content, pdf)

        self.login("staff")
        self.assertEqual(self.client.get(path).status_code, 403)
        self.write(path, {"file": data_url(pdf, "application/pdf")}, "PUT", expected=405)

    def test_owner_backup_restores_a_standalone_database(self):
        self.setup_property()
        agreement = self.book("Backup example", "001", "2025-01-01")
        buffer = io.BytesIO()
        Image.new("RGB", (200, 300), "white").save(buffer, "JPEG")
        document = buffer.getvalue()
        self.legacy_document(agreement, "image/jpeg", document)
        photo = self.client.get(f"/api/agreements/{agreement}/document")
        self.assertEqual(photo.headers["Content-Type"], "image/jpeg")
        self.assertTrue(photo.headers["Content-Disposition"].startswith("inline"))
        self.assertEqual(photo.content, document)
        response = self.client.get("/api/backup")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Disposition"], f'attachment; filename="roomrent-{self.now}.sqlite3"')
        source = Path(self.directory.name) / "download.sqlite3"
        source.write_bytes(response.content)
        backup.restore(source)
        restored = source.with_name("restored.sqlite3")
        backup.restore(source, restored)
        with sqlite3.connect(restored) as db:
            self.assertEqual(db.execute("SELECT name FROM tenants").fetchone()[0], "Backup example")
            photo = db.execute("SELECT COUNT(*) AS n FROM photos").fetchone()[0]
            self.assertEqual(photo, 1)
            self.assertEqual(db.execute("SELECT content FROM agreement_documents").fetchone()[0], document)
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()[0], 0)
        with self.assertRaises(FileExistsError):
            backup.restore(source, restored)
        invalid = source.with_name("invalid.sqlite3")
        invalid.write_bytes(b"not a database")
        with self.assertRaises(sqlite3.Error):
            backup.restore(invalid, source.with_name("invalid-restored.sqlite3"))
        self.assertEqual(self.read("/api/session")["role"], "owner")
        self.login("staff")
        self.assertEqual(self.client.get("/api/backup").status_code, 403)

    def test_owner_actions_cash_by_payment_date_and_receipts(self):
        self.setup_property()
        lease = self.book("Receipt example", "001", "2025-01-01")
        self.move(lease, "move-in", "2025-01-01", "100", "20")
        self.write("/api/invoices/generate", {})
        invoices = self.read(f"/api/agreements/{lease}")["invoices"]
        invoice = next(row["id"] for row in invoices if row["period_end"] == "2025-02-01")
        later = next(row["id"] for row in invoices if row["period_end"] == "2025-03-01")
        for meter in self.read("/api/overview")["meters"]:
            if meter["room"] == "001":
                self.write("/api/readings", {"meter": meter["id"], "on_date": "2025-02-01", "value": "200"})
        with patch("roomrent.business.today", return_value=date(2025, 2, 1)):
            self.write(f"/api/invoices/{invoice}/issue", {})
        payment = self.write(f"/api/invoices/{invoice}/pay", {
            "currency": "USD", "amount": "25", "on_date": "2025-03-05", "method": "bank", "reference": "Demo <bank>",
        })["id"]
        second = self.write(f"/api/invoices/{invoice}/pay", {
            "currency": "KHR", "amount": "800", "on_date": "2025-03-05", "method": "cash",
        })["id"]
        path = f"/print/payment/{payment}"
        html = self.client.get(path)
        self.assertEqual(html.status_code, 200)
        for snippet in ("បង្កាន់ដៃទទួលប្រាក់", "វិក្កយបត្រលេខ៖ 001", "25.00 USD", "05/03/2025", "Demo &lt;bank&gt;"):
            self.assertIn(snippet, html.text)
        self.assertIn("800 រៀល", self.client.get(f"/print/payment/{second}").text)
        booking = self.book("Refund example", "002", "2025-03-01")
        self.write(f"/api/agreements/{booking}/cancel", {})
        self.write(f"/api/agreements/{booking}/settle", {
            "kind": "refund", "amount": "10", "on_date": "2025-03-05", "method": "cash",
        })
        task = self.write("/api/tasks", {"kind": "repair", "room": "002", "due_on": "2025-03-04"})["id"]
        self.write("/api/accounting/expenses", {"description": "Supplies", "amount": "500", "currency": "KHR",
                                                 "starts_in": "2025-03", "months": 1, "paid_on": "2025-03-06"})
        self.assertEqual(self.read("/api/accounting?month=2025-02")["cash"]["received"], {"USD": 0, "KHR": 0})
        self.assertEqual(self.read("/api/accounting?month=2025-03")["cash"], {
            "received": {"USD": 2500, "KHR": 800}, "rent_refunds": {"USD": 0, "KHR": 0},
            "deposits_received": {"USD": 5000, "KHR": 0}, "deposit_refunds": {"USD": 1000, "KHR": 0},
            "net": {"USD": 6500, "KHR": 300},
        })
        with patch("roomrent.app.today", return_value=date(2025, 3, 6)):
            actions = self.read("/api/overview?include_actions=true")["actions"]
        self.assertEqual([item["id"] for item in actions["overdue"]], [invoice])
        self.assertEqual(actions["readings"], [
            {"id": later, "room": "001", "period_end": "2025-03-01", "missing": ["electricity", "water"]},
        ])
        self.assertEqual(actions["refunds"], [
            {"id": booking, "room": "002", "amount": 4000, "currency": "USD", "kind": "deposit"},
        ])
        self.assertIn(task, [item["id"] for item in actions["staff"]])
        self.write(f"/api/payments/{second}/reverse", {"reason": "Duplicate entry"})
        self.assertEqual(self.client.get(f"/print/payment/{second}").status_code, 422)
        self.assertEqual(self.read("/api/accounting?month=2025-03")["cash"]["net"]["KHR"], -500)
        self.login("staff")
        self.assertNotIn("actions", self.read("/api/overview?include_actions=true"))
        self.assertEqual(self.client.get(path).status_code, 403)

    def test_monthly_invoice_payment_handover_and_refund(self):
        self.setup_property()
        old = self.book("Example tenant", "001", "2025-01-01", gender="ស្រី")
        self.move(old, "move-in", "2025-01-01", "100", "20.0")
        meters = {item["kind"]: item["id"] for item in self.read("/api/overview")["meters"] if item["room"] == "001"}
        self.write("/api/invoices/generate", {})
        invoices = self.read(f"/api/agreements/{old}")["invoices"]
        invoice = next(row["id"] for row in invoices if row["period_end"] == "2025-02-01")
        self.write(f"/api/invoices/{invoice}/issue", {}, expected=422)
        self.write("/api/readings", {"meter": meters["electricity"], "on_date": "2025-02-01", "value": "200"})
        self.write("/api/readings", {"meter": meters["water"], "on_date": "2025-02-01", "value": "26.0"})
        self.assertEqual(self.write("/api/invoices/generate", {})["created"], 0)
        self.write(f"/api/invoices/{invoice}/issue", {})
        item = self.read(f"/api/invoices/{invoice}")
        self.assertEqual(item["number"], 1)
        self.assertEqual(item["totals"], {"USD": 5000, "KHR": 127000})
        self.write(f"/api/invoices/{invoice}/pay", {
            "currency": "USD", "amount": "25", "on_date": self.now, "method": "cash",
        })
        self.assertEqual(self.read(f"/api/invoices/{invoice}")["balance"], {"USD": 2500, "KHR": 127000})
        html = self.client.get(f"/print/invoice/{invoice}")
        self.assertEqual(html.status_code, 200)
        self.assertIn('<main class="bill-stack monthly">', html.text)
        self.assertEqual(html.text.count('class="bill-copy"'), 2)
        self.assertEqual(html.text.count("data:image/png;base64,"), 2)
        tenant_copy, owner_copy = html.text.split('class="bill-copy"')[1:]
        self.assertIn('alt="QR សម្រាប់បង់ប្រាក់"', tenant_copy)
        self.assertIn('<p class="copy-label payment-account">Example Bank &amp; Owner</p>', tenant_copy)
        self.assertIn('alt="QR សម្រាប់បង់ប្រាក់"', owner_copy)
        self.assertNotIn('Example Bank &amp; Owner', owner_copy)
        self.assertEqual(html.text.count("វិក្កយបត្រលេខ៖ 001</h2>"), 2)
        qr = self.read("/api/settings")["payment_qr"]
        self.assertEqual(self.client.get(f"/api/photos/{qr}").headers["Content-Type"], "image/png")
        for copy in ("ច្បាប់អ្នកជួល", "ច្បាប់ម្ចាស់ផ្ទះ"):
            self.assertIn(f'aria-label="{copy}"', html.text)
        for snippet in ("តម្លៃបង់ជារៀល", "តម្លៃបង់ជាដុល្លារ", "01/02/2025", "127,000 រៀល", "012345678", "ភេទ៖ ស្រី"):
            self.assertEqual(html.text.count(snippet), 2, snippet)
        self.assertEqual(html.text.count("Example property address"), 2)
        self.assertEqual(html.text.count(" បើហួសគិត២០០០៛/ថ្ងៃ</p>"), 2)
        self.assertEqual(html.text.count("50.00 USD"), 4)
        self.assertIn("វិក្កយបត្រ", html.text)
        self.write("/api/settings", {
            "business_name": "ផ្ទះជួល សាកល្បង", "due_days": 5, "proration": "daily",
            "address": "Updated address", "payment_qr_label": "Updated account holder",
        }, "PUT")
        settings = self.read("/api/settings")
        self.assertEqual(settings["payment_qr"], qr)
        self.assertEqual(settings["payment_qr_label"], "Updated account holder")
        self.assertEqual(self.client.get(f"/print/invoice/{invoice}").text, html.text)
        self.move(old, "move-out", "2025-02-10", "235", "28.3")
        final = next(row["id"] for row in self.read(f"/api/agreements/{old}")["invoices"]
                     if row["period_end"] == "2025-02-10")
        final_record = self.read(f"/api/invoices/{final}")
        self.assertEqual(final_record["lines"][0]["amount"], 1607)
        bills = {row["kind"]: row["amount"] for row in final_record["lines"]}
        self.assertEqual((bills["electricity"], bills["water"]), (35000, 4600))
        self.write(f"/api/invoices/{final}/issue", {})
        self.assertEqual(self.read(f"/api/invoices/{final}")["number"], 2)
        refund = self.write(f"/api/agreements/{old}/settle", {
            "kind": "refund", "amount": "50", "on_date": self.now, "method": "bank", "reference": "fictional-transfer",
        })["id"]
        self.assertEqual(self.read(f"/api/agreements/{old}")["held"], 0)
        self.assertIn("បង្កាន់ដៃសងប្រាក់កក់", self.client.get(f"/print/refund/{refund}").text)
        new = self.book("Next tenant", "001", "2025-02-12", "45")
        self.move(new, "move-in", "2025-02-12", "239", "28.6")
        agreement = self.read(f"/api/agreements/{new}")
        self.assertEqual(agreement["vacancy"]["usage"], {"electricity": "4", "water": "0.3"})
        self.assertEqual(agreement["held"], 4500)
        self.assertEqual(self.read(f"/api/invoices/{invoice}")["balance"]["USD"], 2500)

    def test_first_bill_shows_move_in_readings_until_both_cutoff_readings_arrive(self):
        self.setup_property()
        self.write("/api/settings", {"business_name": "RoomRent example", "due_days": 5,
                   "proration": "daily", "billing_day": 1}, "PUT")
        self.write("/api/rates", {"effective_on": "2025-12-04", **{
            kind: {"rate": "2000" if kind in business.UTILITIES else "0", "currency": "KHR"}
            for kind in business.CHARGES
        }}, "PUT")
        lease = self.book("First bill example", "001", "2025-12-04")
        self.move(lease, "move-in", "2025-12-04", "5", "20")
        self.write("/api/invoices/generate", {})
        period = next(row for row in self.read(f"/api/agreements/{lease}")["invoices"]
                      if row["period_end"] == "2026-01-01")
        self.assertEqual(period["period_start"], "2025-12-04")
        invoice = period["id"]
        path = f"/api/invoices/{invoice}"
        meters = {meter["kind"]: meter["id"] for meter in self.read("/api/overview")["meters"]
                  if meter["room"] == "001"}
        draft = self.read(path)
        self.assertEqual(draft["meter_readings"], {
            "electricity": {"opening": "5", "closing": None, "cutoff_meter_id": meters["electricity"]},
            "water": {"opening": "20", "closing": None, "cutoff_meter_id": meters["water"]},
        })
        self.write(f"{path}/issue", {}, expected=422)
        self.assertEqual(self.client.get(f"/print/invoice/{invoice}").status_code, 422)
        self.write("/api/readings", {"meter": meters["electricity"], "on_date": "2026-01-01", "value": "10"})
        draft = self.read(path)
        self.assertEqual(draft["meter_readings"]["electricity"], {
            "opening": "5", "closing": "10", "cutoff_meter_id": None,
        })
        self.assertIn("Missing water closing reading", self.write(f"{path}/issue", {}, expected=422)["error"])
        self.write("/api/readings", {"meter": meters["water"], "on_date": "2026-01-01", "value": "23"})
        self.write(f"{path}/issue", {})
        issued = self.read(path)
        self.assertNotIn("meter_readings", issued)
        electricity = next(line for line in issued["lines"] if line["kind"] == "electricity")
        self.assertEqual((electricity["opening"], electricity["closing"], electricity["usage"],
                          electricity["amount"]), ("5", "10", "5", 10000))
        printed = self.client.get(f"/print/invoice/{invoice}")
        self.assertEqual(printed.status_code, 200)
        self.assertIn('<html lang="km">', printed.text)

    def test_overtime_periods_and_meter_replacement(self):
        self.setup_property()
        lease = self.book("Meter example", "002", "2025-01-31")
        self.move(lease, "move-in", "2025-01-31", "200", "6")
        self.assertEqual(business.cutoff_after(date(2025, 1, 31), 31), date(2025, 2, 28))
        self.assertEqual(business.cutoff_after(date(2025, 2, 28), 31), date(2025, 3, 31))
        meters = {item["kind"]: item["id"] for item in self.read("/api/overview")["meters"] if item["room"] == "002"}
        replaced = self.write(f"/api/meters/{meters['electricity']}/replace", {
            "on_date": "2025-02-12", "final": "230", "initial": "2", "location": "Ground-floor cabinet",
        })["id"]
        self.write("/api/readings", {"meter": replaced, "on_date": "2025-02-28", "value": "12"})
        water = self.write("/api/readings", {"meter": meters["water"], "on_date": "2025-02-28", "value": "7"})["id"]
        self.write("/api/invoices/generate", {})
        invoice = next(item["id"] for item in self.read(f"/api/agreements/{lease}")["invoices"]
                       if item["period_end"] == "2025-02-28")
        self.write(f"/api/invoices/{invoice}/issue", {})
        detail = self.read(f"/api/invoices/{invoice}")
        electrical = next(line for line in detail["lines"] if line["kind"] == "electricity")
        self.assertEqual(electrical["usage"], "40")
        self.write(f"/api/readings/{water}", {"value": "8", "reason": "Verified photo"}, "PUT", 422)
        draft = self.write(f"/api/invoices/{invoice}/void", {"reason": "Correct water reading"})["id"]
        self.assertEqual(self.read(f"/api/invoices/{invoice}")["number"], 1)
        self.assertIsNone(self.read(f"/api/invoices/{draft}")["number"])
        self.write(f"/api/readings/{water}", {"value": "8", "reason": "Verified photo"}, "PUT")
        self.write(f"/api/invoices/{draft}/issue", {})
        self.assertEqual(self.read(f"/api/invoices/{draft}")["number"], 2)
        self.assertEqual(self.read(f"/api/invoices/{draft}")["totals"]["KHR"], detail["totals"]["KHR"] + 2000)
        old_qr = self.client.get(f"/api/meters/{meters['electricity']}/sticker").content
        self.write("/api/scan/qr", {"photo": data_url(old_qr, "image/png")}, expected=422)

    def test_invoice_numbers_follow_issue_order_across_rooms(self):
        self.setup_property()
        first = self.book("Tenant of 001", "001", "2025-01-01")
        second = self.book("Tenant of 002", "002", "2025-01-01")
        for lease, room in ((first, "001"), (second, "002")):
            self.move(lease, "move-in", "2025-01-01", "10", "20")
            for meter in self.read("/api/overview")["meters"]:
                if meter["room"] == room:
                    self.write("/api/readings", {"meter": meter["id"], "on_date": "2025-02-01", "value": "30"})
        self.write("/api/invoices/generate", {})

        def first_draft(lease):
            return next(item for item in self.read(f"/api/agreements/{lease}")["invoices"]
                        if item["period_end"] == "2025-02-01")

        early, late = sorted([first_draft(first), first_draft(second)], key=lambda item: item["id"])
        self.assertIsNone(early["number"])
        self.assertIsNone(late["number"])
        for expected, invoice in enumerate((late, early), start=1):
            path = f"/api/invoices/{invoice['id']}"
            self.write(f"{path}/issue", {})
            self.assertEqual(self.read(path)["number"], expected)

    def test_excel_preview_rollback_and_permissions(self):
        request = self.client.get("/api/excel?template=true")
        self.assertEqual(request.status_code, 200)
        book = load_workbook(io.BytesIO(request.content))
        for index, sheet_row in enumerate(book["Rooms"].iter_rows(min_row=2), 1):
            sheet_row[1].value = "ground" if index <= 11 else "upper"
        tab = book["Tenants"]
        for legacy_column in ("bank", "bank_account", "opening_electricity", "opening_water"):
            tab.cell(row=1, column=tab.max_column + 1, value=legacy_column)
        values = {
            "room_number": "002", "name": "Spreadsheet tenant", "phone": "010000000",
            "status": "active", "move_in_date": "2025-01-01", "billing_start_on": "2025-07-01",
            "opening_electricity": 80, "opening_water": 12, "identity_number": "001234567",
            "bank": "ABA", "bank_account": "0009123", "gender": "ស្រី",
        }
        headers = [cell.value for cell in tab[1]]
        tab.append([values.get(column) for column in headers])
        tab.append([values.get(column) for column in headers])
        def file_data():
            output = io.BytesIO()
            book.save(output)
            return data_url(output.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertFalse(self.write("/api/excel", {"file": file_data(), "apply": True})["applied"])
        self.assertEqual(self.read("/api/tenants"), [])
        tab.delete_rows(3)
        self.assertEqual(self.write("/api/excel", {"file": file_data()})["issues"], [])
        self.assertEqual(self.read("/api/tenants"), [])
        self.assertTrue(self.write("/api/excel", {"file": file_data(), "apply": True})["applied"])
        workbook = load_workbook(io.BytesIO(self.client.get("/api/excel?full=true&floor=ground").content))
        exported = list(workbook["Tenants"].values)
        self.assertIn("001234567", exported[1])
        self.assertIn("0009123", exported[1])
        self.assertIn("010000000", exported[1])
        self.assertEqual(exported[1][exported[0].index("gender")], "ស្រី")
        self.write("/api/invoices/generate", {})
        self.assertEqual(min(row["period_start"] for row in self.read("/api/invoices")), "2025-07-01")
        self.login("staff")
        self.assertEqual(self.client.get("/api/tenants").status_code, 403)
        self.assertEqual(self.client.get("/api/excel?full=true").status_code, 403)
        room = self.read("/api/overview")["rooms"][1]
        self.assertEqual((room["tenant"], room["start_on"]), ("Spreadsheet tenant", "2025-01-01"))
        self.assertEqual(set(room), {"id", "floor", "state", "needs_setup", "tenant", "start_on"})
        self.assertEqual(self.client.post("/api/readings", json={}).status_code, 403)

    def test_simplified_register_uses_separately_imported_meter_readings(self):
        template = self.client.get("/api/excel?template=true")
        book = load_workbook(io.BytesIO(template.content))
        for room in book["Rooms"].iter_rows(min_row=2):
            room[1].value = "ground" if int(room[0].value) <= 11 else "upper"
        tab = book["Tenants"]
        headers = [cell.value for cell in tab[1]]
        self.assertNotIn("opening_water", headers)
        self.assertNotIn("opening_electricity", headers)
        fields = {"room_number": "001", "name": "Register example", "phone": "010000000",
                  "status": "active", "move_in_date": "2025-01-15", "billing_start_on": "2025-02-01"}
        tab.append([fields.get(key) for key in headers])
        readings = book["Meter Readings"]

        def file_data():
            buffer = io.BytesIO()
            book.save(buffer)
            return data_url(buffer.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        readings.append(["001", "2025-02-01", None, 100])
        self.assertTrue(self.write("/api/excel/meter-history", {"file": file_data(), "apply": True})["applied"])
        preview = self.write("/api/excel", {"file": file_data(), "apply": True})
        self.assertFalse(preview["applied"])
        self.assertIn("Missing water opening reading on 2025-02-01", preview["issues"][0])
        self.assertEqual(self.read("/api/tenants"), [])

        readings.cell(row=2, column=3, value=0)
        self.assertTrue(self.write("/api/excel/meter-history", {"file": file_data(), "apply": True})["applied"])
        self.assertTrue(self.write("/api/excel", {"file": file_data(), "apply": True})["applied"])
        room = self.read("/api/overview")["rooms"][0]
        self.assertEqual((room["state"], room["floor"]), ("active", "ground"))
        with database() as db:
            for kind, expected in (("electricity", "100"), ("water", "0")):
                reading = business.handover(db, room["lease"], kind, "move_in")
                self.assertEqual((reading["on_date"], reading["value"]), ("2025-02-01", expected))

    def test_room_profile_and_current_services(self):
        self.setup_property()
        tenant = self.write("/api/tenants", {
            "name": "Room profile test", "gender": "ប្រុស", "phone": "010000000", "identity_number": "001234567",
        })["id"]
        self.write(f"/api/tenants/{tenant}", {
            "name": "Room profile test", "phone": "010000000", "identity_number": "001234567", "telegram": "@example",
        }, "PUT")
        lease = self.write("/api/agreements", {"room": "001", "tenant": tenant,
                           "booked_on": "2025-01-01", "deposit_currency": "USD"})["id"]
        path = f"/api/agreements/{lease}"
        self.assertNotIn("services", self.read(path))
        self.move(lease, "move-in", "2025-01-01", "100", "20")
        meters = {item["kind"]: item["id"] for item in self.read("/api/overview")["meters"] if item["room"] == "001"}
        self.write("/api/readings", {"meter": meters["electricity"], "on_date": "2025-02-01", "value": "135"})
        replaced = self.write(f"/api/meters/{meters['electricity']}/replace", {
            "on_date": "2025-02-05", "final": "145", "initial": "2", "location": "Cabinet",
        })["id"]
        self.write("/api/readings", {"meter": replaced, "on_date": "2025-02-10", "value": "17"})
        self.write("/api/readings", {"meter": meters["water"], "on_date": "2025-02-10", "value": "26"})
        self.write(f"{path}/services", {"effective_on": "2025-02-01", "wifi": {"mode": "off"},
                   "trash": {"mode": "fixed", "rate": "7000", "currency": "KHR"}}, "PUT")
        self.write(f"{path}/services", {"effective_on": "2025-02-03", "wifi": {"mode": "standard"},
                   "trash": {"mode": "off"}}, "PUT")
        with patch.object(business, "today", return_value=date(2025, 2, 10)):
            profile = self.read(path)
        self.assertEqual(profile["tenant_profile"]["gender"], "ប្រុស")
        self.assertEqual(profile["tenant_profile"]["identity_number"], "001234567")
        self.assertEqual(profile["tenant_profile"]["telegram"], "@example")
        services = profile["services"]
        self.assertEqual(services["period_start"], "2025-02-01")
        self.assertEqual(services["metered"]["electricity"], {"usage": "25", "last_reading": "17", "as_of": "2025-02-10"})
        self.assertIsNone(services["metered"]["water"]["usage"])
        self.assertFalse(services["fixed"]["wifi"]["enabled"])
        self.assertEqual(services["fixed"]["trash"]["price"]["rate"], "7000")
        self.login("staff")
        self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.get(f"/api/tenants/{tenant}").status_code, 403)
        room = self.read("/api/overview")["rooms"][0]
        self.assertEqual(room["state"], "active")
        self.assertEqual((room["tenant"], room["start_on"]), ("Room profile test", "2025-01-01"))
        self.assertNotIn("rent", room)

    def test_synthetic_photo_scan_and_qr(self):
        meter = self.read("/api/overview")["meters"][0]
        qr = self.client.get(f"/api/meters/{meter['id']}/sticker").content
        scan = self.write("/api/scan/qr", {"photo": data_url(qr, "image/png")})
        self.assertEqual(scan["id"], meter["id"])
        if not shutil.which("tesseract"):
            self.skipTest("Tesseract is not installed.")
        photo = display_photo("00139.6")
        detected = self.write("/api/scan/meter", {"photo": photo})
        self.assertIn("00139.6", detected["suggestions"])
        self.write("/api/readings", {"meter": meter["id"], "on_date": self.now, "value": "139.6", "photo": photo})
        reading = self.read(f"/api/meters/{meter['id']}/history")["readings"][0]
        self.assertIsNone(reading["photo"])

    def test_meter_scan_focuses_on_the_selected_rotated_register(self):
        if not shutil.which("tesseract"):
            self.skipTest("Tesseract is not installed.")
        self.login("staff")
        display = Image.open(io.BytesIO(base64.b64decode(display_photo("00139.6").split(",")[1])))
        image = Image.new("RGB", (1040, 535), "#e6e6e6")
        image.paste(display, (200, 152))
        font = ImageFont.truetype("DejaVuSans.ttf", 72)
        ImageDraw.Draw(image).text((200, 35), "99999", font=font, fill="black")
        rotated = image.transpose(Image.Transpose.ROTATE_90)
        output = io.BytesIO()
        rotated.save(output, "PNG")
        photo = data_url(output.getvalue(), "image/png")
        corners = [[y / (image.height - 1), 1 - x / (image.width - 1)]
                   for x, y in ((200, 152), (849, 152), (849, 341), (200, 341))]
        result = self.write("/api/scan/meter", {"photo": photo, "corners": corners})
        self.assertEqual(result["suggestions"], ["00139.6"])
        preview = Image.open(io.BytesIO(base64.b64decode(result["preview"].split(",")[1])))
        self.assertGreater(preview.width, preview.height)
        self.write("/api/scan/meter", {"photo": photo, "corners": [corners[i] for i in (0, 2, 1, 3)]}, expected=422)

    def test_meter_scan_retries_single_line_and_reads_a_decimal_comma(self):
        self.login("staff")
        photo = display_photo("00139,6")
        passes = [SimpleNamespace(returncode=0, stdout=b""), SimpleNamespace(returncode=0, stdout=b"00139,6\n")]
        with patch.object(media.shutil, "which", return_value="/usr/bin/tesseract"), \
                patch.object(media.subprocess, "run", side_effect=passes) as run:
            result = self.write("/api/scan/meter", {"photo": photo})
        self.assertEqual(result["suggestions"], ["00139.6"])
        self.assertEqual([call.args[0][4] for call in run.call_args_list], ["6", "7"])

    def test_cleaned_meter_retry_requires_agreement_with_any_original_reading(self):
        crop = Image.new("RGB", (320, 80))
        cleaned = Image.new("RGB", (320, 80))
        incomplete = [("0277", 0.90)] * 6
        agrees = [("02787", 0.80)] * 6
        conflicts = [("02767", 0.72)] + incomplete[:5]
        with patch.object(meter_digits, "digit_predictions", side_effect=[incomplete, agrees]) as predict:
            self.assertEqual(meter_digits.suggest_five_digits(crop, cleaned), "02787")
            self.assertIs(predict.call_args.args[0], cleaned)
        with patch.object(meter_digits, "digit_predictions", side_effect=[conflicts, agrees]):
            self.assertIsNone(meter_digits.suggest_five_digits(crop, cleaned))

    def test_electricity_scan_finds_five_black_digits_in_a_full_photo(self):
        if not shutil.which("tesseract"):
            self.skipTest("Tesseract is not installed.")
        self.login("staff")
        image = Image.new("RGB", (900, 650), "#ddd")
        draw = ImageDraw.Draw(image)
        draw.rectangle((210, 241, 452, 294), fill="#222")
        draw.rectangle((453, 241, 612, 294), fill="#99322a")
        draw.text((307, 244), "02787", font=ImageFont.truetype("DejaVuSans.ttf", 34), fill="white")
        draw.text((470, 244), "6", font=ImageFont.truetype("DejaVuSans.ttf", 34), fill="white")
        draw.text((319, 338), "88219", font=ImageFont.truetype("DejaVuSans.ttf", 36), fill="black")

        def scan(image, **options):
            output = io.BytesIO()
            image.save(output, "PNG")
            return self.write("/api/scan/meter", {
                "photo": data_url(output.getvalue(), "image/png"),
                "find_window": True,
                **options,
            })

        result = scan(image, black_digits=True)
        self.assertIs(result.get("tentative"), True)
        self.assertEqual(result["suggestions"], ["02787"])
        self.assertIn("preview", result)
        result = scan(image, meter_kind="electricity")
        self.assertEqual(result["suggestions"], ["02787"])
        self.assertIn("confident", result)
        draw.rectangle((210, 241, 452, 294), fill="#ddd")
        self.assertEqual(scan(image, meter_kind="electricity"), {"suggestions": []})

    def test_water_scan_straightens_a_full_photo_and_keeps_leading_zeros(self):
        self.login("staff")
        image = Image.new("RGB", (840, 680), "#b5a88c")
        draw = ImageDraw.Draw(image)
        draw.ellipse((180, 100, 660, 580), fill="#7c7364", outline="#ae9051", width=30)
        draw.rectangle((275, 216, 565, 310), outline="#1c1c1c", width=6)
        draw.rectangle((287, 227, 554, 300), fill="#181818")
        draw.text((310, 227), "0032", font=ImageFont.truetype("DejaVuSans.ttf", 62), fill="white")
        draw.text((310, 350), "8999", font=ImageFont.truetype("DejaVuSans.ttf", 38), fill="#222")
        turned = image.rotate(58, expand=True, fillcolor="#b5a88c")
        output = io.BytesIO()
        turned.save(output, "PNG")
        body = {"photo": data_url(output.getvalue(), "image/png"), "find_window": True, "meter_kind": "water"}
        result = self.write("/api/scan/meter", body)
        self.assertEqual(result["suggestions"], ["0032"])
        self.assertIs(result["confident"], True)
        self.assertIn("preview", result)
        # JPEG compression previously made the printed 8999 below the dial
        # compete with the actual mechanical reading.
        compressed = io.BytesIO()
        turned.save(compressed, "JPEG", quality=86)
        with patch.object(telegram_meters, "fetch_photo", return_value=data_url(compressed.getvalue(), "image/jpeg")):
            self.assertEqual(telegram_records.album_reading({"photo": [{"file_id": "fake"}]}), {"water": "32"})

    def test_rolling_water_digits_require_review(self):
        crop = Image.new("RGB", (320, 110))
        upper = [("0089", .98)] * 6
        lower = [("0090", .98)] * 6
        with patch.object(meter_digits, "digit_predictions", side_effect=[upper, lower]):
            _, confident, _ = meter_digits.read_water_digits(crop)
        self.assertFalse(confident)

    def test_black_digit_scan_omits_the_red_wheel_and_returns_a_review_suggestion(self):
        self.login("staff")
        image = Image.new("RGB", (500, 120), "#262626")
        ImageDraw.Draw(image).rectangle((414, 0, 499, 119), fill="#a92a23")
        output = io.BytesIO()
        image.save(output, "PNG")
        body = {
            "photo": data_url(output.getvalue(), "image/png"),
            "corners": [[0, 0], [1, 0], [1, 1], [0, 1]],
            "black_digits": True,
        }
        votes = [("02787", 0.81)] * 4 + [("02797", 0.84), ("0277", 0.96)]
        with patch.object(media, "scan_text", return_value=iter(["0277", "0277"])), \
                patch.object(meter_digits, "digit_predictions", return_value=votes) as predict:
            result = self.write("/api/scan/meter", body)
        sent_crop = predict.call_args.args[0]
        self.assertLess(sent_crop.width, 560)
        self.assertLess(sent_crop.getpixel((sent_crop.width - 5, sent_crop.height // 2))[0], 65)
        self.assertEqual(result["suggestions"], ["02787"])
        self.assertIs(result["tentative"], True)
        uncertain = [("02787", 0.80)] * 3 + [("02797", 0.80)] * 3
        with patch.object(media, "scan_text", return_value=iter(["", ""])), \
                patch.object(meter_digits, "digit_predictions", return_value=uncertain):
            result = self.write("/api/scan/meter", body)
        self.assertEqual(result["suggestions"], [])

    def test_meter_scan_finds_an_outlined_register_and_ignores_a_green_room_sign(self):
        if not shutil.which("tesseract"):
            self.skipTest("Tesseract is not installed.")
        display = Image.open(io.BytesIO(base64.b64decode(display_photo("00139.6").split(",")[1])))
        image = Image.new("RGB", (1000, 650), "#ddd")
        image.paste(display, (152, 230))
        draw = ImageDraw.Draw(image)
        draw.text((200, 55), "99999", fill="black", font=ImageFont.truetype("DejaVuSans.ttf", 72))
        draw.rounded_rectangle((144, 224, 808, 427), radius=12, outline="#10ff20", width=6)
        image = image.transpose(Image.Transpose.ROTATE_180)
        output = io.BytesIO()
        image.save(output, "PNG")
        body = {"photo": data_url(output.getvalue(), "image/png"), "find_window": True}
        result = self.write("/api/scan/meter", body)
        self.assertEqual(result["suggestions"], ["00139.6"])
        self.assertGreater(result["corners"][0][0], result["corners"][1][0])
        self.assertIn("preview", result)

        sign = Image.new("RGB", (480, 320), "white")
        draw = ImageDraw.Draw(sign)
        draw.rectangle((40, 70, 440, 250), fill="#145b4d")
        draw.text((175, 100), "002", fill="#001836", font=ImageFont.truetype("DejaVuSans.ttf", 72))
        output = io.BytesIO()
        sign.save(output, "PNG")
        body["photo"] = data_url(output.getvalue(), "image/png")
        self.assertEqual(self.write("/api/scan/meter", body), {"suggestions": []})
        compressed = io.BytesIO()
        sign.save(compressed, "JPEG", quality=86)
        for photo in (body["photo"], data_url(compressed.getvalue(), "image/jpeg")):
            with patch.object(telegram_meters, "fetch_photo", return_value=photo):
                self.assertEqual(telegram_records.album_reading({"photo": [{"file_id": "fake"}]}), {"room": "002"})

    def test_move_in_bill_keeps_deposit_separate_and_credits_paid_rent(self):
        self.setup_property()
        lease = self.book("Move-in example", "003", "2025-01-01", "25")
        self.assertEqual(self.client.get(f"/print/move-in/{lease}").status_code, 422)
        self.write(f"/api/agreements/{lease}/move-in", {
            "start_on": "2025-01-01", "rent": "45", "rent_currency": "USD",
            "rent_received": "45", "rent_method": "bank", "rent_reference": "example-advance",
            "readings": {"electricity": {"value": "106.5"}, "water": {"value": "19"}},
            "staff_handover": True,
        })
        html = self.client.get(f"/print/move-in/{lease}")
        self.assertEqual(html.status_code, 200)
        for snippet in ("<h2>វិក្កយបត្រចូលស្នាក់នៅ", "ថ្ងៃចូលស្នាក់នៅ៖ 01/01/2025",
                        "01/02/2025", "106.5", "25.00 USD", "70.00 USD"):
            self.assertEqual(html.text.count(snippet), 2, snippet)
        handovers = self.read("/api/tasks")["tasks"]
        self.assertEqual([(item["room"], item["kind"]) for item in handovers], [("003", "handover")])

        self.move(lease, "move-out", "2025-01-16", "130.5", "21")
        end_bill = next(row["id"] for row in self.read(f"/api/agreements/{lease}")["invoices"]
                        if row["status"] == "draft")
        self.write(f"/api/agreements/{lease}/refund-advance", {"method": "cash"}, expected=422)
        self.write(f"/api/invoices/{end_bill}/issue", {})
        invoice = self.read(f"/api/invoices/{end_bill}")
        self.assertEqual(invoice["advance_credit"], {"amount": 2177, "currency": "USD"})
        self.assertEqual(invoice["balance"]["USD"], 0)
        self.assertEqual(self.read(f"/api/agreements/{lease}")["held"], 2500)
        report = self.read("/api/accounting?month=2025-01")["cash"]
        self.assertEqual(report["received"]["USD"], 4500)
        self.assertEqual(report["deposits_received"]["USD"], 2500)
        self.assertIn({"id": lease, "room": "003", "currency": "USD", "amount": 2323, "kind": "rent"},
                      self.read("/api/overview?include_actions=true")["actions"]["refunds"])
        self.write(f"/api/agreements/{lease}/refund-advance", {"method": "cash"})
        self.assertEqual(self.read(f"/api/agreements/{lease}")["move_in_bill"],
                         {"advance": 4500, "remaining": 0, "refund": 2323})
        self.assertEqual(self.read(f"/api/accounting?month={self.now[:7]}")["cash"]["rent_refunds"]["USD"], 2323)
        self.write(f"/api/agreements/{lease}/refund-advance", {"method": "cash"}, expected=422)

    def test_staff_tasks_queue_telegram_assignments_and_reminders(self):
        due = (today() + timedelta(days=1)).isoformat()
        token = f"{1000 + secrets.randbelow(9000)}:{secrets.token_urlsafe(18)}"
        chat_id = str(-(1 + secrets.randbelow(10**9)))
        with patch.dict(os.environ, {
            "ROOMRENT_TELEGRAM_TOKEN": token,
            "ROOMRENT_TELEGRAM_CHAT_ID": chat_id,
        }), patch.object(tasks, "telegram_call") as telegram:
            task_id = self.write("/api/tasks", {
                "kind": "clean", "room": "003", "due_on": due, "assignee": "Team A",
                "instructions": "Private tenant information for testing",
            })["id"]
            tasks.deliver_notifications()
            tasks.deliver_notifications()
            telegram.assert_called_once()
            method, payload = telegram.call_args.args
            self.assertEqual(method, "sendMessage")
            self.assertEqual(payload["chat_id"], chat_id)
            self.assertIn("Room 003", payload["text"])
            self.assertIn(due, payload["text"])
            self.assertNotIn("Private tenant", payload["text"])
            self.assertNotIn("entities", payload)
            self.assertEqual(self.read("/api/tasks")["tasks"][0]["telegram"], {"assigned": "sent", "due": "pending"})

            self.login("staff")
            self.write("/api/tasks", {"kind": "clean", "due_on": due}, expected=403)
            self.write(f"/api/tasks/{task_id}/cancel", {}, expected=403)
            self.write(f"/api/tasks/{task_id}/complete", {})
            with database(write=True) as db:
                db.execute("UPDATE task_notices SET next_attempt=0 WHERE task=? AND kind='due'", (task_id,))
            tasks.deliver_notifications()
            telegram.assert_called_once()
            self.assertEqual(self.read("/api/tasks")["tasks"][0]["state"], "done")
            self.assertEqual(self.client.get("/print/move-in/1").status_code, 403)

    def test_manual_room_meter_task_sends_alert_and_requires_both_readings(self):
        token = f"{1000 + secrets.randbelow(9000)}:{secrets.token_urlsafe(18)}"
        with patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": token, "ROOMRENT_TELEGRAM_CHAT_ID": "-9000001"}), \
                patch.object(tasks, "telegram_call") as telegram:
            task_id = self.write("/api/tasks", {
                "kind": "meter", "room": "002", "due_on": self.now, "notify": True, "assignee": "@meter_staff",
            })["id"]
            tasks.deliver_notifications()
            telegram.assert_called_once()
            payload = telegram.call_args.args[1]
            self.assertTrue(payload["text"].startswith("@meter_staff\n"))
            self.assertIn("Room 002", payload["text"])
            self.assertIn("Please record the water and electricity readings.", payload["text"])
            self.assertEqual(payload["entities"], [{"type": "mention", "offset": 0, "length": len("@meter_staff")}])
            self.assertEqual(self.read("/api/tasks")["tasks"][0]["telegram"], {"assigned": "sent"})
        self.login("staff")
        path = f"/api/tasks/{task_id}/readings"
        meters = {row["kind"]: row["id"] for row in self.read(path)["meters"]}
        self.write(f"/api/tasks/{task_id}/complete", {}, expected=422)
        self.assertFalse(self.write(path, {"meter": meters["electricity"], "value": "590"})["complete"])
        self.assertEqual(self.read("/api/tasks")["tasks"][0]["state"], "open")
        self.write("/api/readings", {"meter": meters["water"], "on_date": self.now, "value": "76"})
        self.assertEqual(self.read("/api/tasks")["tasks"][0]["state"], "done")

    def test_contact_import_links_rooms_without_creating_agreements(self):
        self.setup_property()
        workbook = load_workbook(io.BytesIO(self.client.get("/api/excel?template=true").content))
        columns = [cell.value for cell in workbook["Tenants"][1]]
        for room in ("001", "002"):
            fields = {"room_number": room, "name": "Register example", "identity_number": "000012345",
                      "move_in_date": "2025-09-08", "deposit": "25"}
            workbook["Tenants"].append([fields.get(column) for column in columns])
        buffer = io.BytesIO()
        workbook.save(buffer)
        payload = {"file": data_url(buffer.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                   "contacts_only": True}
        preview = self.write("/api/excel", payload)
        self.assertFalse(preview["issues"])
        self.assertEqual(len(preview["preview"]), 2)
        self.assertEqual(self.read("/api/tenants"), [])
        for _ in range(2):
            self.assertTrue(self.write("/api/excel", {**payload, "apply": True})["applied"])
        rooms = self.read("/api/overview")["rooms"][:2]
        self.assertEqual([room["registered_name"] for room in rooms], ["Register example"] * 2)
        self.assertTrue(all(room["needs_setup"] for room in rooms))
        self.assertEqual([room["reported_deposit"] for room in rooms], [2500, 2500])
        self.assertEqual(len(self.read("/api/tenants")), 1)
        self.assertEqual(self.read("/api/agreements"), [])
        self.assertEqual(self.read("/api/invoices?include_move_in=true"), [])
        self.login("staff")
        staff_rooms = self.read("/api/overview")["rooms"]
        self.assertEqual(staff_rooms[0]["registered_name"], "Register example")
        self.assertEqual(staff_rooms[0]["reported_move_in"], "2025-09-08")
        self.assertNotIn("registered_tenant", staff_rooms[0])
        self.assertNotIn("reported_deposit", staff_rooms[0])
        self.assertTrue(staff_rooms[0]["needs_setup"])
        self.assertFalse(staff_rooms[2]["needs_setup"])
        state = {"files": {kind: kind for kind in telegram_records.PHOTO_ORDER},
                 "values": {"room": "001", "electricity": "00576", "water": "0056"}}
        with database() as db:
            review, buttons = telegram_records.review(db, state)
        self.assertIn("Tenant: Register example", review)
        self.assertIn("Reported move-in: 08-09-2025", review)
        self.assertEqual(buttons, {"remove_keyboard": True})

    def test_profit_loss_allocates_billed_revenue_and_expenses_to_service_months(self):
        self.setup_property()
        lease = self.book("Profit test tenant", "001", "2025-01-20")
        self.write(f"/api/agreements/{lease}/move-in", {
            "start_on": "2025-01-20", "rent_currency": "USD", "rent_received": "10", "rent_method": "cash",
            "readings": {"electricity": {"value": "10"}, "water": {"value": "20"}},
        })
        for meter in self.read("/api/overview")["meters"]:
            if meter["room"] == "001":
                self.write("/api/readings", {"meter": meter["id"], "on_date": "2025-02-20",
                                             "value": "10" if meter["kind"] == "electricity" else "20"})
        self.write("/api/invoices/generate", {})
        invoice = next(item["id"] for item in self.read("/api/invoices?room=001") if item["period_end"] == "2025-02-20")
        self.write(f"/api/invoices/{invoice}/issue", {})
        self.write("/api/accounting/expenses", {
            "description": "Property services", "currency": "USD", "amount": "30",
            "starts_in": "2025-01", "months": 2, "paid_on": "2025-02-28",
        })
        self.write("/api/accounting/expenses", {
            "description": "Supplies", "currency": "KHR", "amount": "10000", "starts_in": "2025-01", "months": 1,
        })
        jan_path = "/api/accounting?month=2025-01&khr_per_usd=4000"
        january = self.read(jan_path)
        report = january["profit_loss"]
        self.assertEqual(report["revenue"]["rent"]["USD"], 1941)
        self.assertEqual(report["income"], {"USD": 1941, "KHR": 5817})
        self.assertEqual(report["expenses"], {"USD": 1500, "KHR": 10000})
        self.assertEqual(report["net"], {"USD": 441, "KHR": -4183})
        self.assertEqual(report["net_usd"], 336)
        self.assertEqual(january["cash"]["received"]["USD"], 1000)
        self.assertEqual(january["cash"]["deposits_received"]["USD"], 5000)
        february = self.read("/api/accounting?month=2025-02")["profit_loss"]
        self.assertEqual(february["income"], {"USD": 3059, "KHR": 9183})
        self.assertEqual(february["net"]["USD"], 1559)
        self.assertEqual(february["drafts"], 1)
        print_path = "/print/profit-loss/2025-01?khr_per_usd=4000"
        printout = self.client.get(print_path)
        self.assertEqual(printout.status_code, 200)
        for snippet in ("4.41 USD", "-4,183 រៀល", "3.36 USD", "?pdf=true&amp;khr_per_usd=4000"):
            self.assertIn(snippet, printout.text)
        self.assertEqual(self.client.get("/api/accounting?month=2025-01&khr_per_usd=0").status_code, 422)
        with patch.object(media, "pdf_bytes", return_value=b"%PDF-test"):
            pdf = self.client.get(f"{print_path}&pdf=true")
        self.assertIn("roomrent-profit-loss-2025-01.pdf", pdf.headers["content-disposition"])
        self.write(f"/api/invoices/{invoice}/void", {"reason": "Billing correction"})
        self.assertEqual(self.read(jan_path)["profit_loss"]["income"], {"USD": 0, "KHR": 0})
        self.login("staff")
        self.assertEqual(self.client.get(print_path).status_code, 403)

    def test_monthly_expenses_track_coverage_and_cash_by_currency(self):
        endpoint = "/api/accounting/expenses"
        wifi = {"description": "Wi-Fi", "amount": "90.01", "currency": "USD", "starts_in": "2025-10",
                "months": 9, "paid_on": "2025-09-30", "note": "Nine-month renewal"}
        self.write(endpoint, wifi)
        power = {"description": "Electricity", "amount": "12500", "currency": "KHR", "starts_in": "2025-10", "months": 1}
        expense = self.write(endpoint, power)["id"]
        self.write(endpoint, {**wifi, "starts_in": "2025-13"}, expected=422)
        self.write(endpoint, {**wifi, "amount": "0"}, expected=422)
        self.write(endpoint, {**wifi, "months": 0}, expected=422)

        def month(value):
            return self.read(f"/api/accounting?month={value}")

        september = month("2025-09")
        self.assertEqual(september["covered"], {"USD": 0, "KHR": 0})
        self.assertEqual(september["paid"], {"USD": 9001, "KHR": 0})
        october = month("2025-10")
        self.assertEqual(october["covered"], {"USD": 1001, "KHR": 12500})
        self.assertEqual(october["paid"], {"USD": 0, "KHR": 0})
        self.assertEqual(month("2026-06")["covered"]["USD"], 1000)
        self.assertEqual(month("2026-07")["expenses"], [])
        covered = [f"2025-{n:02}" for n in range(10, 13)] + [f"2026-{n:02}" for n in range(1, 7)]
        self.assertEqual(sum(month(key)["covered"]["USD"] for key in covered), 9001)
        self.write(f"{endpoint}/{expense}", {**power, "paid_on": "2025-11-01"}, "PUT")
        self.assertEqual(month("2025-10")["covered"]["KHR"], 12500)
        self.assertEqual(month("2025-11")["paid"]["KHR"], 12500)
        self.login("staff")
        self.assertEqual(self.client.get("/api/accounting").status_code, 403)
        self.write(endpoint, wifi, expected=403)

    def test_print_sample_without_creating_an_invoice(self):
        path = "/print/test-invoice"
        empty_header = self.client.get(path)
        self.assertIn('<a href="/#settings">កែព័ត៌មានផ្ទះជួល</a>', empty_header.text)
        self.assertIn('<p class="copy-label payment-account">QR សាកល្បង</p>', empty_header.text)
        self.setup_property()
        self.write("/api/settings", {**self.read("/api/settings"), "phone": "010 000 000"}, "PUT")
        template = self.read("/api/invoice-template")
        self.write("/api/invoice-template", {**template, "monthly_title": "Sample & receipt"}, "PUT")
        html = self.client.get(path)
        self.assertEqual(html.status_code, 200)
        self.assertEqual(html.text.count("Sample &amp; receipt៖ 001</h2>"), 2)
        self.assertEqual(html.text.count("TEST PRINT · DO NOT PAY"), 2)
        self.assertIn("Sample &amp; receipt", html.text)
        self.assertIn("id=\"print-page\"", html.text)
        self.assertEqual(html.text.count('alt="QR សាកល្បង"'), 2)
        self.assertEqual(html.text.count("Example property address"), 2)
        self.assertEqual(html.text.count("010 000 000"), 2)
        self.assertEqual(html.text.count("Example Bank &amp; Owner"), 1)
        payment_qr = self.read("/api/settings")["payment_qr"]
        photo = self.client.get(f"/api/photos/{payment_qr}").content
        self.assertNotIn(data_url(photo, "image/png"), html.text)
        self.assertEqual(self.read("/api/invoices?include_move_in=true"), [])
        self.assertEqual(self.read("/api/tenants"), [])
        self.login("staff")
        self.assertEqual(self.client.get(path).status_code, 403)

    def test_tenant_excel_can_add_and_update_contacts_after_preview(self):
        self.setup_property()
        path = "/api/excel/tenant-contacts"
        book = load_workbook(io.BytesIO(self.client.get(path).content))
        sheet = book["Tenants"]
        columns = {cell.value: cell.column for cell in sheet[1]}
        for room in ("001", "002"):
            row = {"room_number": room, "name": "Workbook example", "phone": "010000000",
                   "identity_number": "000012345", "move_in_date": "2025-01-01"}
            sheet.append([row.get(key) for key in columns])

        def payload(workbook):
            buffer = io.BytesIO()
            workbook.save(buffer)
            return {"file": data_url(buffer.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}

        incoming = payload(book)
        self.write(path, {**incoming, "apply": True}, expected=422)
        self.assertEqual(self.read("/api/tenants"), [])
        preview = self.write(path, incoming)
        self.assertEqual([item["status"] for item in preview["preview"]], ["new", "linked"])
        self.assertEqual(self.read("/api/tenants"), [])
        self.assertTrue(self.write(path, {**incoming, "apply": True, "preview_token": preview["preview_token"]})["applied"])
        tenant = self.read("/api/tenants")[0]
        self.assertEqual(tenant["rooms"], "001, 002")

        download = load_workbook(io.BytesIO(self.client.get(path).content))
        sheet = download["Tenants"]
        self.assertEqual([sheet.cell(row, columns["tenant_id"]).value for row in (2, 3)], [tenant["id"]] * 2)
        for row in (2, 3):
            sheet.cell(row, columns["name"], "Edited workbook example")
            sheet.cell(row, columns["phone"]).value = None
        changes = payload(download)
        preview = self.write(path, changes)
        self.assertEqual([item["status"] for item in preview["preview"]], ["updated", "unchanged"])
        self.assertEqual(self.read("/api/tenants")[0]["name"], "Workbook example")
        token = preview["preview_token"]
        self.write(f"/api/tenants/{tenant['id']}", {"name": "Intervening edit", "phone": "010000000",
                   "identity_number": "000012345"}, "PUT")
        self.write(path, {**changes, "apply": True, "preview_token": token}, expected=422)
        self.assertEqual(self.read("/api/tenants")[0]["name"], "Intervening edit")
        updated = self.write(path, changes)
        self.assertTrue(self.write(path, {**changes, "apply": True, "preview_token": updated["preview_token"]})["applied"])
        self.assertEqual(self.read("/api/tenants")[0]["name"], "Edited workbook example")
        self.assertEqual(self.read("/api/tenants")[0]["phone"], "010000000")

        sheet.cell(3, columns["name"], "Conflicting shared contact")
        conflict = self.write(path, {**payload(download), "apply": True})
        self.assertFalse(conflict["applied"])
        self.assertIn("same contact details", conflict["issues"][0])
        self.assertEqual(self.read("/api/tenants")[0]["name"], "Edited workbook example")
        self.assertEqual(self.read("/api/agreements"), [])
        self.assertEqual(self.read("/api/invoices?include_move_in=true"), [])
        self.login("staff")
        self.assertEqual(self.client.get(path).status_code, 403)
        self.write(path, incoming, expected=403)

    def test_walk_in_creates_one_occupied_room_without_a_separate_reservation(self):
        self.setup_property()
        path = "/api/rooms/001/register"
        body = {
            "new_tenant": {"name": "Walk-in", "phone": "012345678", "identity_number": "0001234",
                           "photo": data_url(media.sticker(7), "image/png")},
            "start_on": self.now, "deposit": "25", "deposit_currency": "USD", "deposit_on": self.now,
            "rent_received": "20", "rent_method": "cash", "staff_handover": True,
            "readings": {"electricity": {"value": "100"}, "water": {"value": "25"}},
        }
        self.login("staff")
        self.write(path, body, expected=403)
        self.login("owner")
        self.write(path, {**body, "deposit_on": ""}, expected=422)
        self.write(path, {**body, "readings": {"electricity": {"value": "100"}}}, expected=422)
        self.write(path, {**body, "start_on": (today() + timedelta(days=1)).isoformat()}, expected=422)
        self.assertEqual(self.read("/api/tenants"), [])
        self.assertEqual(self.read("/api/agreements"), [])
        with database() as db:
            self.assertIsNone(db.execute("SELECT id FROM photos WHERE kind='identity'").fetchone())
            self.assertIsNone(db.execute("SELECT id FROM readings").fetchone())
        lease = self.write(path, body)["id"]
        self.write(path, body, expected=422)
        self.assertEqual(len(self.read("/api/agreements")), 1)
        self.assertEqual(len(self.read("/api/tenants")), 1)
        agreement = self.read(f"/api/agreements/{lease}")
        self.assertEqual((agreement["room"], agreement["state"], agreement["start_on"]), ("001", "active", self.now))
        self.assertEqual((agreement["rent"], agreement["held"], agreement["move_in_bill"]["advance"]), (5000, 2500, 2000))
        self.assertTrue(agreement["tenant_profile"]["identity_photo"])
        self.assertEqual(self.client.get(f"/print/move-in/{lease}").status_code, 200)
        self.assertEqual([item["kind"] for item in self.read("/api/tasks")["tasks"]], ["handover"])
        self.assertEqual(self.read("/api/overview")["rooms"][0]["state"], "active")

    def test_walk_in_reuses_tenant_and_staff_readings_and_protects_pending_rooms(self):
        self.setup_property()
        tenant = self.write("/api/tenants", {"name": "Returning tenant", "phone": "012345678"})["id"]
        body = {"tenant": tenant, "start_on": self.now, "deposit_currency": "USD"}
        with database(write=True) as db:
            db.execute("INSERT INTO room_registrations(room,tenant,reported_deposit,reported_currency) VALUES (?,?,?,?)",
                       ("001", tenant, 2000, "USD"))
        self.write("/api/rooms/001/register", {**body, "readings": {
            "water": {"value": "15"}, "electricity": {"value": "100"}}}, expected=422)
        self.assertEqual(self.read("/api/overview")["rooms"][0]["reported_deposit"], 2000)
        self.login("staff")
        for meter in self.read("/api/overview")["meters"]:
            if meter["room"] == "012":
                self.write("/api/readings", {"meter": meter["id"], "on_date": self.now, "value": "15"})
        self.login("owner")
        self.write("/api/rooms/012/register", {**body, "new_tenant": {}}, expected=422)
        lease = self.write("/api/rooms/012/register", body)["id"]
        agreement = self.read(f"/api/agreements/{lease}")
        self.assertEqual((agreement["tenant"], agreement["state"], agreement["rent"]), (tenant, "active", 4000))
        self.assertEqual(len(self.read("/api/tenants")), 1)
        with database() as db:
            rows = db.execute("SELECT * FROM readings WHERE lease=? AND purpose='move_in'", (lease,)).fetchall()
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(row["recorded_by"] == "staff" and row["photo"] is None for row in rows))

    def test_registration_deposits_are_per_room_and_confirmed_once(self):
        self.setup_property()
        path = "/api/excel/tenant-contacts"
        start = "2025-01-01"
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        def workbook(usd, khr, received=None):
            book = load_workbook(io.BytesIO(self.client.get(path).content))
            sheet = book["Tenants"]
            sheet.delete_rows(2, sheet.max_row)
            for number, value, currency, day in [("001", usd, "USD", None), ("012", khr, "KHR", received)]:
                item = dict(room_number=number, name="Shared tenant", identity_number="001122",
                            move_in_date=start, deposit=value, deposit_currency=currency, deposit_date=day)
                sheet.append([item.get(cell.value) for cell in sheet[1]])
            buffer = io.BytesIO()
            book.save(buffer)
            return {"file": data_url(buffer.getvalue(), mime)}

        def apply(incoming):
            preview = self.write(path, incoming)
            self.assertEqual(preview["issues"], [])
            result = self.write(path, {**incoming, "apply": True, "preview_token": preview["preview_token"]})
            self.assertTrue(result["applied"])
            return preview["preview"]

        apply(workbook(None, None))
        rows = apply(workbook(12.35, 80000, start))
        self.assertEqual([item["status"] for item in rows], ["updated", "updated"])
        self.assertEqual(rows[0]["deposit"], "$12.35")
        self.assertEqual(rows[1]["deposit_date"], start)
        self.assertFalse(self.read("/api/agreements"))
        self.assertEqual(len(self.read("/api/tenants")), 1)
        exported = self.client.get(path).content
        self.assertEqual([item["status"] for item in apply({"file": data_url(exported, mime)})],
                         ["unchanged", "unchanged"])
        self.assertTrue(self.write(path, workbook(0, 1.5))["issues"])
        self.assertTrue(self.write(path, workbook(-1, None))["issues"])
        apply(workbook(None, None))
        rooms = self.read("/api/overview")["rooms"]
        self.assertEqual(rooms[11]["reported_deposit"], 80000)
        self.assertEqual(rooms[11]["reported_currency"], "KHR")
        self.assertEqual(rooms[11]["reported_deposit_on"], start)
        registration = dict(tenant=rooms[0]["registered_tenant"], reported_move_in=start,
                            reported_deposit=1235, reported_currency="USD", reported_deposit_on=None)
        activate = "/api/room-registrations/001/activate"
        body = dict(registration=registration, start_on=start, billing_start_on=self.now, deposit="12.35",
                    deposit_currency="USD", use_staff_readings=True, readings={"electricity": {"value": "42"}})
        self.login("staff")
        self.write(activate, body, expected=403)
        self.login("owner")
        self.assertIn("deposit", self.write(activate, body, expected=422)["error"])
        body["deposit_on"] = start
        self.assertIn("water", self.write(activate, body, expected=422)["error"])
        self.assertEqual(self.read("/api/agreements"), [])
        self.assertEqual(self.read("/api/overview")["rooms"][0]["reported_deposit"], 1235)
        body["readings"]["water"] = {"value": "12"}
        self.write(activate, {**body, "registration": {**registration, "reported_deposit": 0}}, expected=422)
        identifier = self.write(activate, body)["id"]
        self.write(activate, body, expected=422)
        rows = apply(workbook(99, 0))
        self.assertTrue(rows[0]["agreement_locked"])
        lease = self.read(f"/api/agreements/{identifier}")
        self.assertEqual((lease["state"], lease["deposit"], lease["deposit_on"]), ("active", 1235, start))
        self.assertEqual((lease["start_on"], lease["billing_start_on"]), (start, self.now))
        self.assertEqual(len(self.read("/api/agreements")), 1)
        rooms = self.read("/api/overview")["rooms"]
        self.assertFalse(rooms[0]["needs_setup"])
        self.assertEqual(rooms[11]["reported_deposit"], 0)
        self.assertIsNone(rooms[11]["reported_deposit_on"])

    def test_staff_meter_tasks_move_in_invoice_and_template(self):
        self.setup_property()
        template = self.read("/api/invoice-template")
        self.write("/api/invoice-template", {**template, "move_in_title": "Arrival & receipt"}, "PUT")
        lease = self.book("Meter workflow tenant", "001", "2025-01-01")
        start, end = "2025-01-01", "2025-02-01"
        opening = f"/api/agreements/{lease}/opening-readings/request"
        token = f"{1000 + secrets.randbelow(9000)}:{secrets.token_urlsafe(18)}"
        with patch.dict(os.environ, {"ROOMRENT_TELEGRAM_TOKEN": token, "ROOMRENT_TELEGRAM_CHAT_ID": "-9000001",
                                     "ROOMRENT_TELEGRAM_STAFF_USERNAME": "@default_staff"}), \
                patch.object(tasks, "telegram_call") as telegram:
            identifier = self.write(opening, {"on_date": start})["id"]
            self.assertEqual(self.write(opening, {"on_date": start})["id"], identifier)
            tasks.deliver_notifications()
            telegram.assert_called_once()
            self.assertIn("Room 001", telegram.call_args.args[1]["text"])
            self.assertTrue(telegram.call_args.args[1]["text"].startswith("@default_staff\n"))
            self.assertNotIn("Meter workflow tenant", telegram.call_args.args[1]["text"])
            self.assertEqual(self.client.get(f"/print/move-in/{lease}").status_code, 422)
            self.login("staff")
            path = f"/api/tasks/{identifier}/readings"
            meters = {row["kind"]: row["id"] for row in self.read(path)["meters"]}
            wrong = next(row["id"] for row in self.read("/api/overview")["meters"] if row["room"] == "002")
            self.write(path, {"meter": wrong, "value": "3"}, expected=422)
            self.write(f"/api/tasks/{identifier}/complete", {}, expected=422)
            self.assertFalse(self.write(path, {"meter": meters["electricity"], "value": "100"})["complete"])
            self.assertTrue(self.write(path, {"meter": meters["water"], "value": "20"})["complete"])
            self.login("owner")
            self.write(f"/api/agreements/{lease}/move-in", {
                "start_on": start, "rent_currency": "USD", "use_staff_readings": True,
            })
            self.write("/api/invoice-template", template, "PUT")
            self.assertIn("Arrival &amp; receipt", self.client.get(f"/print/move-in/{lease}").text)
            with patch("roomrent.app.today", return_value=date.fromisoformat(end)):
                self.write("/api/invoices/generate", {})
            board = self.read("/api/tasks")["tasks"]
            cutoff = next(row for row in board if row["meter_request"] == "cutoff")
            self.assertEqual(cutoff["due_on"], end)
            tasks.deliver_notifications()
            self.assertIn("វិក្កយបត្រប្រចាំខែ", telegram.call_args.args[1]["text"])
            invoices = self.read("/api/invoices?room=001&include_move_in=true")
            self.assertEqual(len(invoices), 2)
            self.assertEqual(next(row for row in invoices if row.get("type") == "move_in")["tenant_name"], "Meter workflow tenant")
            invoice = next(row["id"] for row in invoices if row["status"] == "draft")
            self.write(f"/api/invoices/{invoice}/issue", {}, expected=422)
            self.login("staff")
            for kind, value in (("electricity", "140"), ("water", "25")):
                self.write(f"/api/tasks/{cutoff['id']}/readings", {"meter": meters[kind], "value": value})
            self.login("owner")
            self.write(f"/api/invoices/{invoice}/issue", {})
            self.assertEqual(self.client.get(f"/print/invoice/{invoice}").status_code, 200)

    def test_meter_history_import_and_fixed_service_selection(self):
        self.setup_property()
        lease = self.book("Meter history example", "001", "2025-01-01")
        self.move(lease, "move-in", "2025-01-01", "100", "20")
        url = f"/api/agreements/{lease}/services"
        self.assertEqual(self.read(url)["rules"]["wifi"]["mode"], "standard")
        self.write(url, {"effective_on": "2025-01-01", "wifi": {"mode": "off"}, "trash": {"mode": "off"}}, "PUT")

        response = self.client.get("/api/excel/meter-history")
        self.assertEqual(response.status_code, 200)
        book = load_workbook(io.BytesIO(response.content))
        sheet = book["Meter Readings"]
        self.assertEqual(sheet.max_row, 1)
        sheet.append(["001", "2025-03-01", 30.5, 250])
        sheet.append([1, date(2025, 2, 1), 26, 200])

        def import_history(apply=False):
            buffer = io.BytesIO()
            book.save(buffer)
            return self.write("/api/excel/meter-history", {
                "apply": apply, "file": data_url(buffer.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            })

        self.assertEqual(import_history()["counts"], {"new": 4, "existing": 0})
        self.assertEqual(import_history(True)["counts"], {"new": 4, "existing": 0})
        self.assertEqual(import_history(True)["counts"], {"new": 0, "existing": 4})
        sheet.append(["001", "2025-02-01", 27, None])
        self.assertFalse(import_history(True)["applied"])
        self.assertIn("different reading", import_history()["issues"][0])

        self.write("/api/invoices/generate", {})
        bills = self.read(f"/api/agreements/{lease}")["invoices"]
        first = next(x["id"] for x in bills if x["period_end"] == "2025-02-01")
        next_bill = next(x["id"] for x in bills if x["period_end"] == "2025-03-01")
        self.write(f"/api/invoices/{first}/issue", {})
        first_detail = self.read(f"/api/invoices/{first}")
        self.assertEqual([line["kind"] for line in first_detail["lines"]], ["rent", "electricity", "water"])
        self.assertEqual(first_detail["totals"], {"USD": 5000, "KHR": 112000})
        html = self.client.get(f"/print/invoice/{first}").text
        self.assertNotIn(media.LABELS["wifi"], html)
        self.assertNotIn(media.LABELS["trash"], html)

        settings = {"effective_on": "2025-02-01", "wifi": {"mode": "fixed", "rate": "3.50", "currency": "USD"},
                    "trash": {"mode": "standard"}}
        self.write(url, {**settings, "effective_on": "2025-01-01"}, "PUT", 422)
        self.write(url, settings, "PUT")
        self.write(f"/api/invoices/{next_bill}/issue", {})
        detail = self.read(f"/api/invoices/{next_bill}")
        self.assertEqual(detail["totals"], {"USD": 5350, "KHR": 64000})
        for kind in ("wifi", "trash"):
            self.assertIn(media.LABELS[kind], self.client.get(f"/print/invoice/{next_bill}").text)
        self.assertEqual(self.read(f"/api/invoices/{first}")["totals"], first_detail["totals"])


if __name__ == "__main__":
    unittest.main()
