"""Reproduce or evaluate the isolated 48/6/6 full-photo experiment."""
import argparse
import csv
import hashlib
import json
import os
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import torch

from . import augment_ocr
from . import check_displays
from . import display_ocr
from . import prepare_displays
from . import train_displays
from .prepare_displays import DATASET, KINDS, ROOT, SPLITS, annotations
from .read_display import DisplayReader

BASELINE = ROOT / "runs/digits_v6.pt"
EXAMPLES = ("images/IMG_8477.JPG", "images/IMG_8478.JPG",
            "examples/electricity_obstructed.jpg", "examples/water_marked.jpg",
            "examples/electricity_marked.jpg")


def verify_split():
    """Require equal class counts and check the shared v6 specialists for leakage."""
    records = list(annotations())
    counts = Counter((kind, split) for _, kind, split, _, _ in records)
    labeled = Counter(split for _, _, split, _, text in records if text)
    if any([counts[kind, s] for s in SPLITS] != [16, 2, 2] for kind in KINDS):
        raise ValueError("Each display type must have 16/2/2 original photos")
    if [labeled[s] for s in SPLITS] != [38, 5, 5]:
        raise ValueError("Expected 38/5/5 complete readings")
    with (DATASET / "display_labels.csv").open() as file:
        original = {row["photo"]: row["split"] for row in csv.DictReader(file)}
    for path, kind, split, _, text in records:
        previous = original[path.relative_to(DATASET).as_posix()]
        if previous == "train" and split != "train":
            raise ValueError(f"The baseline already trained on {path.name}")
        if text and (kind != "room" or previous == "test") and previous != split:
            raise ValueError(f"Changed a labeled meter or test photo: {path.name}")
    print("Original photos 48/6/6, labeled readings 38/5/5")
    return records


def verify_data(data):
    """Check source labels, per-source counts and duplicate files across both builds."""
    check_displays.check(data)
    augment_ocr.check_extra(data / "extra")
    seen = set()
    for folder, copies in ((data, 65), (data / "extra", 32)):
        counts = Counter()
        with (folder / "ocr.csv").open() as file:
            for row in csv.DictReader(file):
                digest = hashlib.sha256((folder / row["image_path"]).read_bytes()).digest()
                if digest in seen:
                    raise ValueError(f"Duplicate crop in {folder}: {row['image_path']}")
                seen.add(digest)
                if row["split"] == "train":
                    counts[row["source"]] += 1
        if len(counts) != 38 or set(counts.values()) != {copies}:
            raise ValueError(f"Expected {copies} crops per training source in {folder}")
    if len(list((data / "images/train").glob("*.jpg"))) != 96:
        raise ValueError("Expected two detector views per training source")


def select_reader(folder, data, candidates):
    """Choose by full validation photos first, then aligned validation rows."""
    destination = folder / "weights/reader.pt"
    if destination.exists():
        raise FileExistsError(destination)
    validation = display_ocr.data_for(data, "val")
    records = verify_split()
    extra = torch.load(BASELINE, weights_only=True, map_location="cpu")
    states = {name: torch.load(path, weights_only=True, map_location="cpu")
              for name, path in candidates.items()}
    results = {}
    with TemporaryDirectory(dir=folder) as tmp:
        for name, state in states.items():
            if "reference_digits" not in state:
                state["reference_digits"] = states["finetuned"]["digits"]
            for key in ("covered_digits", "turning_digits", "position_weights"):
                state[key] = extra[key]
            trial = Path(tmp) / "reader.pt"
            torch.save(state, trial)
            model = DisplayReader(folder / "weights/best.pt", trial, 416, .25)
            exact = {}
            for confidence in (.25, .50, .75):
                model.confidence = confidence
                exact[confidence] = score(model, records, "val", verbose=False)["correct"]
            # Use the original threshold on a tie. Do not choose based on test data.
            threshold = max(exact, key=exact.get)
            rows, digits = display_ocr.score(model.digits, validation)
            with torch.inference_mode():
                loss = torch.nn.functional.cross_entropy(model.digits(validation[0]), validation[1])
            results[name] = dict(full_rows=exact[threshold], aligned_rows=rows,
                                 aligned_digits=digits, loss=float(loss),
                                 confidence=threshold, exact_by_confidence=exact)
    winner = max(results, key=lambda k: validation_rank(results[k]))
    print("Validation", results, "selected", winner)
    torch.save(states[winner], destination)
    with (folder / "selection.json").open("w") as file:
        json.dump(dict(selected=winner, confidence=results[winner]["confidence"],
                       validation=results), file, indent=2)
        file.write("\n")


