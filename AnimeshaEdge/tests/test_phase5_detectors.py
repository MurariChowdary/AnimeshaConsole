"""Phase 5 unit & integration tests for ConveyorMotionDetector and HybridConveyorDetector."""

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "src"))

from ai.base import BoundingBox, Detection, InferenceResult, ObjectDetectorProvider
from ai.motion_detector import ConveyorMotionDetector
from ai.hybrid_detector import HybridConveyorDetector
from src.camera_ai_config import BUILTIN_PRESETS, validate_ai_config
from geometry.crossing_engine import DirectionalCountingEngine
from geometry.virtual_line import VirtualLine
from tracking.hungarian_tracker import HungarianVelocityTracker


def _make_conveyor_frame(w: int = 320, h: int = 240, sack_x: int | None = None, brown_sack: bool = True, brightness_boost: int = 0) -> np.ndarray:
    """Create a realistic dark textured belt frame with optional moving matte brown jute sack."""
    rng = np.random.default_rng(42)
    frame = np.full((h, w, 3), 38 + brightness_boost, dtype=np.uint8)
    # Belt frame borders & texture
    frame[:40, :] = 65 + brightness_boost
    frame[-35:, :] = 65 + brightness_boost
    noise = rng.integers(-4, 5, size=(h, w, 3), dtype=np.int16)
    frame = np.clip(frame.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    if sack_x is not None:
        # Matte brown jute sack (low brightness V~115, rich brown Lab a/b -> ignored by bright-white filter!)
        color = (58, 92, 132) if brown_sack else (210, 215, 220)
        cv2.rectangle(frame, (sack_x, 90), (sack_x + 56, 154), color, -1)
        cv2.rectangle(frame, (sack_x + 4, 94), (sack_x + 52, 150), (45, 75, 112), 2)
    return frame


class _StubAIDetector(ObjectDetectorProvider):
    def __init__(self, per_call_detections):
        self.per_call_detections = per_call_detections
        self.calls = 0

    def load(self, model_path: str = "", **kwargs) -> bool:
        return True

    def unload(self) -> None:
        pass

    def is_loaded(self) -> bool:
        return True

    def get_info(self):
        return {"provider": "StubAI"}

    def detect(self, frame, **kwargs) -> InferenceResult:
        dets = self.per_call_detections(self.calls, frame)
        self.calls += 1
        return InferenceResult("StubAI", 1.0, frame.shape[1], frame.shape[0], detections=dets)


def test_motion_detector_empty_belt_zero_fp():
    det = ConveyorMotionDetector(min_persistence_frames=2)
    roi = BoundingBox(0.05, 0.15, 0.95, 0.85)
    for _ in range(20):
        fr = _make_conveyor_frame(sack_x=None)
        res = det.detect(fr, confidence_threshold=0.20, roi=roi)
        assert len(res.detections) == 0, f"Empty belt should yield 0 detections, got {res.detections}"


def test_motion_detector_dark_brown_jute_sack_and_lighting_guard():
    det = ConveyorMotionDetector(min_persistence_frames=2, enable_belt_flow_gate=False)
    tracker = HungarianVelocityTracker(high_threshold=0.30, low_threshold=0.15, min_hits_to_confirm=2, iou_gate=0.10)
    tracker.class_aware = False
    vl = VirtualLine(0.50, 0.15, 0.50, 0.85, margin_norm=0.05)
    engine = DirectionalCountingEngine(vl, stationary_suppression_enabled=True, min_displacement_norm=0.03, min_hits_before_crossing=2)
    roi = BoundingBox(0.05, 0.15, 0.95, 0.85)

    # Bootstrap background with 8 empty belt frames
    for i in range(8):
        fr = _make_conveyor_frame(sack_x=None)
        res = det.detect(fr, confidence_threshold=0.20, roi=roi)
        tracker.update(res.detections, timestamp=i * 0.1)

    # Move matte brown jute sack from left (x=30) across center x=160 to right (x=240)
    detected_frames = 0
    for step in range(18):
        x = 30 + step * 12
        fr = _make_conveyor_frame(sack_x=x, brown_sack=True)
        res = det.detect(fr, confidence_threshold=0.20, roi=roi)
        if res.detections:
            detected_frames += 1
        ts = (8 + step) * 0.1
        trks = tracker.update(res.detections, timestamp=ts)
        engine.update(trks, timestamp=ts, frame_width=320, frame_height=240)

    assert detected_frames >= 8, f"Expected dark brown jute sack detected across belt, got {detected_frames}"
    assert engine.total_count == 1, f"Expected exact 1 crossing for brown jute sack, got {engine.total_count}"

    # Sudden global flash / exposure jump must be suppressed rather than counted as a sack
    flash = _make_conveyor_frame(sack_x=None, brightness_boost=120)
    res_flash = det.detect(flash, confidence_threshold=0.20, roi=roi)
    assert len(res_flash.detections) == 0, "Sudden global brightness jump must yield 0 detections"


def test_hybrid_worker_exclusion_and_deduplication():
    roi = BoundingBox(0.05, 0.15, 0.95, 0.85)
    motion = ConveyorMotionDetector(min_persistence_frames=2, enable_belt_flow_gate=False)

    # AI detects:
    # - A 'person' on the right edge (worker walking by) overlapping a moving region
    # - A 'jute bag' on the left-top belt (same box moving with motion!)
    # - Misses an unlabelled moving item on bottom-left (motion should promote it once persistent!)
    def stub_fn(call_idx, frame):
        if call_idx < 8:
            return []
        step = call_idx - 8
        bx = (30 + step * 12) / 320.0
        dets = [
            Detection(box=BoundingBox(bx, 90 / 240.0, (30 + step * 12 + 56) / 320.0, 154 / 240.0), class_id=0, class_name="jute bag", confidence=0.65),
            Detection(box=BoundingBox(0.70, 0.20, 0.92, 0.80), class_id=1, class_name="person", confidence=0.80),
        ]
        return dets

    hybrid = HybridConveyorDetector(
        ai_detector=_StubAIDetector(stub_fn),
        motion_detector=motion,
        dedup_iou_threshold=0.25,
        motion_promote_min_conf=0.35,
    )

    for i in range(8):
        fr = _make_conveyor_frame(sack_x=None)
        hybrid.detect(fr, confidence_threshold=0.15, roi=roi, class_masking_enabled=True, allowed_classes=["sack / bag"])

    # Now place both the brown sack (seen by AI) and a fake bright moving blob INSIDE the person box (x=0.72..0.88)
    for step in range(4):
        sx = 30 + step * 12
        fr = _make_conveyor_frame(sack_x=sx, brown_sack=True)
        # Draw person moving block on right where AI reports person
        cv2.rectangle(fr, (230 + step * 2, 60), (285 + step * 2, 185), (180, 140, 120), -1)
        res = hybrid.detect(fr, confidence_threshold=0.15, roi=roi, class_masking_enabled=True, allowed_classes=["sack / bag"])

    # Person must NOT appear as a counted item & overlapping brown sack must NOT be duplicated!
    classes = [d.class_name for d in res.detections]
    assert "person" not in [c.lower() for c in classes], f"Worker leaked into detections: {classes}"
    assert classes.count("jute bag") == 1, f"Expected single deduplicated jute bag, got {classes}"
    assert res.diagnostics.get("person_guards", 0) >= 1


def test_motion_preset_validation():
    res = validate_ai_config(BUILTIN_PRESETS["conveyor_motion_assisted"]["config"])
    assert res["ok"], f"Expected conveyor_motion_assisted to validate: {res['errors']}"
    assert res["config"]["detection"]["detection_method"] == "motion"


def test_hybrid_preset_validation():
    cfg = BUILTIN_PRESETS["conveyor_hybrid_experimental"]["config"]
    res = validate_ai_config(cfg)
    assert res["ok"], f"Expected conveyor_hybrid_experimental to validate: {res['errors']}"
    assert res["config"]["detection"]["detection_method"] == "hybrid"
    assert any("hybrid" in w.lower() for w in res["warnings"])


if __name__ == "__main__":
    test_motion_detector_empty_belt_zero_fp()
    test_motion_detector_dark_brown_jute_sack_and_lighting_guard()
    test_hybrid_worker_exclusion_and_deduplication()
    test_motion_preset_validation()
    test_hybrid_preset_validation()
    print("ALL PHASE 5 DETECTOR TESTS PASSED!")
