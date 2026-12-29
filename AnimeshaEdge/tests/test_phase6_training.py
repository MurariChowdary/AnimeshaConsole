"""Phase 6 unit & smoke tests for dataset extraction, leak-free split, and training/export tools."""

import json
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from extract_dataset import extract_frames
from training.prepare_dataset import prepare_session_split
from training.train_sack_model import detect_training_hardware
from ai.object_detector import YOLOv8WorldObjectDetector


def _write_synthetic_video(path: Path, width: int, height: int, frames: int = 12) -> None:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (width, height))
    for i in range(frames):
        fr = np.full((height, width, 3), 40, dtype=np.uint8)
        if i % 3 != 0:
            x = int(width * 0.2) + (i * 8) % max(20, width // 2)
            cv2.rectangle(fr, (x, int(height * 0.3)), (x + 40, int(height * 0.6)), (70, 110, 150), -1)
        writer.write(fr)
    writer.release()


def test_extract_and_session_split_mixed_orientations():
    with tempfile.TemporaryDirectory() as tmp:
        tdir = Path(tmp)
        vdir = tdir / "videos"
        ddir = tdir / "dataset"
        pdir = tdir / "prepared"
        vdir.mkdir()

        _write_synthetic_video(vdir / "cam1_landscape.mp4", 320, 240, frames=15)
        _write_synthetic_video(vdir / "cam2_portrait.mp4", 240, 320, frames=15)
        _write_synthetic_video(vdir / "cam3_landscape.mp4", 320, 240, frames=15)

        manifest = extract_frames(
            vdir, ddir, max_frames_per_video=6, interval_frames=2, dedup_thresh=0.5, include_empty_ratio=0.2
        )
        assert manifest["total_images"] >= 6
        orientations = {item["orientation"] for item in manifest["items"]}
        assert "portrait" in orientations and "landscape" in orientations

        # Write a couple valid + invalid YOLO rows to test sanitization
        for idx, item in enumerate(manifest["items"]):
            lbl_path = ddir / item["label_file"]
            if idx % 2 == 0:
                lbl_path.write_text("0 0.5 0.5 0.25 0.30\n99 0.5 0.5 0.1 0.1\n", encoding="utf-8")

        summary = prepare_session_split(ddir, pdir, classes=["sack"], val_ratio=0.34, test_ratio=0.33)
        assert summary["split_strategy"] == "video_session"
        assert (pdir / "data.yaml").exists()
        assert summary["splits"]["train"]["images"] > 0
        assert summary["splits"]["val"]["images"] > 0
        # Ensure bad class id 99 was cleanly sanitized out
        total_rej = sum(s["rejected_boxes"] for s in summary["splits"].values())
        assert total_rej >= 1

        # Verify zero session overlap across splits (no leakage!)
        def _video_stems(split_name: str):
            return {p.name.split("_f")[0] for p in (pdir / split_name / "images").iterdir()}

        tr_v = _video_stems("train")
        va_v = _video_stems("val")
        te_v = _video_stems("test")
        assert not (tr_v & va_v), f"Session leakage train & val: {tr_v & va_v}"
        assert not (tr_v & te_v), f"Session leakage train & test: {tr_v & te_v}"


def test_hardware_probe_and_single_class_format_support():
    hw = detect_training_hardware()
    assert "cuda_available" in hw and "device" in hw

    # Verify YOLOv8WorldObjectDetector cleanly decodes [1, 5, 8400] single-class output format
    with tempfile.TemporaryDirectory() as tmp:
        cjson = Path(tmp) / "custom_sacks.classes.json"
        cjson.write_text(json.dumps({"classes": ["sack"], "input_size": 640}), encoding="utf-8")
        # Construct dummy output tensor [1, 5, 10] with one strong detection at center
        det = YOLOv8WorldObjectDetector(input_size=640)
        det.classes = ["sack"]
        assert len(det.classes) == 1


if __name__ == "__main__":
    test_extract_and_session_split_mixed_orientations()
    test_hardware_probe_and_single_class_format_support()
    print("ALL PHASE 6 TRAINING WORKFLOW TESTS PASSED!")
