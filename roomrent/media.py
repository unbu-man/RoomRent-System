import base64
import io
import os
import re
import shutil
import subprocess
import unicodedata
from html import escape

import zxingcpp
from PIL import Image, ImageOps
from playwright.sync_api import Error as BrowserError, sync_playwright

from .store import FormError, money_text, one, photo_bytes, require

KHMER_DIGITS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
LABELS = {
    "rent": "ថ្លៃបន្ទប់", "electricity": "ថ្លៃភ្លើង", "water": "ថ្លៃទឹក",
    "wifi": "ថ្លៃវ៉ាយហ្វាយ", "trash": "ថ្លៃសំរាម",
}


def read_meter_qr(value):
    image = Image.open(io.BytesIO(photo_bytes(value)))
    barcode = zxingcpp.read_barcode(image, formats=zxingcpp.BarcodeFormat.QRCode)
    match = re.fullmatch(r"RR-METER:([1-9][0-9]{0,8})", barcode.text) if barcode else None
    if not match:
        raise FormError("No RoomRent meter sticker could be read. Select the meter or retake the photo.")
    return int(match[1])


def sticker(meter_id):
    barcode = zxingcpp.create_barcode(f"RR-METER:{meter_id}", zxingcpp.BarcodeFormat.QRCode)
    image = Image.fromarray(zxingcpp.write_barcode_to_image(barcode, size_hint=240))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def ocr(value, kind):
    image = Image.open(io.BytesIO(photo_bytes(value)))
    image = ImageOps.autocontrast(ImageOps.grayscale(image))
    output = io.BytesIO()
    image.save(output, "PNG")
    executable = shutil.which("tesseract")
    if not executable:
        return {"suggestions": [], "message": "Text scanning is unavailable on this server. Enter the details manually."}
    command = [executable, "stdin", "stdout", "--psm", "11" if kind == "identity" else "6"]
    if kind == "identity":
        command += ["-l", "khm+eng"]
    else:
        command += ["-l", "eng", "-c", "tessedit_char_whitelist=0123456789.,"]
    try:
        result = subprocess.run(command, input=output.getvalue(), capture_output=True, timeout=12)
    except (OSError, subprocess.TimeoutExpired):
        return {"suggestions": [], "message": "Text scanning timed out. Enter the details manually."}
    if result.returncode:
        return {"suggestions": [], "message": "The OCR language is unavailable. Enter the details manually."}
    raw = unicodedata.normalize("NFC", result.stdout.decode("utf-8", errors="replace")).strip().translate(KHMER_DIGITS)
    if kind == "identity":
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        ids = list(dict.fromkeys(re.findall(r"(?<!\d)\d{8,12}(?!\d)", raw)))
        labeled = re.search(r"(?:full\s*name|name|ឈ្មោះ)\s*[:：]?\s+([^\n\d]+)", raw, re.I)
        plausible = [
            line for line in lines if re.fullmatch(r"[A-Z][A-Z '\u2019-]{4,}", line)
            and " " in line and not any(word in line for word in ("CAMBODIA", "IDENTITY", "KINGDOM", "NATIONAL"))
        ]
        name = labeled.group(1).strip() if labeled else (plausible[0] if plausible else "")
        return {"identity_number": ids[0] if ids else "", "name": name, "suggestions": ids, "text": raw[:3000]}
    # A comma between thousands groups is a separator. A decimal point is preserved.
    raw = re.sub(r"(?<=\d),(\d{3})(?=\D|$)", r"\1", raw)
    suggestions = list(dict.fromkeys(re.findall(r"(?<![\d.])\d{1,12}(?:\.\d{1,6})?(?![\d.])", raw)))
    return {"suggestions": suggestions[:12], "text": raw[:1500]}


def document(title, body):
    return f"""<!doctype html><html lang="km"><head><meta charset="utf-8"><title>{escape(title)}</title>
<style>
@page {{ size: A4; margin: 12mm; }}
* {{ box-sizing: border-box }}
body {{ margin: 0 auto; color: #18202c; font: 11px 'Noto Sans Khmer', 'Khmer Sangam MN', sans-serif; }}
.copy {{ border: 1px solid #48515f; padding: 9mm; height: 132mm; margin-inline: 1px; overflow: hidden; }}
.copy + .copy {{ margin-top: 6mm; }}
.header {{ display: flex; align-items: center; border-bottom: 1px solid #526071; gap: 12px; padding-bottom: 8px; margin-bottom: 9px; }}
.header > div {{ flex: 1; }}
.header img {{ width: 74px; height: 74px; object-fit: contain }}
h1 {{ margin: 0; font-size: 19px }} h2 {{ margin: 2px 0; font-size: 15px }}
p {{ margin: 4px 0; overflow-wrap: anywhere }}
.meta {{ display: grid; grid-template-columns: 1fr 1fr; gap: 2px 16px; padding-bottom: 7px; }}
table {{ width: 100%; border-collapse: collapse; table-layout: fixed }}
th, td {{ border: 1px solid #83909e; padding: 5px 4px; text-align: center; overflow-wrap: anywhere }}
th {{ font-weight: bold; background: #edf2f6 }} td:first-child, th:first-child {{ text-align: left; width: 22% }}
.totals {{ font-weight: 700 }} .sign {{ display: flex; justify-content: space-around; margin-top: 17px }}
.receipt {{ height: auto; min-height: 87mm }} .notice {{ margin-top: 6px; font-size: 9px }}
@media screen {{ body {{ max-width: 190mm; padding: 6mm; background: white }} }}
</style></head><body>{body}</body></html>"""


