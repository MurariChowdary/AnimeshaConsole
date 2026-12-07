"""Evaluate a custom trained sack ONNX model on held-out test images + empty belts."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import cv2

_SRC_DIR = Path(__file__).resolve().parent.parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ai.base import BoundingBox
from ai.object_detector import YOLOv8WorldObjectDetector


def _load_yolo_gt_boxes(label_path: Path) -> List[BoundingBox]:
    if not label_path.exists():
        return []
    boxes: List[BoundingBox] = []
    for line in label_path.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split()
        if len(parts) < 5:
            continue
        cx, cy, bw, bh = [float(x) for x in parts[1:5]]
        boxes.append(
            BoundingBox(
                max(0.0, cx - bw / 2.0),
                max(0.0, cy - bh / 2.0),
                min(1.0, cx + bw / 2.0),
                min(1.0, cy + bh / 2.0),
            )
        )
    return boxes


def evaluate_sack_detector(
    onnx_path: Path,
    test_images_dir: Path,
    test_labels_dir: Path,
    conf: float = 0.25,
    iou_thresh: float = 0.50,
    input_size: int = 640,
) -> Dict[str, Any]:
    """Compute precision, recall, F1, empty-belt FP rate, and CPU latency."""
    det = YOLOv8WorldObjectDetector(input_size=input_size)
    if not det.load(str(onnx_path)):
        raise RuntimeError(f"Failed to load ONNX model: {onnx_path}")

    img_paths = sorted(
        [p for p in Path(test_images_dir).iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"}]
    )
    tp = fp = fn = 0
    empty_images = 0
    empty_fp_images = 0
    latencies: List[float] = []

    for img_p in img_paths:
        frame = cv2.imread(str(img_p))
        if frame is None:
            continue
        gt_boxes = _load_yolo_gt_boxes(Path(test_labels_dir) / f"{img_p.stem}.txt")
        res = det.detect(frame, confidence_threshold=conf, class_masking_enabled=False)
        latencies.append(res.inference_time_ms)
        pred_boxes = [d.box for d in res.detections]

        if not gt_boxes:
            empty_images += 1
            if pred_boxes:
                empty_fp_images += 1
            fp += len(pred_boxes)
            continue

        matched_gt = set()
        for pb in pred_boxes:
            best_i = -1
            best_iou = 0.0
            for idx, gb in enumerate(gt_boxes):
                if idx in matched_gt:
                    continue
                v = pb.iou(gb)
                if v > best_iou:
                    best_iou = v
                    best_i = idx
            if best_i >= 0 and best_iou >= iou_thresh:
                matched_gt.add(best_i)
                tp += 1
            else:
                fp += 1
        fn += len(gt_boxes) - len(matched_gt)

    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    avg_ms = sum(latencies) / len(latencies) if latencies else 0.0

    return {
        "model": str(onnx_path),
        "images_evaluated": len(img_paths),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "empty_images": empty_images,
        "empty_belt_false_positive_images": empty_fp_images,
        "avg_latency_ms": round(avg_ms, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate custom sack ONNX model on test split.")
    parser.add_argument("--onnx", type=Path, required=True)
    parser.add_argument("--test-images", type=Path, required=True)
    parser.add_argument("--test-labels", type=Path, required=True)
    parser.add_argument("--conf", type=float, default=0.25)
    args = parser.parse_args()
    print(json.dumps(evaluate_sack_detector(args.onnx, args.test_images, args.test_labels, conf=args.conf), indent=2))


if __name__ == "__main__":
    main()
