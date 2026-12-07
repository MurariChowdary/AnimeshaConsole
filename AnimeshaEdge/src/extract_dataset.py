"""Dataset Extraction and Preparation Utility for Custom Conveyor Sack / Package Detection.

Extracts representative, diverse frames from warehouse conveyor video footage to prepare
a custom YOLO training dataset (YOLO11 / YOLOv8 / YOLO-World fine-tuning) for sack and
package counting.

Usage:
    python -m src.extract_dataset --videos-dir data/uploads/videos --output-dir data/conveyor_dataset --max-frames 400
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import cv2

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("extract_dataset")


def extract_frames(
    video_path: Path,
    output_dir: Path,
    num_frames: int = 100,
    stride: int | None = None,
) -> int:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        log.error(f"Cannot open video: {video_path}")
        return 0

    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total_frames <= 0:
        cap.release()
        return 0

    if stride is None:
        stride = max(1, total_frames // num_frames)

    images_dir = output_dir / "images" / "train"
    labels_dir = output_dir / "labels" / "train"
    images_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)

    v_stem = video_path.stem.replace(" ", "_")
    saved = 0
    f_idx = 0

    while True:
        ok, frame = cap.read()
        if not ok or frame is None:
            break

        if f_idx % stride == 0 and saved < num_frames:
            img_name = f"{v_stem}_f{f_idx:06d}.jpg"
            img_path = images_dir / img_name
            lbl_path = labels_dir / f"{v_stem}_f{f_idx:06d}.txt"

            cv2.imwrite(str(img_path), frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
            # Create blank label file for negative background examples or manual labeling
            if not lbl_path.exists():
                lbl_path.touch()

            saved += 1

        f_idx += 1

    cap.release()
    log.info(f"Extracted {saved} frames from {video_path.name}")
    return saved


def generate_data_yaml(output_dir: Path) -> Path:
    yaml_path = output_dir / "data.yaml"
    abs_out = output_dir.resolve().as_posix()
    content = f"""# Animesha Conveyor Belt Sack & Package Custom Dataset
path: {abs_out}
train: images/train
val: images/train  # Split into images/val when labels are complete

# Classes
names:
  0: sack
  1: box
"""
    with open(yaml_path, "w", encoding="utf-8") as f:
        f.write(content)
    log.info(f"Generated dataset config at: {yaml_path}")
    return yaml_path


def main():
    parser = argparse.ArgumentParser(description="Extract frames for YOLO sack detection training.")
    parser.add_argument("--videos-dir", type=Path, default=Path("data/uploads/videos"), help="Directory containing conveyor videos")
    parser.add_argument("--output-dir", type=Path, default=Path("data/conveyor_dataset"), help="Output dataset directory")
    parser.add_argument("--max-frames-per-video", type=int, default=80, help="Max frames per video")
    args = parser.parse_args()

    videos = list(args.videos_dir.glob("*.mp4")) + list(args.videos_dir.glob("*.avi")) + list(args.videos_dir.glob("*.mkv"))
    if not videos:
        log.warning(f"No video files found in {args.videos_dir}")
        return

    total_extracted = 0
    for v in videos:
        total_extracted += extract_frames(v, args.output_dir, num_frames=args.max_frames_per_video)

    generate_data_yaml(args.output_dir)
    log.info(f"Finished dataset extraction: {total_extracted} total frames prepared in {args.output_dir}")


if __name__ == "__main__":
    main()
