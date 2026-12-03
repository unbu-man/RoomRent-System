import base64
import io
import os
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont

from roomrent import business, media
from roomrent.app import app
from roomrent.store import today


def data_url(content, mime):
    return f"data:{mime};base64," + base64.b64encode(content).decode()


def display_photo(text):
    image = Image.new("RGB", (650, 190), "white")
    font = ImageFont.truetype("DejaVuSans.ttf", 95)
    ImageDraw.Draw(image).text((32, 25), text, font=font, fill="black")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return data_url(buffer.getvalue(), "image/png")


class RentWorkflow(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.env = patch.dict(os.environ, {
            "ROOMRENT_DB": str(Path(self.directory.name) / "test.sqlite3"),
            "ROOMRENT_OWNER_PASSWORD": "owner-test-password",
            "ROOMRENT_STAFF_PASSWORD": "staff-test-password",
            "ROOMRENT_SECURE_COOKIE": "0",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = self.enterContext(TestClient(app))
        self.login("owner")
        self.now = today().isoformat()

    def login(self, role):
        result = self.client.post("/api/login", json={"role": role, "password": f"{role}-test-password"})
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
        }, "PUT")
        rates = dict(zip(business.CHARGES, ("1000", "2000", "10000", "5000")))
        self.write("/api/rates", {"effective_on": "2025-01-01", **{
            key: {"rate": amount, "currency": "KHR"} for key, amount in rates.items()
        }}, "PUT")

    def book(self, name, room, day, deposit="50"):
        tenant = self.write("/api/tenants", {"name": name, "phone": "012345678"})["id"]
        return self.write("/api/agreements", {
            "room": room, "tenant": tenant, "booked_on": day, "deposit": deposit,
            "deposit_currency": "USD", "deposit_on": day,
        })["id"]

    def move(self, agreement, event, day, electric, water):
        return self.write(f"/api/agreements/{agreement}/{event}", {
            "start_on" if event == "move-in" else "end_on": day, "rent_currency": "USD",
            "readings": {"electricity": {"value": electric}, "water": {"value": water}},
        })

    def test_monthly_invoice_payment_handover_and_refund(self):
        self.setup_property()
        old = self.book("Example tenant", "001", "2025-01-01")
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
        self.assertEqual(item["totals"], {"USD": 5000, "KHR": 127000})
        self.write(f"/api/invoices/{invoice}/pay", {
            "currency": "USD", "amount": "25", "on_date": self.now, "method": "cash",
        })
        self.assertEqual(self.read(f"/api/invoices/{invoice}")["balance"], {"USD": 2500, "KHR": 127000})
        html = self.client.get(f"/print/invoice/{invoice}")
        self.assertEqual(html.status_code, 200)
        self.assertEqual(html.text.count('class="bill-copy"'), 2)
        self.assertEqual(html.text.count("data:image/jpeg;base64,"), 1)
        for copy in ("ច្បាប់អ្នកជួល", "ច្បាប់ម្ចាស់ផ្ទះ"):
            self.assertEqual(html.text.count(copy), 1, copy)
        for snippet in ("តម្លៃបង់ជារៀល", "តម្លៃបង់ជាដុល្លារ", "01/02/2025", "127,000 រៀល", "012345678"):
            self.assertEqual(html.text.count(snippet), 2, snippet)
        self.assertEqual(html.text.count("50.00 USD"), 4)
        self.assertIn("វិក្កយបត្រ", html.text)
        self.move(old, "move-out", "2025-02-10", "235", "28.3")
        final = next(row["id"] for row in self.read(f"/api/agreements/{old}")["invoices"]
                     if row["period_end"] == "2025-02-10")
        final_record = self.read(f"/api/invoices/{final}")
        self.assertEqual(final_record["lines"][0]["amount"], 1607)
        bills = {row["kind"]: row["amount"] for row in final_record["lines"]}
        self.assertEqual((bills["electricity"], bills["water"]), (35000, 4600))
        self.write(f"/api/invoices/{final}/issue", {})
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
        self.write(f"/api/readings/{water}", {"value": "8", "reason": "Verified photo"}, "PUT")
        self.write(f"/api/invoices/{draft}/issue", {})
        self.assertEqual(self.read(f"/api/invoices/{draft}")["totals"]["KHR"], detail["totals"]["KHR"] + 2000)
        old_qr = self.client.get(f"/api/meters/{meters['electricity']}/sticker").content
        self.write("/api/scan/qr", {"photo": data_url(old_qr, "image/png")}, expected=422)

    def test_excel_preview_rollback_and_permissions(self):
        request = self.client.get("/api/excel?template=true")
        self.assertEqual(request.status_code, 200)
        book = load_workbook(io.BytesIO(request.content))
        for index, sheet_row in enumerate(book["Rooms"].iter_rows(min_row=2), 1):
            sheet_row[1].value = "ground" if index <= 11 else "upper"
        tab = book["Tenants"]
        values = {
            "room_number": "002", "name": "Spreadsheet tenant", "phone": "010000000",
            "status": "active", "move_in_date": "2025-01-01", "billing_start_on": "2025-07-01",
            "opening_electricity": 80, "opening_water": 12, "identity_number": "001234567",
            "bank": "ABA", "bank_account": "0009123",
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
        self.write("/api/invoices/generate", {})
        self.assertEqual(min(row["period_start"] for row in self.read("/api/invoices")), "2025-07-01")
        self.login("staff")
        self.assertEqual(self.client.get("/api/tenants").status_code, 403)
        self.assertEqual(self.client.get("/api/excel?full=true").status_code, 403)
        self.assertNotIn("tenant", self.read("/api/overview")["rooms"][1])
        self.assertEqual(self.client.post("/api/readings", json={}).status_code, 403)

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
        self.assertEqual(self.client.get(f"/api/photos/{reading['photo']}").headers["Content-Type"], "image/jpeg")


if __name__ == "__main__":
    unittest.main()