def validation_rank(metrics):
    return (metrics["full_rows"], metrics["aligned_rows"], metrics["aligned_digits"], -metrics["loss"])


def train(folder, device):
    data = ROOT / "generated/split80"
    if folder.exists():
        raise FileExistsError("Choose a fresh --name for training")
    if not data.exists():
        prepare_displays.build(data, copies=1, rows=64, seed=42)
    extra = data / "extra"
    if not extra.exists():
        augment_ocr.build(extra, copies=32, seed=2026)
    verify_data(data)
    train_displays.train(data, epochs=32, size=416, batch=4, device=device, name=folder.name)
    with TemporaryDirectory(dir=folder) as tmp:
        trials = {key: Path(tmp) / f"{key}.pt" for key in ("base", "finetuned", "transfer")}
        display_ocr.train(data, trials["base"], 12, report_test=False)
        display_ocr.train(data, trials["finetuned"], 12, extra, trials["base"], report_test=False)
        display_ocr.train(data, trials["transfer"], 12, extra, BASELINE, report_test=False)
        select_reader(folder, data, trials)


def score(model, records, split, verbose=True):
    rows = []
    for path, kind, partition, _, expected in records:
        if partition != split:
            continue
        result = model.read(path)
        rows.append(dict(photo=path.name, kind=kind, expected=expected or None,
                         detected=result.get("kind"), reading=result["reading"],
                         prediction=result["prediction"], reason=result.get("reason")))
    labeled = [r for r in rows if r["expected"]]
    correct = sum(r["kind"] == r["detected"] and r["reading"] == r["expected"] for r in labeled)
    detected = sum(r["kind"] == r["detected"] for r in rows)
    if verbose:
        print(f"{split} exact {correct}/{len(labeled)}, correct type {detected}/{len(rows)}")
    return dict(correct=correct, labeled=len(labeled), detected=detected, photos=len(rows), rows=rows)


def compare(folder, records):
    with (folder / "selection.json").open() as file:
        selected = json.load(file)
    settings = [("v6", ROOT / "runs/compact/weights/best.pt", BASELINE, .25)]
    pose = folder / "weights/best.pt"
    ocr = folder / "weights/reader.pt"
    if selected["confidence"] != .25:
        settings.append(("80/10/10 original threshold", pose, ocr, .25))
    settings.append(("80/10/10", pose, ocr, selected["confidence"]))
    results = {}
    for label, pose, ocr, confidence in settings:
        print(f"{label} at confidence {confidence:.2f}")
        model = DisplayReader(pose, ocr, 416, confidence)
        report = {s: score(model, records, s) for s in ("val", "test")}
        report["confidence"] = confidence
        report["examples"] = [model.read(DATASET / photo) for photo in EXAMPLES]
        for i, row in enumerate(report["examples"], 1):
            print(f"Photo {i}  {row['prediction'] or row.get('partial', 'No reading')}"
                  + (" (estimate)" if row.get("estimated") else ""))
        results[label] = report
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default="split80")
    parser.add_argument("--train", action="store_true", help="Train in a fresh --name before evaluating")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--save", action="store_true", help="Save a new comparison.json in the run folder")
    args = parser.parse_args()
    if not args.name or Path(args.name).name != args.name or args.name == "..":
        parser.error("Use a single folder name")
    os.environ["ROOMRENT_SPLIT"] = "80-10-10"
    records = verify_split()
    folder = ROOT / "runs" / args.name
    if args.train:
        train(folder, args.device)
    results = compare(folder, records)
    if args.save:
        with (folder / "comparison.json").open("x") as file:
            json.dump(results, file, indent=2)
            file.write("\n")
