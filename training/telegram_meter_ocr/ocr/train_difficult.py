"""Fine-tune separate digit classifiers for covered electricity digits and turning wheels."""
import argparse
from copy import deepcopy
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn

from .digit_samples import glyphs, jitter, specialist_cells
from .display_ocr import reader
from .prepare_displays import ROOT, annotations, rectify


def degrade(patch, rng):
    scale = rng.uniform(.33, .95)
    low = cv2.resize(patch, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    low = low + rng.normal(0, rng.uniform(0, 5), low.shape)
    return cv2.resize(np.clip(low, 0, 255).astype(np.uint8), patch.shape[::-1],
                      interpolation=cv2.INTER_LINEAR)


def obstruct(cell, rng):
    """Cover a variable portion of a known digit with a dark streak and optional glare."""
    patch = cell.copy()
    h, w = patch.shape
    x = int(rng.uniform(.30, .70)*w)
    y = int(rng.uniform(.37, .64)*h)
    thickness = int(rng.uniform(.18, .51)*w)
    bottom = int(rng.integers(2))
    if rng.random() < .55:
        cv2.ellipse(patch, (x, y), (thickness//2+2, int(rng.integers(3, 9))),
                    float(rng.uniform(-30, 30)), 0, 360, int(rng.integers(120, 230)), -1)
    cv2.line(patch, (x, y), (x+int(rng.integers(-6, 7)), bottom*h),
             int(rng.integers(0, 25)), thickness, cv2.LINE_AA)
    return degrade(patch, rng)


def electricity(split, rng, copies):
    patches, labels = [], []
    for path, kind, partition, points, text in annotations():
        if partition != split or kind != "electricity" or not text:
            continue
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        crop = rectify(image, points * image.shape[1::-1], kind)
        for cell, digit in zip(np.hsplit(crop, len(text)), text):
            for _ in range(copies):
                patches.append(obstruct(cell, rng))
                labels.append(int(digit))
    return specialist_cells(patches, covered=True), torch.tensor(labels)


def wheel_pair(bank, face, upper, rng):
    """Render two consecutive numerals with the upper one as the last whole unit."""
    canvas = np.zeros((120, 40), np.uint8)
    height = int(rng.integers(31, 43))
    pitch = height + int(rng.integers(4, 12))
    middle = int(rng.integers(50, 71))
    center = int(rng.integers(15, 23))
    for offset in (0, 1):
        digit = (upper + offset) % 10
        w = int(rng.integers(15, 25)) if digit != 1 else int(rng.integers(8, 15))
        x = center - w//2 + int(rng.integers(-2, 3))
        y = middle + offset*pitch - pitch//2 - height//2
        canvas[y:y+height, x:x+w] = cv2.resize(bank[digit][face], (w, height))
        if rng.random() < .8:
            cv2.circle(canvas, (center+15, y+height//2), 3, 225, -1)
    canvas = canvas[12:-12].copy()
    canvas[:int(rng.integers(0, 16))] = int(rng.integers(120, 255))
    canvas[96-int(rng.integers(0, 16)):] = int(rng.integers(120, 255))
    return degrade(canvas, rng)


def water(split, rng, copies):
    # Match the contrast of rendered strokes to the bright dots and frame.
    bank = [[cv2.normalize(g, None, 0, 255, cv2.NORM_MINMAX) for g in faces]
            for faces in glyphs()]
    # Hold out different fonts during model selection and final evaluation.
    faces = {"train": [0, 1, 4], "val": [2], "test": [3]}[split]
    labels = torch.arange(10).repeat_interleave(copies)
    patches = [wheel_pair(bank, rng.choice(faces), digit, rng) for digit in labels.tolist()]
    return specialist_cells(patches), labels


@torch.inference_mode()
def evaluate(model, dataset):
    x, y = dataset
    logits = model.eval()(x)
    return int((logits.argmax(1) == y).sum()), nn.functional.cross_entropy(logits, y).item()


def varied_fonts(rng, n=16):
    """Vary stroke weight without borrowing the validation or test fonts."""
    bank = [[] for _ in range(10)]
    for _ in range(n):
        face = int(rng.choice([cv2.FONT_HERSHEY_SIMPLEX, cv2.FONT_HERSHEY_DUPLEX]))
        thickness = int(rng.integers(8, 26))
        for d in range(10):
            image = np.zeros((140, 140), np.uint8)
            cv2.putText(image, str(d), (16, 110), face, 4, 255, thickness, cv2.LINE_AA)
            x, y, w, h = cv2.boundingRect(image)
            bank[d].append(image[y:y+h, x:x+w])
    return bank


def simulated_register(bank, face, digit, rng, *, mask=obstruct):
    """Vary the dial's vertical phase, visible window, illumination and resolution."""
    height = int(rng.integers(22, 33))
    width = int(rng.integers(13, 22)) if digit != 1 else int(rng.integers(6, 13))
    pitch = height + int(rng.integers(5, 13))
    center = int(rng.integers(18, 32))
    left = int(rng.integers(16, 25)) - width//2
    canvas = np.zeros((48, 40), np.float32)
    for offset in (-1, 0, 1):
        top = center - height//2 + offset*pitch
        a, b = max(top, 0), min(top+height, 48)
        if a < b:
            shape = cv2.resize(bank[(digit+offset) % 10][face], (width, height))
            canvas[a:b, left:left+width] = shape[a-top:b-top]
    background = rng.uniform(22, 84)
    canvas *= rng.uniform(.14, .52)
    canvas += background + rng.normal(0, 5, canvas.shape)
    edge = int(rng.integers(36, 50))
    canvas[edge-2:edge] = background*.65
    canvas[edge:] = background + rng.uniform(15, 65)
    canvas = cv2.GaussianBlur(canvas, (7, 7), rng.uniform(.55, 1.9))
    return mask(np.clip(canvas, 0, 255).astype(np.uint8), rng)


def training_batch(generator, rng):
    # Draw new masks every epoch. Only the training partition supplies real digits.
    bank = varied_fonts(rng)
    electric = generator is electricity
    render = simulated_register if electric else wheel_pair
    labels = torch.arange(10).repeat_interleave(300 if electric else 600)
    patches = []
    for digit in labels.tolist():
        face = int(rng.integers(len(bank[digit])))
        patch = render(bank, face, digit, rng)
        if not electric:
            # Vary focus and stroke widths, including the dots beside the numbers.
            kernel = np.ones((int(rng.integers(1, 4)), int(rng.integers(1, 4))), np.uint8)
            patch = (cv2.erode if rng.random() < .5 else cv2.dilate)(patch, kernel)
        patches.append(patch)
    x = specialist_cells(patches, covered=electric)
    if electric:
        real_x, real_y = electricity("train", rng, 40)
        x = torch.cat((x, real_x))
        labels = torch.cat((labels, real_y))
    return x, labels


def fit(initial, generator, epochs):
    rng = np.random.default_rng(8101)
    model = reader(10)
    model.load_state_dict(initial)
    val = generator("val", np.random.default_rng(456), 30)
    hits, error = evaluate(model, val)
    print(f"{generator.__name__}: v4 validation {hits}/{len(val[1])}, loss {error:.4f}")
    best, selected, best_epoch = (hits, -error), deepcopy(initial), 0
    optimizer = torch.optim.AdamW(model.parameters(), lr=.00045)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, epochs, eta_min=.00005)
    for epoch in range(epochs):
        x, y = training_batch(generator, rng)
        counts = y.bincount(minlength=10).float()
        loss = nn.CrossEntropyLoss(weight=(counts.mean()/counts).sqrt(), label_smoothing=.025)
        model.train()
        for idx in torch.randperm(len(y)).split(128):
            optimizer.zero_grad(set_to_none=True)
            error = loss(model(jitter(x[idx])), y[idx])
            error.backward()
            optimizer.step()
        schedule.step()
        hits, error = evaluate(model, val)
        print(f"Epoch {epoch+1}: {len(x)} cells, {hits}/{len(val[1])} validation digits, loss {error:.4f}")
        if (hits, -error) > best:
            best = hits, -error
            selected = deepcopy(model.state_dict())
            best_epoch = epoch+1
    print(f"{generator.__name__}: selected epoch {best_epoch}")
    return selected


def position_weights():
    """Laplace-smoothed digit frequencies relative to all five positions."""
    counts = torch.ones(5, 10)
    for _, kind, split, _, text in annotations():
        if split == "train" and kind == "electricity" and text:
            for position, digit in enumerate(text):
                counts[position, int(digit)] += 1
    return counts / counts.mean(0)


@torch.inference_mode()
def compare(previous, current):
    """Check both readers on identical simulations after selecting the epochs."""
    for key, generator in (("covered_digits", electricity), ("turning_digits", water)):
        models = []
        for weights in (previous, current):
            model = reader(10).eval()
            model.load_state_dict(weights[key])
            models.append(model)
        for split, seed, copies in (("val", 456, 30), ("test", 789, 30), ("test", 9279, 100)):
            x, y = generator(split, np.random.default_rng(seed), copies)
            scores = [model(x).softmax(1) for model in models]
            names = ["baseline", "fine-tuned"]
            if generator is electricity:
                # electricity() emits all copies of each digit in left-to-right order.
                positions = torch.arange(len(y)) // copies % 5
                scores.append(scores[-1] * current["position_weights"][positions])
                names.append("with position")
            results = [f"{name} {int((p.argmax(1) == y).sum())}/{len(y)}"
                       for name, p in zip(names, scores)]
            print(f"{generator.__name__} simulated {split} seed {seed}", ", ".join(results))


def train(start, checkpoint, epochs, base=None):
    if epochs < 1 or start.resolve() == checkpoint.resolve() or checkpoint.exists():
        raise ValueError("Choose a positive epoch count and a new output checkpoint")
    torch.manual_seed(314)
    torch.set_num_threads(3)
    weights = torch.load(start, weights_only=True, map_location="cpu")
    if not {"covered_digits", "turning_digits", "reference_digits"} <= weights.keys():
        raise ValueError("Start with the v4 reader including both specialist classifiers")
    previous = weights.copy()
    if base:
        fresh = torch.load(base, weights_only=True, map_location="cpu")
        for key in ("digits", "reference_digits", "classes", "templates"):
            weights[key] = fresh[key]
    for key, generator in (("covered_digits", electricity), ("turning_digits", water)):
        weights[key] = fit(weights[key], generator, epochs)
    weights["position_weights"] = position_weights()
    compare(previous, weights)
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    torch.save(weights, checkpoint)
    print("Saved", checkpoint)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=Path, default=ROOT / "runs/digits_v4.pt")
    parser.add_argument("--base", type=Path, help="Optional new base reader with reference weights")
    parser.add_argument("--checkpoint", type=Path, default=ROOT / "runs/digits_v5.pt")
    parser.add_argument("--epochs", type=int, default=12)
    train(**vars(parser.parse_args()))
