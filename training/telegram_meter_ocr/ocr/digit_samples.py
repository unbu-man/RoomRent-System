"""Additional training cells from partial readings and rendered number wheels."""
import csv
import re

import cv2
import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFont

from .prepare_displays import DATASET, DIGITS, annotations, rectify

UNKNOWN = 10


def partial_rows():
    sources = {p: (kind, split, points, text) for p, kind, split, points, text in annotations()}
    seen = set()
    with (DATASET / "partial_digits.csv").open() as f:
        for row in csv.DictReader(f):
            path = (DATASET / row["photo"]).resolve()
            kind, split, points, complete = sources[path]
            text = row["visible_digits"]
            if (split != "train" or complete or path in seen or "?" not in text
                    or not re.fullmatch(r"[0-9?]{%d}" % DIGITS[kind], text)):
                raise ValueError(f"Invalid partial training row: {path}")
            seen.add(path)
            image = cv2.imread(str(path))
            yield rectify(image, points * image.shape[1::-1], kind), kind, text


def glyphs():
    # Use bundled faces so the same training recipe works on a Mac or Colab.
    bank = [[] for _ in range(10)]
    for digit in range(10):
        for face in (cv2.FONT_HERSHEY_SIMPLEX, cv2.FONT_HERSHEY_DUPLEX,
                     cv2.FONT_HERSHEY_PLAIN, cv2.FONT_HERSHEY_COMPLEX_SMALL, None):
            canvas = np.zeros((112, 100), np.uint8)
            if face is None:
                im = Image.fromarray(canvas)
                ImageDraw.Draw(im).text((5, 5), str(digit), fill=255, font=ImageFont.load_default(size=86))
                canvas = np.asarray(im)
            else:
                cv2.putText(canvas, str(digit), (8, 94), face, 4, 10, cv2.LINE_AA)
            x, y, w, h = cv2.boundingRect(canvas)
            bank[digit].append(canvas[y:y+h, x:x+w])
    return bank


def synthetic_cells(per_class=350, seed=42):
    """Render equal counts of 0–9 and examples that should trigger a retake."""
    bank = glyphs()
    rng = np.random.default_rng(seed)
    patches, labels = [], []
    for target in range(UNKNOWN+1):
        for _ in range(per_class):
            digit = target if target < UNKNOWN else int(rng.integers(10))
            face = int(rng.integers(len(bank[0])))
            height = int(rng.integers(15, 26))
            width = int(rng.integers(9, 18)) if digit != 1 else int(rng.integers(6, 12))
            spacing = height + int(rng.integers(3, 8))
            cx, cy = 12 + int(rng.integers(-2, 3)), 16 + int(rng.integers(-3, 4))
            rolling = target == UNKNOWN and rng.random() < .7
            if rolling:
                cy = 16 - spacing//2 + int(rng.integers(-1, 2))
            canvas = np.zeros((96, 48), np.uint8)
            for offset in (-1, 0, 1):
                top = 32 + cy + offset*spacing - height//2
                left = 12 + cx - width//2
                if 0 <= top <= len(canvas)-height:
                    glyph = bank[(digit + offset) % 10][face]
                    canvas[top:top+height, left:left+width] = cv2.resize(glyph, (width, height))
            patch = canvas[32:64, 12:36].copy()
            if target == UNKNOWN and not rolling:
                # Simulate a physical obstruction across the center of a wheel.
                x = int(rng.integers(3, 11))
                patch[6:26, x:x+10] = 0
            if rng.random() < .6:
                patch = cv2.GaussianBlur(patch, (5, 5), rng.uniform(.45, 1.3))
            patches.append(patch)
            labels.append(target)
    x = torch.tensor(np.stack(patches), dtype=torch.float32)[:, None]
    x = (x - x.mean((2, 3), keepdim=True)) / x.std((2, 3), keepdim=True).clamp_min(5)
    return x, torch.tensor(labels)


def jitter(batch):
    """Vary alignment and apparent wheel size independently for every cell."""
    n = len(batch)
    theta = torch.eye(2, 3).repeat(n, 1, 1)
    theta[:, 0, 0] += torch.empty(n).uniform_(-.15, .15)
    theta[:, 1, 1] += torch.empty(n).uniform_(-.13, .13)
    theta[:, 0, 1] = torch.empty(n).uniform_(-.10, .10)
    theta[:, 1, 0] = torch.empty(n).uniform_(-.06, .06)
    theta[:, :, 2] = torch.empty(n, 2).uniform_(-.15, .15)
    grid = torch.nn.functional.affine_grid(theta, batch.shape, align_corners=False)
    shifted = torch.nn.functional.grid_sample(batch, grid, padding_mode="border", align_corners=False)
    return shifted + .055 * torch.randn_like(shifted)


def specialist_cells(patches, covered=False, *, raw_channel=False):
    """Prepare both simulated and real grayscale cells for the second pass."""
    small = [cv2.resize(p, (24, 32), interpolation=cv2.INTER_AREA) for p in patches]
    values = np.asarray(small, dtype=np.float32)
    raw = values
    if covered:
        # Limit the impact of very dark obstructions and specular highlights.
        background, bright = np.percentile(values, [50, 95], axis=(1, 2), keepdims=True)
        values = np.clip(values, background, bright).astype(np.float32)
    # Retain shadows and glare alongside the clipped strokes in v6.
    x = torch.from_numpy(np.stack((values, raw), axis=1) if raw_channel else values[:, None])
    return (x-x.mean((2, 3), keepdim=True)) / x.std((2, 3), keepdim=True, correction=0).clamp_min(5)
