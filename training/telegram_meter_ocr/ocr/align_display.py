"""Refine noisy pose endpoints by matching the typical row layout of each class."""
import csv

import cv2
import numpy as np

from .prepare_displays import KINDS


def make_templates(data):
    samples = {kind: [] for kind in KINDS}
    with (data / "ocr.csv").open() as file:
        for row in csv.DictReader(file):
            if row["split"] != "train" or not row["image_path"].endswith("_000.jpg"):
                continue
            gray = cv2.imread(str(data / row["image_path"]), cv2.IMREAD_GRAYSCALE)
            if row["kind"] == "water" and np.median(gray) > 125:
                gray = 255-gray
            samples[row["kind"]].append((gray.astype(np.float32)-gray.mean())/max(gray.std(), 5))
    return {kind: np.mean(rows, axis=0).astype(np.float32) for kind, rows in samples.items()}


def refine(image, pair, template, kind):
    """Search around the predicted axis without using any expected reading."""
    start, end = pair
    axis = end - start
    th, tw = template.shape
    # Work on a small patch, leaving room to correct scale, skew and center.
    side = 240
    center = np.array([side/2, side/2])
    half = np.array([55., 0.])
    src = np.float32([start, end, start + [-axis[1], axis[0]]])
    dst = np.float32([center-half, center+half, center-half+[0, 110]])
    transform = cv2.getAffineTransform(src, dst)
    patch = cv2.warpAffine(image, transform, (side, side), borderMode=cv2.BORDER_REPLICATE)
    patch = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).astype(np.float32)
    best, selected = -1., pair
    angles = range(-48, 49, 6) if kind == "water" else range(-16, 17, 4)
    for angle in angles:
        rotation = cv2.getRotationMatrix2D(tuple(center), angle, 1.)
        rotated = cv2.warpAffine(patch, rotation, (side, side), borderMode=cv2.BORDER_REPLICATE)
        for width in range(74, 148, 8):
            height = round(width * th / tw)
            ref = cv2.resize(template, (width, height), interpolation=cv2.INTER_AREA)
            x, y = int((side-width)/2)-30, int((side-height)/2)-30
            area = rotated[y:y+height+60, x:x+width+60]
            matches = cv2.matchTemplate(area, ref, cv2.TM_CCOEFF_NORMED)
            _, peak, _, loc = cv2.minMaxLoc(matches)
            # Prefer a close fit near the detector when two regions look similar.
            score = peak - .002*np.linalg.norm(np.array(loc)-30) - .001*abs(width-110)
            if score > best:
                best = score
                left, mid = x+loc[0], y+loc[1]+height/2
                candidate = np.float32([[[left, mid], [left+width, mid]]])
                aligned = cv2.transform(candidate, cv2.invertAffineTransform(rotation))
                selected = cv2.transform(aligned, cv2.invertAffineTransform(transform))[0]
    return selected, float(best)
