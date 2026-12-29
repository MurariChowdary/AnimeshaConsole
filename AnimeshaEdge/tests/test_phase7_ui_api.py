"""Phase 7 regression tests for UI & API controls, catalog endpoints, and parameter persistence."""

import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from src.benchmark_api import handle_benchmark_api
from src.config_store import ConfigStore
from src.site_api import _write_test_runtime_json, handle_get
from src.test_config import DEFAULT_CONFIG, TestConfigManager, discover_available_models
from src.video_delivery_processor import VideoDeliveryProcessor


class _DummyHandler:
    def __init__(self, path: str):
        self.path = path
        self.status = None
        self.payload = None

    def _json(self, data, status: int = 200):
        self.status = status
        self.payload = data

    def _fail(self, msg: str, status: int = 400):
        self.status = status
        self.payload = {"ok": False, "error": msg}


def test_catalog_and_delivery_presets_api():
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        cfg = ConfigStore(td_path / "config.db")
        try:
            state = {
                "config": cfg,
                "events": None,
                "lock": threading.Lock(),
                "runner": SimpleNamespace(events_db=td_path / "events.db", status=lambda s: {"running": False}),
                "activity": SimpleNamespace(add=lambda *a, **kw: None),
            }

            h1 = _DummyHandler("/api/deliveries/presets")
            assert handle_get(h1, "/api/deliveries/presets", lambda k, d=None: d, state)
            assert h1.status == 200
            assert isinstance(h1.payload.get("presets"), list) and len(h1.payload["presets"]) >= 4
            preset_ids = {p["preset_id"] for p in h1.payload["presets"]}
            assert "conveyor_motion_assisted" in preset_ids
            assert "conveyor_hybrid_experimental" in preset_ids
            models = h1.payload.get("models") or []
            if Path(r"C:\Animesha\models\yolov8s-worldv2_industrial.onnx").exists():
                mids = {m["model_id"] for m in models}
                assert "yolov8s_world_industrial" in mids
                assert all(m.get("capability") == "object_detection" for m in models)

            h2 = _DummyHandler("/api/ai/catalog")
            assert handle_get(h2, "/api/ai/catalog", lambda k, d=None: d, state)
            assert h2.status == 200
            cat_mids = {m["model_id"] for m in h2.payload.get("models", [])}
            assert "conveyor_motion_assisted" in cat_mids
        finally:
            cfg.close()


def test_benchmark_models_api():
    res = handle_benchmark_api("/api/benchmark/models", "GET", {}, None)
    assert res is not None and res[0] == 200
    mids = {m["model_id"] for m in res[1]["models"]}
    if Path(r"C:\Animesha\models\yolov8s-worldv2_industrial.onnx").exists():
        assert "yolov8s_world_industrial" in mids


def test_test_config_roundtrip_and_discovery():
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        cfg_file = td_path / "test_config.json"
        prof_file = td_path / "test_profiles.json"
        mgr = TestConfigManager(config_file=cfg_file, profiles_file=prof_file)
        loaded = mgr.load_config()
        assert loaded["detection"]["detection_method"] == DEFAULT_CONFIG["detection"]["detection_method"]
        assert loaded["detection"]["class_masking_enabled"] is True

        loaded["detection"]["detection_method"] = "hybrid"
        loaded["detection"]["class_masking_enabled"] = False
        loaded["detection"]["confidence_floor"] = 0.10
        assert mgr.save_config(loaded)
        reloaded = mgr.load_config()
        assert reloaded["detection"]["detection_method"] == "hybrid"
        assert reloaded["detection"]["class_masking_enabled"] is False
        assert reloaded["detection"]["confidence_floor"] == 0.10

        cfg_store = ConfigStore(td_path / "config.db")
        try:
            runtime_path = _write_test_runtime_json(cfg_store, td_path, reloaded)
        finally:
            cfg_store.close()
        runtime_data = json.loads(runtime_path.read_text(encoding="utf-8"))
        assert runtime_data["ai_config"]["detection"]["detection_method"] == "hybrid"
        assert runtime_data["ai_config"]["detection"]["class_masking_enabled"] is False

        # Discovery labels for industrial and custom sack weights
        fake_models = td_path / "models"
        fake_models.mkdir()
        (fake_models / "yolov8s-worldv2_industrial.onnx").write_bytes(b"0" * 64)
        (fake_models / "animesha_sacks_v1.onnx").write_bytes(b"0" * 64)
        discovered = {m["filename"]: m for m in discover_available_models(fake_models)}
        assert discovered["yolov8s-worldv2_industrial.onnx"]["dataset"] == "Industrial Sacks"
        assert discovered["yolov8s-worldv2_industrial.onnx"]["role"] == "Object"
        assert discovered["animesha_sacks_v1.onnx"]["dataset"] == "Custom Trained Sacks"
        assert discovered["animesha_sacks_v1.onnx"]["role"] == "Object"


