import base64
import binascii
import io
import json
import math
import os
import re
import shutil
import subprocess
import time
import unicodedata
from datetime import date, timedelta
from html import escape
from pathlib import Path

import zxingcpp
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps
from playwright.sync_api import Error as BrowserError, sync_playwright

from .meter_digits import (
    FIVE_DIGITS, clean_digit_window, find_black_register, find_water_registers,
    read_electricity_digits, read_water_digits, suggest_five_digits, trim_red_wheel,
)
from .store import MAX_PHOTO_BYTES, FormError, money_text, one, photo_bytes, photo_mime_type, require

KHMER_DIGITS = str.maketrans("០១២៣៤៥៦៧៨៩", "0123456789")
LABELS = {
    "rent": "ថ្លៃបន្ទប់", "electricity": "ថ្លៃភ្លើង", "water": "ថ្លៃទឹក",
    "wifi": "ថ្លៃវ៉ាយហ្វាយ", "trash": "ថ្លៃសំរាម",
}

def agreement_document(value):
    if not isinstance(value, str) or len(value) > MAX_PHOTO_BYTES * 4 // 3 + 100:
        raise FormError("Choose a photo or PDF up to 6 MB.")
    header, _, encoded = value.partition(",")
    if header.startswith("data:image/"):
        return "image/jpeg", photo_bytes(value)
    if header != "data:application/pdf;base64":
        raise FormError("Choose a JPEG, PNG, WebP, or PDF file.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except binascii.Error as error:
        raise FormError("This PDF could not be read.") from error
    if len(raw) > MAX_PHOTO_BYTES:
        raise FormError("Choose a photo or PDF up to 6 MB.")
    if not raw.startswith(b"%PDF-") or not raw.rstrip().endswith(b"%%EOF"):
        raise FormError("This PDF could not be read.")
    return "application/pdf", raw


def read_meter_qr(value):
    image = Image.open(io.BytesIO(photo_bytes(value)))
    barcode = zxingcpp.read_barcode(image, formats=zxingcpp.BarcodeFormat.QRCode)
    match = re.fullmatch(r"RR-METER:([1-9][0-9]{0,8})", barcode.text) if barcode else None
    if not match:
        raise FormError("No RoomRent meter sticker could be read. Select the meter or retake the photo.")
    return int(match[1])


def sticker(meter_id):
    return qr_png(f"RR-METER:{meter_id}")


def qr_png(text):
    barcode = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
    image = Image.fromarray(barcode.to_image(scale=8))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def outline_turn(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def outline_corners(image):
    # Look for bright green markup enclosing the digits, even on a green meter body.
    sample = image.copy()
    sample.thumbnail((1200, 1200))
    red, green, blue = sample.split()
    excess_green = ImageChops.subtract(green, ImageChops.lighter(red, blue))
    mask = ImageChops.multiply(
        excess_green.point([0] * 80 + [255] * 176),
        green.point([0] * 155 + [255] * 101),
    ).filter(ImageFilter.MedianFilter(3))
    bounds = mask.getbbox()
    if not bounds:
        return None

    # Seal small JPEG gaps and find the area inside the stroke.
    stroke = ImageOps.expand(mask.crop(bounds), border=2).filter(ImageFilter.MaxFilter(3))
    ImageDraw.floodfill(stroke, (0, 0), 128)
    inside = stroke.point([255] + [0] * 255)
    area = inside.histogram()[255]
    if not 100 <= area <= sample.width * sample.height / 2:
        return None

    # The first and last inside pixel on each row suffice for the convex hull.
    x0, y0 = bounds[:2]
    extremes = set()
    for y in range(inside.height):
        row = inside.crop((0, y, inside.width, y + 1)).getbbox()
        if row:
            extremes.update(((x0 + row[0] - 2, y0 + y - 2), (x0 + row[2] - 3, y0 + y - 2)))
    points = sorted(extremes)
    hull = []
    for side in (points, reversed(points)):
        chain = []
        for point in side:
            while len(chain) >= 2 and outline_turn(chain[-2], chain[-1], point) <= 0:
                chain.pop()
            chain.append(point)
        hull.extend(chain[:-1])

    # Fitting four corners lets the meter crop reuse manual selection's deskewing.
    while len(hull) > 4:
        corner = min(range(len(hull)), key=lambda i: outline_turn(hull[i - 1], hull[i], hull[(i + 1) % len(hull)]))
        hull.pop(corner)
    if len(hull) != 4:
        return None
    a, b, c, d = hull
    quad_area = (outline_turn(a, b, c) + outline_turn(a, c, d)) / 2
    if not 0.72 * area <= quad_area <= 1.22 * area:
        return None
    length = math.dist(a, b) + math.dist(c, d)
    height = math.dist(b, c) + math.dist(d, a)
    if max(length, height) < 1.35 * min(length, height):
        return None
    if length < height:
        hull = hull[1:] + hull[:1]
    if hull[0][0] > hull[1][0]:
        hull = hull[2:] + hull[:2]
    return [[x / (sample.width - 1), y / (sample.height - 1)] for x, y in hull]


def meter_window(image, corners):
    invalid = "Tap the four corners around the digits in order."
    if not isinstance(corners, list) or len(corners) != 4:
        raise FormError(invalid)
    for point in corners:
        if not isinstance(point, list) or len(point) != 2 or any(
            type(value) not in (int, float) or not 0 <= value <= 1 for value in point
        ):
            raise FormError(invalid)

    points = [(x * (image.width - 1), y * (image.height - 1)) for x, y in corners]
    edges = [(end[0] - start[0], end[1] - start[1])
             for start, end in zip(points, points[1:] + points[:1])]
    turns = [a[0] * b[1] - a[1] * b[0] for a, b in zip(edges, edges[1:] + edges[:1])]
    if any(turn <= 0 for turn in turns):
        raise FormError(invalid)
    top, right, bottom, left = (math.hypot(*edge) for edge in edges)
    width = (top + bottom) / 2
    height = (left + right) / 2
    if min(top, right, bottom, left) < 6 or width < height:
        raise FormError("Select the full row of digits or take a closer photo.")

    # Start above the first digit, then map the four corners to an upright strip.
    quad = tuple(value for index in (0, 3, 2, 1) for value in points[index])
    scale = min(1000 / width, 160 / height)
    return image.transform((round(width * scale), round(height * scale)),
                           Image.Transform.QUAD, quad, Image.Resampling.BICUBIC)


def ocr(value, kind, *, corners=None, find_window=False, black_digits=False, meter_kind=None):
    automatic = kind == "meter" and corners is None and find_window is True
    focused = kind == "meter" and (corners is not None or automatic)
    image = Image.open(io.BytesIO(photo_bytes(value, lossless=focused)))
    if automatic and meter_kind == "water":
        if result := scan_water_register(image):
            return result
    if automatic and meter_kind == "electricity":
        black_digits = True
    located_register = False
    if automatic:
        if black_digits is True:
            corners = find_black_register(image)
            located_register = corners is not None
        corners = corners or outline_corners(image)
        if corners is None:
            return {"suggestions": []}
    if focused:
        try:
            window = meter_window(image, corners)
        except FormError:
            if not automatic:
                raise
            return {"suggestions": []}
        if located_register and meter_kind == "electricity":
            digits = trim_red_wheel(window)
            preview = clean_digit_window(digits)
            reading, confident = read_electricity_digits(digits, preview)
            if reading:
                return meter_preview(preview, corners, [reading],
                                     confident=confident, tentative=not confident)
        result = focused_meter_ocr(window, corners, automatic and not located_register, black_digits is True)
        if (located_register or (automatic and meter_kind)) and result["suggestions"]:
            result["tentative"] = True
        return result

    gray = ImageOps.autocontrast(ImageOps.grayscale(image))
    scans = (("11", gray),) if kind == "identity" else (("6", gray), ("7", gray))
    detected = {"suggestions": []}
    try:
        for raw in scan_text(scans, kind):
            if kind == "identity":
                return identity_suggestions(raw)
            detected = meter_suggestions(raw)
            if detected["suggestions"]:
                break
    except FormError as error:
        return {"suggestions": [], "message": str(error)}
    return detected


def scan_water_register(image):
    candidates = []
    for corners in find_water_registers(image):
        try:
            window = meter_window(image, corners)
        except FormError:
            continue
        for preview, points in ((window, corners), (window.transpose(Image.Transpose.ROTATE_180), corners[2:] + corners[:2])):
            reading, clear, support = read_water_digits(preview)
            candidates.append((clear, support, reading, preview, points))
    if not candidates:
        return None

    clear, _, reading, preview, points = max(candidates, key=lambda hit: (hit[0], hit[1]))
    alternatives = {hit[2] for hit in candidates if hit[2] is not None}
    confident = clear and len(alternatives) == 1
    suggestions = [reading] if reading and len(alternatives) == 1 else []
    return meter_preview(clean_digit_window(preview), points, suggestions,
                         confident=confident, tentative=bool(suggestions) and not confident)


def meter_preview(image, corners, suggestions, **extra):
    output = io.BytesIO()
    image.save(output, "JPEG", quality=92)
    return {**extra, "suggestions": suggestions,
            "preview": "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii"),
            "corners": corners}


def focused_meter_ocr(window, corners, automatic, black_digits=False):
    # Try the other orientation for outlined photos. Keep the preview available
    # even if the OCR cannot agree on every digit.
    previews = [window, window.transpose(Image.Transpose.ROTATE_180)] if automatic else [window]
    if black_digits:
        previews = [trim_red_wheel(preview) for preview in previews]
    scans = []
    for preview in previews:
        gray = ImageOps.autocontrast(ImageOps.grayscale(preview), cutoff=2)
        if sum(gray.histogram()[:128]) > gray.width * gray.height / 2:
            gray = ImageOps.invert(gray)
        gray = gray.filter(ImageFilter.UnsharpMask(radius=1.5, percent=120, threshold=2))
        scans.extend(("7", ImageOps.expand(candidate, border=16, fill=255)) for candidate in
                     (gray, gray.point([0] * 155 + [255] * 101)))
    orientation = 0
    suggestions = []
    extra = {}
    try:
        text = list(scan_text(scans, "meter", require_confidence=True))
        matches = []
        for index in range(len(previews)):
            first, second = text[index * 2:index * 2 + 2]
            valid = FIVE_DIGITS.fullmatch(first) if black_digits else re.fullmatch(r"[0-9]+(?:[.,][0-9]+)*", first)
            if first == second and valid:
                reading = meter_suggestions(first)["suggestions"]
                if len(reading) == 1:
                    matches.append((index, reading))
        if len(matches) == 1:
            orientation, suggestions = matches[0]
    except FormError as error:
        extra["message"] = str(error)

    preview = previews[orientation]
    if black_digits:
        cleaned = clean_digit_window(preview)
        if not automatic and not suggestions:
            if possible := suggest_five_digits(preview, cleaned):
                suggestions = [possible]
                extra = {"tentative": True}
        preview = cleaned
    else:
        preview = preview.filter(ImageFilter.UnsharpMask(radius=1.5, percent=100, threshold=3))

    return meter_preview(preview, corners[2:] + corners[:2] if orientation else corners, suggestions, **extra)


def scan_text(scans, kind, *, require_confidence=False):
    executable = shutil.which("tesseract")
    if not executable:
        raise FormError("Text scanning is unavailable on this server. Enter the details manually.")
    options = ["-l", "khm+eng"] if kind == "identity" else ["-l", "eng", "-c", "tessedit_char_whitelist=0123456789.,"]
    if require_confidence:
        options.append("tsv")
    deadline = time.monotonic() + 12
    for mode, scan_image in scans:
        output = io.BytesIO()
        scan_image.save(output, "PNG")
        try:
            result = subprocess.run([executable, "stdin", "stdout", "--psm", mode, *options],
                                    input=output.getvalue(), capture_output=True,
                                    timeout=max(0.01, deadline - time.monotonic()))
        except (OSError, subprocess.TimeoutExpired) as error:
            raise FormError("Text scanning timed out. Enter the details manually.") from error
        if result.returncode:
            raise FormError("The OCR language is unavailable. Enter the details manually.")
        raw = result.stdout.decode("utf-8", errors="replace")
        if require_confidence:
            words = [line.split("\t", 11) for line in raw.splitlines() if line.startswith("5\t")]
            raw = words[0][11] if len(words) == 1 and float(words[0][10]) >= 60 else ""
        yield unicodedata.normalize("NFC", raw).strip().translate(KHMER_DIGITS)


def meter_suggestions(raw):
    # Preserve the existing thousands separator convention and recognize decimal commas.
    raw = re.sub(r"(?<=\d),(\d{3})(?=\D|$)", r"\1", raw)
    raw = re.sub(r"(?<=\d),(?=\d)", ".", raw)
    suggestions = list(dict.fromkeys(re.findall(r"(?<![\d.])\d{1,12}(?:\.\d{1,6})?(?![\d.])", raw)))
    return {"suggestions": suggestions[:12], "text": raw[:1500]}


def identity_suggestions(raw):
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    ids = list(dict.fromkeys(re.findall(r"(?<!\d)\d{8,12}(?!\d)", raw)))
    labeled = re.search(r"(?:full\s*name|name|ឈ្មោះ)\s*[:：]?\s+([^\n\d]+)", raw, re.I)
    plausible = [
        line for line in lines if re.fullmatch(r"[A-Z][A-Z '\u2019-]{4,}", line)
        and " " in line and not any(word in line for word in ("CAMBODIA", "IDENTITY", "KINGDOM", "NATIONAL"))
    ]
    name = labeled.group(1).strip() if labeled else (plausible[0] if plausible else "")
    return {"identity_number": ids[0] if ids else "", "name": name, "suggestions": ids, "text": raw[:3000]}


def invoice_font():
    system_font = Path("/usr/share/fonts/truetype/khmeros/KhmerOSsiemreap.ttf")
    path = Path(os.environ.get("ROOMRENT_SIEMREAP_FONT") or system_font).expanduser()
    try:
        font = path.read_bytes()
    except OSError:
        return ""
    if not font.startswith(b"\x00\x01\x00\x00"):
        return ""
    encoded = base64.b64encode(font).decode("ascii")
    return (
        "@font-face {font-family: 'RoomRent Siemreap'; "
        f"src: url(data:font/ttf;base64,{encoded}) format('truetype'); font-display: block;}}"
    )


def document(title, body, *, printing_tools=False, test_print=False, pdf_href="?pdf=true"):
    settings_link = '<a href="/#settings">កែព័ត៌មានផ្ទះជួល</a>' if test_print else ""
    toolbar = f"""
<div class="print-tools">
  {settings_link}
  <button type="button" id="print-page">បោះពុម្ព</button>
  <a href="{escape(pdf_href)}">ទាញយក PDF</a>
</div>
<script src="/print.js" defer></script>""" if printing_tools else ""
    return f"""<!doctype html><html lang="km"><head><meta charset="utf-8"><title>{escape(title)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
{invoice_font()}
@page {{ size: A4; margin: 10mm 12mm 12mm; }}
@page monthly-invoice {{ size: A4; margin: 8.5mm 12mm 12mm; }}
* {{ box-sizing: border-box }}
body {{ margin: 0 auto; color: #171717; font: 12px/1.45 'RoomRent Siemreap', 'Khmer OS Siemreap', 'Noto Serif Khmer', serif; }}
h1 {{ margin: 0; font-size: 19px }} h2 {{ margin: 2px 0; font-size: 15px }}
p {{ margin: 4px 0; overflow-wrap: anywhere }}
.receipt {{ border: 1px solid #303030; padding: 9mm; min-height: 87mm; }}
.sign {{ display: flex; justify-content: space-around; margin-top: 17px }}
.bill-copy {{ color: #171717; display: flex; flex-direction: column; min-height: 123mm; margin-inline: .4mm; break-inside: avoid; }}
.bill-copy + .bill-copy {{ margin-top: 17mm; }}
.copy-label {{ margin: 0 0 1mm; font-size: 9.5px; }}
.bill-head {{ display: grid; grid-template-columns: 26mm minmax(0,1fr) 31mm; gap: 2mm; align-items: center;
             min-height: 25.5mm; border: 1px solid #222; padding: 1mm 2mm; }}
.bill-head img {{ width: 25mm; height: 25mm; object-fit: contain; justify-self: start; }}
.bill-property {{ text-align: center; overflow-wrap: anywhere; }}
.bill-property h1 {{ font-size: 16px; }}
.bill-property h2 {{ font-size: 12px; }}
.bill-property p {{ font-size: 10px; line-height: 1.5; }}
.bill-contact {{ align-self: start; text-align: right; overflow-wrap: anywhere; }}
.bill-content {{ display: flex; flex: 1; flex-direction: column; margin-top: 3mm; border: 1px solid #222; }}
.bill-tenant {{ display: flex; gap: 2mm 5mm; flex-wrap: wrap; align-items: baseline; padding: 1mm 2mm; }}
.bill-tenant span {{ overflow-wrap: anywhere; }}
.bill-tenant strong {{ margin-left: auto; white-space: nowrap; }}
.bill-items {{ width: 100%; border-collapse: collapse; table-layout: fixed; }}
.bill-items th,.bill-items td {{ border: 1px solid #333; padding: .7mm 1.4mm; text-align: center; overflow-wrap: anywhere; }}
.bill-items th {{ font-size: 11px; }}
.bill-items th:first-child,.bill-items td:first-child {{ text-align: left; border-left: 0; }}
.bill-items th:last-child,.bill-items td:last-child {{ border-right: 0; }}
.bill-items .bill-amount {{ text-align: right; font-variant-numeric: tabular-nums; }}
.bill-items tfoot {{ font-weight: 700; }}
.bill-bottom {{ display: flex; flex: 1; flex-direction: column; padding: 1.5mm 2mm; }}
.bill-date {{ text-align: right; margin: 0; }}
.bill-bottom .sign {{ min-height: 18mm; margin: 1mm 0 2mm; text-align: center; }}
.bill-due {{ color: #9a2828; font-style: italic; margin: auto 0 0; padding-top: 2mm; }}
.notice {{ margin-top: 1mm; font-size: 9px; }}
.monthly .bill-copy {{ min-height: 124.5mm; font-size: 14px; line-height: 1.38; }}
.monthly .bill-copy + .bill-copy {{ margin-top: 19mm; }}
.monthly .copy-label {{ min-height: 4.8mm; margin: 0; font-size: 13px; }}
.monthly .bill-copy + .bill-copy .copy-label:not(.payment-account) {{ display: none; }}
.monthly .bill-head {{ position: relative; display: flex; justify-content: center;
                       min-height: 25.5mm; padding: 1mm 27mm; }}
.monthly .bill-copy + .bill-copy .bill-head {{ min-height: 27.5mm; }}
.monthly .bill-head img {{ position: absolute; left: .8mm; top: 50%; transform: translateY(-50%); }}
.monthly .bill-contact {{ position: absolute; top: 2.5mm; right: 7mm; max-width: 37mm; font-size: 13px; }}
.monthly .bill-property h1 {{ padding-inline: 12mm; font-size: 18px; }}
.monthly .bill-property h2 {{ margin: 0; font-size: 14px; }}
.monthly .bill-property p {{ margin: 1.2mm 0 0; font-size: 13px; }}
.monthly .bill-content {{ margin-top: 4mm; }}
.monthly .bill-copy + .bill-copy .bill-content {{ margin-top: 0; border-top: 0; }}
.monthly .bill-tenant {{ flex-wrap: nowrap; gap: 1mm; padding: .6mm 2mm; }}
.monthly .bill-tenant span:nth-child(1) {{ flex: 0 1 28%; min-width: 0; }}
.monthly .bill-tenant span:nth-child(2) {{ flex: 0 1 9%; min-width: 0; }}
.monthly .bill-tenant span:nth-child(3) {{ flex: 0 1 32%; min-width: 0; }}
.monthly .bill-tenant strong {{ margin-left: 0; }}
.monthly .bill-items th,.monthly .bill-items td {{ height: 7.25mm; padding-block: .5mm; }}
.monthly .bill-items th {{ font-size: inherit; }}
.monthly .bill-bottom {{ padding: .4mm 2mm 4mm; }}
.monthly .bill-date {{ padding-right: 7mm; word-spacing: .35em; }}
.monthly .bill-bottom .sign {{ justify-content: space-between; }}
.monthly .sign span {{ width: 41%; }}
.print-tools {{ display: none; }}
@media print {{
  .bill-stack.monthly {{ page: monthly-invoice; }}
  .monthly .bill-copy + .bill-copy {{ margin-top: 15mm; }}
  .monthly .bill-items th,.monthly .bill-items td {{ height: 6.5mm; }}
  .bill-stack.compact {{ zoom: .89; }}
  .bill-stack.compact .bill-copy {{ min-height: 118mm; line-height: 1.32; }}
  .bill-stack.compact .bill-copy + .bill-copy {{ margin-top: 7mm; }}
  .bill-stack.compact .bill-head {{ grid-template-columns: 23mm minmax(0,1fr) 25mm; }}
  .bill-stack.compact .bill-head img {{ width: 22mm; height: 22mm; }}
  .bill-stack.compact .bill-property h1 {{ font-size: 14px; line-height: 1.35; }}
  .bill-stack.compact .bill-property p {{ font-size: 9px; line-height: 1.4; }}
  .bill-stack.monthly.compact .bill-property h1 {{ font-size: 16px; }}
  .bill-stack.monthly.compact .bill-property p {{ font-size: 12px; }}
  .bill-stack.compact .bill-items th,.bill-stack.compact .bill-items td {{ padding-block: .5mm; }}
  .bill-stack.compact .bill-bottom .sign {{ min-height: 10mm; }}
}}
@media screen {{
  body {{ max-width: 198mm; padding: 5mm; background: white }}
  .print-tools {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; justify-content: flex-end; }}
  .print-tools a,.print-tools button {{ padding: 7px 12px; background: #19493a; color: white; border: 0;
                                        border-radius: 6px; font: inherit; text-decoration: none; cursor: pointer; }}
}}
@media screen and (max-width: 540px) {{
  body {{ padding: 8px; }}
  .bill-head {{ grid-template-columns: 15mm minmax(0,1fr) 20mm; }}
  .bill-head img {{ width: 15mm; height: 15mm; }}
  .bill-items th,.bill-items td {{ padding-inline: .5mm; font-size: 9px; }}
  .monthly .bill-head {{ padding: 6mm 16mm 1mm; }}
  .monthly .bill-contact {{ top: 1mm; right: 2mm; max-width: 50%; font-size: 9px; }}
  .monthly .bill-property h1 {{ padding-inline: 0; }}
  .monthly .bill-tenant {{ flex-wrap: wrap; font-size: 10px; }}
  .monthly .bill-tenant span:nth-child(n) {{ flex-basis: 48%; }}
  .monthly .bill-items td,.monthly .bill-items th {{ font-size: 9px; }}
}}
</style></head><body>{toolbar}{body}</body></html>"""


def bill_date(value):
    return date.fromisoformat(value).strftime("%d/%m/%Y")


def meter_report_document(db, report):
    title = "របាយការណ៍កត់លេខកុងទ័រប្រចាំខែ"
    year, month = report["month"].split("-")
    property_name = one(db, "SELECT business_name FROM configuration WHERE id=1")["business_name"]

    def meter_cell(meter):
        if not meter:
            return "—"
        if meter["on_date"] is None:
            return "មិនទាន់កត់"
        return f'{escape(meter["value"])} · {date.fromisoformat(meter["on_date"]):%d-%m-%Y}'

    rows = "".join(
        f'<tr><th scope="row">{escape(room)}</th><td>{meter_cell(meters.get("electricity"))}</td>'
        f'<td>{meter_cell(meters.get("water"))}</td></tr>'
        for room, meters in report["rooms"].items()
    )
    body = f"""
<header>
  <h1>{title}</h1>
  <p>{escape(property_name)}</p>
  <p>ខែ {month}/{year} · កុងទ័រដែលបានកត់ <strong>{report["recorded"]} / {report["total"]}</strong></p>
</header>
<table class="bill-items">
  <thead><tr><th scope="col" style="width: 17%">បន្ទប់</th><th scope="col">ភ្លើង (kWh)</th>
  <th scope="col">ទឹក (m³)</th></tr></thead>
  <tbody>{rows}</tbody>
</table>
"""
    return document(title, body, printing_tools=True)


def bill_amount(value, currency):
    if currency == "KHR":
        return f"{value:,} រៀល"
    return f"{money_text(value, currency).removeprefix('$')} USD"


def profit_loss_document(db, report):
    title = "របាយការណ៍ចំណេញ និងខាតប្រចាំខែ"
    year, month = report["month"].split("-")
    property_name = one(db, "SELECT business_name FROM configuration WHERE id=1")["business_name"]
    result = report["profit_loss"]

    def row(label, amounts):
        return (f'<tr><th scope="row">{label}</th><td class="bill-amount">{bill_amount(amounts["USD"], "USD")}</td>'
                f'<td class="bill-amount">{bill_amount(amounts["KHR"], "KHR")}</td></tr>')

    labels = {"rent": "ថ្លៃជួល", "electricity": "ថ្លៃភ្លើង", "water": "ថ្លៃទឹក", "wifi": "ថ្លៃ Wi-Fi", "trash": "ថ្លៃសំរាម"}
    income_rows = "".join(row(labels[kind], amounts) for kind, amounts in result["revenue"].items())
    combined = ""
    pdf_href = "?pdf=true"
    if rate := result.get("khr_per_usd"):
        pdf_href += f"&khr_per_usd={rate}"
        combined = (f'<p><strong>ចំណេញ ឬខាតសរុបគិតជា USD៖ {bill_amount(result["net_usd"], "USD")}</strong>'
                    f' · អត្រា {escape(rate)} KHR សម្រាប់ 1 USD</p>')
    draft_note = f'<p>វិក្កយបត្រព្រាងដែលពាក់ព័ន្ធនឹងខែនេះ៖ {result["drafts"]}</p>' if result["drafts"] else ""
    body = f"""
<header><h1>{title}</h1><p>{escape(property_name)}</p><p>ខែ {month}/{year}</p></header>
<table class="bill-items">
  <thead><tr><th scope="col" style="width: 48%">បរិយាយ</th><th scope="col">USD</th><th scope="col">KHR</th></tr></thead>
  <tbody>{income_rows}{row("ចំណូលសរុប", result["income"])}{row("ចំណាយសម្រាប់ខែនេះ", result["expenses"])}</tbody>
  <tfoot>{row("ចំណេញ ឬខាតសុទ្ធ", result["net"])}</tfoot>
</table>
{combined}
<p>ចំណូលពីវិក្កយបត្រដែលបានចេញ ត្រូវបានបែងចែកតាមថ្ងៃក្នុងរយៈពេលគិតថ្លៃ។
ចំណាយត្រូវបានគិតតាមខែដែលចំណាយនោះគ្របដណ្តប់។</p>
{draft_note}
"""
    return document(title, body, printing_tools=True, pdf_href=pdf_href)


def invoice_document(db, invoice):
    template = invoice.get("template", {})
    heading = template.get("monthly_title", "វិក្កយបត្រលេខ")
    reference = f"{invoice['number']:03}"
    title = f"{heading}៖ {reference}"
    rows = []
    replacement = False
    prorated = False
    lines = {line["kind"]: line for line in invoice["lines"]}
    for kind in ("rent", "water", "electricity", "wifi", "trash"):
        line = lines.get(kind)
        if not line:
            continue
        opening, closing = line.get("opening", ""), line.get("closing", "")
        usage = ""
        if kind == "rent":
            opening, closing = bill_date(invoice["period_start"]), bill_date(invoice["period_end"])
            usage = "១ ខែ"
        elif kind in ("water", "electricity"):
            unit = "kWh" if kind == "electricity" else "m³"
            usage = f"{line['usage']} {unit}"
            replacement |= line.get("opening_meter") != line.get("closing_meter")
        if line.get("prorated"):
            prorated = True
            usage = f"{line['days']}/{line['nominal_days']} ថ្ងៃ"
        cells = "".join(f"<td>{escape(value)}</td>" for value in (LABELS[kind], opening, closing, usage))
        amounts = "".join(
            f'<td class="bill-amount">{bill_amount(line["amount"], currency) if currency == line["currency"] else ""}</td>'
            for currency in ("KHR", "USD")
        )
        rows.append(f"<tr>{cells}{amounts}</tr>")
    if not any(kind in lines for kind in ("wifi", "trash")):
        rows.append(f"<tr><td>ផ្សេងៗ</td>{'<td></td>' * 5}</tr>")
    credit = invoice.get("advance_credit")
    if credit:
        amounts = "".join(
            f'<td class="bill-amount">{("−" + bill_amount(credit["amount"], currency)) if currency == credit["currency"] else ""}</td>'
            for currency in ("KHR", "USD")
        )
        rows.append(f'<tr><td colspan="4">កាត់ថ្លៃបន្ទប់ដែលបានបង់មុន</td>{amounts}</tr>')
    note = "<p class='notice'>TEST PRINT · DO NOT PAY</p>" if invoice.get("test_print") else ""
    if replacement:
        note += "<p class='notice'>បានប្ដូរកុងទ័រក្នុងអំឡុងពេលនេះ។ ការប្រើប្រាស់សរុបគិតពីកុងទ័រទាំងពីរ។</p>"
    if prorated:
        note += "<p class='notice'>ថ្លៃសេវាប្រចាំខែត្រូវបានគិតតាមចំនួនថ្ងៃ។</p>"
    issued_on = date.fromisoformat(invoice["issued_on"])
    issued = f"ថ្ងៃទី {issued_on.day} ខែ {issued_on.month} ឆ្នាំ {issued_on.year}"
    payment_note = template.get("payment_note", "បើហួសគិត២០០០៛/ថ្ងៃ")
    due = escape(f"សូមបង់ប្រាក់យ៉ាងយូរត្រឹមថ្ងៃទី {bill_date(invoice['due_on'])} {payment_note}".rstrip())
    compact = len(rows) >= 6 or (replacement and prorated)
    return two_copy_bill(db, title, invoice, rows, invoice["totals"], issued, due, note=note,
                         compact=compact, monthly=True)


def test_invoice_document(db, day, template):
    business = one(db, "SELECT business_name,address,phone,payment_qr_label,due_days FROM configuration WHERE id=1")
    if not business["payment_qr_label"]:
        business["payment_qr_label"] = "QR សាកល្បង"
    lines = [
        {"kind": "rent", "amount": 5000, "currency": "USD"},
        {"kind": "water", "amount": 10000, "currency": "KHR", "opening": "20", "closing": "25", "usage": "5"},
        {"kind": "electricity", "amount": 80000, "currency": "KHR", "opening": "100", "closing": "140", "usage": "40"},
        {"kind": "wifi", "amount": 10000, "currency": "KHR"},
        {"kind": "trash", "amount": 5000, "currency": "KHR"},
    ]
    return invoice_document(db, {
        "test_print": True, "number": 1, "template": template, "business": business, "room": "001",
        "tenant_name": "អ្នកជួលគំរូ", "tenant_gender": "—", "period_start": (day - timedelta(days=30)).isoformat(),
        "period_end": day.isoformat(), "issued_on": day.isoformat(),
        "due_on": (day + timedelta(days=business["due_days"] if business["due_days"] is not None else 5)).isoformat(),
        "lines": lines, "totals": {currency: sum(line["amount"] for line in lines if line["currency"] == currency)
                                   for currency in ("KHR", "USD")},
    })


def two_copy_bill(db, title, invoice, rows, totals, date_line, footer, *, note="", total_label="សរុប", compact=False,
                  monthly=False):
    business = invoice["business"]
    if invoice.get("test_print"):
        image = qr_png("RoomRent test print - no payment")
        qr_label_alt = "QR សាកល្បង"
    else:
        qr = one(db, "SELECT jpg FROM photos WHERE id=? AND kind='payment_qr'", (business["payment_qr"],))
        image = qr["jpg"] if qr else None
        qr_label_alt = "QR សម្រាប់បង់ប្រាក់"
    qr_html = "<span></span>"
    if image:
        encoded = base64.b64encode(image).decode("ascii")
        qr_html = f'<img alt="{qr_label_alt}" src="data:{photo_mime_type(image)};base64,{encoded}">'
    total_cells = "".join(
        f'<td class="bill-amount">{bill_amount(totals[currency], currency)}</td>'
        for currency in ("KHR", "USD")
    )
    body = []
    phone = f"ទូរស័ព្ទ៖ {escape(business['phone'])}" if business["phone"] else ""
    tenant_phone = escape(invoice.get("tenant_phone", ""))
    tenant_details = f"<span>ទូរស័ព្ទ៖ {tenant_phone}</span>" if tenant_phone or monthly else ""
    widths = (13.8, 15.6, 15.6, 16.9, 18.9, 19.2) if monthly else (13.5, 15.5, 15.5, 15.5, 20.5, 19.5)
    columns = "".join(f'<col style="width:{width}%">' for width in widths)
    description = '<th scope="col" aria-label="បរិយាយ"></th>' if monthly else '<th scope="col">បរិយាយ</th>'
    total_heading = f'<th scope="row" colspan="4">{total_label}</th>'
    if monthly:
        gender = escape(invoice.get("tenant_gender", ""))
        tenant_details = f"<span>ភេទ៖ {gender}</span>{tenant_details}"
        total_heading = f'<th scope="row">{total_label}</th><td></td><td></td><td></td>'
    qr_label = business.get("payment_qr_label", "") if monthly and image else ""
    account_label = f'<p class="copy-label payment-account">{escape(qr_label)}</p>' if qr_label else ""
    for renter, copy in ((True, "ច្បាប់អ្នកជួល"), (False, "ច្បាប់ម្ចាស់ផ្ទះ")):
        qr_markup = qr_html if renter or monthly else "<span></span>"
        label = account_label if renter and account_label else f'<p class="copy-label">{copy}</p>'
        body.append(f"""<section class="bill-copy" aria-label="{copy}">
{label}
<header class="bill-head">{qr_markup}<div class="bill-property">
<h1>{escape(business['business_name'])}</h1>
<p>{escape(business['address'])}</p><h2>{escape(title)}</h2>
</div><span class="bill-contact">{phone}</span></header>
<div class="bill-content">
<div class="bill-tenant"><span>ឈ្មោះអ្នកជួល៖ {escape(invoice['tenant_name'])}</span>
{tenant_details}<strong>បន្ទប់លេខ {escape(invoice['room'])}</strong></div>
<table class="bill-items"><colgroup>{columns}</colgroup>
<thead><tr>{description}<th scope="col">លេខចាស់</th><th scope="col">លេខថ្មី</th>
<th scope="col">ចំនួនប្រើ</th><th scope="col">តម្លៃបង់ជារៀល</th><th scope="col">តម្លៃបង់ជាដុល្លារ</th></tr></thead>
<tbody>{''.join(rows)}</tbody><tfoot><tr>{total_heading}{total_cells}</tr></tfoot></table>
<div class="bill-bottom"><p class="bill-date">{date_line}</p>
{note}<div class="sign"><span>អ្នកបង់ប្រាក់</span><span>អ្នកទទួលប្រាក់</span></div>
<p class="bill-due">{footer}</p>
</div></div></section>""")
    compact = compact or any(len(value) > limit for value, limit in (
        (business["business_name"], 60), (business["address"], 150),
        (business["phone"], 26), (invoice["tenant_name"], 70),
        (invoice.get("tenant_phone", ""), 26),
    ))
    stack = "bill-stack"
    if monthly:
        stack += " monthly"
    if compact:
        stack += " compact"
    return document(title, f'<main class="{stack}">{"".join(body)}</main>', printing_tools=True,
                    test_print=invoice.get("test_print", False))


def move_in_document(db, bill):
    heading = bill.get("template", {}).get("move_in_title", "វិក្កយបត្រចូលស្នាក់នៅ")
    title = f"{heading} MI-{bill['lease']:05}"
    rows = []
    charges = (
        ("ថ្លៃបន្ទប់ប្រចាំខែ", bill_date(bill["billing_start_on"]), bill_date(bill["period_end"]),
         bill["rent"], bill["rent_currency"]),
        ("ប្រាក់កក់ដែលបានទទួល", "", bill_date(bill["deposit_on"]) if bill["deposit"] and bill["deposit_on"] else "",
         bill["deposit"], bill["deposit_currency"]),
        ("ថ្លៃបន្ទប់ដែលបានបង់មុន", "", bill_date(bill["received_on"]) if bill["received_on"] else "",
         bill["advance"], bill["rent_currency"]),
    )
    for label, start, stop, amount, currency in charges:
        cells = "".join(f"<td>{value}</td>" for value in (label, start, stop, ""))
        amounts = "".join(
            f'<td class="bill-amount">{bill_amount(amount, key) if currency == key else ""}</td>'
            for key in ("KHR", "USD")
        )
        rows.append(f"<tr>{cells}{amounts}</tr>")
    for kind in ("water", "electricity"):
        if kind in bill["readings"]:
            value = escape(bill["readings"][kind])
            rows.append(f"<tr><td>{LABELS[kind]}</td><td></td><td>{value}</td><td></td><td></td><td></td></tr>")
    totals = {"KHR": 0, "USD": 0}
    totals[bill["deposit_currency"]] += bill["deposit"]
    totals[bill["rent_currency"]] += bill["advance"]
    start_line = f"ថ្ងៃចូលស្នាក់នៅ៖ {bill_date(bill['start_on'])}"
    footer = "ថ្លៃទឹក និងថ្លៃភ្លើង គិតនៅវិក្កយបត្រប្រចាំខែ។"
    note = ("<p class='notice'>ថ្លៃបន្ទប់ដែលបានបង់មុននឹងត្រូវកាត់ចេញពីវិក្កយបត្រប្រចាំខែ។</p>"
            if bill["advance"] else "")
    return two_copy_bill(db, title, bill, rows, totals, start_line, footer, note=note,
                         total_label="សរុបប្រាក់ដែលបានទទួល", compact=True)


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


def payment_document(db, payment_id):
    payment = require(one(db, """
        SELECT p.*,i.number,i.snapshot,l.room FROM payments p
        JOIN invoices i ON i.id=p.invoice JOIN leases l ON l.id=i.lease
        WHERE p.id=? AND p.method IN ('cash','bank') AND p.reversed_reason IS NULL AND i.status='issued'
    """, (payment_id,)), "Payment receipt is unavailable.")
    bill = json.loads(payment["snapshot"])
    business = bill["business"]
    title = f"បង្កាន់ដៃទទួលប្រាក់ PR-{payment_id:05}"
    method = "សាច់ប្រាក់" if payment["method"] == "cash" else "ផ្ទេរតាមធនាគារ"
    reference = f"<p>លេខយោង៖ {escape(payment['reference'])}</p>" if payment["reference"] else ""
    body = f"""<section class="receipt"><h1>{escape(business['business_name'])}</h1>
<p>{escape(business['address'])} · {escape(business['phone'])}</p>
<h2>{title}</h2>
<p>អ្នកជួល៖ {escape(bill['tenant_name'])} · បន្ទប់លេខ {escape(payment['room'])}</p>
<p>វិក្កយបត្រលេខ៖ {(payment['number'] or payment['invoice']):03}</p>
<p>ប្រាក់បានទទួល៖ <strong>{bill_amount(payment['amount'], payment['currency'])}</strong> · {method}</p>
<p>ថ្ងៃទទួលប្រាក់៖ {bill_date(payment['on_date'])}</p>{reference}
<div class="sign"><span>អ្នកបង់ប្រាក់ __________________</span><span>អ្នកទទួលប្រាក់ __________________</span></div></section>"""
    return document(title, body, printing_tools=True)


def pdf_bytes(html):
    try:
        with sync_playwright() as playwright:
            executable = os.getenv("ROOMRENT_CHROMIUM") or None
            with playwright.chromium.launch(executable_path=executable) as browser:
                page = browser.new_page()
                page.set_content(html, timeout=10000)
                page.evaluate("document.fonts.ready")
                return page.pdf(prefer_css_page_size=True, print_background=True)
    except BrowserError as error:
        raise FormError("PDF generation is unavailable. Open the print view to print or save as PDF.") from error
