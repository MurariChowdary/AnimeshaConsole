"""Unit and integration tests for Phase 2 conveyor video pipeline fixes."""

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.ai.object_detector import expand_allowed_classes, is_class_allowed
from src.camera_ai_config import BUILTIN_PRESETS, validate_ai_config
from src.geometry.crossing_engine import DirectionalCountingEngine
from src.geometry.virtual_line import VirtualLine
from src.tracking.hungarian_tracker import HungarianVelocityTracker
from src.ai.base import BoundingBox, Detection
from src.video_pipeline_utils import (
    VideoTimestampClock,
    compute_counting_summary,
    resolve_roi_and_line,
)
import src.video_delivery_processor as vdp


def test_independent_roi_and_lines():
    # Diagonal line MUST NOT be overwritten into a horizontal exit line when ROI is active
    roi, (p1, p2), legacy = resolve_roi_and_line(
        "0.20,0.20,0.80,0.80",
        roi_raw="0.10,0.10,0.90,0.90",
        roi_enabled=True,
        legacy_roi_mode=False,
    )
    assert roi == (0.10, 0.10, 0.90, 0.90)
    assert p1 == (0.20, 0.20) and p2 == (0.80, 0.80)
    assert legacy is False

    # Vertical line inside independent ROI
    roi2, (vp1, vp2), _ = resolve_roi_and_line(
        "0.50,0.00,0.50,1.00",
        roi_raw="0.15,0.12,0.85,0.88",
        roi_enabled=True,
    )
    assert roi2 == (0.15, 0.12, 0.85, 0.88)
    assert vp1 == (0.50, 0.00) and vp2 == (0.50, 1.00)

    # Coordinate clamping
    roi3, (cp1, cp2), _ = resolve_roi_and_line("-0.2,0.5,1.4,0.5", roi_raw="-0.1,0.1,1.2,0.9", roi_enabled=True)
    assert roi3 == (0.0, 0.1, 1.0, 0.9)
    assert cp1 == (0.0, 0.5) and cp2 == (1.0, 0.5)


def test_class_masking_and_synonyms():
    # Global / non-conveyor mode must NOT treat handbag/backpack as sack
    gen_set = expand_allowed_classes(["sack / bag", "box / package"], conveyor_alias_fallback=False)
    assert gen_set is not None
    assert is_class_allowed("cardboard box", gen_set, conveyor_alias_fallback=False)
    assert is_class_allowed("jute sack", gen_set, conveyor_alias_fallback=False)
    assert not is_class_allowed("handbag", gen_set, conveyor_alias_fallback=False)
    assert not is_class_allowed("backpack", gen_set, conveyor_alias_fallback=False)
    assert not is_class_allowed("person", gen_set, conveyor_alias_fallback=False)

    # Conveyor alias fallback enables handbag/backpack when opted in
    conv_set = expand_allowed_classes(["sack / bag"], conveyor_alias_fallback=True)
    assert is_class_allowed("handbag", conv_set, conveyor_alias_fallback=True)
    assert is_class_allowed("backpack", conv_set, conveyor_alias_fallback=True)

    # Presets validation check
    cfg = BUILTIN_PRESETS["conveyor_standard_neural"]["config"]
    res = validate_ai_config(cfg)
    assert res["ok"], f"Expected conveyor preset to validate cleanly: {res['errors']}"


def test_counting_summary_and_fast_successive_crossings():
    summary = compute_counting_summary(in_count=1, out_count=1, unique_count=2, production_direction="both")
    assert summary["total_crossings"] == 2
    assert summary["net_count"] == 0
    assert summary["forward_count"] == 1
    assert summary["reverse_count"] == 1
    assert summary["production_count"] == 2

    prod_in = compute_counting_summary(in_count=3, out_count=1, unique_count=4, production_direction="in")
    assert prod_in["production_count"] == 3

    # Simulate two distinct sacks crossing a vertical line only 0.25s apart (< 0.8s!)
    tracker = HungarianVelocityTracker(high_threshold=0.15, low_threshold=0.08, min_hits_to_confirm=2, iou_gate=0.10)
    vl = VirtualLine(0.5, 0.0, 0.5, 1.0, margin_norm=0.04)
    engine = DirectionalCountingEngine(vl, stationary_suppression_enabled=True, min_displacement_norm=0.02, min_hits_before_crossing=2)

    crossings_all = []
    # Sack 1 crosses at ~t=0.25s; Sack 2 (offset in y) crosses at ~t=0.50s (0.25s later!)
    for step in range(10):
        ts = step * 0.08
        dets = []
        x1 = 0.30 + step * 0.05
        if x1 < 0.85:
            dets.append(Detection(box=BoundingBox(x1, 0.20, x1 + 0.12, 0.38), class_id=0, class_name="sack", confidence=0.80))
        x2 = 0.12 + step * 0.05
        if x2 < 0.85:
            dets.append(Detection(box=BoundingBox(x2, 0.60, x2 + 0.12, 0.78), class_id=0, class_name="sack", confidence=0.80))
        trks = tracker.update(dets, timestamp=ts)
        crossings_all.extend(engine.update(trks, timestamp=ts, frame_width=640, frame_height=480))

    assert len(crossings_all) == 2, f"Expected 2 closely spaced crossings (<0.8s apart), got {len(crossings_all)}"
    assert len({e.track_id for e in crossings_all}) == 2


