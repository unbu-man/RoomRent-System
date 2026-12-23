"""Train a fixed-position digit classifier for water and electricity rows."""

import argparse
import random
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from PIL import Image, ImageEnhance
from torch import nn
from torch.utils.data import DataLoader, Dataset

from .train_meter_ocr import LABEL_LENGTH, prepare_image, validate_data

HEIGHT = 48
WIDTH = 256
POSITIONS = 5
CHARS = "0123456789"


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--epochs", type=int, default=100)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--target-accuracy", type=float, default=0.95)
    parser.add_argument("--train-all", action="store_true",
                        help="Train on every labeled crop and evaluate on the same crops.")
    return parser.parse_args()


class MeterPositionRows(Dataset):
    def __init__(self, frame, data_dir, split):
        self.rows = frame if split == "all" else frame[frame["split"] == split]
        self.rows = self.rows.reset_index(drop=True)
        self.data_dir = data_dir
        self.augment = split == "train"

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        row = self.rows.iloc[index]
        with Image.open(self.data_dir / row["image_path"]) as source:
            image, _ = prepare_image(source)
        if self.augment:
            if random.random() < 0.7:
                image = ImageEnhance.Contrast(image).enhance(random.uniform(0.75, 1.30))
            if random.random() < 0.7:
                image = ImageEnhance.Brightness(image).enhance(random.uniform(0.75, 1.25))
        pixels = np.asarray(image, dtype=np.float32) / 255.0
        pixels = torch.from_numpy((1.0 - pixels)[None, :, :])
        target = torch.full((POSITIONS,), -1, dtype=torch.long)
        target[:len(row["reading"])] = torch.tensor(
            [int(digit) for digit in row["reading"]], dtype=torch.long
        )
        return pixels, target, row["meter_kind"], row["reading"]


def collate_batch(items):
    images, targets, kinds, readings = zip(*items)
    return torch.stack(images), torch.stack(targets), kinds, readings


class MeterPositionModel(nn.Module):
    def __init__(self):
        super().__init__()
        self.cnn = nn.Sequential(
            nn.Conv2d(1, 32, 3, padding=1), nn.ReLU(inplace=True), nn.MaxPool2d(2, 2),
            nn.Conv2d(32, 64, 3, padding=1), nn.ReLU(inplace=True), nn.MaxPool2d(2, 2),
            nn.Conv2d(64, 128, 3, padding=1), nn.ReLU(inplace=True), nn.MaxPool2d(2, 2),
            nn.AdaptiveAvgPool2d((1, 16)),
        )
        self.shared = nn.Sequential(nn.Flatten(), nn.Linear(128 * 16, 256), nn.ReLU(inplace=True))
        self.positions = nn.ModuleList(nn.Linear(256, len(CHARS)) for _ in range(POSITIONS))

    def forward(self, images):
        features = self.shared(self.cnn(images))
        return [head(features) for head in self.positions]


def decode(model, images, kinds):
    logits = model(images)
    predictions = []
    for batch_index, kind in enumerate(kinds):
        count = LABEL_LENGTH[kind]
        prediction = "".join(str(logits[position][batch_index].argmax().item())
                             for position in range(count))
        predictions.append(prediction)
    return predictions


def evaluate(model, loader, device):
    model.eval()
    exact = chars = total_chars = 0
    by_kind = {}
    with torch.no_grad():
        for images, targets, kinds, readings in loader:
            images = images.to(device)
            predictions = decode(model, images, kinds)
            for prediction, expected, kind in zip(predictions, readings, kinds):
                matched = prediction == expected
                exact += matched
                chars += sum(a == b for a, b in zip(prediction, expected))
                total_chars += len(expected)
                correct, count = by_kind.get(kind, (0, 0))
                by_kind[kind] = (correct + matched, count + 1)
    count = sum(item[1] for item in by_kind.values())
    return {
        "exact": exact / count if count else 0.0,
        "exact_count": exact,
        "char": chars / total_chars if total_chars else 0.0,
        "count": count,
        "by_kind": {kind: {"exact": correct / n, "correct": correct, "count": n}
                    for kind, (correct, n) in by_kind.items()},
    }


def load_checkpoint(checkpoint, device):
    saved = torch.load(checkpoint, map_location=device, weights_only=True)
    model = MeterPositionModel().to(device)
    model.load_state_dict(saved["state_dict"])
    model.eval()
    return model


