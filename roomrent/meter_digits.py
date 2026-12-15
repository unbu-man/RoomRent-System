"""Locate and read the whole-unit digits on mechanical meters."""

import logging
import re
from collections import Counter
from functools import lru_cache

from PIL import Image, ImageChops, ImageOps

FIVE_DIGITS = re.compile(r"[0-9]{5}")
FOUR_DIGITS = re.compile(r"[0-9]{4}")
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
    chroma = red - np.maximum(green, blue)
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    for threshold in (20, 26):
        mask = ((red >= 50) & (chroma >= threshold)).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), dtype=np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        found = black_registers(sample, gray, contours)
        if len(found) == 1:
            return found[0]
    return None


def black_registers(sample, gray, contours):
    import cv2
    import numpy as np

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

            # Leave room for the first wheel when the red band is short or tilted.
            corners = [seam + x * width * across + y * height * down
                       for x, y in ((-1.10, -0.18), (0.02, -0.18), (0.02, 0.59), (-1.10, 0.59))]
            if all(0 <= x <= sample.width - 1 and 0 <= y <= sample.height - 1 for x, y in corners):
                found.append([[float(x / (sample.width - 1)), float(y / (sample.height - 1))]
                              for x, y in corners])

    return found


def find_water_registers(image):
    """Propose dark, framed mechanical-counter windows at any rotation."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    sample = image.convert("L")
    sample.thumbnail((900, 900))
    gray = np.asarray(sample)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    kernel = np.ones((5, 5), np.uint8)
    masks = [cv2.Canny(blurred, 20, 60)]
    masks.extend((blurred < np.percentile(blurred, p)).astype(np.uint8) for p in (10, 17, 25, 33))
    ranked = []
    for mask in masks:
        closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(closed, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area = cv2.contourArea(contour)
            if not 0.002 * gray.size < area < 0.12 * gray.size:
                continue
            center, (width, height), angle = cv2.minAreaRect(contour)
            if width < height:
                width, height, angle = height, width, angle + 90
            if height < 12 or not 1.65 <= width / height <= 4.7 or area < 0.51 * width * height:
                continue
            center = np.array(center)
            theta = np.deg2rad(angle)
            across = np.array([np.cos(theta), np.sin(theta)])
            down = np.array([-across[1], across[0]])
            strip = center + np.linspace(-0.36, 0.36, 18)[:, None] * width * across
            probe = strip + np.array([-0.68, 0, 0.68, -.3, -.15, .15, .3])[:, None, None] * height * down
            x, y = np.rint(probe).astype(int).transpose(2, 0, 1)
            if x.min() < 0 or y.min() < 0 or x.max() >= sample.width or y.max() >= sample.height:
                continue
            top, middle, bottom = np.median(gray[y[:3], x[:3]], axis=1)
            surround = np.median([top, bottom])
            contrast = surround - middle
            if contrast < 12:
                continue
            # Printed serial numbers can look like a dark strip on the center
            # scan line. A mechanical counter also has a dark background above
            # and below that line, between the light digits.
            if np.percentile(gray[y[3:], x[3:]], 65) > surround - 12:
                continue
            points = [center + x * width * across + y * height * down
                      for x, y in ((-.5, -.5), (.5, -.5), (.5, .5), (-.5, .5))]
            if all(0 <= x < sample.width - 1 and 0 <= y < sample.height - 1 for x, y in points):
                score = contrast + 50 * area / (width * height) - 8 * abs(width / height - 3)
                ranked.append((score, center, width, height, points))

    windows = []
    seen = []
    for _, center, width, height, points in sorted(ranked, key=lambda item: item[0], reverse=True):
        if any(np.linalg.norm(prior - center) < height * .4 and abs(span - width) < width * .18
               for prior, span in seen):
            continue
        seen.append((center, width))
        windows.append([[float(x / (sample.width - 1)), float(y / (sample.height - 1))] for x, y in points])
        if len(windows) == 4:
            break
    return windows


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


def digit_votes(predictions, pattern, minimum):
    return Counter(text for text, score in predictions if pattern.fullmatch(text) and score >= minimum)


def crop_digit_row(image, left, top, right, bottom):
    return image.crop((round(left * image.width), round(top * image.height),
                       round(right * image.width), round(bottom * image.height)))


def read_electricity_digits(image, cleaned):
    """Return a suggestion and whether it holds across different crops or processing."""
    try:
        original = list(digit_predictions(image))
        denoised = list(digit_predictions(cleaned))
        votes = digit_votes(original, FIVE_DIGITS, .70)
        cleaned_votes = digit_votes(denoised, FIVE_DIGITS, .70)
        for text, count in votes.most_common(1):
            if count >= 4:
                raw_clear = digit_votes(original, FIVE_DIGITS, .89)[text] >= 5
                cleaned_clear = digit_votes(denoised, FIVE_DIGITS, .86)[text] >= 5
                if raw_clear and cleaned_clear and not (votes.keys() | cleaned_votes.keys()) - {text}:
                    return text, True
                inset = crop_digit_row(image, .02, .22, .985, .79)
                inset_votes = digit_votes(digit_predictions(inset), FIVE_DIGITS, .90)
                agreement = inset_votes[text] >= 5 and not (votes.keys() | cleaned_votes.keys() | inset_votes.keys()) - {text}
                return text, agreement
        for text, count in cleaned_votes.most_common(1):
            if count == 6 and not votes.keys() - {text}:
                return text, False
    except (ImportError, OSError, RuntimeError, ValueError):
        logger.warning("The electricity meter recognizer is unavailable.", exc_info=True)
    return None, False


def read_water_digits(window):
    """Read the main four-wheel row while testing two crops for rolling digits."""
    try:
        upper = list(digit_predictions(crop_digit_row(window, .04, .12, .87, .80)))
        lower = list(digit_predictions(crop_digit_row(window, .04, .28, .87, .82)))
    except (ImportError, OSError, RuntimeError, ValueError):
        logger.warning("The water meter recognizer is unavailable.", exc_info=True)
        return None, False, 0

    evidence = digit_votes(upper + lower, FOUR_DIGITS, .65)
    best = evidence.most_common(1)
    if not best:
        return None, False, 0
    reading, support = best[0]
    first = digit_votes(upper, FOUR_DIGITS, .87)
    second = digit_votes(lower, FOUR_DIGITS, .87)
    clear = min(first[reading], second[reading]) >= 5 and len(evidence) == 1
    return (reading if support >= 4 else None), clear, support


def reading_votes(image):
    return digit_votes(digit_predictions(image), FIVE_DIGITS, .70)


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
