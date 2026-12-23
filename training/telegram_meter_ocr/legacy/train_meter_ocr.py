"""Train and evaluate a digit-only CRNN on labeled meter-row crops."""

import argparse
import random
import re
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from PIL import Image, ImageEnhance, ImageOps
from torch import nn
from torch.nn import CTCLoss
from torch.utils.data import DataLoader, Dataset

HEIGHT = 48
WIDTH = 256
MODEL_SEQUENCE_LENGTH = 64
CHARS = "0123456789"
BLANK = 0
CHAR_TO_INDEX = {char: index + 1 for index, char in enumerate(CHARS)}
INDEX_TO_CHAR = {index + 1: char for index, char in enumerate(CHARS)}
LABEL_LENGTH = {"electricity": 5, "water": 4}


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True,
                        help="Directory containing meter_readings.csv and its images.")
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--target-accuracy", type=float, default=0.95,
                        help="Benchmark only; does not guarantee safe deployment.")
    return parser.parse_args()


def validate_data(data_dir):
    manifest = data_dir / "meter_readings.csv"
    if not manifest.is_file():
        raise FileNotFoundError(f"Missing {manifest}. Add labeled meter crops first.")
    frame = pd.read_csv(manifest, dtype=str).fillna("")
    required = {"image_path", "meter_kind", "reading", "meter_group", "split"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"CSV is missing columns: {', '.join(sorted(missing))}")
    if frame.empty:
        raise ValueError("meter_readings.csv has no examples yet; add labeled crops before training.")

    errors = []
    for row_number, row in frame.iterrows():
        line = row_number + 2
        kind, reading, split = row["meter_kind"], row["reading"], row["split"]
        if kind not in LABEL_LENGTH:
            errors.append(f"row {line}: meter_kind must be electricity or water")
        if not re.fullmatch(r"[0-9]+", reading) or len(reading) != LABEL_LENGTH.get(kind, -1):
            errors.append(f"row {line}: reading must be the correct number of digits")
        if split not in {"train", "validation", "test"}:
            errors.append(f"row {line}: split must be train, validation, or test")
        if not row["meter_group"].strip():
            errors.append(f"row {line}: meter_group is required")
        image_path = (data_dir / row["image_path"]).resolve()
        if not image_path.is_relative_to(data_dir.resolve()):
            errors.append(f"row {line}: image_path must stay inside the data directory")
        elif not image_path.is_file():
            errors.append(f"row {line}: image not found: {row['image_path']}")

    if set(frame["split"]) != {"train", "validation", "test"}:
        errors.append("provide at least one train, validation, and test example")
    group_splits = frame.groupby("meter_group")["split"].nunique()
    if (group_splits > 1).any():
        errors.append("the same meter_group appears in more than one split")
    if errors:
        raise ValueError("Fix the dataset before training:\n- " + "\n- ".join(errors[:30]))
    return frame


