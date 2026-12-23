"""Check generated labels, source partitions, and decoded image files before training."""
import argparse
import csv
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
import yaml

from .prepare_displays import ROOT, KINDS, SPLITS, DIGITS, annotations, pose_label


def check(data):
    config = yaml.safe_load((data / "data.yaml").read_text())
    if (Path(config["path"]).resolve() != data.resolve() or config["names"] != list(KINDS)
            or config["kpt_shape"] != [2, 3]):
        raise ValueError("Incompatible or moved dataset. Regenerate it here.")
    records = {path.stem: (kind, split, points, reading)
               for path, kind, split, points, reading in annotations()}
    counts = Counter()
    for split in SPLITS:
        folder = data / "images" / split
        if (data / config[split]).resolve() != folder.resolve():
            raise ValueError(f"Wrong YOLO image directory for {split}")
        if {p.stem for p in folder.glob("*.jpg")} != {p.stem for p in (data / "labels" / split).glob("*.txt")}:
            raise ValueError(f"Unpaired YOLO annotations in {split}")
        for photo in folder.glob("*.jpg"):
            source, index = photo.stem.rsplit("_", 1)
            kind, original_split, points, _ = records[source]
            image = cv2.imread(str(photo))
            if image is None or split != original_split or (split != "train" and int(index)):
                raise ValueError(f"Invalid image or split for {photo}")
            label = (data / "labels" / split / (photo.stem + ".txt")).read_text()
            values = np.array(label.split(), float)
            if (values.shape != (11,) or values[0] != KINDS.index(kind)
                    or values[7] != 2 or values[10] != 2):
                raise ValueError(f"Bad keypoints: {photo}")
            box = values[1:5]
            xy = values[[5, 6, 8, 9]].reshape(2, 2)
            if (not np.all((box > 0) & (box <= 1)) or not np.all((xy > 0) & (xy < 1))
                    or np.any(abs(xy-box[:2]) > box[2:]/2 + 1e-6)):
                raise ValueError(f"Row outside box: {photo}")
            if int(index) == 0 and label != pose_label(points * image.shape[1::-1], image.shape, kind):
                raise ValueError(f"Changed source annotation: {photo}")
            counts[source, "pose"] += 1
    seen = set()
    with (data / "ocr.csv").open() as file:
        for row in csv.DictReader(file):
            source = Path(row["source"]).stem
            kind, split, _, reading = records[source]
            rel = Path(row["image_path"])
            if (not reading or row["reading"] != reading or row["kind"] != kind or row["split"] != split
                    or rel in seen or rel.parent != Path("ocr") / split or rel.stem.rsplit("_", 1)[0] != source):
                raise ValueError(f"Invalid OCR record: {row}")
            seen.add(rel)
            crop = cv2.imread(str(data / rel))
            if crop is None or crop.shape[1] != 40 * DIGITS[kind]:
                raise ValueError(f"Bad crop: {rel}")
            counts[source, "ocr"] += 1
    for source, (_, split, _, reading) in records.items():
        for task in ("pose", "ocr"):
            n = counts[source, task]
            required = task == "pose" or bool(reading)
            if bool(n) != required or (split != "train" and n > 1):
                raise ValueError(f"Missing or duplicated {task} data: {source}")
    print(f"Checked {sum(counts.values())} images from {len(records)} original photos.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=ROOT / "generated")
    check(p.parse_args().data)
