"""Recognition for mechanical electricity counters with five whole-unit digits."""

import logging
import re
from collections import Counter
from functools import lru_cache

from PIL import Image, ImageChops, ImageOps

FIVE_DIGITS = re.compile(r"[0-9]{5}")
logger = logging.getLogger(__name__)


def find_black_register(image):
    """Locate the black five-wheel row beside a horizontal red fractional band."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None

    sample = image.copy()
    sample.thumbnail((1200, 1200))
    pixels = np.asarray(sample)
    red, green, blue = pixels.astype(np.int16).transpose(2, 0, 1)
    mask = ((red >= 50) & (red - np.maximum(green, blue) >= 20)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), dtype=np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    found = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < 110:
            continue
        center, (width, height), angle = cv2.minAreaRect(contour)
        if width < height:
            width, height, angle = height, width, angle + 90
        angle = (angle + 90) % 180 - 90
        if (height < 9 or not 2 * height <= width <= 6 * height or abs(angle) > 34
                or area < 0.70 * width * height):
            continue

        radians = np.deg2rad(angle)
        axis = np.array([np.cos(radians), np.sin(radians)])
        # The dark strip sits beside the red band and contrasts with the meter face.
        for direction in (1, -1):
            across = direction * axis
            down = np.array([-across[1], across[0]])
            seam = np.array(center) - width / 2 * across
            strip = seam + np.linspace(-0.90, -0.08, 17)[:, None] * width * across
            probe = strip + np.array([0, -0.80, 0.85])[:, None, None] * height * down
            px, py = np.rint(probe).astype(int).transpose(2, 0, 1)
            if (px.min() < 0 or py.min() < 0 or px.max() >= sample.width
                    or py.max() >= sample.height):
                continue
            middle, top, bottom = np.median(gray[py, px], axis=1)
            if min(top, bottom) - middle < 18:
                continue

            # Keep the five wheels and omit the mark to their left and the red wheel.
            corners = [seam + x * width * across + y * height * down
                       for x, y in ((-1.00, -0.18), (0.02, -0.18), (0.02, 0.59), (-1.00, 0.59))]
            if all(0 <= x <= sample.width - 1 and 0 <= y <= sample.height - 1 for x, y in corners):
                found.append([[float(x / (sample.width - 1)), float(y / (sample.height - 1))]
                              for x, y in corners])

    return found[0] if len(found) == 1 else None


def trim_red_wheel(image):
    """Remove a red fractional wheel to the right of the selected digit row."""
    middle = image.crop((0, image.height // 4, image.width, 3 * image.height // 4))
    red, green, blue = middle.split()
    excess_red = ImageChops.subtract(red, ImageChops.lighter(green, blue))
    mask = ImageChops.multiply(excess_red.point([0] * 14 + [255] * 242),
                              red.point([0] * 65 + [255] * 191))
    coverage = mask.resize((image.width, 1), Image.Resampling.BOX).tobytes()
    run = 0
    required = max(8, image.width // 25)
    for column in range(int(image.width * 0.55), image.width):
        run = run + 1 if coverage[column] >= 102 else 0
        if run == required:
            return image.crop((0, 0, column - run + 1, image.height))
    return image


def clean_digit_window(image):
    """Reduce speckle before stretching contrast on the digit strip."""
    gray = image.convert("L")
    if gray.height > 80:
        width = max(1, round(gray.width * 80 / gray.height))
        gray = gray.resize((width, 80), Image.Resampling.LANCZOS)
    try:
        import cv2
        import numpy as np
    except ImportError:
        return ImageOps.autocontrast(gray, cutoff=2).convert("RGB")

    denoised = cv2.fastNlMeansDenoising(np.asarray(gray), h=8, templateWindowSize=7, searchWindowSize=15)
    return ImageOps.autocontrast(Image.fromarray(denoised), cutoff=2).convert("RGB")


@lru_cache(maxsize=1)
def recognizer():
    from rapidocr_onnxruntime import RapidOCR

    # The pinned package includes the local PP-OCRv4 weights and its character table.
    return RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1).text_rec


def digit_predictions(image):
    import numpy as np

    reader = recognizer()
    decode = reader.postprocess_op
    allowed = [0] + [decode.dict[str(digit)] for digit in range(10)]  # Keep the CTC blank.
    _, model_height, model_width = reader.rec_image_shape
    gray = ImageOps.autocontrast(image.convert("L"), cutoff=3)
    for variant in (image, gray.convert("RGB"), ImageOps.invert(gray).convert("RGB")):
        for sample in (variant, variant.resize((352, 80), Image.Resampling.BICUBIC)):
            bgr = np.asarray(sample)[:, :, ::-1].copy()
            ratio = max(sample.width / sample.height, model_width / model_height)
            batch = reader.resize_norm_img(bgr, ratio)[None]
            probabilities = reader.session(batch)[0]
            restricted = np.zeros_like(probabilities)
            restricted[..., allowed] = probabilities[..., allowed]
            yield decode(restricted)[0]


def reading_votes(image):
    return Counter(text for text, score in digit_predictions(image)
                   if FIVE_DIGITS.fullmatch(text) and score >= 0.70)


def suggest_five_digits(image, cleaned):
    try:
        votes = reading_votes(image)
        for text, count in votes.most_common(1):
            if count >= 4:
                return text

        # A cleaned retry must agree across all six views. Keep an inconclusive
        # result if the original strip supported a different five-digit value.
        for text, count in reading_votes(cleaned).most_common(1):
            if count == 6 and not votes.keys() - {text}:
                return text
    except (ImportError, OSError, RuntimeError, ValueError):
        logger.warning("The five-digit meter recognizer is unavailable.", exc_info=True)
    return None
