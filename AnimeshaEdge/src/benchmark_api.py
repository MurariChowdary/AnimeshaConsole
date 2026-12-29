"""
Benchmark API Endpoints for AnimeshaAI Unified Vision Platform.
Provides clean REST API endpoints for models, trackers, video catalog,
ground truth annotations, benchmark execution, and run comparisons.
Strictly isolated from production delivery APIs.
"""

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

import json
import uuid
import threading
import logging
from typing import Dict, Any, Optional, Tuple

from ai.model_registry import ModelRegistry, ModelMetadata, ModelCapability
from ai.object_detector import YOLOXObjectDetector, YOLOv8WorldObjectDetector
from ai.face_detector import YuNetFaceDetector
from ai.face_recognition import SFaceFaceRecognizer
from ai.feature_extractor import MobileNetV2FeatureExtractor
from tracking.tracker_registry import TrackerRegistry
from tracking.hungarian_tracker import HungarianVelocityTracker
from tracking.centroid_tracker import CentroidProximityTracker
from tracking.bytetrack_adapter import ByteTrackAdapter
from benchmarking.db import BenchmarkDatabase
from benchmarking.dataset import VideoDatasetManager
from benchmarking.runner import BenchmarkRunner
from benchmarking.comparator import BenchmarkComparator

log = logging.getLogger("animesha.api.benchmark")

# Initialize Singletons
_db = BenchmarkDatabase()
_dataset_mgr = VideoDatasetManager(_db)
_model_reg = ModelRegistry()
_model_reg.set_models_dir(r"C:\Animesha\models")

# Register Verified Standard + Industrial + Auto-Discovered Models
if not _model_reg.list_models():
    _model_reg.ensure_standard_registered()
    _model_reg.discover_models_dir()

# Register Verified Trackers
_tracker_reg = TrackerRegistry()
if not _tracker_reg.list_trackers():
    _tracker_reg.register(
        tracker_id="hungarian_velocity",
        display_name="Hungarian Velocity Tracker",
        description="Hungarian assignment with constant-velocity extrapolation and newborn travel budget.",
        factory=lambda **kw: HungarianVelocityTracker(**kw),
        default_params={"iou_gate": 0.20, "birth_travel_widths_per_sec": 12.0}
    )
    _tracker_reg.register(
        tracker_id="centroid_proximity",
        display_name="Centroid Proximity Tracker",
        description="Euclidean nearest-neighbor centroid association for stable low-motion scenes.",
        factory=lambda **kw: CentroidProximityTracker(**kw),
        default_params={"max_distance": 0.25}
    )
    _tracker_reg.register(
        tracker_id="bytetrack",
        display_name="ByteTrack 2-Stage Adapter",
        description="Two-stage high/low confidence association for dense occlusions and motion blur.",
        factory=lambda **kw: ByteTrackAdapter(**kw),
        default_params={"high_threshold": 0.50, "low_threshold": 0.15}
    )

_runner = BenchmarkRunner(_db, _model_reg, _tracker_reg)
_comparator = BenchmarkComparator(_db)
_active_jobs: Dict[str, Dict[str, Any]] = {}
_jobs_lock = threading.Lock()


