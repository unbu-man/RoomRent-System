"""Create YOLO pose labels and aligned OCR rows from the same original photos."""
import argparse
import csv
import hashlib
import os
import re
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "dataset"
KINDS = ("electricity", "water", "room")
DIGITS = dict(electricity=5, water=4, room=3)
SPLITS = ("train", "val", "test")


def active_split():
    """Return the optional assignment file for the isolated 80/10/10 experiment."""
    scheme = os.environ.get("ROOMRENT_SPLIT", "original")
    if scheme == "original":
        return None
    if scheme != "80-10-10":
        raise ValueError(f"Unknown split {scheme}")
    with (DATASET / "split_80_10_10.csv").open() as file:
        rows = list(csv.DictReader(file))
    mapping = {row["photo"]: row["split"] for row in rows}
    if len(mapping) != len(rows) or Counter(mapping.values()) != {"train": 48, "val": 6, "test": 6}:
        raise ValueError("Expected 48/6/6 distinct original photos")
    return mapping


def annotations():
    groups, seen, names = {}, set(), set()
    assignment = active_split()
    with (DATASET / "display_labels.csv").open() as manifest:
        for row in csv.DictReader(manifest):
            path = (DATASET / row["photo"]).resolve()
            kind, split, group = row["kind"], row["split"], row["group"]
            if assignment is not None:
                split = assignment.pop(row["photo"])
            reading = row["reading"]
            if not path.is_relative_to(DATASET / "images") or not path.is_file():
                raise ValueError(f"Invalid photo: {path}")
            digest = hashlib.sha256(path.read_bytes()).digest()
            if digest in seen or path.stem in names:
                raise ValueError(f"Duplicate photo or stem: {path}")
            seen.add(digest)
            names.add(path.stem)
            if kind not in KINDS or split not in SPLITS or not group or groups.setdefault(group, split) != split:
                raise ValueError(f"Invalid class, split or inconsistent group: {row}")
            if reading and not re.fullmatch(r"[0-9]{%d}" % DIGITS[kind], reading):
                raise ValueError(f"Invalid reading: {row}")
            points = np.array([[float(row[f"x_{end}"]), float(row[f"y_{end}"])]
                               for end in ("start", "end")])
            if not np.all((points > 0) & (points < 1)) or np.linalg.norm(points[1]-points[0]) < .01:
                raise ValueError(f"Invalid endpoints: {row}")
            yield path, kind, split, points, reading
    if assignment:
        raise ValueError('Split contains unknown photos')


def rectify(image, points, kind, *, vertical_pad=0):
    """Map the left and right edges of the reading to fixed-width character cells."""
    start, end = points
    dx, dy = end - start
    width = 40 * DIGITS[kind]
    height = {"electricity": 48, "water": 66, "room": 74}[kind] + 2*vertical_pad
    src = np.float32([start, end, start + [-dy, dx]])
    dst = np.float32([[0, height/2], [width, height/2], [0, height/2 + width]])
    return cv2.warpAffine(image, cv2.getAffineTransform(src, dst), (width, height),
                          borderMode=cv2.BORDER_REPLICATE)


def pose_label(points, shape, kind):
    # Include some bezel around the endpoints so that narrow displays are detectable.
    bounds = np.array(shape[1::-1])
    start, end = points
    axis = end - start
    side = np.array([-axis[1], axis[0]])
    corners = [(start+end)/2 + i*.64*axis + j*.38*side for i in (-1, 1) for j in (-1, 1)]
    low, high = np.min(corners, axis=0), np.max(corners, axis=0)
    low, high = np.clip(low / bounds, 0, 1), np.clip(high / bounds, 0, 1)
    values = [*((high+low)/2), *(high-low), *(start/bounds), 2, *(end/bounds), 2]
    return str(KINDS.index(kind)) + " " + " ".join(f"{v:.8f}" for v in values) + "\n"


def vary(image, rng):
    contrast = rng.uniform(.74, 1.26)
    image = cv2.addWeighted(image, contrast, image, 0, rng.uniform(-22, 22))
    if rng.random() < .4:
        image = cv2.GaussianBlur(image, (3, 3), rng.uniform(.35, 1.1))
    if rng.random() < .45:
        noise = rng.normal(0, rng.uniform(1, 5), image.shape[:2]).astype(np.int16)
        image = np.clip(image.astype(np.int16) + noise[:, :, None], 0, 255).astype(np.uint8)
    return image


