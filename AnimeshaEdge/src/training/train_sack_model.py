"""Fine-tune a dedicated custom YOLOv8 sack/conveyor detector.

Runs Ultralytics YOLO fine-tuning (yolov8n/yolov8s/yolov8m) with conveyor-ready
augmentations, verifies CUDA availability clearly, and keeps weights/runs out of
Git-tracked production source folders.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict


def detect_training_hardware() -> Dict[str, Any]:
    """Inspect PyTorch/CUDA hardware availability honestly."""
    info: Dict[str, Any] = {"torch_available": False, "cuda_available": False, "device": "cpu"}
    try:
        import torch

        info["torch_available"] = True
        info["torch_version"] = torch.__version__
        info["cuda_available"] = bool(torch.cuda.is_available())
        if info["cuda_available"]:
            info["device"] = "0"
            info["gpu_name"] = torch.cuda.get_device_name(0)
        else:
            info["device"] = "cpu"
    except ImportError as exc:
        info["error"] = str(exc)
    return info


def train_sack_detector(
    data_yaml: Path,
    base_weights: str = "yolov8s.pt",
    project_dir: Path = Path("training_runs"),
    run_name: str = "animesha_sacks_v1",
    epochs: int = 80,
    imgsz: int = 640,
    batch: int = 16,
    device: str = "auto",
    allow_cpu_training: bool = False,
) -> Dict[str, Any]:
    """Launch Ultralytics YOLOv8 training with conveyor-safe augmentations."""
    data_yaml = Path(data_yaml)
    if not data_yaml.exists():
        raise FileNotFoundError(f"data.yaml not found: {data_yaml}")

    hw = detect_training_hardware()
    if not hw.get("torch_available"):
        raise RuntimeError(
            "PyTorch/Ultralytics not installed in this environment. Use isolated training venv."
        )

    target_device = hw["device"] if device == "auto" else device
    if target_device == "cpu" and not allow_cpu_training:
        raise RuntimeError(
            "No NVIDIA CUDA GPU detected (CPU-only machine). Pass allow_cpu_training=True only for tiny pilots, "
            "or run full training on GPU workstation/cloud."
        )

    from ultralytics import YOLO

    model = YOLO(base_weights)
    results = model.train(
        data=str(data_yaml.resolve()),
        project=str(Path(project_dir).resolve()),
        name=run_name,
        epochs=int(epochs),
        imgsz=int(imgsz),
        batch=int(batch) if target_device != "cpu" else min(int(batch), 4),
        device=target_device,
        # Industrial conveyor augmentations (lighting, belt textures, scale, orientation)
        hsv_h=0.015,
        hsv_s=0.55,
        hsv_v=0.45,
        degrees=10.0,
        translate=0.10,
        scale=0.35,
        fliplr=0.50,
        flipud=0.0,
        mosaic=0.70,
        mixup=0.10,
        patience=20,
        exist_ok=True,
    )

    save_dir = Path(getattr(results, "save_dir", Path(project_dir) / run_name))
    best_pt = save_dir / "weights" / "best.pt"
    summary = {
        "status": "completed",
        "hardware": hw,
        "device_used": target_device,
        "base_weights": base_weights,
        "data_yaml": str(data_yaml),
        "save_dir": str(save_dir),
        "best_pt": str(best_pt) if best_pt.exists() else "",
    }
    (save_dir / "train_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Train custom YOLOv8 conveyor sack detector.")
    parser.add_argument("--data-yaml", type=Path, required=True)
    parser.add_argument("--weights", default="yolov8s.pt", help="yolov8n.pt | yolov8s.pt | yolov8m.pt")
    parser.add_argument("--project-dir", type=Path, default=Path("training_runs"))
    parser.add_argument("--name", default="animesha_sacks_v1")
    parser.add_argument("--epochs", type=int, default=80)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--allow-cpu", action="store_true")
    args = parser.parse_args()
    out = train_sack_detector(
        data_yaml=args.data_yaml,
        base_weights=args.weights,
        project_dir=args.project_dir,
        run_name=args.name,
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device,
        allow_cpu_training=args.allow_cpu,
    )
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