def invoice_document(db, invoice):
    title = f"វិក្កយបត្រ RR-{invoice['id']:05}"
    business = invoice["business"]
    qr = one(db, "SELECT jpg FROM photos WHERE id=? AND kind='payment_qr'", (business["payment_qr"],))
    qr_html = '<img alt="QR" src="data:image/jpeg;base64,' + base64.b64encode(qr["jpg"]).decode() + '">' if qr else ""
    rows = ""
    replacement = False
    prorated = False
    for line in invoice["lines"]:
        rate = f"{line['rate']} {line['currency']}"
        old, new = line.get("opening", ""), line.get("closing", "")
        unit = " kWh" if line["kind"] == "electricity" else " m³"
        usage = f"{line['usage']}{unit}" if "usage" in line else ""
        if line.get("prorated"):
            prorated = True
            usage = f"{line['days']}/{line['nominal_days']} ថ្ងៃ"
        if line.get("opening_meter") != line.get("closing_meter"):
            replacement = True
        shown = [money_text(line["amount"], currency) if currency == line["currency"] else ""
                 for currency in ("USD", "KHR")]
        values = (LABELS[line["kind"]], old, new, usage, rate, *shown)
        rows += "<tr>" + "".join(f"<td>{escape(value)}</td>" for value in values) + "</tr>"
    totals = invoice["totals"]
    rows += f"""<tr class="totals"><td colspan="5">សរុប</td><td>{money_text(totals['USD'], 'USD')}</td>
<td>{money_text(totals['KHR'], 'KHR')}</td></tr>"""
    note = ""
    if replacement:
        note += "<p class='notice'>បានប្ដូរកុងទ័រក្នុងអំឡុងពេលនេះ។ ការប្រើប្រាស់សរុបគិតពីកុងទ័រទាំងពីរ។</p>"
    if prorated:
        note += "<p class='notice'>ថ្លៃសេវាប្រចាំខែត្រូវបានគិតតាមចំនួនថ្ងៃ។</p>"
    body = ""
    contact = [escape(business[key]) for key in ("address", "phone") if business[key]]
    for copy, image in (("ច្បាប់អ្នកជួល", qr_html), ("ច្បាប់ម្ចាស់ផ្ទះ", "")):
        subtitle = " · ".join([*contact, copy])
        body += f"""<section class="copy"><header class="header"><div>
<h1>{escape(business['business_name'])}</h1><h2>{title}</h2>
<p>{subtitle}</p>
</div>{image}</header>
<div class="meta">
<div>អ្នកជួល {escape(invoice['tenant_name'])}</div><div>បន្ទប់ {escape(invoice['room'])}</div>
<div>រយៈពេល {invoice['period_start']} → {invoice['period_end']}</div>
<div>ថ្ងៃចេញ {invoice['issued_on']} · ថ្ងៃកំណត់បង់ {invoice['due_on']}</div></div>
<table><thead><tr><th>បរិយាយ</th><th>លេខចាស់</th><th>លេខថ្មី</th><th>ចំនួនប្រើ</th><th>តម្លៃឯកតា</th><th>ដុល្លារ</th><th>រៀល</th></tr></thead>
<tbody>{rows}</tbody></table>{note}<div class="sign"><span>អ្នកបង់ប្រាក់ __________________</span><span>អ្នកទទួលប្រាក់ __________________</span></div></section>"""
    return document(title, body)


def refund_document(db, refund_id):
    refund = require(one(db, """
        SELECT s.*, l.room, l.deposit_currency, t.name, c.business_name
        FROM settlements s JOIN leases l ON l.id=s.lease JOIN tenants t ON t.id=l.tenant
        JOIN configuration c ON c.id=1 WHERE s.id=? AND s.kind='refund'
    """, (refund_id,)), "Refund not found.")
    title = f"បង្កាន់ដៃសងប្រាក់កក់ RF-{refund_id:05}"
    method = "សាច់ប្រាក់" if refund["method"] == "cash" else "ផ្ទេរតាមធនាគារ"
    amount = money_text(refund["amount"], refund["deposit_currency"])
    body = f"""<section class="copy receipt"><h1>{escape(refund['business_name'])}</h1>
<h2>{title}</h2><p>អ្នកជួល {escape(refund['name'])} · បន្ទប់ {escape(refund['room'])}</p>
<p>ប្រាក់បានសង {amount} · {refund['on_date']} · {method}</p>
<p>លេខយោង {escape(refund['reference'])}</p>
<div class="sign"><span>អ្នកទទួលប្រាក់ __________________</span><span>អ្នកសងប្រាក់ __________________</span></div></section>"""
    return document(title, body)


def pdf_bytes(html):
    try:
        with sync_playwright() as playwright:
            executable = os.getenv("ROOMRENT_CHROMIUM") or None
            with playwright.chromium.launch(executable_path=executable) as browser:
                page = browser.new_page()
                page.set_content(html, timeout=10000)
                return page.pdf(prefer_css_page_size=True, print_background=True)
    except BrowserError as error:
        raise FormError("PDF generation is unavailable. Open the print view to print or save as PDF.") from error
