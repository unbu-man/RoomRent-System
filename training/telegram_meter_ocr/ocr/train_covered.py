"""Fine-tune the covered-digit reader on distant, partially obscured registers."""
import argparse
from copy import deepcopy
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn

from .digit_samples import jitter, specialist_cells
from .display_ocr import reader
from .prepare_displays import ROOT, annotations, rectify
from .train_difficult import obstruct, position_weights, simulated_register, varied_fonts


def lower_obstruction(cell, rng):
    """Simulate a dark object rising into a small display, with glare above it."""
    h, w = cell.shape
    x = int(rng.uniform(.36, .65)*w)
    y = int(rng.uniform(.45, .68)*h)
    radius = int(rng.uniform(.12, .26)*w)
    patch = cell.copy()
    if rng.random() < .85:
        highlight = patch.copy()
        center = (x + int(rng.integers(-4, 5)), y - int(rng.integers(3, 10)))
        cv2.ellipse(highlight, center, (radius+2, int(rng.integers(3, 8))),
                    rng.uniform(-40, 40), 0, 360, int(rng.integers(130, 230)), -1)
        strength = rng.uniform(.25, .85)
        patch = cv2.addWeighted(patch, 1-strength, highlight, strength, 0)
    drift = int(rng.integers(-7, 8))
    polygon = np.int32([(x-radius+drift, h), (x-radius, y+2), (x, y-2),
                        (x+radius, y), (x+radius+drift, h)])
    cv2.fillConvexPoly(patch, polygon, int(rng.integers(0, 25)), cv2.LINE_AA)
    # A distant photo can have fewer than 15 source pixels per digit.
    width = int(rng.integers(11, 25))
    small = cv2.resize(patch, (width, round(width*h/w)), interpolation=cv2.INTER_AREA)
    noisy = small.astype(np.float32) + rng.normal(0, rng.uniform(1, 6), small.shape)
    return cv2.resize(np.clip(noisy, 0, 255).astype(np.uint8), (w, h))


def sources(split):
    result = []
    for path, kind, partition, points, text in annotations():
        if partition == split and kind == "electricity" and text:
            image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            row = rectify(image, points * image.shape[1::-1], kind)
            for pos, (cell, digit) in enumerate(zip(np.hsplit(row, len(text)), text)):
                result.append((cell, int(digit), pos))
    return result


def batch(real, rng, copies, mask, *, augment=False):
    images, labels, positions = [], [], []
    for cell, digit, pos in real:
        for _ in range(copies):
            source = cell
            if augment:
                # Randomize illumination per cell so exposure cannot stand in for a label.
                gain = rng.uniform(.5, 1.6)
                source = (cell.astype(np.float32)-np.median(cell))*gain+rng.uniform(28, 96)
                source = np.clip(source, 0, 255).astype(np.uint8)
            images.append(mask(source, rng))
            labels.append(digit)
            positions.append(pos)
    return images, labels, positions


def training_data(real, rng):
    patches, labels, _ = batch(real, rng, 48, lower_obstruction, augment=True)
    regular, targets, _ = batch(real, rng, 32, obstruct, augment=True)
    patches.extend(regular)
    labels.extend(targets)
    bank = varied_fonts(rng)
    for digit in range(10):
        for i in range(200):
            face = int(rng.integers(len(bank[digit])))
            mask = lower_obstruction if i % 2 else obstruct
            patches.append(simulated_register(bank, face, digit, rng, mask=mask))
            labels.append(digit)
    return specialist_cells(patches, covered=True, raw_channel=True), torch.tensor(labels)


def evaluation_data(split, seed, copies, mask):
    patches, labels, positions = batch(sources(split), np.random.default_rng(seed), copies, mask)
    return (specialist_cells(patches, covered=True, raw_channel=True),
            torch.tensor(labels), torch.tensor(positions))


@torch.inference_mode()
def metrics(model, data, prior):
    x, y, positions = data
    channels = model[0].in_channels
    p = model.eval()(x[:, :channels]).softmax(1)
    adjusted = p * prior[positions]
    raw = int((p.argmax(1) == y).sum())
    hits = int((adjusted.argmax(1) == y).sum())
    return hits, raw


def fit(weights, epochs):
    torch.manual_seed(967)
    torch.set_num_threads(3)
    rng = np.random.default_rng(967)
    real = sources("train")
    prior = position_weights()
    old = reader(10)
    old.load_state_dict(weights["covered_digits"])
    model = reader(10, channels=2)
    initial = old.state_dict()
    initial["0.weight"] = torch.cat([initial["0.weight"], torch.zeros_like(initial["0.weight"])], 1)
    model.load_state_dict(initial)
    val = [evaluation_data("val", 456, 30, obstruct),
           evaluation_data("val", 2468, 30, lower_obstruction)]
    optimizer = torch.optim.AdamW(model.parameters(), lr=.00045)
    decay = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, epochs, eta_min=.00003)
    best = (-1, -1)
    for epoch in range(epochs+1):
        if epoch:
            x, y = training_data(real, rng)
            counts = y.bincount(minlength=10).float()
            criterion = nn.CrossEntropyLoss(weight=(counts.mean()/counts).sqrt(), label_smoothing=.02)
            model.train()
            for idx in torch.randperm(len(y)).split(128):
                optimizer.zero_grad(set_to_none=True)
                loss = criterion(model(jitter(x[idx])), y[idx])
                loss.backward()
                optimizer.step()
            decay.step()
        normal, lower = [metrics(model, data, prior) for data in val]
        print(f"Epoch {epoch}: validation (with position, visual only) standard {normal}, lower {lower}")
        score = (normal[0]+lower[0], normal[1]+lower[1])
        if score > best:
            best, selected, step = score, deepcopy(model.state_dict()), epoch
    print(f"Selected epoch {step} on validation. {len(real)*80+2000} training examples per epoch.")
    model.load_state_dict(selected)
    for seed, copies, mask in [(789, 30, obstruct), (9279, 100, obstruct), (19081, 100, lower_obstruction)]:
        data = evaluation_data("test", seed, copies, mask)
        print(f"Test {mask.__name__} seed {seed}, {len(data[1])} cases: v5 {metrics(old,data,prior)}, "
              f"v6 {metrics(model,data,prior)}")
    weights["covered_digits"] = selected
    weights["position_weights"] = prior


def train(start, checkpoint, epochs):
    if epochs < 1 or checkpoint.exists():
        raise ValueError("Use a new output checkpoint and a positive epoch count.")
    weights = torch.load(start, weights_only=True, map_location="cpu")
    fit(weights, epochs)
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    torch.save(weights, checkpoint)
    print("Saved", checkpoint)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=Path, default=ROOT / "runs/digits_v5.pt")
    parser.add_argument("--checkpoint", type=Path, default=ROOT / "runs/digits_v6.pt")
    parser.add_argument("--epochs", type=int, default=14)
    train(**vars(parser.parse_args()))
