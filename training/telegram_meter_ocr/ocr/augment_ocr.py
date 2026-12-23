"""Make additional training crops from the original, labeled training photographs."""
import argparse
import csv
import hashlib
from pathlib import Path

import cv2
import numpy as np

from .prepare_displays import ROOT, annotations, rectify, write_image


def transform(crop, rng):
    h, w = crop.shape[:2]
    # Keep the rotations modest. A few degrees at the far end of a long row
    # already moves the last digit by a sizable fraction of its height.
    angle = rng.uniform(-5, 5) * min(1., h * 3 / w)
    zoom = rng.uniform(.94, 1.045)
    matrix = cv2.getRotationMatrix2D((w/2, h/2), angle, zoom)
    matrix[:, 2] += rng.uniform(-1.5, 1.5, 2)
    sample = cv2.warpAffine(crop, matrix, (w, h), borderMode=cv2.BORDER_REPLICATE)
    # Vary resolution independently of geometry to mimic distant phone shots.
    scale = rng.uniform(.48, 1.)
    low = cv2.resize(sample, (round(w*scale), round(h*scale)), interpolation=cv2.INTER_AREA)
    sample = cv2.resize(low, (w, h), interpolation=cv2.INTER_CUBIC)
    light = np.linspace(*rng.uniform(.65, 1.3, 2), w)[None, :, None]
    gamma = rng.uniform(.75, 1.35)
    sample = 255 * np.power(sample.astype(np.float32)/255, gamma) * light
    sample += rng.normal(0, rng.uniform(.5, 3), (h, w, 1))
    sample = np.clip(sample, 0, 255).astype(np.uint8)
    if rng.random() < .35:
        sample = cv2.GaussianBlur(sample, (3, 3), rng.uniform(.45, 1.15))
    return sample, angle, zoom, scale


def build(out, copies, seed):
    if copies < 1:
        raise ValueError("Use a positive number of copies.")
    records = [r for r in annotations() if r[2] == "train" and r[4]]
    out.mkdir(exist_ok=False, parents=True)
    (out / "train").mkdir()
    with (out / "ocr.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["image_path", "kind", "reading", "split", "source", "angle", "zoom", "resolution"])
        for path, kind, _, pair, reading in records:
            image = cv2.imread(str(path))
            crop = rectify(image, pair * image.shape[1::-1], kind)
            rng = np.random.default_rng([seed, int(hashlib.sha256(path.name.encode()).hexdigest()[:8], 16)])
            for index in range(copies):
                sample, angle, zoom, scale = transform(crop, rng)
                rel = f"train/{path.stem}_{index:03}.jpg"
                write_image(out / rel, sample, int(rng.integers(60, 97)))
                writer.writerow([rel, kind, reading, "train", path.name, round(angle, 5),
                                 round(zoom, 5), round(scale, 5)])
    print(f"Wrote {len(records)*copies} new OCR images from {len(records)} training photos to {out}")


def check_extra(directory):
    allowed = {path.name: (kind, text) for path, kind, split, _, text in annotations()
               if split == "train" and text}
    seen = set()
    with (directory / "ocr.csv").open() as file:
        for row in csv.DictReader(file):
            rel = Path(row["image_path"])
            path = (directory / rel).resolve()
            if (row["split"] != "train" or allowed.get(row["source"]) != (row["kind"], row["reading"])
                    or rel.parent != Path("train") or not path.is_relative_to(directory.resolve())
                    or rel.stem.rsplit("_", 1)[0] != Path(row["source"]).stem):
                raise ValueError(f"Invalid extra training example: {row}")
            digest = hashlib.sha256(path.read_bytes()).digest()
            if digest in seen or cv2.imread(str(path)) is None:
                raise ValueError(f"Duplicate or unreadable image: {path}")
            seen.add(digest)
    if not seen:
        raise ValueError("No extra images found.")
    print(f"Verified {len(seen)} unique training-only images.")
    return len(seen)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "generated/extra")
    parser.add_argument("--copies", type=int, default=32)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if not args.check_only:
        build(args.out, args.copies, args.seed)
    check_extra(args.out)