def change_view(image, points, kind, rng):
    h, w = image.shape[:2]
    center = points.mean(axis=0)
    limit = 55 if kind == "water" else 12
    scale = rng.uniform(.88, min(2.6, .72 * min(w, h) / np.linalg.norm(points[1]-points[0])))
    matrix = cv2.getRotationMatrix2D(tuple(center), rng.uniform(-limit, limit), scale)
    offset = rng.uniform(-.14, .14, 2) * [w, h]
    matrix[:, 2] += offset
    moved = cv2.transform(points[None], matrix)[0]
    # Keep the entire display visible. Never reflect, flip, or cut through a digit.
    margin = np.linalg.norm(moved[1]-moved[0]) * .38
    if np.any(moved < margin) or np.any(moved > [w, h] - margin):
        return vary(image, rng), points
    view = cv2.warpAffine(image, matrix, (w, h), borderMode=cv2.BORDER_REPLICATE)
    return vary(view, rng), moved


def write_image(path, image, quality=94):
    if not cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, quality]):
        raise OSError(path)


def build(out, copies, rows, seed):
    records = list(annotations())
    if min(copies, rows) < 0 or {s for _, _, s, _, _ in records} != set(SPLITS):
        raise ValueError("Use nonnegative copy counts and all three splits.")
    out.mkdir(parents=True, exist_ok=False)
    for category in ("images", "labels", "ocr"):
        for split in SPLITS:
            (out / category / split).mkdir(parents=True)
    counts = Counter()
    with (out / "ocr.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["image_path", "kind", "reading", "split", "source"])
        for path, kind, split, normalized, reading in records:
            rng = np.random.default_rng([seed, int(hashlib.sha256(path.name.encode()).hexdigest()[:8], 16)])
            original = cv2.imread(str(path))
            if original is None:
                raise ValueError(f"Cannot read {path}")
            h, w = original.shape[:2]
            scale = min(1., 960 / max(w, h))
            base = cv2.resize(original, (round(w*scale), round(h*scale)), interpolation=cv2.INTER_AREA)
            points = normalized * base.shape[1::-1]
            for index in range(1 + (copies if split == "train" else 0)):
                image, pair = change_view(base, points, kind, rng) if index else (base, points)
                name = f"{path.stem}_{index:03}"
                write_image(out / "images" / split / f"{name}.jpg", image, int(rng.integers(73, 97)) if index else 97)
                (out / "labels" / split / f"{name}.txt").write_text(pose_label(pair, image.shape, kind))
                counts["pose", split] += 1
            if not reading:
                continue
            crop = rectify(original, normalized * [w, h], kind)
            ch, cw = crop.shape[:2]
            for index in range(1 + (rows if split == "train" else 0)):
                sample = crop
                if index:
                    matrix = cv2.getRotationMatrix2D((cw/2, ch/2), rng.uniform(-3, 3), rng.uniform(.97, 1.03))
                    matrix[:, 2] += rng.uniform(-2, 2, 2)
                    sample = vary(cv2.warpAffine(crop, matrix, (cw, ch), borderMode=cv2.BORDER_REPLICATE), rng)
                rel = f"ocr/{split}/{path.stem}_{index:03}.jpg"
                write_image(out / rel, sample, int(rng.integers(70, 98)) if index else 98)
                writer.writerow([rel, kind, reading, split, path.name])
                counts["ocr", split] += 1
    config = dict(path=str(out.resolve()), train="images/train", val="images/val", test="images/test",
                  names=list(KINDS), kpt_shape=[2, 3], flip_idx=[0, 1])
    (out / "data.yaml").write_text(yaml.safe_dump(config))
    print(f"Built {out} from {len(records)} photos.")
    for task in ("pose", "ocr"):
        print(task, {s: counts[task, s] for s in SPLITS})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=ROOT / "generated")
    p.add_argument("--copies", type=int, default=24, help="Extra detector views per training photo")
    p.add_argument("--rows", type=int, default=64, help="Extra OCR variants per labeled training photo")
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args()
    build(args.out.resolve(), args.copies, args.rows, args.seed)
