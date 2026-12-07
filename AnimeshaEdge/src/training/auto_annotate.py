"""Pre-label extracted conveyor frames using Industrial YOLO-World ONNX.

Writes YOLO-format .txt annotations plus ANNOTATION_REVIEW_REQUIRED.md so
operators ALWAYS inspect/correct bounding boxes before training.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import cv2

import sys
_SRC_DIR = Path(__file__).resolve().parent.parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ai.base import BoundingBox
from ai.object_detector import YOLOv8WorldObjectDetector


REVIEW_GUIDE = """# MANDATORY HUMAN ANNOTATION REVIEW CHECKLIST

These `.txt` labels were auto-generated as starter pseudo-labels ONLY.
Before launching `train_sack_model.py`:

1. Load `images/` + `labels/` + `data.yaml` into **CVAT**, **Label Studio**, or **Roboflow**.
2. Inspect every image carefully:
   - Fix tightly cropped or oversized boxes around stacked background bags.
   - Remove false positives on workers, hands, lighting reflections, or belts.
   - Add missing boxes for matte brown jute sacks, overlapping bags, or tilted sacks.
   - Verify empty-belt background images remain strictly empty (`0` lines in `.txt`).
3. Keep class `0` mapped consistently to `sack` (or your target `names` order in `data.yaml`).
4. Run `prepare_dataset.py` after review to produce leak-free `train/val/test` splits.
"""


def auto_annotate_dataset(
    dataset_dir: Path,
    model_onnx: Path = Path(r"C:\Animesha\models\yolov8s-worldv2_industrial.onnx"),
    conf: float = 0.12,
    roi_bounds: Optional[List[float]] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Generate starter YOLO .txt annotations using exported ONNX model."""
    dataset_dir = Path(dataset_dir)
    images_dir = dataset_dir / "images"
    labels_dir = dataset_dir / "labels"
    labels_dir.mkdir(parents=True, exist_ok=True)

    det = YOLOv8WorldObjectDetector(input_size=640)
    if not det.load(str(model_onnx)):
        raise RuntimeError(f"Failed to load ONNX pre-labeler: {model_onnx}")

    roi = BoundingBox(*roi_bounds) if roi_bounds and len(roi_bounds) == 4 else None
    img_files = sorted(
        [p for p in images_dir.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"}]
    )

    total_boxes = 0
    labeled_images = 0
    skipped_existing = 0

    for img_path in img_files:
        lbl_path = labels_dir / f"{img_path.stem}.txt"
        if lbl_path.exists() and lbl_path.read_text(encoding="utf-8").strip() and not overwrite:
            skipped_existing += 1
            continue

        frame = cv2.imread(str(img_path))
        if frame is None:
            continue
        res = det.detect(
            frame,
            confidence_threshold=conf,
            roi=roi,
            containment_filter_enabled=True,
            class_masking_enabled=True,
            allowed_classes=["sack / bag", "box / package"],
            conveyor_alias_fallback=True,
        )
        rows: List[str] = []
        for d in res.detections:
            if (d.class_name or "").strip().lower() == "person":
                continue
            cx, cy = d.box.center
            bw, bh = d.box.width, d.box.height
            if bw <= 0.01 or bh <= 0.01:
                continue
            rows.append(f"0 {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}")

        lbl_path.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
        if rows:
            labeled_images += 1
            total_boxes += len(rows)

    (dataset_dir / "ANNOTATION_REVIEW_REQUIRED.md").write_text(REVIEW_GUIDE, encoding="utf-8")
    report = {
        "dataset_dir": str(dataset_dir),
        "prelabel_model": str(model_onnx),
        "images_scanned": len(img_files),
        "labeled_images": labeled_images,
        "total_starter_boxes": total_boxes,
        "skipped_existing_nonempty": skipped_existing,
        "review_required": True,
    }
    (dataset_dir / "auto_annotate_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Pre-annotate conveyor images (requires human review).")
    parser.add_argument("--dataset-dir", type=Path, required=True)
    parser.add_argument("--model-onnx", type=Path, default=Path(r"C:\Animesha\models\yolov8s-worldv2_industrial.onnx"))
    parser.add_argument("--conf", type=float, default=0.12)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    print(json.dumps(auto_annotate_dataset(args.dataset_dir, args.model_onnx, conf=args.conf, overwrite=args.overwrite), indent=2))


if __name__ == "__main__":
    main()
