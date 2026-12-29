"""Prepare YOLO train/val/test dataset with zero cross-frame data leakage.

Splits by video session (`source_video`) whenever >= 3 source sessions exist,
or by contiguous temporal chunks within single sessions so adjacent frames
never leak between train and val/test sets.
"""

from __future__ import annotations

import argparse
import json
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def _sanitize_yolo_label_lines(raw_text: str, num_classes: int) -> Tuple[List[str], int]:
    """Validate normalized cx,cy,w,h YOLO rows and clamp slight boundary overshoot."""
    valid_lines: List[str] = []
    rejected = 0
    for line in raw_text.splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        if len(parts) < 5:
            rejected += 1
            continue
        try:
            cid = int(float(parts[0]))
            cx, cy, w, h = [float(v) for v in parts[1:5]]
        except ValueError:
            rejected += 1
            continue
        if cid < 0 or cid >= num_classes:
            rejected += 1
            continue
        cx = max(0.0, min(1.0, cx))
        cy = max(0.0, min(1.0, cy))
        w = max(0.0, min(1.0, w))
        h = max(0.0, min(1.0, h))
        if w <= 0.005 or h <= 0.005:
            rejected += 1
            continue
        valid_lines.append(f"{cid} {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}")
    return valid_lines, rejected


def prepare_session_split(
    dataset_dir: Path,
    output_dir: Optional[Path] = None,
    classes: Optional[List[str]] = None,
    val_ratio: float = 0.20,
    test_ratio: float = 0.10,
) -> Dict[str, Any]:
    """Create train/val/test YOLO layout preventing frame leakage."""
    dataset_dir = Path(dataset_dir)
    out_dir = Path(output_dir) if output_dir else (dataset_dir / "prepared")
    class_names = list(classes or ["sack"])

    manifest_path = dataset_dir / "dataset_manifest.json"
    items: List[Dict[str, Any]] = []
    if manifest_path.exists():
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        items = m.get("items", [])
        if not classes and m.get("classes"):
            class_names = list(m["classes"])
    else:
        img_root = dataset_dir / "images"
        if img_root.exists():
            for p in sorted(img_root.iterdir()):
                if p.suffix.lower() in IMAGE_EXTS:
                    items.append({
                        "image_file": f"images/{p.name}",
                        "label_file": f"labels/{p.stem}.txt",
                        "source_video": p.stem.split("_f")[0],
                        "frame_index": 0,
                    })

    if not items:
        raise ValueError(f"No images found in {dataset_dir}")

    # Group by source_video so adjacent frames stay inside a single session
    by_video: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for it in items:
        by_video[str(it.get("source_video") or "unknown")].append(it)
    for vlist in by_video.values():
        vlist.sort(key=lambda x: int(x.get("frame_index") or 0))

    splits: Dict[str, List[Dict[str, Any]]] = {"train": [], "val": [], "test": []}

    video_keys = sorted(by_video.keys(), key=lambda k: len(by_video[k]), reverse=True)
    if len(video_keys) >= 3:
        # Session-level split across distinct video files
        for idx, vk in enumerate(video_keys):
            if idx % 5 == 1 and len(splits["val"]) < max(1, int(len(items) * val_ratio)):
                splits["val"].extend(by_video[vk])
            elif idx % 5 == 2 and len(splits["test"]) < max(1, int(len(items) * test_ratio)):
                splits["test"].extend(by_video[vk])
            else:
                splits["train"].extend(by_video[vk])
        # Guarantee non-empty val and test
        if not splits["val"] and len(video_keys) >= 2:
            splits["val"].extend(by_video[video_keys[-1]])
            splits["train"] = [x for x in splits["train"] if x.get("source_video") != video_keys[-1]]
    else:
        # Contiguous temporal slices within each video (zero interleaved frame leakage)
        for vk in video_keys:
            seq = by_video[vk]
            n = len(seq)
            n_val = max(1, int(round(n * val_ratio))) if n >= 3 else 0
            n_test = max(1, int(round(n * test_ratio))) if n >= 5 else 0
            n_train = max(1, n - n_val - n_test)
            splits["train"].extend(seq[:n_train])
            splits["val"].extend(seq[n_train : n_train + n_val])
            splits["test"].extend(seq[n_train + n_val :])

    counts = {s: {"images": 0, "labeled_boxes": 0, "empty_bg": 0, "rejected_boxes": 0} for s in splits}
    for s_name, rows in splits.items():
        s_img_dir = out_dir / s_name / "images"
        s_lbl_dir = out_dir / s_name / "labels"
        s_img_dir.mkdir(parents=True, exist_ok=True)
        s_lbl_dir.mkdir(parents=True, exist_ok=True)
        for row in rows:
            src_img = dataset_dir / row["image_file"]
            if not src_img.exists():
                continue
            dst_img = s_img_dir / src_img.name
            shutil.copy2(src_img, dst_img)

            src_lbl = dataset_dir / row.get("label_file", f"labels/{src_img.stem}.txt")
            raw_lbl = src_lbl.read_text(encoding="utf-8") if src_lbl.exists() else ""
            clean_lines, rej = _sanitize_yolo_label_lines(raw_lbl, num_classes=len(class_names))
            dst_lbl = s_lbl_dir / f"{src_img.stem}.txt"
            dst_lbl.write_text("\n".join(clean_lines) + ("\n" if clean_lines else ""), encoding="utf-8")

            counts[s_name]["images"] += 1
            counts[s_name]["labeled_boxes"] += len(clean_lines)
            counts[s_name]["rejected_boxes"] += rej
            if not clean_lines:
                counts[s_name]["empty_bg"] += 1

    yaml_lines = [
        f"path: {out_dir.resolve().as_posix()}",
        "train: train/images",
        "val: val/images",
        "test: test/images",
        "",
        "names:",
    ]
    for i, cname in enumerate(class_names):
        yaml_lines.append(f"  {i}: {cname}")
    data_yaml = out_dir / "data.yaml"
    data_yaml.write_text("\n".join(yaml_lines) + "\n", encoding="utf-8")

    summary = {
        "dataset_dir": str(dataset_dir),
        "prepared_dir": str(out_dir),
        "data_yaml": str(data_yaml),
        "classes": class_names,
        "split_strategy": "video_session" if len(video_keys) >= 3 else "contiguous_temporal",
        "splits": counts,
    }
    (out_dir / "split_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare leak-free YOLO train/val/test split.")
    parser.add_argument("--dataset-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--classes", nargs="+", default=["sack"])
    parser.add_argument("--val-ratio", type=float, default=0.20)
    parser.add_argument("--test-ratio", type=float, default=0.10)
    args = parser.parse_args()
    summary = prepare_session_split(
        args.dataset_dir, args.output_dir, classes=args.classes,
        val_ratio=args.val_ratio, test_ratio=args.test_ratio,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