def prepare_image(image):
    image = ImageOps.autocontrast(image.convert("L"), cutoff=1)
    scale = min(HEIGHT / image.height, WIDTH / image.width)
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    image = image.resize(size, Image.Resampling.LANCZOS)
    canvas = Image.new("L", (WIDTH, HEIGHT), 255)
    canvas.paste(image, (0, (HEIGHT - image.height) // 2))
    return canvas, image.width


class MeterRows(Dataset):
    def __init__(self, frame, data_dir, split):
        self.rows = frame[frame["split"] == split].reset_index(drop=True)
        self.data_dir = data_dir
        self.augment = split == "train"

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        row = self.rows.iloc[index]
        with Image.open(self.data_dir / row["image_path"]) as source:
            image, content_width = prepare_image(source)
        reading = row["reading"]
        input_length = MODEL_SEQUENCE_LENGTH
        required_steps = len(reading) + sum(a == b for a, b in zip(reading, reading[1:]))
        if input_length < required_steps:
            raise ValueError(f"Crop is too narrow for CTC reading {reading!r}: {row['image_path']}")
        if self.augment:
            if random.random() < 0.6:
                image = ImageEnhance.Contrast(image).enhance(random.uniform(0.8, 1.25))
            if random.random() < 0.6:
                image = ImageEnhance.Brightness(image).enhance(random.uniform(0.8, 1.2))
        pixels = np.asarray(image, dtype=np.float32) / 255.0
        pixels = torch.from_numpy((1.0 - pixels)[None, :, :])
        target = torch.tensor([CHAR_TO_INDEX[digit] for digit in reading], dtype=torch.long)
        return pixels, target, input_length, reading, row["meter_kind"]


def collate_batch(items):
    images, targets, widths, readings, kinds = zip(*items)
    return (torch.stack(images), torch.cat(targets),
            torch.tensor(widths, dtype=torch.long),
            torch.tensor([len(text) for text in readings], dtype=torch.long),
            readings, kinds)


class MeterCRNN(nn.Module):
    def __init__(self):
        super().__init__()
        self.cnn = nn.Sequential(
            nn.Conv2d(1, 32, 3, padding=1), nn.ReLU(inplace=True), nn.MaxPool2d(2, 2),
            nn.Conv2d(32, 64, 3, padding=1), nn.ReLU(inplace=True), nn.MaxPool2d(2, 2),
            nn.Conv2d(64, 128, 3, padding=1), nn.ReLU(inplace=True), nn.MaxPool2d((2, 1)),
        )
        self.sequence = nn.LSTM(128, 128, bidirectional=True, batch_first=True)
        self.classifier = nn.Linear(256, len(CHARS) + 1)

    def forward(self, images):
        features = self.cnn(images).mean(dim=2).transpose(1, 2)
        sequence, _ = self.sequence(features)
        return self.classifier(sequence).log_softmax(dim=2).transpose(0, 1)


def decode(logits, lengths):
    predictions = logits.argmax(dim=2).cpu()
    decoded = []
    for batch_index, length in enumerate(lengths.tolist()):
        output = []
        previous = BLANK
        for token in predictions[:length, batch_index].tolist():
            if token != BLANK and token != previous:
                output.append(INDEX_TO_CHAR[token])
            previous = token
        decoded.append("".join(output))
    return decoded


def load_checkpoint(checkpoint, device):
    saved = torch.load(checkpoint, map_location=device, weights_only=True)
    model = MeterCRNN().to(device)
    model.load_state_dict(saved["state_dict"])
    model.eval()
    return model


def predict_image(model, image_path, device):
    with Image.open(image_path) as source:
        image, content_width = prepare_image(source)
    pixels = np.asarray(image, dtype=np.float32) / 255.0
    pixels = torch.from_numpy((1.0 - pixels)[None, None, :, :]).to(device)
    input_length = MODEL_SEQUENCE_LENGTH
    if input_length < 1:
        raise ValueError(f"Crop is too narrow for OCR: {image_path}")
    with torch.no_grad():
        logits = model(pixels)
    prediction = decode(logits, torch.tensor([input_length], dtype=torch.long))[0]
    return prediction


def evaluate(model, loader, device, loss_function=None):
    model.eval()
    exact = chars = total_chars = 0
    by_kind = {}
    total_loss = 0.0
    batches = 0
    with torch.no_grad():
        for images, targets, lengths, target_lengths, readings, kinds in loader:
            images, targets = images.to(device), targets.to(device)
            lengths = lengths.to(device)
            target_lengths = target_lengths.to(device)
            logits = model(images)
            if loss_function:
                total_loss += loss_function(logits, targets, lengths, target_lengths).item()
                batches += 1
            predictions = decode(logits, lengths)
            for prediction, expected, kind in zip(predictions, readings, kinds):
                matched = prediction == expected
                exact += matched
                chars += sum(a == b for a, b in zip(prediction, expected))
                total_chars += len(expected)
                stats = by_kind.setdefault(kind, [0, 0])
                stats[0] += matched
                stats[1] += 1
    count = sum(count for _, count in by_kind.values())
    return {
        "exact": exact / count if count else 0.0,
        "exact_count": exact,
        "char": chars / total_chars if total_chars else 0.0,
        "count": count,
        "by_kind": {kind: {"exact": correct / n, "correct": correct, "count": n}
                    for kind, (correct, n) in by_kind.items()},
        "loss": total_loss / batches if batches else None,
    }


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
    print(f"\nTraining on {device}")
    train_loader = DataLoader(MeterRows(frame, data_dir, "train"), batch_size=args.batch_size,
                              shuffle=True, collate_fn=collate_batch)
    val_loader = DataLoader(MeterRows(frame, data_dir, "validation"), batch_size=args.batch_size,
                            shuffle=False, collate_fn=collate_batch)
    test_loader = DataLoader(MeterRows(frame, data_dir, "test"), batch_size=args.batch_size,
                             shuffle=False, collate_fn=collate_batch)
    model = MeterCRNN().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3)
    loss_function = CTCLoss(blank=BLANK, zero_infinity=True)
    output_dir = (args.output_dir or Path(__file__).resolve().parents[1] / "models").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    checkpoint = output_dir / "meter_crnn.pt"

    best_accuracy = -1.0
    stale_epochs = 0
    for epoch in range(1, args.epochs + 1):
        model.train()
        running_loss = 0.0
        for images, targets, lengths, target_lengths, _, _ in train_loader:
            images, targets = images.to(device), targets.to(device)
            lengths = lengths.to(device)
            target_lengths = target_lengths.to(device)
            optimizer.zero_grad(set_to_none=True)
            logits = model(images)
            loss = loss_function(logits, targets, lengths, target_lengths)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            optimizer.step()
            running_loss += loss.item()

        validation = evaluate(model, val_loader, device, loss_function)
        train_loss = running_loss / max(1, len(train_loader))
        print(f"Epoch {epoch:02d}: train loss {train_loss:.4f}, "
              f"validation exact {validation['exact']:.1%}, "
              f"character {validation['char']:.1%}")
        if validation["exact"] > best_accuracy:
            best_accuracy = validation["exact"]
            stale_epochs = 0
            torch.save({"state_dict": model.state_dict(), "height": HEIGHT, "width": WIDTH,
                        "characters": CHARS, "blank": BLANK}, checkpoint)
        else:
            stale_epochs += 1
            if stale_epochs >= 6:
                print("Early stopping: validation exact accuracy did not improve.")
                break

    model = load_checkpoint(checkpoint, device)
    result = evaluate(model, test_loader, device)
    print("\nHeld-out TEST results (used only after training):")
    print(f"Exact full-reading accuracy: {result['exact']:.1%} "
          f"({result['exact_count']}/{result['count']})")
    print(f"Character accuracy: {result['char']:.1%}")
    for kind, stats in sorted(result["by_kind"].items()):
        print(f"{kind}: {stats['exact']:.1%} exact "
              f"({stats['correct']}/{stats['count']})")

    print(f"\nCheckpoint saved to: {checkpoint}")
    both_kinds_tested = set(result["by_kind"]) == set(LABEL_LENGTH)
    each_kind_passed = both_kinds_tested and all(
        stats["exact"] >= args.target_accuracy for stats in result["by_kind"].values()
    )
    if result["exact"] < args.target_accuracy or not each_kind_passed:
        if not both_kinds_tested:
            print("The test split must include both water and electricity to benchmark both.")
        print(f"Below the {args.target_accuracy:.0%} overall/per-meter benchmark. Do not deploy; "
              "inspect errors and collect more varied meter examples.")
    else:
        print(f"Meets the {args.target_accuracy:.0%} overall and per-meter benchmark on this test set only. "
              "This is not a safety guarantee; keep manual confirmation.")


if __name__ == "__main__":
    main()
