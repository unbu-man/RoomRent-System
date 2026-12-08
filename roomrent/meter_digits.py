"""Recognition for mechanical electricity counters with five whole-unit digits."""

import logging
import re
from collections import Counter
from functools import lru_cache

from PIL import Image, ImageChops, ImageOps

FIVE_DIGITS = re.compile(r"[0-9]{5}")
logger = logging.getLogger(__name__)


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


def suggest_five_digits(image):
    try:
        votes = Counter(text for text, score in digit_predictions(image) if FIVE_DIGITS.fullmatch(text) and score >= 0.70)
    except (ImportError, OSError, RuntimeError, ValueError):
        logger.warning("The five-digit meter recognizer is unavailable.", exc_info=True)
        return None
    if votes:
        text, count = votes.most_common(1)[0]
        # Keep this as a manual-review suggestion even when most variants agree.
        if count >= 4:
            return text
    return None