def test_app_js_controls_and_video_job_params():
    app_js = (ROOT / "src" / "web" / "app.js").read_text(encoding="utf-8")
    required_ids = [
        "videoDetectionMethod",
        "videoModelSelect",
        "videoConfSlider",
        "videoClassMaskCheck",
        "videoDirectionSelect",
        "videoRoiToggle",
        "videoFunnelRow",
        "videoDiagnosticNote",
        "independentRoi: true",
        "cfgDetectionMethod",
        "cfgClassMaskCheck",
        "selBenchmarkMethod",
        "industrial_sacks",
        "motion_bags",
        "hybrid_experimental",
    ]
    for token in required_ids:
        assert token in app_js, f"Missing expected Phase 7 UI token: {token}"

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        import cv2
        import numpy as np
        import src.video_delivery_processor as vdp

        vid_path = td_path / "tiny.mp4"
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(vid_path), fourcc, 10.0, (160, 120))
        for _ in range(3):
            writer.write(np.zeros((120, 160, 3), dtype=np.uint8))
        writer.release()

        orig = (
            vdp.DATA_DIR,
            vdp.MODELS_DIR,
            vdp.UPLOADS_DIR,
            vdp.BELT_DB_PATH,
            vdp.BELT_PICTURES_DIR,
            vdp.JOBS_STORE_PATH,
            vdp.VideoDeliveryProcessor._instance,
        )
        try:
            data_sub = td_path / "data"
            vdp.DATA_DIR = data_sub
            if Path(r"C:\Animesha\models").exists():
                vdp.MODELS_DIR = Path(r"C:\Animesha\models")
            vdp.UPLOADS_DIR = data_sub / "uploads" / "videos"
            vdp.BELT_DB_PATH = data_sub / "belt_items.db"
            vdp.BELT_PICTURES_DIR = data_sub / "belt_items"
            vdp.JOBS_STORE_PATH = data_sub / "video_jobs.json"
            vdp.VideoDeliveryProcessor._instance = None

            proc = VideoDeliveryProcessor()
            job = proc.create_and_start_job(
                video_path=str(vid_path),
                ref="PHASE7_PARAM_TEST",
                build="test",
                line="0.5,0.0,0.5,1.0",
                roi="0.1,0.1,0.9,0.9",
                roi_enabled=True,
                detection_method="motion",
                confidence_threshold=0.12,
                class_masking_enabled=False,
                model_id="yolov8s_world_industrial",
                counting_direction="in_only",
                pacing="max",
            )
            for _ in range(600):
                if job.status in ("completed", "error"):
                    break
                time.sleep(0.1)
            assert job.status in ("completed", "error"), f"job1 did not finish in time: {job.status}"
            d = job.to_dict()
            assert d["detection_method"] == "motion"
            assert d["roi_enabled"] is True
            roi_vals = [round(float(x), 2) for x in d["roi"].split(",")]
            assert roi_vals == [0.1, 0.1, 0.9, 0.9], f"Unexpected roi: {d['roi']}"
            assert d["counting_direction"] == "in_only"
            assert d["class_masking_enabled"] is False
            assert "frames_decoded" in d and "diagnostic_message" in d

            # Also verify Auto detection_method with preset_id='conveyor_motion_assisted' resolves to 'motion'
            job2 = proc.create_and_start_job(
                video_path=str(vid_path),
                ref="PHASE7_AUTO_MOTION_PRESET",
                preset_id="conveyor_motion_assisted",
                build="test",
                pacing="max",
            )
            for _ in range(600):
                if job2.status in ("completed", "error"):
                    break
                time.sleep(0.1)
            assert job2.status in ("completed", "error"), f"job2 did not finish in time: {job2.status}"
            assert job2.to_dict()["detection_method"] == "motion"
        finally:
            (
                vdp.DATA_DIR,
                vdp.MODELS_DIR,
                vdp.UPLOADS_DIR,
                vdp.BELT_DB_PATH,
                vdp.BELT_PICTURES_DIR,
                vdp.JOBS_STORE_PATH,
                vdp.VideoDeliveryProcessor._instance,
            ) = orig


