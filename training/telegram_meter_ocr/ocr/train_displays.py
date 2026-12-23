"""Fine-tune a two-keypoint YOLO26n model on full RoomRent photographs."""
import argparse
from pathlib import Path

from .prepare_displays import ROOT


def train(data, epochs, size, batch, device, name):
    from ultralytics import YOLO

    weights = ROOT / "models" / "yolo26n-pose.pt"
    weights.parent.mkdir(exist_ok=True)
    model = YOLO(str(weights))
    model.train(data=str(data.resolve() / "data.yaml"), epochs=epochs, imgsz=size,
                batch=batch, device=device, workers=0, project=str(ROOT / "runs"),
                name=name, patience=12, seed=42, plots=False, cache=False,
                fliplr=0., flipud=0., mosaic=0., mixup=0., copy_paste=0.,
                degrees=6., translate=.045, scale=.12, hsv_h=.01,
                hsv_s=.20, hsv_v=.18, optimizer="AdamW", lr0=.001,
                warmup_epochs=2., warmup_bias_lr=.01, nbs=8, close_mosaic=0)
    print("Best detector:", model.trainer.best)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=ROOT / "generated")
    p.add_argument("--epochs", type=int, default=45)
    p.add_argument("--size", type=int, default=640)
    p.add_argument("--batch", type=int, default=4)
    p.add_argument("--device", default="cpu", help="cpu, mps on Apple silicon, or 0 on CUDA")
    p.add_argument("--name", default="displays")
    train(**vars(p.parse_args()))
