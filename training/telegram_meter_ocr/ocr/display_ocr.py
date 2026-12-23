"""Train a shared digit reader and score complete, aligned rows without losing zeros."""
import argparse
import csv
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn

from .prepare_displays import DIGITS, ROOT
from .align_display import make_templates
from .augment_ocr import check_extra
from .digit_samples import UNKNOWN, jitter, partial_rows, synthetic_cells


def reader(classes=10, channels=1):
    layers = []
    for size in (16, 32, 48):
        layers.extend([nn.Conv2d(channels, size, 3, padding=1), nn.BatchNorm2d(size),
                       nn.ReLU(), nn.MaxPool2d(2)])
        channels = size
    return nn.Sequential(*layers, nn.Flatten(), nn.Dropout(.2), nn.Linear(48*4*3, classes))


def cells(image, kind):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    # Normalize signs and light-faced meters to light digits on a dark background.
    if kind == "room" or (kind == "water" and np.median(gray) > 125):
        gray = 255-gray
    gray = cv2.resize(gray, (DIGITS[kind]*24, 32), interpolation=cv2.INTER_AREA)
    values = np.stack(np.hsplit(gray, DIGITS[kind])).astype(np.float32)
    mean, std = values.mean((1, 2), keepdims=True), values.std((1, 2), keepdims=True)
    return torch.from_numpy(((values-mean)/np.maximum(std, 5))[:, None])


def data_for(data, split):
    inputs, labels, rows = [], [], []
    with (data / "ocr.csv").open() as f:
        for row in csv.DictReader(f):
            if row["split"] != split:
                continue
            image = cv2.imread(str(data / row["image_path"]))
            inputs.append(cells(image, row["kind"]))
            labels.extend(map(int, row["reading"]))
            rows.append(row)
    if not rows:
        raise ValueError(f"No labeled OCR rows in {split}")
    return torch.cat(inputs), torch.tensor(labels), rows


@torch.inference_mode()
def score(model, dataset, verbose=False):
    images, labels, rows = dataset
    preds = model.eval()(images).argmax(1)
    hits = 0
    offset = 0
    for row in rows:
        length = len(row["reading"])
        text = "".join("?" if v == UNKNOWN else str(v) for v in preds[offset:offset+length].tolist())
        hits += text == row["reading"]
        offset += length
        if verbose:
            print(row["source"], row["kind"], "expected", row["reading"], "got", text)
    return hits, int((preds == labels).sum())


def train(data, checkpoint, epochs, extra=None, start=None, *, report_test=True):
    torch.manual_seed(42)
    torch.set_num_threads(3)
    images, labels, rows = data_for(data, "train")
    if extra:
        check_extra(extra)
        more_images, more_labels, more_rows = data_for(extra, "train")
        images = torch.cat([images, more_images])
        labels = torch.cat([labels, more_labels])
        print(f"OCR training rows: {len(rows)} original set + {len(more_rows)} added = {len(rows)+len(more_rows)}")
    val = data_for(data, "val")
    extra_x, extra_y = synthetic_cells()
    pieces, targets = [images, extra_x], [labels, extra_y]
    for crop, kind, text in partial_rows():
        pieces.append(cells(crop, kind).repeat(65, 1, 1, 1))
        targets.append(torch.tensor([UNKNOWN if ch == "?" else int(ch) for ch in text]).repeat(65))
    images, labels = torch.cat(pieces), torch.cat(targets)
    counts = torch.bincount(labels, minlength=UNKNOWN+1)
    if not counts.all():
        raise ValueError(f"Missing training digits: {counts}")
    print("Training samples by digit 0-9 and unreadable:", counts.tolist())
    model = reader(UNKNOWN+1)
    reference = {}
    if start:
        if start.resolve() == checkpoint.resolve():
            raise ValueError("Use a separate output checkpoint for fine-tuning.")
        reference["reference_digits"] = torch.load(start, map_location="cpu", weights_only=True)["digits"]
        model.load_state_dict(reference["reference_digits"])
        print("Fine-tuning", start)
    optimizer = torch.optim.AdamW(model.parameters(), lr=.0004 if start else .002)
    loss = nn.CrossEntropyLoss(weight=(counts.float().mean()/counts).sqrt())
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    templates = {k: torch.from_numpy(v) for k, v in make_templates(data).items()}
    best = (-1, -1, -float("inf"))
    for epoch in range(epochs):
        model.train()
        for idx in torch.randperm(len(labels)).split(128):
            optimizer.zero_grad(set_to_none=True)
            error = loss(model(jitter(images[idx])), labels[idx])
            error.backward()
            optimizer.step()
        metrics = score(model, val)
        print(f"Epoch {epoch+1}: validation {metrics[0]}/{len(val[2])} rows, {metrics[1]}/{len(val[1])} digits")
        with torch.no_grad():
            val_loss = nn.functional.cross_entropy(model(val[0]), val[1]).item()
        criterion = (*metrics, -val_loss)
        if criterion > best:
            best = criterion
            torch.save({"digits": model.state_dict(), "templates": templates, "classes": UNKNOWN+1, **reference}, checkpoint)
    if report_test:
        model.load_state_dict(torch.load(checkpoint, map_location="cpu", weights_only=True)["digits"])
        test = data_for(data, "test")
        exact, correct = score(model, test, True)
        print(f"Test with manually aligned crops: {exact}/{len(test[2])} rows, {correct}/{len(test[1])} digits")
    print("OCR checkpoint:", checkpoint)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=ROOT / "generated")
    p.add_argument("--checkpoint", type=Path, default=ROOT / "runs" / "retrained" / "digits.pt")
    p.add_argument("--extra", type=Path, help="Training-only directory from augment_ocr.py")
    p.add_argument("--start", type=Path, help="Initial weights for fine-tuning")
    p.add_argument("--epochs", type=int, default=12)
    args = p.parse_args()
    if args.epochs < 1:
        p.error("Use at least one epoch")
    train(**vars(args))
