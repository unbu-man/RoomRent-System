"""Suggest the digits in a full photo, or test the entire detector-to-reader pipeline."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from ultralytics import YOLO

from .display_ocr import cells, reader
from .digit_samples import UNKNOWN, specialist_cells
from .align_display import refine
from .wheel_ocr import recheck, aligned_transition
from .prepare_displays import KINDS, ROOT, annotations, rectify, write_image


class DisplayReader:
    covered = turning = position_weights = None
    raw_channel = False

    def __init__(self, detector, ocr, size, confidence):
        if not detector.is_file() or not ocr.is_file():
            raise FileNotFoundError("Supply trained pose and OCR checkpoints with --detector and --ocr.")
        self.pose = YOLO(str(detector))
        if self.pose.task != "pose" or list(self.pose.names.values()) != list(KINDS):
            raise ValueError("Use the three-class RoomRent pose checkpoint.")
        weights = torch.load(ocr, map_location="cpu", weights_only=True)
        self.classes = weights.get("classes", 10)
        self.digits = reader(self.classes)
        self.digits.load_state_dict(weights["digits"])
        self.templates = {k: v.numpy() for k, v in weights["templates"].items()}
        self.digits.eval()
        self.reference = None
        if "reference_digits" in weights:
            self.reference = reader(self.classes)
            self.reference.load_state_dict(weights["reference_digits"])
            self.reference.eval()
        if "covered_digits" in weights:
            self.position_weights = weights.get("position_weights")
            channels = weights["covered_digits"]["0.weight"].size(1)
            self.raw_channel = channels == 2
            self.covered = reader(10, channels=channels).eval()
            self.covered.load_state_dict(weights["covered_digits"])
            self.turning = reader(10).eval()
            self.turning.load_state_dict(weights["turning_digits"])
        self.size = size
        self.confidence = confidence

    @torch.inference_mode()
    def read(self, path, crop_path=None):
        image = cv2.imread(str(path))
        if image is None:
            raise ValueError(f"Cannot open photo: {path}")
        result = self.pose.predict(image, device="cpu", imgsz=self.size, conf=self.confidence,
                                   verbose=False)[0]
        answer = dict(photo=path.name, review_required=True, reading=None, prediction=None)
        if len(result.boxes) != 1:
            return dict(answer, reason=f"Found {len(result.boxes)} candidate displays")
        kind = result.names[int(result.boxes.cls[0])]
        answer.update(kind=kind, detection_score=round(float(result.boxes.conf[0]), 3))
        points = result.keypoints.xy[0].cpu().numpy()
        if (points.shape != (2, 2) or not np.isfinite(points).all()
                or np.any(points <= 0) or np.any(points >= image.shape[1::-1])
                or np.linalg.norm(points[1]-points[0]) < 24
                or float(result.keypoints.conf[0].min()) < .5):
            return dict(answer, reason="Unclear or incomplete digit row")
        points, fit = refine(image, points, self.templates[kind], kind)
        answer["alignment_score"] = round(fit, 3)
        if fit < .32 or np.any(points <= 0) or np.any(points >= image.shape[1::-1]):
            return dict(answer, reason="No clear row of digits")
        crop = rectify(image, points, kind)
        # Small alignment errors can change a digit. Require consistent predictions.
        h, w = crop.shape[:2]
        views = [cv2.warpAffine(crop, np.float32([[1, 0, x], [0, 1, y]]), (w, h),
                                borderMode=cv2.BORDER_REPLICATE)
                 for x, y in [(0, 0), (-2, 0), (2, 0), (0, -2), (0, 2)]]
        batch = torch.cat([cells(view, kind) for view in views])
        probabilities = self.digits(batch).reshape(len(views), -1, self.classes).softmax(2)
        scores, indices = probabilities.mean(0).max(1)
        votes = (probabilities.argmax(2) == indices).sum(0)
        confirmed = confident_digits(scores, indices, votes)
        if self.reference is not None and kind == "water":
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            if np.median(gray) > 125:
                gray = 255 - gray
            for i, cell in enumerate(np.hsplit(gray, len(indices))):
                if confirmed[i]:
                    continue
                extra = recheck(cell, (self.digits, self.reference), int(indices[i]) == UNKNOWN)
                if extra is None:
                    continue
                indices[i], scores[i] = extra
                confirmed[i] = True
                answer.setdefault("rechecked_positions", []).append(i+1)
        if self.reference is not None and kind == "electricity":
            blocked = obstruction_mask(crop)
            if blocked.any():
                confirmed[torch.from_numpy(blocked)] = False
                answer["obstructed_positions"] = (np.flatnonzero(blocked)+1).tolist()
        answer.update(summarize_digits(scores, indices, votes, confirmed))
        answer["prediction"] = answer["reading"]
        if self.reference is not None and "partial" in answer:
            crop = self.review_details(answer, image, points, crop)
        if answer.get("estimated"):
            # The first pass score may be for the reject class, not the estimate.
            answer.pop("weakest_digit_score", None)
        if crop_path:
            write_image(crop_path, crop, 98)
        return answer

    def review_details(self, answer, image, points, crop):
        """Attach review-only hints and return the crop showing the evidence."""
        partial = answer["partial"]
        if answer.get("obstructed_positions"):
            answer["reason"] = "Possible obstruction"
        if partial.count("?") != 1:
            return crop
        pos = partial.index("?")
        if answer.get("obstructed_positions") and self.covered is not None:
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            digit = estimate_digit(self.covered, gray, pos, covered=True,
                                   prior=self.position_weights, raw_channel=self.raw_channel)
            if digit is not None:
                answer.update(prediction=partial.replace("?", str(digit)), estimated=True,
                              reason="Covered digit. Verify with a clear photo")
        elif answer["kind"] == "water" and pos == len(partial)-1 and self.turning is not None:
            crop = rectify(image, points, "water", vertical_pad=15)
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            if np.median(gray[15:-15]) > 125:
                gray = 255 - gray
            cell = np.hsplit(gray, len(partial))[-1]
            pair = aligned_transition(cell, (self.digits, self.reference))
            # During a 9 → 0 carry the prefix may also have changed.
            if pair and pair[1] != 0 and estimate_digit(self.turning, gray, pos) == pair[0]:
                answer.update(prediction=partial[:-1] + str(pair[0]), estimated=True,
                              reason="Moving wheel. Check the last whole unit")
        return crop


def estimate_digit(model, gray, position, *, covered=False, prior=None, raw_channel=False):
    """Average nearby crops without promoting a guess to a regular OCR reading."""
    h, w = gray.shape
    count = 5 if covered else 4
    cell = np.hsplit(gray, count)[position]
    interior = cell[h//6:3*h//4, 5:-5]
    if np.percentile(interior, 95) - np.median(interior) < 20:
        return None
    patches = []
    for x in (-2, 0, 2):
        for y in (-2, 0, 2):
            moved = cv2.warpAffine(gray, np.float32([[1, 0, x], [0, 1, y]]),
                                   (w, h), borderMode=cv2.BORDER_REPLICATE)
            patches.append(np.hsplit(moved, count)[position])
    inputs = specialist_cells(patches, covered=covered, raw_channel=raw_channel)
    scores = model(inputs).softmax(1).mean(0)
    if covered and prior is not None:
        scores = scores * prior[position]
    return int(scores.argmax())


def summary(result):
    kind = result.get("kind", "Display").capitalize()
    reading = result.get("prediction") or result["reading"] or result.get("partial", "No reading")
    status = result.get("reason", "Verify against the photo")
    if result.get("estimated"):
        status = "Estimate · " + status
    return f"{kind} · {reading} · {status}"


def obstruction_mask(crop):
    """Detect an isolated dark obstruction against a much lighter register."""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    interior = gray[len(gray)//6:3*len(gray)//4]
    dark = np.array([np.percentile(cell, 5) for cell in np.hsplit(interior, 5)])
    background = np.median(dark)
    return (dark < .5*background) & (background-dark > 20)


def confident_digits(scores, indices, votes):
    return (scores >= .60) & (votes >= 4) & (indices != UNKNOWN)


def summarize_digits(scores, indices, votes, confirmed=None):
    """Keep uncertain positions out of the reading, including the reject class."""
    if confirmed is None:
        confirmed = confident_digits(scores, indices, votes)
    text = "".join(str(int(i)) if bool(ok) else "?" for i, ok in zip(indices, confirmed))
    details = dict(weakest_digit_score=round(float(scores.min()), 3))
    if "?" in text:
        reason = "Unreadable or rolling digit" if (indices == UNKNOWN).any() else "Uncertain digit"
        return dict(details, reading=None, partial=text, reason=reason)
    return dict(details, reading=text)


def evaluate(model, split):
    count = found = labeled = hits = returned = 0
    for path, kind, partition, _, expected in annotations():
        if partition != split:
            continue
        result = model.read(path)
        print(json.dumps(dict(result, expected_kind=kind, expected=expected or None)))
        count += 1
        found += result.get("kind") == kind
        if expected:
            labeled += 1
            returned += result["reading"] is not None
            hits += result.get("kind") == kind and result["reading"] == expected
    print(f"{split}: correct type {found}/{count}, suggestions {returned}/{labeled} labeled photos, "
          f"exact readings {hits}/{labeled} including abstentions as misses.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--photo", type=Path)
    source.add_argument("--evaluate", choices=["val", "test"])
    p.add_argument("--detector", type=Path, default=ROOT / "runs/compact/weights/best.pt")
    p.add_argument("--ocr", type=Path, default=ROOT / "runs/digits_v6.pt")
    p.add_argument("--size", type=int, default=416)
    p.add_argument("--confidence", type=float, default=.25)
    p.add_argument("--crop", type=Path, help="New file for visually checking the aligned row")
    p.add_argument("--summary", action="store_true", help="Show a short notebook-friendly result")
    args = p.parse_args()
    if not 0 < args.confidence < 1:
        p.error("Use a confidence threshold between zero and one.")
    if args.crop and (args.evaluate or args.crop.exists()):
        p.error("Use --crop only with --photo, specifying a new output file.")
    engine = DisplayReader(args.detector, args.ocr, args.size, args.confidence)
    if args.evaluate:
        evaluate(engine, args.evaluate)
    else:
        result = engine.read(args.photo, args.crop)
        if args.summary:
            print(summary(result))
        else:
            print(json.dumps(result, indent=2))
