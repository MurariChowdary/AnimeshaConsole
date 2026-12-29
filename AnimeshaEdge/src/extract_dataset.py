"""Phase 6 Conveyor Dataset Frame Extractor.

Extracts diverse, deduplicated frames across conveyor videos (supporting both
portrait and landscape orientations), tracks metadata in dataset_manifest.json,
includes configurable empty-belt frames for negative-sample balance, and
generates starter Ultralytics data.yaml configuration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import cv2
import numpy as np


VIDEO_EXTS = {".mp4", ".avi", ".mov", ".mkv", ".webm"}
DEFAULT_CLASSES = ["sack"]


def _file_sha256_short(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:12]


def _frame_signature(frame: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA).astype(np.float32)


def extract_frames(
    videos_dir: Path,
    output_dir: Path,
    max_frames_per_video: int = 80,
    interval_sec: float = 0.5,
    interval_frames: Optional[int] = None,
    dedup_thresh: float = 2.5,
    include_empty_ratio: float = 0.15,
) -> Dict[str, Any]:
    """Extract frames with deduplication and manifest generation."""
    videos_dir = Path(videos_dir)
    output_dir = Path(output_dir)
    images_dir = output_dir / "images"
    labels_dir = output_dir / "labels"
    images_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)

    video_files = sorted(
        [p for p in videos_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS]
    ) if videos_dir.exists() else []

    records: List[Dict[str, Any]] = []
    skipped_duplicates = 0

    for vpath in video_files:
        cap = cv2.VideoCapture(str(vpath))
        if not cap.isOpened():
            continue

        fps = float(cap.get(cv2.CAP_PROP_FPS)) or 25.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        sha_short = _file_sha256_short(vpath)
        orientation = "portrait" if height > width else "landscape"
        step = max(1, int(interval_frames) if interval_frames else int(round(fps * max(0.05, interval_sec))))
        if total_frames > 0 and max_frames_per_video > 0:
            step = max(step, max(1, total_frames // max_frames_per_video))

        prev_kept_sig: Optional[np.ndarray] = None
        saved_for_video = 0
        # Reserve up to ~include_empty_ratio frames even if static (for empty-belt negative robustness)
        max_static_keep = max(1, int(round(max_frames_per_video * max(0.0, include_empty_ratio))))
        static_kept = 0
        frame_idx = 0

        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if frame_idx % step == 0 and saved_for_video < max_frames_per_video:
                sig = _frame_signature(frame)
                is_static_dup = False
                mad = 999.0
                if prev_kept_sig is not None:
                    mad = float(np.mean(np.abs(sig - prev_kept_sig)))
                    if mad < dedup_thresh:
                        is_static_dup = True

                keep = (not is_static_dup) or (static_kept < max_static_keep and saved_for_video % 10 == 0)
                if keep:
                    stem = f"{vpath.stem[:32]}_{sha_short}_f{frame_idx:06d}"
                    img_path = images_dir / f"{stem}.jpg"
                    cv2.imwrite(str(img_path), frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
                    # Pre-create matching empty .txt placeholder only if absent so reviewers can mark negatives cleanly
                    lbl_path = labels_dir / f"{stem}.txt"
                    if not lbl_path.exists():
                        lbl_path.write_text("", encoding="utf-8")

                    records.append({
                        "image_file": f"images/{img_path.name}",
                        "label_file": f"labels/{lbl_path.name}",
                        "source_video": vpath.name,
                        "video_sha256_short": sha_short,
                        "frame_index": frame_idx,
                        "timestamp_sec": round(frame_idx / fps, 3),
                        "width": int(frame.shape[1]),
                        "height": int(frame.shape[0]),
                        "orientation": orientation,
                        "motion_diff_mad": round(mad, 3) if prev_kept_sig is not None else None,
                        "static_background_candidate": bool(is_static_dup),
                    })
                    prev_kept_sig = sig
                    saved_for_video += 1
                    if is_static_dup:
                        static_kept += 1
                else:
                    skipped_duplicates += 1
            frame_idx += 1
        cap.release()

    manifest = {
        "videos_dir": str(videos_dir),
        "output_dir": str(output_dir),
        "classes": list(DEFAULT_CLASSES),
        "total_images": len(records),
        "skipped_static_duplicates": skipped_duplicates,
        "videos_processed": len(video_files),
        "items": records,
    }
    manifest_path = output_dir / "dataset_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    generate_data_yaml(output_dir, classes=DEFAULT_CLASSES)
    return manifest


def generate_data_yaml(output_dir: Path, classes: Optional[List[str]] = None) -> Path:
    """Write Ultralytics-compatible data.yaml (default 1 class: sack, extensible)."""
    output_dir = Path(output_dir)
    cls_list = list(classes or DEFAULT_CLASSES)
    yaml_lines = [
        f"path: {output_dir.resolve().as_posix()}",
        "train: train/images",
        "val: val/images",
        "test: test/images",
        "",
        "names:",
    ]
    for idx, name in enumerate(cls_list):
        yaml_lines.append(f"  {idx}: {name}")
    yaml_path = output_dir / "data.yaml"
    yaml_path.write_text("\n".join(yaml_lines) + "\n", encoding="utf-8")
    return yaml_path


def main():
    parser = argparse.ArgumentParser(description="Extract deduplicated frames for custom sack/conveyor YOLO training.")
    parser.add_argument("--videos-dir", type=Path, default=Path("data/uploads/videos"), help="Directory containing conveyor videos")
    parser.add_argument("--output-dir", type=Path, default=Path("data/conveyor_dataset"), help="Output dataset directory")
    parser.add_argument("--max-frames-per-video", type=int, default=80, help="Max frames per video")
    parser.add_argument("--interval-sec", type=float, default=0.5, help="Sampling interval in seconds")
    parser.add_argument("--interval-frames", type=int, default=None, help="Explicit frame step override")
    parser.add_argument("--dedup-thresh", type=float, default=2.5, help="Mean abs pixel diff threshold for dedup")
    parser.add_argument("--include-empty-ratio", type=float, default=0.15, help="Fraction of static/empty samples retained as negatives")
    args = parser.parse_args()

    manifest = extract_frames(
        videos_dir=args.videos_dir,
        output_dir=args.output_dir,
        max_frames_per_video=args.max_frames_per_video,
        interval_sec=args.interval_sec,
        interval_frames=args.interval_frames,
        dedup_thresh=args.dedup_thresh,
        include_empty_ratio=args.include_empty_ratio,
    )
    print(f"Extracted {manifest['total_images']} frames across {manifest['videos_processed']} videos -> {args.output_dir}")


if __name__ == "__main__":
    main()