def test_video_timestamp_clock():
    clk = VideoTimestampClock(fps=25.0, prefer_decoder_pts=True)
    ts1 = clk.next_timestamp(0.0, 1)
    ts2 = clk.next_timestamp(40.0, 2)
    ts3 = clk.next_timestamp(40.0, 3)  # stagnant PTS -> fallback monotonic increment
    assert ts1 == 0.0
    assert abs(ts2 - 0.04) < 1e-6
    assert ts3 > ts2

    clk.on_loop()
    ts4 = clk.next_timestamp(0.0, 1)
    assert ts4 > ts3, f"Expected monotonic timestamp across loop wrap: {ts4} <= {ts3}"


def test_job_diagnostic_persistence():
    orig_store = vdp.JOBS_STORE_PATH
    with tempfile.TemporaryDirectory() as tmp:
        vdp.JOBS_STORE_PATH = Path(tmp) / "video_jobs.json"
        vdp.VideoDeliveryProcessor._instance = None
        proc = vdp.VideoDeliveryProcessor()

        j = vdp.VideoJob(
            job_id="job-test-persist",
            video_name="sample.mp4",
            video_path="sample.mp4",
            ref="DELIV_TEST",
            build="test",
            status="completed",
            roi="0.1,0.1,0.9,0.9",
            roi_enabled=True,
            preset_id="conveyor_standard_neural",
            loaded_model="yolov8s-worldv2_boxes.onnx",
            model_id="yolov8s_world_logistics",
            detection_method="ai",
            confidence_threshold=0.18,
            class_masking_enabled=False,
            frames_decoded=100,
            frames_processed=100,
            raw_detections=42,
            passed_confidence=42,
            passed_class=42,
            passed_roi=38,
            accepted_detections=38,
            rejected_detections=4,
            rejected_reasons={"rejected_class": 0, "rejected_nms": 2, "rejected_size": 2},
            confirmed_tracks=5,
            forward_count=3,
            reverse_count=1,
            total_crossings=4,
            net_count=2,
            unique_products=4,
            production_count=3,
            total_count=4,
            avg_latency_ms=85.4,
            peak_latency_ms=112.1,
            diagnostic_message="Pipeline healthy",
        )
        proc.jobs[j.job_id] = j
        proc._save_jobs()

        # Append a minimal legacy job entry to ensure backward compatibility
        data = json.loads(vdp.JOBS_STORE_PATH.read_text(encoding="utf-8"))
        data.append({
            "job_id": "job-legacy-old",
            "video_name": "old.mp4",
            "ref": "OLD_REF",
            "build": "roi_test",
            "status": "completed",
            "in_count": 7,
            "out_count": 0,
            "total_count": 7,
        })
        vdp.JOBS_STORE_PATH.write_text(json.dumps(data), encoding="utf-8")

        proc2 = vdp.VideoDeliveryProcessor()
        restored = proc2.get_job("job-test-persist")
        assert restored is not None
        assert restored["loaded_model"] == "yolov8s-worldv2_boxes.onnx"
        assert restored["raw_detections"] == 42
        assert restored["confirmed_tracks"] == 5
        assert restored["total_crossings"] == 4
        assert restored["net_count"] == 2
        assert restored["roi_enabled"] is True
        assert restored["class_masking_enabled"] is False
        assert restored["diagnostic_message"] == "Pipeline healthy"

        old_restored = proc2.get_job("job-legacy-old")
        assert old_restored is not None
        assert old_restored["total_count"] == 7
        assert old_restored["detection_method"] == "ai"

    vdp.JOBS_STORE_PATH = orig_store


if __name__ == "__main__":
    test_independent_roi_and_lines()
    test_class_masking_and_synonyms()
    test_counting_summary_and_fast_successive_crossings()
    test_video_timestamp_clock()
    test_job_diagnostic_persistence()
    print("ALL PHASE 2 TESTS PASSED!")