def handle_benchmark_api(path: str, method: str, query_params: Dict[str, str], body_data: Optional[Dict[str, Any]]) -> Optional[Tuple[int, Dict[str, Any]]]:
    """
    Dispatcher for /api/benchmark/* routes.
    Returns (status_code, json_dict) or None if route not handled.
    """
    clean_path = path.split("?")[0].rstrip("/")

    # 1. Models List
    if clean_path == "/api/benchmark/models" and method == "GET":
        cap = query_params.get("capability")
        models = _model_reg.list_models(capability=cap, verified_only=True)
        return (200, {"status": "ok", "models": models})

    # 2. Trackers List (Verified Only!)
    if clean_path == "/api/benchmark/trackers" and method == "GET":
        trackers = _tracker_reg.list_trackers()
        return (200, {"status": "ok", "trackers": trackers})

    # 3. Videos Catalog
    if clean_path == "/api/benchmark/videos" and method == "GET":
        # Scan if empty
        vids = _db.list_videos()
        if not vids:
            _dataset_mgr.scan_and_index_videos()
            vids = _db.list_videos()
        return (200, {"status": "ok", "videos": vids})

    if clean_path == "/api/benchmark/videos/scan" and method == "POST":
        indexed = _dataset_mgr.scan_and_index_videos()
        return (200, {"status": "ok", "scanned_count": len(indexed), "videos": _db.list_videos()})

    # 4. Ground Truth Annotations
    if clean_path == "/api/benchmark/ground_truth":
        if method == "GET":
            vid_id = query_params.get("video_id")
            if not vid_id:
                return (400, {"status": "error", "message": "Missing video_id"})
            gt = _db.get_ground_truth(vid_id)
            if gt:
                gt["expected_total"] = gt.get("expected_total_count", 0)
                gt["expected_in"] = gt.get("expected_in_count", 0)
                gt["expected_out"] = gt.get("expected_out_count", 0)
            return (200, {"status": "ok", "ground_truth": gt})
        elif method == "POST":
            data = body_data or {}
            vid_id = data.get("video_id")
            if not vid_id:
                return (400, {"status": "error", "message": "Missing video_id"})
            
            def _to_int(val, default=0):
                if val is None:
                    return default
                try:
                    return int(val)
                except (ValueError, TypeError):
                    return default

            raw_tot = data.get("expected_total_count") if data.get("expected_total_count") is not None else data.get("expected_total")
            raw_in = data.get("expected_in_count") if data.get("expected_in_count") is not None else data.get("expected_in")
            raw_out = data.get("expected_out_count") if data.get("expected_out_count") is not None else data.get("expected_out")

            exp_total = _to_int(raw_tot, 0)
            exp_in = _to_int(raw_in, exp_total)
            exp_out = _to_int(raw_out, 0)

            ann_id = f"gt_{vid_id}"
            _db.set_ground_truth(
                annotation_id=ann_id,
                video_id=vid_id,
                expected_total=exp_total,
                expected_in=exp_in,
                expected_out=exp_out,
                notes=str(data.get("notes") or "")
            )
            return (200, {
                "status": "ok",
                "message": "Ground truth saved",
                "ground_truth": {
                    "video_id": vid_id,
                    "expected_total": exp_total,
                    "expected_total_count": exp_total,
                    "expected_in": exp_in,
                    "expected_out": exp_out
                }
            })

    # 5. Start Benchmark Run
    if clean_path == "/api/benchmark/run" and method == "POST":
        data = body_data or {}
        video_id = data.get("video_id")
        model_id = data.get("model_id", "yolox_s_coco")
        tracker_id = data.get("tracker_id", "hungarian_velocity")
        detection_method = (data.get("detection_method") or "ai").strip().lower()
        conf = float(data.get("confidence_threshold", 0.25))
        vl = data.get("virtual_line", {"p1": [0.1, 0.5], "p2": [0.9, 0.5], "margin": 0.05})
        roi_raw = data.get("roi")
        roi_box = None
        if isinstance(roi_raw, dict) and all(k in roi_raw for k in ("x1", "y1", "x2", "y2")):
            from ai.base import BoundingBox
            roi_box = BoundingBox(float(roi_raw["x1"]), float(roi_raw["y1"]), float(roi_raw["x2"]), float(roi_raw["y2"]))
        containment = bool(data.get("containment_filter_enabled", False))
        class_masking = bool(data.get("class_masking_enabled", False))
        allowed = data.get("allowed_classes")
        stationary = bool(data.get("stationary_suppression_enabled", True))
        max_f = int(data.get("max_frames")) if data.get("max_frames") else None

        run_id = f"run_{uuid.uuid4().hex[:8]}"
        
        # Launch async execution worker
        def _worker():
            try:
                _runner.run_benchmark(
                    run_id=run_id,
                    video_id=video_id,
                    model_id=model_id,
                    tracker_id=tracker_id,
                    confidence_threshold=conf,
                    roi=roi_box,
                    virtual_line_coords=vl,
                    containment_filter_enabled=containment,
                    class_masking_enabled=class_masking,
                    allowed_classes=allowed,
                    stationary_suppression_enabled=stationary,
                    detection_method=detection_method,
                    max_frames=max_f
                )
            except Exception as e:
                log.error(f"Worker failed for run {run_id}: {e}")

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

        return (200, {"status": "ok", "run_id": run_id, "message": "Benchmark execution queued"})

    # 6. Check Benchmark Run Status & Details
    if clean_path == "/api/benchmark/run/status" and method == "GET":
        run_id = query_params.get("run_id")
        if not run_id:
            return (400, {"status": "error", "message": "Missing run_id"})
        details = _db.get_run_details(run_id)
        if not details:
            return (404, {"status": "error", "message": "Run not found"})
        return (200, {"status": "ok", "run": details})

    # 7. List Historical Runs
    if clean_path == "/api/benchmark/runs" and method == "GET":
        conn = _db.get_connection()
        cursor = conn.execute("""
            SELECT r.*, m.expected_count, m.predicted_count, m.count_error, m.count_accuracy_pct
            FROM benchmark_runs r
            LEFT JOIN benchmark_metrics m ON r.run_id = m.run_id
            ORDER BY r.created_at DESC LIMIT 50
        """)
        runs = [dict(row) for row in cursor.fetchall()]
        return (200, {"status": "ok", "runs": runs})

    # 8. Compare Runs
    if clean_path == "/api/benchmark/compare" and method == "POST":
        data = body_data or {}
        run_ids = data.get("run_ids", [])
        if not run_ids:
            return (400, {"status": "error", "message": "Missing run_ids list"})
        comparison = _comparator.compare_runs(run_ids)
        return (200, {"status": "ok", "comparison": comparison})

    return None
