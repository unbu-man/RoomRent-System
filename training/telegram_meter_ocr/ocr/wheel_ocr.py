"""Recheck uncertain water wheels against the register center and adjacent digit."""
import cv2
import numpy as np
import torch

from .digit_samples import UNKNOWN


def components(cell):
    """Find bright numeral shapes, ignoring narrow side markings and the frame."""
    roi = cell[:, 3:-3]
    _, mask = cv2.threshold(roi, 0, 255, cv2.THRESH_OTSU)
    mask[(mask > 0).mean(1) > .75] = 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    h, w = roi.shape
    boxes = [(x, y, bw, bh) for x, y, bw, bh, area in stats[1:]
             if .2*w < bw < .8*w and .2*h <= bh <= .72*h and area > .045*h*w]
    return roi, sorted(boxes, key=lambda b: b[1])


def shape_views(roi, box):
    """Center the individual glyph, varying scale and thresholding independently."""
    x, y, w, h = box
    patch = roi[y:y+h, x:x+w].astype(np.float32)
    threshold, _ = cv2.threshold(roi, 0, 255, cv2.THRESH_OTSU)
    gray = np.maximum(patch - np.median(roi), 0)
    views = []
    for height in (18, 20, 22):
        width = int(np.clip(round(height*w/h), 7, 14))
        for source in (gray, np.float32(patch > threshold)):
            view = np.zeros((32, 24), np.float32)
            left, top = (24-width)//2, (32-height)//2
            view[top:top+height, left:left+width] = cv2.resize(
                source, (width, height), interpolation=cv2.INTER_AREA)
            views.append((view-view.mean()) / max(view.std(), .01))
    return torch.from_numpy(np.stack(views))[:, None]


def strong_digit(probs):
    """Require both readers to agree and at least ten of twelve votes."""
    score, digit = probs.mean((0, 1)).max(0)
    if (digit == UNKNOWN or score < .80 or (probs.argmax(2) == digit).sum() < 10
            or (probs.mean(1).argmax(1) != digit).any()):
        return None
    return int(digit), float(score)


def consensus(views, models):
    return strong_digit(torch.stack([model(views).softmax(1) for model in models]))


def aligned_transition(cell, models):
    """Retry a missed transition only when opposite deskew angles agree."""
    pair = transition(cell, models)
    if pair is not None:
        return pair
    height, width = cell.shape
    results = []
    for angle in (-3, 3):
        matrix = cv2.getRotationMatrix2D((width/2, height/2), angle, 1.)
        rotated = cv2.warpAffine(cell, matrix, (width, height), borderMode=cv2.BORDER_REPLICATE)
        results.append(transition(rotated, models))
    return results[0] if results[0] == results[1] else None


def transition(cell, models):
    """Require the same pair at multiple alignments and no conflicting pair."""
    w = cell.shape[1]
    padded = cv2.copyMakeBorder(cell, 0, 0, 4, 4, cv2.BORDER_REPLICATE)
    pairs = []
    for left in range(0, 9, 2):
        pair = _transition_at(padded[:, left:left+w], models)
        if pair is not None:
            pairs.append(pair)
    if len(pairs) >= 2 and len(set(pairs)) == 1:
        return pairs[0]
    return None


def _transition_at(cell, models):
    """Report both printed digits for review when the index lies between them.

    The taller crop can include part of the bezel over one numeral. Require
    a strong match on one side and independent support for its neighbor.
    Never turn a transition into a confirmed digit.
    """
    roi, boxes = components(cell)
    if len(boxes) != 2:
        return None
    (x1, y1, w1, h1), (x2, y2, w2, h2) = boxes
    height, width = roi.shape
    if (y1+h1/2 >= .4*height or y2+h2/2 <= .6*height
            or not 0 < y2-y1-h1 < .25*height or abs(x1+w1/2-x2-w2/2) > .25*width
            or min(h1, h2) < .25*height or max(h1, h2) > .5*height):
        return None
    predictions = []
    for box in boxes:
        views = shape_views(roi, box)
        predictions.append(torch.stack([m(views).softmax(1) for m in models]))
    matches = [strong_digit(probs) for probs in predictions]
    for side, match in enumerate(matches):
        if match is None:
            continue
        digit = match[0]
        adjacent = (digit + (1 if side == 0 else -1)) % 10
        if matches[1-side] and matches[1-side][0] != adjacent:
            return None
        other = predictions[1-side]
        # At least one model must consistently identify the partly visible shape.
        support = (other.argmax(2) == adjacent).sum(1)
        if ((support >= 5) & (other[:, :, adjacent].mean(1) >= .60)).any():
            return (digit, adjacent) if side == 0 else (adjacent, digit)
    return None


def recheck(cell, models, rolling):
    """Reject a clipped, off-center or unsupported transition between wheels."""
    roi, boxes = components(cell)
    h = len(roi)
    middle = [box for box in boxes if box[1] + 2 < h/2 < box[1]+box[3]-2]
    if len(middle) != 1:
        return None
    box = middle[0]
    x, y, w, bh = box
    if y < 2 or y+bh > h-2 or bh < .43*h or abs((y+bh/2)/h-.5) > .2:
        return None
    # A rejected wheel needs independent evidence from its adjacent numeral.
    if rolling and len(boxes) != 2:
        return None
    candidate = consensus(shape_views(roi, box), models)
    if candidate is None:
        return None
    if rolling:
        other = boxes[1 - boxes.index(box)]
        if abs((other[0]+other[2]/2) - (x+w/2)) > .25*roi.shape[1]:
            return None
        neighbor = consensus(shape_views(roi, other), models)
        step = 1 if other[1] > y else -1
        if neighbor is None or neighbor[0] != (candidate[0]+step) % 10:
            return None
    return candidate