def predict_image(model, image_path, device, meter_kind):
    if meter_kind not in LABEL_LENGTH:
        raise ValueError("meter_kind must be electricity or water")
    with Image.open(image_path) as source:
        image, _ = prepare_image(source)
    pixels = np.asarray(image, dtype=np.float32) / 255.0
    pixels = torch.from_numpy((1.0 - pixels)[None, None, :, :]).to(device)
    prediction = decode(model, pixels, (meter_kind,))[0]
    return prediction


def main():
    args = parse_args()
    if args.epochs < 1 or args.batch_size < 1 or not 0 <= args.target_accuracy <= 1:
        raise ValueError("epochs and batch-size must be positive; target-accuracy must be 0..1")
    data_dir = args.data_dir.resolve()
    frame = validate_data(data_dir)
    print("Examples by split and meter type:")
    print(frame.groupby(["split", "meter_kind"]).size().to_string())

    torch.manual_seed(42)
    random.seed(42)
    np.random.seed(42)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    train_split = "all" if args.train_all else "train"
    train_loader = DataLoader(MeterPositionRows(frame, data_dir, train_split),
                              batch_size=args.batch_size, shuffle=True,
                              collate_fn=collate_batch)
    if args.train_all:
        val_loader = train_loader
        test_loader = DataLoader(MeterPositionRows(frame, data_dir, "all"),
                                 batch_size=args.batch_size, shuffle=False,
                                 collate_fn=collate_batch)
    else:
        val_loader = DataLoader(MeterPositionRows(frame, data_dir, "validation"),
                                batch_size=args.batch_size, shuffle=False,
                                collate_fn=collate_batch)
        test_loader = DataLoader(MeterPositionRows(frame, data_dir, "test"),
                                 batch_size=args.batch_size, shuffle=False,
                                 collate_fn=collate_batch)
    model = MeterPositionModel().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=2e-3)
    loss_function = nn.CrossEntropyLoss(ignore_index=-1)
    output_dir = (args.output_dir or Path(__file__).resolve().parents[1] / "models").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    checkpoint = output_dir / ("meter_position_all.pt" if args.train_all else "meter_position.pt")

    best_accuracy = -1.0
    stale_epochs = 0
    for epoch in range(1, args.epochs + 1):
        model.train()
        running_loss = 0.0
        for images, targets, kinds, _ in train_loader:
            images, targets = images.to(device), targets.to(device)
            optimizer.zero_grad(set_to_none=True)
            logits = model(images)
            loss = sum(loss_function(logits[position], targets[:, position])
                       for position in range(POSITIONS))
            loss.backward()
            optimizer.step()
            running_loss += loss.item()
        validation = evaluate(model, val_loader, device)
        print(f"Epoch {epoch:02d}: train loss {running_loss / len(train_loader):.4f}, "
              f"validation exact {validation['exact']:.1%}, "
              f"character {validation['char']:.1%}")
        if validation["exact"] > best_accuracy:
            best_accuracy = validation["exact"]
            stale_epochs = 0
            torch.save({"state_dict": model.state_dict(), "height": HEIGHT,
                        "width": WIDTH, "characters": CHARS,
                        "positions": POSITIONS}, checkpoint)
        else:
            stale_epochs += 1
            if stale_epochs >= args.epochs:
                print("Early stopping: validation exact accuracy did not improve.")
                break

    model = load_checkpoint(checkpoint, device)
    result = evaluate(model, test_loader, device)
    print("\nPILOT ALL-DATA results:" if args.train_all else "\nHeld-out TEST results:")
    print(f"Exact full-reading accuracy: {result['exact']:.1%} "
          f"({result['exact_count']}/{result['count']})")
    print(f"Character accuracy: {result['char']:.1%}")
    for kind, stats in sorted(result["by_kind"].items()):
        print(f"{kind}: {stats['exact']:.1%} exact "
              f"({stats['correct']}/{stats['count']})")
    print(f"\nCheckpoint saved to: {checkpoint}")
    if result["exact"] < args.target_accuracy:
        print(f"Below the {args.target_accuracy:.0%} benchmark. Do not deploy; "
              "collect more varied meter examples.")
    else:
        print(f"Meets the {args.target_accuracy:.0%} benchmark on this test set only.")


if __name__ == "__main__":
    main()
