"""Test one meter-row crop with a trained OCR checkpoint."""

import argparse
from pathlib import Path

import torch

from .train_meter_position import load_checkpoint, predict_image


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="Meter-row crop image to test.")
    parser.add_argument("--expected", help="Verified reading for PASS/MISMATCH.")
    parser.add_argument("--kind", choices=("electricity", "water"),
                        help="Meter kind. If omitted, infer from expected length.")
    parser.add_argument(
        "--checkpoint",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "models" / "meter_position_all.pt",
        help="Trained checkpoint path.",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    image_path = args.image.expanduser().resolve()
    checkpoint = args.checkpoint.expanduser().resolve()
    if not image_path.is_file():
        raise FileNotFoundError(f"Missing test image: {image_path}")
    if not checkpoint.is_file():
        raise FileNotFoundError(
            f"Missing trained checkpoint: {checkpoint}. Run python -m legacy.train_meter_position with --train-all first."
        )

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    meter_kind = args.kind
    if meter_kind is None and args.expected is not None:
        meter_kind = "electricity" if len(args.expected) == 5 else "water"
    if meter_kind is None:
        raise ValueError("Use --kind electricity or --kind water.")

    model = load_checkpoint(checkpoint, device)
    prediction = predict_image(model, image_path, device, meter_kind)
    print(f"Predicted reading: {prediction}")

    if args.expected is not None:
        expected = args.expected
        matched = prediction == expected
        print(f"Expected reading: {expected}")
        print("PASS" if matched else "MISMATCH")


if __name__ == "__main__":
    main()