def test_people_day_and_face_events_and_worker_tracker():
    import sqlite3
    import tempfile
    import threading
    from datetime import datetime
    from pathlib import Path
    from src.events import CrossingLog, EventLog
    from src.site_api import day_events, face_events
    from src.tracking.hungarian_tracker import HungarianVelocityTracker
    from src.unified_worker import UnifiedCameraWorker

    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        known_dir = Path(tmp) / "known_faces"
        data_dir.mkdir(parents=True, exist_ok=True)
        known_dir.mkdir(parents=True, exist_ok=True)
        db_path = data_dir / "events.db"

        now_local = datetime.now().astimezone()
        day_str = now_local.strftime("%Y-%m-%d")
        snap_dir = data_dir / "snapshots" / "cam-door"
        snap_dir.mkdir(parents=True, exist_ok=True)
        ts_ms = int(now_local.timestamp() * 1000)
        hist_snap = snap_dir / f"cross_42_in_{ts_ms}.jpg"
        hist_snap.write_bytes(b"\xff\xd8\xff\xe0dummyjpg")

        clog = CrossingLog(db_path)
        elog = EventLog(db_path, cooldown_seconds=0)
        conn = None
        try:
            clog.record(track_id=42, direction="in", camera_id="cam-door", when=now_local)
            clog.record(
                track_id=9,
                direction="out",
                camera_id="cam-door",
                identity="Alice",
                when=now_local,
                snapshot_path=f"data/snapshots/cam-door/cross_42_in_{ts_ms}.jpg",
            )
            face_dir = data_dir / "faces" / day_str
            face_dir.mkdir(parents=True, exist_ok=True)
            crop = face_dir / "103001_Unknown-001.jpg"
            crop.write_bytes(b"\xff\xd8\xff\xe0crop")
            rel_crop = f"data/faces/{day_str}/103001_Unknown-001.jpg"
            elog.record(
                name="Unknown-001", similarity=0.61, camera_id="cam-door",
                save=lambda _t: rel_crop, expression="Happy", expression_score=0.91,
            )
            elog.record(
                name="Alice", similarity=0.82, camera_id="cam-door",
                expression="Neutral", expression_score=0.88,
            )

            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            lock = threading.Lock()

            d_res = day_events(conn, lock, data_dir, day_str)
            assert d_res["summary"]["total"] == 2
            assert d_res["summary"]["in"] == 1
            assert d_res["summary"]["out"] == 0  # Alice is staff -> excluded from customer out
            assert d_res["summary"]["staff_crossings"] == 1
            assert d_res["summary"]["with_snapshot"] == 2
            vis_ev = [e for e in d_res["events"] if e["track_id"] == 42][0]
            assert vis_ev["snapshot"] == f"data/snapshots/cam-door/cross_42_in_{ts_ms}.jpg"
            assert vis_ev["matched_face"] == "Unknown-001"
            assert vis_ev["expression"] == "Happy"
            assert "Happy" in d_res["available_expressions"]

            f_vis = face_events(conn, lock, data_dir, known_dir, "Unknown-001")
            assert f_vis["profile"]["kind"] == "visitor"
            assert f_vis["profile"]["sightings_count"] == 1
            assert f_vis["profile"]["crossings_count"] == 1
            assert f_vis["profile"]["in_count"] == 1
            assert f_vis["profile"]["dominant_expression"] == "Happy"
            assert any(e["event_kind"] == "crossing" and e["direction"] == "in" for e in f_vis["events"])

            f_expr = face_events(conn, lock, data_dir, known_dir, "Unknown-001", expression="Happy")
            assert len(f_expr["events"]) == 2
            f_none = face_events(conn, lock, data_dir, known_dir, "Unknown-001", expression="Angry")
            assert len(f_none["events"]) == 0

            f_dir = face_events(conn, lock, data_dir, known_dir, "Unknown-001", direction="in", event_kind="crossing")
            assert len(f_dir["events"]) == 1

            f_staff = face_events(conn, lock, data_dir, known_dir, "Alice", direction="out")
            assert f_staff["profile"]["kind"] == "staff"
            assert len(f_staff["events"]) == 1
            assert f_staff["events"][0]["direction"] == "out"

            # Verify faces(days=1) falls back to historical saved crop when sighting today has image_path=NULL
            from datetime import timedelta
            from src.site_api import faces
            old_ts = (now_local - timedelta(days=3)).isoformat(timespec="seconds")
            conn.execute(
                "INSERT INTO events (ts, camera_id, name, similarity, image_path) VALUES (?, ?, ?, ?, ?)",
                (old_ts, "cam-door", "Unknown-099", 0.55, rel_crop),
            )
            conn.execute(
                "INSERT INTO events (ts, camera_id, name, similarity, image_path) VALUES (?, ?, ?, ?, ?)",
                (now_local.isoformat(timespec="seconds"), "cam-door", "Unknown-099", 0.0, None),
            )
            conn.commit()
            today_faces = {f["name"]: f for f in faces(conn, lock, days=1.0)}
            assert "Unknown-099" in today_faces
            assert today_faces["Unknown-099"]["image"] == rel_crop
        finally:
            if conn is not None:
                conn.close()
            clog.close()
            elog.close()

    # 2. Verify UnifiedCameraWorker._configure_tracker_runtime propagates to HungarianVelocityTracker
    dummy_worker = UnifiedCameraWorker.__new__(UnifiedCameraWorker)
    dummy_worker.ai_config = {"purpose": "people_counting"}
    dummy_worker.tracker = HungarianVelocityTracker(min_hits_to_confirm=3, max_lost_frames=15)
    dummy_worker._configure_tracker_runtime({
        "high_threshold": 0.42,
        "low_threshold": 0.12,
        "iou_gate": 0.25,
        "min_hits": 2,
        "max_age_seconds": 1.2,
        "class_aware": False,
    })
    assert dummy_worker.tracker.min_hits_to_confirm == 2
    assert dummy_worker.tracker.max_lost_frames == 10
    assert dummy_worker.tracker.high_threshold == 0.42
    assert dummy_worker.tracker.max_zero_iou_dist == 0.42

    # 3. Verify allow_reverse_recross counts IN then return OUT on same continuous person track
    from src.ai.base import BoundingBox, Detection
    from src.geometry.crossing_engine import DirectionalCountingEngine
    from src.geometry.virtual_line import VirtualLine

    trk = HungarianVelocityTracker(high_threshold=0.3, min_hits_to_confirm=1, max_zero_iou_dist=0.45)
    eng = DirectionalCountingEngine(
        line=VirtualLine(0.5, 0.0, 0.5, 1.0, margin_norm=0.02),
        stationary_suppression_enabled=False,
        min_hits_before_crossing=2,
        in_direction_side=-1,
        allow_reverse_recross=True,
        recross_cooldown_sec=1.0,
    )
    # Person walks x=0.35 -> 0.45 -> 0.65 (IN at t=2.0), pauses, walks back x=0.65 -> 0.35 (OUT at t=5.0)
    evts = []
    for t_val, cx in [(0.0, 0.35), (1.0, 0.42), (2.0, 0.65), (3.5, 0.62), (5.0, 0.35)]:
        det = Detection(BoundingBox(cx - 0.05, 0.2, cx + 0.05, 0.8), 0, "person", 0.9)
        tracks = trk.update([det], timestamp=t_val)
        assert len(tracks) == 1 and tracks[0].track_id == 1, f"track broke at cx={cx}"
        evts.extend(eng.update(tracks, timestamp=t_val))
    assert [e.direction for e in evts] == ["IN", "OUT"], f"expected IN then OUT, got {evts}"


    # Person sits stationary on couch (x=0.62) for 40s, then stands up, crosses to x=0.35 (IN), and returns to x=0.62 (OUT)
    idle_points = [(float(k), 0.62) for k in range(0, 41, 1)]
    walk_points = [(41.0, 0.56), (42.0, 0.35), (43.5, 0.44), (45.0, 0.62)]
    evts = []
    trk_s = HungarianVelocityTracker(high_threshold=0.3, min_hits_to_confirm=1, max_zero_iou_dist=0.45)
    eng_s = DirectionalCountingEngine(
        line=VirtualLine(0.5, 0.0, 0.5, 1.0, margin_norm=0.02),
        stationary_suppression_enabled=True,
        min_displacement_norm=0.03,
        min_velocity_norm_per_sec=0.015,
        min_hits_before_crossing=2,
        in_direction_side=1,
        allow_reverse_recross=True,
        recross_cooldown_sec=1.0,
    )
    for t_val, cx in idle_points + walk_points:
        det = Detection(BoundingBox(cx - 0.05, 0.2, cx + 0.05, 0.8), 0, "person", 0.9)
        tracks = trk_s.update([det], timestamp=t_val)
        assert len(tracks) == 1 and tracks[0].track_id == 1
        evts.extend(eng_s.update(tracks, timestamp=t_val))
    assert [e.direction for e in evts] == ["IN", "OUT"], f"idle-then-walk failed: {evts}"


if __name__ == "__main__":
    test_catalog_and_delivery_presets_api()
    test_benchmark_models_api()
    test_test_config_roundtrip_and_discovery()
    test_app_js_controls_and_video_job_params()
    test_people_day_and_face_events_and_worker_tracker()
    print("ALL PHASE 7 UI & API TESTS PASSED!")
