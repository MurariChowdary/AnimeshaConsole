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


if __name__ == "__main__":
    test_catalog_and_delivery_presets_api()
    test_benchmark_models_api()
    test_test_config_roundtrip_and_discovery()
    test_app_js_controls_and_video_job_params()
    print("ALL PHASE 7 UI & API TESTS PASSED!")
