import base64
import io
import re
from urllib.request import urlopen

from PIL import Image, ImageOps

from . import media, tasks
from .meter_digits import FIVE_DIGITS, FOUR_DIGITS
from .store import FormError, MAX_PHOTO_BYTES, one

SCAN_BUTTON = "Scan meter photo"
SCAN_GUIDE = "Send /scan 003 water or /scan 003 electricity. Use the room number you are checking."
METER_COMMAND = re.compile(r"/scan ([0-9]{1,3}) (electricity|water)", re.IGNORECASE)
PHOTO_PROMPT = "Room {room} · {kind}\nTake a photo of the meter and send it as a reply to this message."
PHOTO_CONTEXT = re.compile(re.escape(PHOTO_PROMPT).replace(r"\{room\}", "([0-9]{3})")
                           .replace(r"\{kind\}", "(Electricity|Water)"))
FILE_PATH = re.compile(r"(?:[\w-]+/)*[\w-]+\.(?:jpe?g|png|webp)", re.ASCII | re.IGNORECASE)


def scan_command(text):
    return text == SCAN_BUTTON or text.partition(" ")[0].lower() == "/scan"


def meter_room(text):
    match = METER_COMMAND.fullmatch(text.strip())
    return (match[1].zfill(3), match[2].lower()) if match else None


def active_meter(db, room, kind):
    return one(db, "SELECT id FROM meters WHERE room=? AND kind=? AND retired_on IS NULL", (room, kind))


def photo_prompt(db, text):
    if not (selection := meter_room(text)):
        return SCAN_GUIDE, None
    room, kind = selection
    if not active_meter(db, room, kind):
        return f"Room {room} has no active {kind} meter.", None
    return PHOTO_PROMPT.format(room=room, kind=kind.title()), {"force_reply": True}


def photo_meter(entry):
    caption = entry.get("caption")
    if isinstance(caption, str) and scan_command(caption.strip()):
        return meter_room(caption)
    replied = entry.get("reply_to_message") or {}
    sender = replied.get("from") or {}
    bot_id = tasks.bot_token().partition(":")[0]
    text = replied.get("text")
    if bot_id and str(sender.get("id")) == bot_id and sender.get("is_bot") is True and isinstance(text, str):
        if match := PHOTO_CONTEXT.fullmatch(text):
            return match[1], match[2].lower()
    return None


def fetch_photo(file_id):
    result = tasks.telegram_call("getFile", {"file_id": file_id})
    path = result.get("file_path") if isinstance(result, dict) else None
    if not isinstance(path, str) or not FILE_PATH.fullmatch(path):
        raise FormError("Telegram did not provide a supported photo. Send another photo to retry.")
    url = f"https://api.telegram.org/file/bot{tasks.bot_token()}/{path}"
    try:
        with urlopen(url, timeout=8) as response:
            photo = response.read(MAX_PHOTO_BYTES + 1)
    except OSError:
        # Keep the token embedded in the file URL out of messages and logs.
        raise tasks.TelegramError("RoomRent could not download the Telegram photo.") from None
    if len(photo) > MAX_PHOTO_BYTES:
        raise FormError("This photo is too large. Send it as a Telegram photo instead of a file.")
    extension = path.rsplit(".", 1)[-1].lower()
    subtype = "jpeg" if extension == "jpg" else extension
    return f"data:image/{subtype};base64," + base64.b64encode(photo).decode("ascii")


def photo_file_id(entry):
    photos = [photo for photo in entry["photo"] if photo.get("file_id")
              and photo.get("file_size", 0) <= MAX_PHOTO_BYTES]
    largest = max(photos, key=lambda photo: photo.get("width", 0) * photo.get("height", 0), default=None)
    return largest["file_id"] if largest else None


def digit_closeup(result):
    if not (preview := result.get("preview")):
        return None
    content = base64.b64decode(preview.partition(",")[2])
    with Image.open(io.BytesIO(content)) as crop:
        padding = max(0, (crop.width + 17) // 18 - crop.height)
        if not padding:
            return content
        output = io.BytesIO()
        ImageOps.expand(crop, (0, padding // 2, 0, padding - padding // 2), fill="white").save(output, "JPEG")
        return output.getvalue()


def scan_reading(photo, kind, *, confident_only=True):
    result = media.ocr(photo, "meter", find_window=True, meter_kind=kind)
    readings = result["suggestions"]
    pattern = FIVE_DIGITS if kind == "electricity" else FOUR_DIGITS
    reading = None
    if (not confident_only or result.get("confident") is True) and len(readings) == 1 and pattern.fullmatch(readings[0]):
        reading = readings[0]
    return reading, digit_closeup(result)


def read_photo(entry, kind):
    if not (file_id := photo_file_id(entry)):
        return "Send a smaller meter photo to retry.", None
    try:
        reading, preview = scan_reading(fetch_photo(file_id), kind)
    except (tasks.TelegramError, FormError, OSError):
        return "I could not open the photo. Send it again or take a new one.", None
    message = reading or "I could not read the digits clearly. Check the meter or send a closer photo."
    if preview:
        message += "\nTap the meter photo to zoom in and check the digits."
    return message, preview
