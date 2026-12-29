"""Phase 8 multi-orientation, edge-case, worker-guard, and persistence acceptance tests."""

import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "src"))

from ai.base import BoundingBox, Detection, InferenceResult, ObjectDetectorProvider
from ai.hybrid_detector import HybridConveyorDetector
from ai.motion_detector import ConveyorMotionDetector
from geometry.crossing_engine import DirectionalCountingEngine
from geometry.virtual_line import VirtualLine
import src.video_delivery_processor as vdp
from src.video_pipeline_utils import compute_counting_summary, resolve_roi_and_line
from tracking.hungarian_tracker import HungarianVelocityTracker


def _belt_frame(w: int, h: int, boxes=None, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    fr = np.full((h, w, 3), 42, dtype=np.uint8)
    noise = rng.integers(-3, 4, size=(h, w, 3), dtype=np.int16)
    fr = np.clip(fr.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    for x1, y1, x2, y2, bgr in (boxes or []):
        cv2.rectangle(fr, (x1, y1), (x2, y2), bgr, -1)
        cv2.rectangle(fr, (x1 + 3, y1 + 3), (x2 - 3, y2 - 3), (max(0, bgr[0] - 20), max(0, bgr[1] - 20), max(0, bgr[2] - 20)), 2)
    return fr


class _StubAI(ObjectDetectorProvider):
    def __init__(self, fn):
        self.fn = fn
        self.idx = 0

    def load(self, model_path: str = "", **kwargs) -> bool:
        return True

    def unload(self) -> None:
        pass

    def is_loaded(self) -> bool:
        return True

    def get_info(self):
        return {"provider": "StubAI"}

    def detect(self, frame, **kwargs) -> InferenceResult:
        dets = self.fn(self.idx, frame)
        self.idx += 1
        return InferenceResult("StubAI", 1.0, frame.shape[1], frame.shape[0], detections=dets)


def test_portrait_and_landscape_geometries():
    # 1. Portrait (480x854) moving top -> bottom across horizontal line
    roi_box, (p1, p2), legacy = resolve_roi_and_line("0.15,0.50,0.85,0.50", "0.10,0.10,0.90,0.90", True)
    assert roi_box == (0.10, 0.10, 0.90, 0.90)
    assert p1 == (0.15, 0.50) and p2 == (0.85, 0.50)
    assert legacy is False

    det_p = ConveyorMotionDetector(min_persistence_frames=2, enable_belt_flow_gate=False)
    trk_p = HungarianVelocityTracker(high_threshold=0.30, low_threshold=0.15, min_hits_to_confirm=2, iou_gate=0.10)
    trk_p.class_aware = False
    eng_p = DirectionalCountingEngine(VirtualLine(0.15, 0.50, 0.85, 0.50, margin_norm=0.05), min_hits_before_crossing=2)
    roi_p = BoundingBox(0.10, 0.10, 0.90, 0.90)

    for i in range(6):
        det_p.detect(_belt_frame(480, 854), roi=roi_p, confidence_threshold=0.20)
    cross_p = []
    for step in range(18):
        y = 140 + step * 30
        res = det_p.detect(_belt_frame(480, 854, boxes=[(180, y, 290, y + 95, (58, 92, 132))]), roi=roi_p, confidence_threshold=0.20)
        trks = trk_p.update(res.detections, timestamp=step * 0.1)
        cross_p.extend(eng_p.update(trks, timestamp=step * 0.1, frame_width=480, frame_height=854))
    assert len(cross_p) == 1, f"Portrait expected 1 crossing, got {len(cross_p)}"

    # 2. Landscape (854x480) moving left -> right across vertical line
    det_l = ConveyorMotionDetector(min_persistence_frames=2, enable_belt_flow_gate=False)
    trk_l = HungarianVelocityTracker(high_threshold=0.30, low_threshold=0.15, min_hits_to_confirm=2, iou_gate=0.10)
    trk_l.class_aware = False
    eng_l = DirectionalCountingEngine(VirtualLine(0.50, 0.10, 0.50, 0.90, margin_norm=0.05), min_hits_before_crossing=2)
    roi_l = BoundingBox(0.05, 0.10, 0.95, 0.90)

    for _ in range(6):
        det_l.detect(_belt_frame(854, 480), roi=roi_l, confidence_threshold=0.20)
    cross_l = []
    for step in range(18):
        x = 120 + step * 32
        res = det_l.detect(_belt_frame(854, 480, boxes=[(x, 185, x + 100, 295, (62, 95, 136))]), roi=roi_l, confidence_threshold=0.20)
        trks = trk_l.update(res.detections, timestamp=step * 0.1)
        cross_l.extend(eng_l.update(trks, timestamp=step * 0.1, frame_width=854, frame_height=480))
    assert len(cross_l) == 1, f"Landscape expected 1 crossing, got {len(cross_l)}"


def test_rapid_consecutive_crossings_and_bidirectional_counts():
    trk = HungarianVelocityTracker(high_threshold=0.20, low_threshold=0.10, min_hits_to_confirm=2, iou_gate=0.10)
    trk.class_aware = False
    eng = DirectionalCountingEngine(VirtualLine(0.50, 0.05, 0.50, 0.95, margin_norm=0.04), min_hits_before_crossing=2, in_direction_side=-1)

    # 3 rapid bags (<0.8s apart total span) going IN (left -> right) plus 1 delayed OUT (right -> left)
    all_events = []
    for step in range(25):
        ts = step * 0.06
        dets = []
        # Bag A crosses around step 4 (0.24s)
        x_a = 0.25 + step * 0.06
        if x_a < 0.88:
            dets.append(Detection(box=BoundingBox(x_a, 0.12, x_a + 0.10, 0.28), class_id=0, class_name="sack", confidence=0.85))
        # Bag B crosses around step 7 (0.42s)
        x_b = 0.08 + step * 0.06
        if x_b < 0.88:
            dets.append(Detection(box=BoundingBox(x_b, 0.42, x_b + 0.10, 0.58), class_id=0, class_name="sack", confidence=0.85))
        # Bag C crosses around step 10 (0.60s)
        x_c = -0.10 + step * 0.06
        if 0.02 <= x_c < 0.88:
            dets.append(Detection(box=BoundingBox(x_c, 0.72, x_c + 0.10, 0.88), class_id=0, class_name="sack", confidence=0.85))
        # Bag D moves reverse (OUT) starting at step 12
        if step >= 12:
            x_d = 0.72 - (step - 12) * 0.06
            if x_d > 0.05:
                dets.append(Detection(box=BoundingBox(x_d, 0.27, x_d + 0.10, 0.40), class_id=0, class_name="sack", confidence=0.85))
        trks = trk.update(dets, timestamp=ts)
        all_events.extend(eng.update(trks, timestamp=ts, frame_width=640, frame_height=480))

    in_ev = [e for e in all_events if e.direction == "IN"]
    out_ev = [e for e in all_events if e.direction == "OUT"]
    assert len(in_ev) == 3, f"Expected 3 rapid IN crossings (<0.8s), got {len(in_ev)}"
    assert len(out_ev) == 1, f"Expected 1 reverse OUT crossing, got {len(out_ev)}"
    summary = compute_counting_summary(in_count=len(in_ev), out_count=len(out_ev), unique_count=4)
    assert summary["total_crossings"] == 4
    assert summary["net_count"] == 2  # Never collapsed to 0 or merged across directions


def test_empty_belt_zero_fp_and_worker_exclusion():
    # Empty belt across Motion & Hybrid
    motion = ConveyorMotionDetector(min_persistence_frames=2)
    hybrid = HybridConveyorDetector(ai_detector=_StubAI(lambda i, f: []), motion_detector=ConveyorMotionDetector(min_persistence_frames=2))
    hybrid.load()
    roi = BoundingBox(0.05, 0.10, 0.95, 0.90)
    for step in range(15):
        fr = _belt_frame(320, 240, seed=step + 1)
        assert len(motion.detect(fr, confidence_threshold=0.20, roi=roi).detections) == 0
        assert len(hybrid.detect(fr, confidence_threshold=0.20, roi=roi).detections) == 0

    # Worker moving on right side MUST be excluded while independent sack on left counts cleanly
    def ai_fn(idx, frame):
        # Worker standing/moving on right half (x: 0.58..0.85)
        return [Detection(box=BoundingBox(0.58, 0.15, 0.86, 0.85), class_id=15, class_name="person", confidence=0.72)]

    hyb = HybridConveyorDetector(
        ai_detector=_StubAI(ai_fn),
        motion_detector=ConveyorMotionDetector(min_persistence_frames=2, enable_belt_flow_gate=False),
    )
    hyb.load()
    trk = HungarianVelocityTracker(high_threshold=0.25, low_threshold=0.10, min_hits_to_confirm=2, iou_gate=0.10)
    trk.class_aware = False
    eng = DirectionalCountingEngine(VirtualLine(0.10, 0.52, 0.55, 0.52, margin_norm=0.05), min_hits_before_crossing=2)
    roi_left = BoundingBox(0.05, 0.10, 0.95, 0.90)

    for _ in range(6):
        hyb.detect(_belt_frame(360, 270), confidence_threshold=0.15, roi=roi_left)

    crossings = []
    for step in range(16):
        y_sack = 35 + step * 11
        # Left genuine sack moves down across center; right box is worker arm moving inside person bbox
        fr = _belt_frame(
            360,
            270,
            boxes=[
                (55, y_sack, 125, y_sack + 45, (60, 94, 134)),
                (225, 80 + (step % 5) * 8, 285, 160 + (step % 5) * 8, (150, 125, 105)),
            ],
        )
        res = hyb.detect(fr, confidence_threshold=0.15, roi=roi_left, class_masking_enabled=True, allowed_classes=["sack / bag"])
        assert all(d.class_name != "person" for d in res.detections)
        assert all(d.box.center[0] < 0.55 for d in res.detections), f"Worker distraction leaked: {res.detections}"
        trks = trk.update(res.detections, timestamp=step * 0.1)
        crossings.extend(eng.update(trks, timestamp=step * 0.1, frame_width=360, frame_height=270))
    assert len(crossings) == 1, f"Expected 1 sack crossing with worker excluded, got {len(crossings)}"


def test_video_processor_restart_persistence():
    orig = (vdp.DATA_DIR, vdp.UPLOADS_DIR, vdp.BELT_DB_PATH, vdp.BELT_PICTURES_DIR, vdp.JOBS_STORE_PATH, vdp.VideoDeliveryProcessor._instance)
    try:
        with tempfile.TemporaryDirectory() as td:
            data_sub = Path(td) / "data"
            vdp.DATA_DIR = data_sub
            vdp.UPLOADS_DIR = data_sub / "uploads" / "videos"
            vdp.BELT_DB_PATH = data_sub / "belt_items.db"
            vdp.BELT_PICTURES_DIR = data_sub / "belt_items"
            vdp.JOBS_STORE_PATH = data_sub / "video_jobs.json"
            vdp.VideoDeliveryProcessor._instance = None

            p1 = vdp.VideoDeliveryProcessor()
            j = vdp.VideoJob(
                job_id="phase8-persist-001",
                video_name="acceptance_clip.mp4",
                video_path="acceptance_clip.mp4",
                ref="DELIV_ACCEPT_01",
                build="test",
                status="completed",
                line="0.5,0.0,0.5,1.0",
                roi="0.1,0.1,0.9,0.9",
                roi_enabled=True,
                detection_method="hybrid",
                loaded_model="yolov8s-worldv2_industrial.onnx",
                model_id="yolov8s_world_industrial",
                confidence_threshold=0.12,
                class_masking_enabled=True,
                frames_decoded=250,
                frames_processed=125,
                raw_detections=190,
                accepted_detections=145,
                confirmed_tracks=6,
                forward_count=4,
                reverse_count=2,
                total_crossings=6,
                net_count=2,
                total_count=6,
                avg_latency_ms=112.5,
                diagnostic_message="Pipeline healthy: 6 confirmed track(s), 6 crossing(s).",
            )
            with p1._lock:
                p1.jobs[j.job_id] = j
                p1._save_jobs()

            # Simulate fresh service restart
            vdp.VideoDeliveryProcessor._instance = None
            p2 = vdp.VideoDeliveryProcessor()
            d = p2.get_job("phase8-persist-001")
            assert d is not None
            assert d["detection_method"] == "hybrid"
            assert d["forward_count"] == 4 and d["reverse_count"] == 2
            assert d["total_crossings"] == 6 and d["net_count"] == 2
            assert d["roi_enabled"] is True and d["roi"] == "0.1,0.1,0.9,0.9"
            assert "Pipeline healthy" in d["diagnostic_message"]
    finally:
        vdp.DATA_DIR, vdp.UPLOADS_DIR, vdp.BELT_DB_PATH, vdp.BELT_PICTURES_DIR, vdp.JOBS_STORE_PATH, vdp.VideoDeliveryProcessor._instance = orig


def test_tracker_jump_cap_and_roi_zone_deadband_recovery():
    # Verify HungarianVelocityTracker enforces high_threshold on cold-start tracks and rejects >0.22 zero-IoU teleports
    trk = HungarianVelocityTracker(high_threshold=0.12, low_threshold=0.06, min_hits_to_confirm=2, iou_gate=0.12, max_lost_frames=7)
    trk.class_aware = False
    low_noise = [Detection(BoundingBox(0.20, 0.60, 0.70, 0.80), 0, "bag", 0.07)]
    assert trk.update(low_noise, timestamp=0.0) == []
    assert len(trk._tracks) == 0, "Cold-start track must require high_threshold, not low_threshold"

    bag_a = [Detection(BoundingBox(0.25, 0.55, 0.75, 0.75), 0, "bag", 0.25)]
    trk.update(bag_a, timestamp=0.1)
    bag_a_up = [Detection(BoundingBox(0.25, 0.50, 0.75, 0.70), 0, "bag", 0.26)]
    confirmed = trk.update(bag_a_up, timestamp=0.2)
    assert len(confirmed) == 1
    tid_a = confirmed[0].track_id

    # Bag far across belt (>0.22 center jump, zero IoU) must NOT hijack Track A; it must form a separate track
    bag_b_far = [Detection(BoundingBox(0.25, 0.12, 0.75, 0.24), 0, "bag", 0.28)]
    trk.update(bag_b_far, timestamp=0.35)
    res_far = trk.update(bag_b_far, timestamp=0.50)
    assert any(t.track_id != tid_a for t in res_far), f"Expected separate track for distant bag, got {res_far}"

    # Verify deadband origin_side==0 recovery in DirectionalCountingEngine.update and 2D ROI transit in update_roi_zone
    vl = VirtualLine(0.0, 0.50, 1.0, 0.50, margin_norm=0.025)
    eng_line = DirectionalCountingEngine(vl, stationary_suppression_enabled=True, min_displacement_norm=0.025, min_hits_before_crossing=2)
    trk2 = HungarianVelocityTracker(high_threshold=0.12, low_threshold=0.06, min_hits_to_confirm=2, iou_gate=0.12)
    trk2.class_aware = False
    ev_line = []
    for step, y1 in enumerate([0.42, 0.46, 0.40, 0.30, 0.18]):  # starts deadband (cy=0.51), +1 side (0.55), crosses to -1 side (0.39->0.27)
        det = [Detection(BoundingBox(0.25, y1, 0.75, y1 + 0.18), 0, "sack", 0.30)]
        ev_line.extend(eng_line.update(trk2.update(det, timestamp=step * 0.13), timestamp=step * 0.13))
    assert len(ev_line) == 1, f"Expected deadband recovery crossing=1, got {len(ev_line)}"

    eng_roi = DirectionalCountingEngine(vl, stationary_suppression_enabled=True, min_displacement_norm=0.025, min_hits_before_crossing=2)
    trk3 = HungarianVelocityTracker(high_threshold=0.12, low_threshold=0.06, min_hits_to_confirm=2, iou_gate=0.12)
    trk3.class_aware = False
    ev_roi = []
    for step, y1 in enumerate([0.62, 0.54, 0.45, 0.33, 0.21]):
        det = [Detection(BoundingBox(0.25, y1, 0.75, y1 + 0.16), 0, "jute bag", 0.30)]
        ev_roi.extend(eng_roi.update_roi_zone(trk3.update(det, timestamp=step * 0.13), (0.15, 0.12, 0.85, 0.88), timestamp=step * 0.13))
    assert len(ev_roi) == 1, f"Expected roi_zone crossing=1, got {len(ev_roi)}"


if __name__ == "__main__":
    test_portrait_and_landscape_geometries()
    test_rapid_consecutive_crossings_and_bidirectional_counts()
    test_empty_belt_zero_fp_and_worker_exclusion()
    test_video_processor_restart_persistence()
    test_tracker_jump_cap_and_roi_zone_deadband_recovery()
    print("ALL PHASE 8 ACCEPTANCE TESTS PASSED!")
