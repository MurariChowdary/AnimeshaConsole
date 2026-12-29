"""
Unified Config-Driven AI Camera & Video Stream Worker.

Executes any camera's independent AI configuration in an isolated process:
- Frame -> ROI -> ModelRegistry Provider -> Resolution-Relative Filters ->
  TrackerRegistry Tracker -> DirectionalCountingEngine -> Snapshots & Storage.
- Zero cross-camera shared mutable state (tracks, counts, and ROI remain strictly independent).
- Zero silent fallbacks: initialization failures report exact errors and record runtime state.
- Exposes MJPEG preview + /counts 5-stage diagnostic telemetry over loopback HTTP.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from . import evidence as media_store
from .belt_daily import daily_delivery, StackReview, review_path, mark_boundaries
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import cv2
import numpy as np

from .ai.base import BoundingBox, Detection, InferenceResult
from .ai.model_registry import ModelCapability, ModelRegistry, resolve_default_models_dir
from .camera import CameraError, ResilientCapture
from .camera_ai_config import BASE_AI_CONFIG, deep_merge_ai_config, validate_ai_config
from .config_store import (
    ConfigStore,
    MAIN_SUBTYPE,
    build_camera_recovery_hooks,
    resolve_camera_connection,
    resolve_host,
)
from .events import CrossingLog
from .geometry.crossing_engine import DirectionalCountingEngine
from .geometry.virtual_line import VirtualLine
from .stream import FrameStreamer, PAGE
from .tracking.tracker_registry import TrackerRegistry

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("animesha.unified_worker")

LINE_PRESETS = {
    "vertical": ((0.5, 0.0), (0.5, 1.0), False),
    "vertical_flip": ((0.5, 0.0), (0.5, 1.0), True),
    "horizontal": ((0.0, 0.5), (1.0, 0.5), False),
    "horizontal_flip": ((0.0, 0.5), (1.0, 0.5), True),
}


class TelemetryStreamer(FrameStreamer):
    """FrameStreamer extended with /counts (5-stage telemetry) and /reset endpoints."""

    def __init__(self, port: int, host: str = "127.0.0.1", worker=None) -> None:
        self.worker = worker
        super().__init__(host=host, port=port)
        self._server.RequestHandlerClass = self._build_handler()

    def _build_handler(self):
        streamer = self
        worker = self.worker

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path == "/counts":
                    stats = worker.get_telemetry() if worker else {}
                    body = json.dumps(stats).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path == "/reset":
                    if worker:
                        worker.reset_counts()
                    body = json.dumps({"ok": True}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                streamer.note_interest()
                if parsed.path == "/mjpeg":
                    streamer._serve_mjpeg(self)
                    return
                if parsed.path.startswith("/raw.jpg") or "raw=1" in self.path or "raw=true" in self.path:
                    streamer._serve_shot(self, raw=True)
                    return
                if parsed.path.startswith("/shot.jpg"):
                    streamer._serve_shot(self, raw=False)
                    return
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                parsed = urlparse(self.path)
                if parsed.path == "/reset":
                    if worker:
                        worker.reset_counts()
                    body = json.dumps({"ok": True}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        return Handler


def _draw_counting_line_with_arrows(img, ln, fw: int, fh: int, in_side: int = 1, thickness: int = 2) -> None:
    """Draw the counting line plus bold filled green IN / blue OUT banner arrows near the upper span."""
    p1 = (int(ln.x1 * fw), int(ln.y1 * fh))
    p2 = (int(ln.x2 * fw), int(ln.y2 * fh))
    cv2.line(img, p1, p2, (0, 191, 255), max(2, thickness), cv2.LINE_AA)

    nx = float(ln.nx) * float(in_side)
    ny = float(ln.ny) * float(in_side)

    # Anchor near upper end of vertical/slanted lines (regardless of flip) or midpoint of horizontal lines
    if abs(p2[1] - p1[1]) >= abs(p2[0] - p1[0]) * 0.35:
        top_pt, bot_pt = (p1, p2) if p1[1] <= p2[1] else (p2, p1)
        t_pos = 0.16
        ax = top_pt[0] + (bot_pt[0] - top_pt[0]) * t_pos
        ay = max(fh * 0.16, top_pt[1] + (bot_pt[1] - top_pt[1]) * t_pos)
    else:
        ax = (p1[0] + p2[0]) * 0.5
        ay = (p1[1] + p2[1]) * 0.5

    m_dim = min(fw, fh)
    gap = max(10.0, m_dim * 0.015)
    shaft_len = max(46.0, m_dim * 0.068)
    head_len = max(24.0, m_dim * 0.036)
    half_shaft = max(14.0, m_dim * 0.021)
    half_head = max(26.0, m_dim * 0.038)

    def _draw_filled_arrow(dx_u: float, dy_u: float, text: str, bgr_fill: tuple[int, int, int]) -> None:
        px_u, py_u = -dy_u, dx_u
        pts = np.array([
            [ax + dx_u * gap + px_u * half_shaft, ay + dy_u * gap + py_u * half_shaft],
            [ax + dx_u * (gap + shaft_len) + px_u * half_shaft, ay + dy_u * (gap + shaft_len) + py_u * half_shaft],
            [ax + dx_u * (gap + shaft_len) + px_u * half_head, ay + dy_u * (gap + shaft_len) + py_u * half_head],
            [ax + dx_u * (gap + shaft_len + head_len), ay + dy_u * (gap + shaft_len + head_len)],
            [ax + dx_u * (gap + shaft_len) - px_u * half_head, ay + dy_u * (gap + shaft_len) - py_u * half_head],
            [ax + dx_u * (gap + shaft_len) - px_u * half_shaft, ay + dy_u * (gap + shaft_len) - py_u * half_shaft],
            [ax + dx_u * gap - px_u * half_shaft, ay + dy_u * gap - py_u * half_shaft],
        ], dtype=np.int32)
        shadow = pts + np.array([3, 4], dtype=np.int32)
        cv2.fillPoly(img, [shadow], (15, 23, 42), cv2.LINE_AA)
        cv2.fillPoly(img, [pts], bgr_fill, cv2.LINE_AA)
        cv2.polylines(img, [pts], True, (255, 255, 255), 2, cv2.LINE_AA)

        cx_txt = ax + dx_u * (gap + shaft_len * 0.56)
        cy_txt = ay + dy_u * (gap + shaft_len * 0.56)
        font_scale = max(0.55, min(0.95, m_dim / 1100.0))
        (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 2)
        tx_org = int(round(cx_txt - tw * 0.5))
        ty_org = int(round(cy_txt + th * 0.5))
        cv2.putText(img, text, (tx_org, ty_org), cv2.FONT_HERSHEY_SIMPLEX, font_scale, (255, 255, 255), 2, cv2.LINE_AA)

    _draw_filled_arrow(nx, ny, "IN", (74, 175, 34))
    _draw_filled_arrow(-nx, -ny, "OUT", (235, 110, 37))


def _resolve_virtual_line(camera_line: Optional[dict], preset_name: str, counting_cfg: dict) -> VirtualLine:
    if isinstance(camera_line, dict) and camera_line.get("p1") and camera_line.get("p2"):
        p1 = camera_line["p1"]
        p2 = camera_line["p2"]
        flip = bool(camera_line.get("flip", False))
        # If stored in ROI mode, place horizontal exit trigger line inside the ROI
        if camera_line.get("mode") == "roi":
            min_x, max_x = min(p1[0], p2[0]), max(p1[0], p2[0])
            min_y, max_y = min(p1[1], p2[1]), max(p1[1], p2[1])
            ey = min_y + (max_y - min_y) * (0.35 if flip else 0.55)
            p1, p2 = (min_x, ey), (max_x, ey)
    else:
        p1, p2, flip = LINE_PRESETS.get(preset_name or "vertical", ((0.5, 0.0), (0.5, 1.0), False))

    if flip:
        p1, p2 = p2, p1
    return VirtualLine(float(p1[0]), float(p1[1]), float(p2[0]), float(p2[1]), margin_norm=0.05)


class UnifiedCameraWorker:
    """Runs an independent detection, tracking, and counting pipeline for one camera or video test."""

    def __init__(
        self,
        slot: str,
        source: str,
        config_db: Path,
        events_db: Path,
        belt_db: Path,
        stream_port: Optional[int] = None,
        stream_host: str = "127.0.0.1",
        config_json_path: Optional[Path] = None,
        test_mode: bool = False,
        loop_file: bool = True,
        max_frames: Optional[int] = None,
    ) -> None:
        self.slot = slot
        self.source = source
        self.config_db = Path(config_db)
        self.events_db = Path(events_db)
        self.belt_db = Path(belt_db)
        self.config_json_path = Path(config_json_path) if config_json_path else None
        self.test_mode = test_mode
        self.loop_file = loop_file
        self.max_frames = max_frames

        self.lock = threading.Lock()
        self.running = False

        self.model_reg = ModelRegistry()
        self.model_reg.set_models_dir(resolve_default_models_dir())
        self.model_reg.discover_models_dir()

        self.tracker_reg = TrackerRegistry()
        self.tracker_reg.ensure_standard_registered()

        self.ai_config: Dict[str, Any] = {}
        self.camera_line_dict: Optional[dict] = None
        self.camera_counting_line_preset: str = "vertical"
        self.config_hash: str = ""

        self.detector = None
        self.tracker = None
        self.counting_engine: Optional[DirectionalCountingEngine] = None
        self.roi_box: Optional[BoundingBox] = None
        self.init_error: Optional[str] = None
        self.warnings: List[str] = []

        # Metrics & 5-stage telemetry
        self.in_count = 0
        self.out_count = 0
        self.total_count = 0
        self.unique_crossed_ids: set[int] = set()
        self.fps = 0.0
        self.det_fps = 0.0
        self.latency_ms = 0.0
        self.raw_detections_last = 0
        self.accepted_detections_last = 0
        self.rejected_detections_last = 0
        self.rejected_reasons_last: Dict[str, int] = {}
        self.active_tracks_last = 0
        self.active_track_items: List[Dict[str, Any]] = []
        self.recent_events: deque = deque(maxlen=25)
        self.category_counts: Dict[str, Dict[str, int]] = {}

        # Persistence handles
        self.crossing_log: Optional[CrossingLog] = None
        self.face_stage: Optional[Any] = None
        self.group_store = None
        self.delivery_id: Optional[int] = None
        self.delivery_day = None
        self.delivery_ref = ""
        self.frame_at = 0.0
        self.stack_review = StackReview()
        self.look_model = None
        self.config_version = "cfg-init"

        # Streamer
        self.streamer = TelemetryStreamer(stream_port, stream_host, worker=self) if stream_port else None

    def _load_camera_record(self) -> Tuple[Dict[str, Any], Optional[dict], str]:
        if self.config_json_path and self.config_json_path.exists():
            raw = json.loads(self.config_json_path.read_text(encoding="utf-8"))
            cfg = raw.get("ai_config", raw)
            line_obj = raw.get("line")
            preset_name = raw.get("counting_line", "vertical")
            return cfg, line_obj, preset_name

        store = ConfigStore(self.config_db)
        try:
            cam = store.camera(self.slot)
            if cam is None:
                return dict(BASE_AI_CONFIG), None, "vertical"
            return (cam.ai_config or dict(BASE_AI_CONFIG)), cam.line, cam.counting_line
        finally:
            store.close()

    def _apply_ai_config(self, cfg: Dict[str, Any], line_obj: Optional[dict], preset_name: str) -> None:
        val = validate_ai_config(cfg, model_reg=self.model_reg, tracker_reg=self.tracker_reg)
        if not val["ok"]:
            raise ValueError("; ".join(val["errors"]))

        self.raw_config_hash = hashlib.sha1(
            json.dumps({"cfg": cfg, "line": line_obj, "preset": preset_name}, sort_keys=True).encode("utf-8")
        ).hexdigest()[:12]
        norm_cfg = val["config"]
        self.warnings = val["warnings"]
        self.ai_config = norm_cfg
        self.camera_line_dict = line_obj
        self.camera_counting_line_preset = preset_name
        self.config_hash = hashlib.sha1(
            json.dumps({"cfg": norm_cfg, "line": line_obj, "preset": preset_name}, sort_keys=True).encode("utf-8")
        ).hexdigest()[:12]
        self.config_version = f"cfg-{self.config_hash[:8]}"

        # 1. Load model or motion-assisted detector
        mod_cfg = norm_cfg["model"]
        det_sec = norm_cfg["detection"]
        det_method = (det_sec.get("detection_method") or "ai").strip().lower()
        model_id = mod_cfg["model_id"]
        req_size = int(mod_cfg.get("input_size") or 640)
        printed = det_method == "motion" and model_id == "conveyor_printed_sacks"
        if printed:
            from .ai.printed_sacks import PrintedSackDetector
            self.detector = PrintedSackDetector()
        elif det_method == "motion":
            from .ai.motion_detector import ConveyorMotionDetector
            self.detector = ConveyorMotionDetector(work_width=min(req_size, 420) if req_size > 0 else 420)
        elif det_method == "hybrid":
            from .ai.hybrid_detector import HybridConveyorDetector
            from .ai.motion_detector import ConveyorMotionDetector
            ai_prov = self.model_reg.get_provider(model_id, input_size=req_size)
            self.detector = HybridConveyorDetector(ai_detector=ai_prov, motion_detector=ConveyorMotionDetector())
        else:
            self.detector = self.model_reg.get_provider(model_id, input_size=req_size)

        # 2. Load tracker
        trk_cfg = norm_cfg["tracking"]
        tracker_id = trk_cfg["tracker_id"]
        if self.tracker is None or getattr(self, "_loaded_tracker_id", None) != tracker_id:
            self.tracker = self.tracker_reg.get_tracker(tracker_id)
            self._loaded_tracker_id = tracker_id
        self._configure_tracker_runtime(trk_cfg)

        # 3. ROI
        roi_cfg = norm_cfg.get("roi", {})
        if roi_cfg.get("enabled") and len(roi_cfg.get("bounds") or []) == 4:
            b = [float(x) for x in roi_cfg["bounds"]]
            self.roi_box = BoundingBox(min(b[0], b[2]), min(b[1], b[3]), max(b[0], b[2]), max(b[1], b[3]))
        else:
            self.roi_box = None

        # 4. Counting Engine
        cnt_cfg = norm_cfg.get("counting", {})
        if cnt_cfg.get("enabled", True):
            vl = _resolve_virtual_line(line_obj, preset_name, cnt_cfg)
            if printed:
                vl.margin_norm = 0.025
            self.counting_engine = DirectionalCountingEngine(
                line=vl,
                settle_hits=4 if printed else 1,
                stationary_suppression_enabled=bool(trk_cfg.get("stationary_suppression_enabled", True)),
                min_displacement_norm=float(trk_cfg.get("min_displacement_norm", 0.03)),
                min_hits_before_crossing=int(cnt_cfg.get("min_hits_before_crossing", 3)),
                allow_reverse_recross=(norm_cfg.get("purpose") == "people_counting"),
                recross_cooldown_sec=float(cnt_cfg.get("recross_cooldown_sec", 1.5)),
            )
        else:
            self.counting_engine = None

        self.init_error = None
        log.info(
            f"[{self.slot}] Applied AI Config: purpose={norm_cfg['purpose']}, "
            f"model={model_id}, tracker={tracker_id}, roi={bool(self.roi_box)}, "
            f"counting={bool(self.counting_engine)}"
        )

    def _record_runtime_state(self, status: str, error_msg: Optional[str] = None, mark_working: bool = False) -> None:
        if self.test_mode or self.config_json_path:
            return
        try:
            store = ConfigStore(self.config_db)
            try:
                state_obj = {
                    "status": status,
                    "pid": os.getpid(),
                    "loaded_model_id": self.ai_config.get("model", {}).get("model_id", ""),
                    "loaded_file": self.ai_config.get("model", {}).get("file_name", ""),
                    "tracker_id": self.ai_config.get("tracking", {}).get("tracker_id", ""),
                    "purpose": self.ai_config.get("purpose", ""),
                    "config_version": self.config_version,
                    "warnings": self.warnings,
                    "error": error_msg,
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                }
                store.record_ai_runtime_state(self.slot, state_obj, mark_as_working=mark_working)
            finally:
                store.close()
        except Exception as e:
            log.warning(f"[{self.slot}] Failed writing runtime state: {e}")

    def _ensure_storage(self) -> None:
        purpose = self.ai_config.get("purpose", "general_detection")
        if self.test_mode:
            conn = sqlite3.connect(str(self.events_db), timeout=10.0)
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS test_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        camera_slot TEXT NOT NULL,
                        track_id INTEGER NOT NULL,
                        label TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        score REAL DEFAULT 0.0,
                        box_json TEXT,
                        snapshot_path TEXT,
                        product_id INTEGER,
                        product_name TEXT,
                        match_similarity REAL DEFAULT 0.0,
                        match_status TEXT DEFAULT 'untagged',
                        matched_angle TEXT,
                        crop_path TEXT,
                        created_at TEXT NOT NULL
                    )
                """)
            conn.close()
            return

        if purpose == "people_counting":
            self.crossing_log = CrossingLog(self.events_db)
            self._init_face_stage()
        elif purpose == "conveyor_counting":
            from .item_groups import GroupStore
            from .item_fingerprint import LookModel
            self.group_store = GroupStore(self.belt_db)
            delivery_ref = f"{self.slot}-{datetime.now():%Y%m%d}"
            d_val = ""
            if not self.config_json_path:
                cs = ConfigStore(self.config_db)
                try:
                    d_val = (cs.setting(f"belt.{self.slot}.delivery") or "").strip()
                    delivery_ref = d_val or delivery_ref
                finally:
                    cs.close()
            if not self.config_json_path and not d_val:
                self._rotate_day(datetime.now().astimezone())
            else:
                self.delivery_ref = d_val
                self.delivery_id, _ = self.group_store.start_delivery(delivery_ref, self.slot, None)
            try:
                self.look_model = LookModel(Path(resolve_default_models_dir()))
            except Exception:
                self.look_model = None

    def _sync_delivery(self, now):
        if not self.group_store or self.test_mode or self.config_json_path:
            return
        # Re-read before committing an event, including the first frame after an outage.
        from contextlib import closing
        with closing(sqlite3.connect(Path(self.config_db).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (f"belt.{self.slot}.delivery",)).fetchone()
        ref = row[0].strip() if row else ""
        if ref != self.delivery_ref:
            self.group_store.end_delivery(self.delivery_id)
            self.delivery_day = None
            if ref:
                self.delivery_id, _ = self.group_store.start_delivery(ref, self.slot, None)
            else:
                self._rotate_day(now)
            self.delivery_ref = ref
        elif not ref:
            self._rotate_day(now)

    def _rotate_day(self, now):
        if self.delivery_day != now.date():
            self.delivery_id = daily_delivery(self.group_store, self.slot, now)
            self.delivery_day = now.date()

    def _init_face_stage(self) -> None:
        """Enable YuNet + SFace unique-visitor & staff recognition alongside people counting."""
        if self.face_stage is not None or self.test_mode:
            return
        try:
            from . import face_stage as _fs
            parser = argparse.ArgumentParser(add_help=False)
            _fs.add_arguments(parser)
            args = parser.parse_args([])
            models_dir = Path(resolve_default_models_dir())
            data_dir = self.events_db.resolve().parent
            is_default_data = data_dir == (Path.cwd().resolve() / "data")
            args.models = models_dir
            args.known_faces = Path("known_faces") if is_default_data else (data_dir.parent / "known_faces")
            args.cache = models_dir / "known_faces.npz"
            args.rebuild = False
            args.db = str(self.events_db)
            args.config_db = str(self.config_db)
            args.strangers_db = str(data_dir / "strangers.db")
            args.faces_dir = Path("data/faces") if is_default_data else (data_dir / "faces")
            args.save_faces = True
            args.save_unknown_only = False
            args.grow_gallery = False
            args.landmarks = False
            args.min_face_px = 45
            args.min_track_frames = 3
            args.min_mint_quality = 0.35
            stage = _fs.FaceStage(
                args,
                self.slot,
                events=True,
                strangers=True,
                log_unknown=True,
                body_reid=False,
            )
            stage.pipeline.detector.setScoreThreshold(0.80)
            self.face_stage = stage
            log.info(
                f"[{self.slot}] Integrated FaceStage active "
                f"(known={len(stage.gallery.people)}, strangers={len(stage.strangers) if stage.strangers else 0})"
            )
        except Exception as e:
            log.warning(f"[{self.slot}] Face recognition sidecar unavailable (continuing footfall-only): {e}")
            self.face_stage = None

    @staticmethod
    def _match_crossing_identity(evt, face_frame, fw: int, fh: int) -> Optional[str]:
        """Return enrolled staff name if an identified face sits inside `evt.box`."""
        if face_frame is None or not getattr(face_frame, "faces", None):
            return None
        bx1, by1, bx2, by2 = [evt.box[i] * (fw if i % 2 == 0 else fh) for i in range(4)]
        best_name: Optional[str] = None
        best_sim = -1.0
        for f in face_frame.faces:
            if not f.identified:
                continue
            fx, fy, fwid, fhei = f.box
            cx, cy = fx + fwid * 0.5, fy + fhei * 0.5
            if bx1 <= cx <= bx2 and by1 <= cy <= by2 and f.similarity > best_sim:
                best_sim = f.similarity
                best_name = f.name
        return best_name

    def _persist_crossing(self, evt, frame: np.ndarray, face_frame=None) -> None:
        purpose = self.ai_config.get("purpose", "general_detection")
        direction_lower = evt.direction.lower()

        # Respect directional filter ("both" | "in" | "out")
        cfg_dir = (self.ai_config.get("counting", {}).get("direction") or "both").lower()
        if cfg_dir in ("in", "out") and direction_lower != cfg_dir:
            return

        with self.lock:
            if direction_lower == "in":
                self.in_count += 1
            else:
                self.out_count += 1
            self.total_count += 1
            self.unique_crossed_ids.add(evt.track_id)
            cat = self.category_counts.setdefault(evt.class_name, {"in": 0, "out": 0, "total": 0})
            cat[direction_lower] += 1
            cat["total"] += 1

        fh, fw = frame.shape[:2]
        x1, y1, x2, y2 = [int(round(evt.box[i] * (fw if i % 2 == 0 else fh))) for i in range(4)]
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(fw, x2), min(fh, y2)

        snap_dir = self.events_db.parent / "snapshots" / ("test" if self.test_mode else self.slot)
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_fname = f"cross_{evt.track_id}_{direction_lower}_{int(time.time()*1000)}.jpg"
        annotated = frame.copy()
        if self.counting_engine:
            _draw_counting_line_with_arrows(
                annotated, self.counting_engine.line, fw, fh,
                in_side=getattr(self.counting_engine, "in_direction_side", 1), thickness=3,
            )
        cv2.rectangle(annotated, (x1, y1), (x2, y2), (34, 197, 94), 3)
        cv2.putText(annotated, f"#{evt.track_id} {evt.class_name} | {evt.direction}", (x1, max(18, y1 - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (34, 197, 94), 2, cv2.LINE_AA)
        snap_path = snap_dir / snap_fname
        media_store.imwrite(str(snap_path), annotated, [cv2.IMWRITE_JPEG_QUALITY, 85])
        rel_snap = f"data/snapshots/{'test' if self.test_mode else self.slot}/{snap_fname}"

        with self.lock:
            self.recent_events.appendleft({
                "track_id": evt.track_id,
                "label": evt.class_name,
                "direction": direction_lower,
                "confidence": round(float(evt.confidence), 3),
                "time": datetime.now().strftime("%H:%M:%S"),
                "snapshot": f"/media?path={rel_snap}",
            })

        if self.test_mode:
            conn = sqlite3.connect(str(self.events_db), timeout=10.0)
            with conn:
                conn.execute(
                    "INSERT INTO test_events (camera_slot, track_id, label, direction, score, box_json, snapshot_path, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (self.slot, evt.track_id, evt.class_name, direction_lower, float(evt.confidence),
                     json.dumps([x1, y1, x2, y2]), f"/media?path={rel_snap}", datetime.now().isoformat(timespec="seconds")),
                )
            conn.close()
            return

        if purpose == "people_counting" and self.crossing_log is not None:
            if face_frame is None and self.face_stage is not None:
                try:
                    face_frame = self.face_stage.process(frame, time.perf_counter())
                except Exception as fe:
                    log.debug(f"[{self.slot}] FaceStage crossing fallback skipped: {fe}")
            matched_identity = self._match_crossing_identity(evt, face_frame, fw, fh)
            self.crossing_log.record(
                track_id=evt.track_id,
                direction=direction_lower,
                camera_id=self.slot,
                identity=matched_identity,
                config_version=self.config_version,
                snapshot_path=rel_snap,
            )
        elif purpose == "conveyor_counting" and self.group_store is not None and self.delivery_id is not None:
            captured_at = datetime.now().astimezone()
            self._sync_delivery(captured_at)
            crop = frame[y1:y2, x1:x2] if (x2 - x1 >= 16 and y2 - y1 >= 16) else None
            fp = None
            if self.look_model and crop is not None:
                try:
                    from .item_fingerprint import fingerprint
                    fp = fingerprint(crop, float((x2 - x1) * (y2 - y1)), self.look_model)
                except Exception:
                    fp = None
            cursor = self.group_store.connection.execute(
                "SELECT id FROM item_groups WHERE LOWER(name) = ? LIMIT 1", (evt.class_name.lower(),)
            )
            row = cursor.fetchone()
            if row:
                group_id = row[0]
            else:
                from .item_groups import _blob, HUE_BINS
                name = evt.class_name.title()
                self.group_store.connection.execute(
                    "INSERT INTO item_groups (name, created, look_sum, hue_sum, sample) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(name) DO NOTHING",
                    (name, datetime.now().isoformat(timespec="seconds"),
                     _blob(fp.look if fp else np.zeros(1280)),
                     _blob(fp.hue if fp else np.zeros(HUE_BINS)), rel_snap),
                )
                group_id = self.group_store.connection.execute(
                    "SELECT id FROM item_groups WHERE name=?", (name,)
                ).fetchone()[0]
            import uuid
            self.group_store.connection.execute(
                "INSERT INTO items (delivery_id, group_id, track_id, direction, camera_id, ts, image, event_uuid) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (self.delivery_id, group_id, evt.track_id, direction_lower, self.slot,
                 captured_at.isoformat(timespec="seconds"), rel_snap, str(uuid.uuid4())),
            )
            self.group_store.connection.commit()

    def reset_counts(self) -> None:
        with self.lock:
            self.in_count = 0
            self.out_count = 0
            self.total_count = 0
            self.unique_crossed_ids.clear()
            self.category_counts.clear()
            self.recent_events.clear()
            if self.counting_engine:
                self.counting_engine.reset()

    def get_telemetry(self) -> Dict[str, Any]:
        with self.lock:
            mod = self.ai_config.get("model", {})
            trk = self.ai_config.get("tracking", {})
            return {
                "slot": self.slot,
                "purpose": self.ai_config.get("purpose", ""),
                "preset_id": self.ai_config.get("preset_id", ""),
                "model": mod.get("file_name", mod.get("model_id", "")),
                "model_id": mod.get("model_id", ""),
                "tracker_id": trk.get("tracker_id", ""),
                "config_version": self.config_version,
                "init_error": self.init_error,
                "warnings": self.warnings,
                "fps": round(self.fps, 1),
                "det_fps": round(self.det_fps, 1),
                "det_latency_ms": round(self.latency_ms, 1),
                "frame_age": round(time.monotonic()-self.frame_at,1) if self.frame_at else None,
                "delivery_ref": self.delivery_ref,
                "inference_engine": getattr(getattr(self.detector, "belt_backend", None), "engine", "default"),
                "raw_detections": self.raw_detections_last,
                "active_detections": self.accepted_detections_last,
                "rejected_detections": self.rejected_detections_last,
                "rejected_reasons": self.rejected_reasons_last,
                "active_tracks": self.active_tracks_last,
                "tracks": list(self.active_track_items),
                "in": self.in_count,
                "out": self.out_count,
                "total": self.total_count,
                "unique": len(self.unique_crossed_ids),
                "categories": dict(self.category_counts),
                "recent": list(self.recent_events),
            }

    def _configure_tracker_runtime(self, trk_cfg: dict) -> None:
        """Apply runtime tracker parameters uniformly across tracker implementations."""
        if self.tracker is None:
            return
        for attr, key in (
            ("high_threshold", "high_threshold"),
            ("low_threshold", "low_threshold"),
            ("iou_gate", "iou_gate"),
            ("max_age_seconds", "max_age_seconds"),
        ):
            if hasattr(self.tracker, attr) and key in trk_cfg:
                setattr(self.tracker, attr, float(trk_cfg[key]))
        if "min_hits" in trk_cfg:
            min_hits = int(trk_cfg["min_hits"])
            for attr in ("min_hits", "min_hits_to_confirm"):
                if hasattr(self.tracker, attr):
                    setattr(self.tracker, attr, min_hits)
        if hasattr(self.tracker, "max_lost_frames"):
            if "max_lost_frames" in trk_cfg:
                setattr(self.tracker, "max_lost_frames", int(trk_cfg["max_lost_frames"]))
            elif "max_age_seconds" in trk_cfg:
                # Map age budget safely for ~8-10 FPS CPU streams (minimum 4 frames)
                setattr(self.tracker, "max_lost_frames", max(4, min(30, int(round(float(trk_cfg["max_age_seconds"]) * 8)))))
        if hasattr(self.tracker, "class_aware") and "class_aware" in trk_cfg:
            setattr(self.tracker, "class_aware", bool(trk_cfg["class_aware"]))
        if hasattr(self.tracker, "max_zero_iou_dist"):
            purpose = (self.ai_config or {}).get("purpose", "")
            default_cap = 0.42 if purpose == "people_counting" else 0.22
            setattr(self.tracker, "max_zero_iou_dist", float(trk_cfg.get("max_zero_iou_dist", default_cap)))

    def _reset_transient_tracking_state(self) -> None:
        """Reset transient tracks & preview buffers after stream recovery without losing committed counts."""
        self.stack_review = StackReview()
        with self.lock:
            self._cached_detections_reset = True
            self.active_tracks_last = 0
            self.active_track_items = []
        if self.tracker is not None and getattr(self, "_loaded_tracker_id", None):
            trk_cfg = (self.ai_config or {}).get("tracking", {})
            self.tracker = self.tracker_reg.get_tracker(self._loaded_tracker_id)
            self._configure_tracker_runtime(trk_cfg)
        if self.streamer:
            self.streamer.clear()

    def run(self) -> int:
        # Initial load & strict validation
        try:
            cfg, line_obj, preset_name = self._load_camera_record()
            self._apply_ai_config(cfg, line_obj, preset_name)
        except Exception as e:
            self.init_error = str(e)
            log.error(f"[{self.slot}] Initialization failed: {e}")
            self._record_runtime_state("error", error_msg=str(e), mark_working=False)
            return 2

        is_file_source = Path(self.source).is_file()
        self._cached_detections_reset = False
        hooks = None
        if not is_file_source and not self.config_json_path:
            hooks = build_camera_recovery_hooks(
                self.slot,
                config_db=self.config_db,
                subtype=MAIN_SUBTYPE,
                on_tracker_reset=self._reset_transient_tracking_state,
                log_logger=log,
            )
        try:
            if is_file_source:
                cap = cv2.VideoCapture(self.source)
                if not cap.isOpened():
                    raise RuntimeError(f"Could not open video file {self.source}")
            else:
                cap = ResilientCapture(
                    self.source,
                    drain=True,
                    source_resolver=hooks["source_resolver"] if hooks else None,
                    on_reconnect=hooks["on_reconnect"] if hooks else None,
                    on_failure=hooks["on_failure"] if hooks else None,
                    allow_initial_offline=bool(hooks),
                )
        except Exception as e:
            self.init_error = f"Video source error: {e}"
            log.error(f"[{self.slot}] {self.init_error}")
            self._record_runtime_state("error", error_msg=self.init_error, mark_working=False)
            return 3

        if hooks and getattr(cap, "raw", None) is not None:
            hooks["on_reconnect"]({"ip": getattr(cap, "current_ip", None), "changed": False, "downtime_s": 0.0, "attempts": 0})

        self._ensure_storage()
        self._record_runtime_state("running", error_msg=None, mark_working=True)

        self.running = True
        frame_count = 0
        total_frames_processed = 0
        det_frames = 0
        t0 = time.time()
        det_t0 = time.time()
        last_cfg_poll = 0.0
        cached_detections: List[Detection] = []

        from .video_pipeline_utils import VideoTimestampClock
        video_fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0) if is_file_source else 25.0
        video_clock = VideoTimestampClock(fps=video_fps, prefer_decoder_pts=True) if is_file_source else None

        try:
            while self.running:
                if self.max_frames is not None and total_frames_processed >= self.max_frames:
                    break

                ok, frame = cap.read()
                if not ok or frame is None:
                    if is_file_source and self.loop_file:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        if video_clock is not None:
                            video_clock.on_loop()
                        self._reset_transient_tracking_state()
                        cached_detections = []
                        ok, frame = cap.read()
                    if not ok or frame is None:
                        if self.max_frames is not None or (is_file_source and not self.loop_file):
                            break
                        time.sleep(0.3)
                        if not is_file_source:
                            cap.release()
                            cap = ResilientCapture(self.source, drain=True,
                                source_resolver=hooks["source_resolver"] if hooks else None,
                                on_reconnect=hooks["on_reconnect"] if hooks else None,
                                on_failure=hooks["on_failure"] if hooks else None,
                                allow_initial_offline=bool(hooks))
                        continue

                wall_now = time.time()
                self.frame_at = time.monotonic()
                if self.delivery_day:
                    self._rotate_day(datetime.now().astimezone())
                frame_count += 1
                total_frames_processed += 1
                if is_file_source and video_clock is not None:
                    pos_ms = cap.get(cv2.CAP_PROP_POS_MSEC)
                    now = video_clock.next_timestamp(pos_ms, total_frames_processed)
                else:
                    now = wall_now
                if wall_now - t0 >= 1.0:
                    self.fps = frame_count / (wall_now - t0)
                    frame_count = 0
                    t0 = wall_now

                # Per-camera config hot-check (every 1.0s, zero impact on other cameras)
                if wall_now - last_cfg_poll >= 1.0:
                    last_cfg_poll = wall_now
                    try:
                        self._sync_delivery(datetime.now().astimezone())
                        new_cfg, new_line, new_preset = self._load_camera_record()
                        new_raw_hash = hashlib.sha1(
                            json.dumps({"cfg": new_cfg, "line": new_line, "preset": new_preset}, sort_keys=True).encode("utf-8")
                        ).hexdigest()[:12]
                        if new_raw_hash != getattr(self, "raw_config_hash", None):
                            self._apply_ai_config(new_cfg, new_line, new_preset)
                            self._record_runtime_state("running", error_msg=None, mark_working=True)
                    except Exception as e:
                        log.warning(f"[{self.slot}] Hot-reload rejected: {e}")
                        self._record_runtime_state("error", error_msg=f"Hot-reload rejected: {e}", mark_working=False)

                mod_cfg = self.ai_config["model"]
                det_cfg = self.ai_config["detection"]
                stride = max(1, int(mod_cfg.get("frame_stride", 1)))

                # Inference (respect configured frame_stride instead of re-running every frame when empty)
                if self._cached_detections_reset:
                    cached_detections = []
                    self._cached_detections_reset = False
                if total_frames_processed == 1 or (total_frames_processed % stride == 0) or not cached_detections and total_frames_processed == 1:
                    masking_on = bool(det_cfg.get("class_masking_enabled", True)) and bool(det_cfg.get("target_classes"))
                    inf_res: InferenceResult = self.detector.detect(
                        frame,
                        confidence_threshold=float(det_cfg.get("confidence_threshold", 0.25)),
                        roi=self.roi_box,
                        containment_filter_enabled=bool(det_cfg.get("containment_filter_enabled", False)),
                        containment_threshold=float(det_cfg.get("containment_iou_threshold", 0.60)),
                        class_masking_enabled=masking_on,
                        allowed_classes=det_cfg.get("target_classes") or None,
                        nms_threshold=float(det_cfg.get("nms_iou_threshold", 0.45)),
                        duplicate_iou_threshold=float(det_cfg.get("duplicate_iou_threshold", 0.35)),
                        min_object_area_pct=float(det_cfg.get("min_object_area_pct", 0.25)),
                        max_object_height_pct=float(det_cfg.get("max_object_height_pct", 80.0)),
                        min_aspect_ratio=float(det_cfg.get("min_aspect_ratio", 0.20)),
                        max_aspect_ratio=float(det_cfg.get("max_aspect_ratio", 4.5)),
                        conveyor_alias_fallback=bool(det_cfg.get("conveyor_alias_fallback", False)),
                    )
                    self.latency_ms = inf_res.inference_time_ms
                    cached_detections = inf_res.detections
                    diag = inf_res.diagnostics or {}
                    with self.lock:
                        self.raw_detections_last = int(diag.get("raw_candidates", len(cached_detections)))
                        self.accepted_detections_last = len(cached_detections)
                        self.rejected_detections_last = max(0, self.raw_detections_last - self.accepted_detections_last)
                        self.rejected_reasons_last = {
                            k: int(diag.get(k, 0))
                            for k in ("rejected_class", "rejected_nms", "rejected_size", "rejected_containment")
                        }
                    det_frames += 1
                    if wall_now - det_t0 >= 1.0:
                        self.det_fps = det_frames / (wall_now - det_t0)
                        det_frames = 0
                        det_t0 = wall_now

                # Filter excluded person tracks if configured for counting
                det_for_track = cached_detections
                if det_cfg.get("exclude_people_from_counts"):
                    det_for_track = [d for d in cached_detections if d.class_name.lower() != "person"]

                tracks = self.tracker.update(det_for_track, timestamp=now)
                if (self.group_store and not is_file_source and
                        "sack" in (det_cfg.get("target_classes") or []) and total_frames_processed % stride == 0):
                    alert = self.stack_review.observe(tracks, datetime.now().astimezone())
                    if alert:
                        try:
                            self.stack_review.save(review_path(Path(self.belt_db), self.slot), alert)
                        except OSError as exc:
                            log.warning("Could not save review flag: %s", exc)
                fh, fw = frame.shape[:2]

                face_frame = None
                if self.face_stage is not None:
                    loop_perf = time.perf_counter()
                    last_face_at = getattr(self, "_last_face_process_at", 0.0)
                    last_face_frame = getattr(self, "_last_face_frame", None)
                    cur_track_ids = {t.track_id for t in tracks}
                    prev_track_ids = getattr(self, "_last_face_track_ids", set())
                    new_arrival = bool(cur_track_ids - prev_track_ids)
                    self._last_face_track_ids = cur_track_ids
                    if tracks:
                        # Run FaceStage on new track arrival or every 2.0s so YuNet+SFace+FER
                        # does not choke every detection frame on CPU (crossings also run on-demand).
                        if new_arrival or (loop_perf - last_face_at) >= 2.0:
                            try:
                                face_frame = self.face_stage.process(frame, loop_perf)
                                self._last_face_process_at = loop_perf
                                self._last_face_frame = face_frame
                            except Exception as fe:
                                log.debug(f"[{self.slot}] FaceStage process skipped frame: {fe}")
                        elif last_face_frame is not None and (loop_perf - last_face_at) <= 2.4:
                            face_frame = last_face_frame
                    else:
                        self._last_face_frame = None
                    try:
                        self.face_stage.housekeep(loop_perf)
                    except Exception:
                        pass

                with self.lock:
                    self.active_tracks_last = len(tracks)
                    self.active_track_items = [
                        {
                            "track_id": t.track_id,
                            "label": t.class_name,
                            "score": round(float(t.confidence), 2),
                            "hits": int(t.hits),
                            "side": str(t.last_crossing_side or "—"),
                        }
                        for t in tracks
                    ]

                if self.counting_engine is not None:
                    crossings = self.counting_engine.update(tracks, timestamp=now, frame_width=fw, frame_height=fh)
                    for evt in crossings:
                        self._persist_crossing(evt, frame, face_frame=face_frame)

                # Draw preview stream frame
                if self.streamer and self.streamer.watched:
                    ann = frame.copy()
                    if len(tracks)>1 and "sack" in (det_cfg.get("target_classes") or []):
                        mark_boundaries(ann,tracks)
                    if self.roi_box:
                        rx1, ry1, rx2, ry2 = self.roi_box.to_pixel(fw, fh)
                        cv2.rectangle(ann, (rx1, ry1), (rx2, ry2), (34, 197, 94), 2)
                    if self.counting_engine:
                        _draw_counting_line_with_arrows(
                            ann, self.counting_engine.line, fw, fh,
                            in_side=getattr(self.counting_engine, "in_direction_side", 1), thickness=2,
                        )
                    if self.face_stage is not None and face_frame is not None:
                        try:
                            self.face_stage.draw(ann, face_frame)
                        except Exception:
                            pass
                    for t in tracks:
                        bx1, by1, bx2, by2 = t.box.to_pixel(fw, fh)
                        cv2.rectangle(ann, (bx1, by1), (bx2, by2), (56, 189, 248), 2)
                        cv2.putText(ann, f"#{t.track_id} {t.class_name} {t.confidence:.2f}", (bx1, max(16, by1 - 6)),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (56, 189, 248), 2, cv2.LINE_AA)
                    hud = f"{self.slot} | {self.ai_config.get('purpose')} | FPS:{self.fps:.1f}"
                    if self.counting_engine:
                        hud += f" | IN:{self.in_count} OUT:{self.out_count} TOT:{self.total_count}"
                    cv2.rectangle(ann, (8, 8), (min(fw - 8, 620), 36), (15, 23, 42), -1)
                    cv2.putText(ann, hud, (14, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (224, 242, 254), 1, cv2.LINE_AA)
                    self.streamer.update(ann, raw=frame)

        finally:
            self.running = False
            cap.release()
            if self.streamer:
                self.streamer.close()
            if self.group_store and self.delivery_id:
                try:
                    self.group_store.end_delivery(self.delivery_id)
                    self.group_store.close()
                except Exception:
                    pass
            if self.face_stage is not None:
                try:
                    self.face_stage.close()
                except Exception:
                    pass
            if self.crossing_log:
                try:
                    self.crossing_log.connection.close()
                except Exception:
                    pass
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Unified per-camera AI worker.")
    parser.add_argument("--camera", required=True, help="Camera slot name in config.db")
    parser.add_argument("--source", default=None, help="Optional video file/RTSP override (for simulated/test streams)")
    parser.add_argument("--config-db", default="data/config.db")
    parser.add_argument("--events-db", default="data/events.db")
    parser.add_argument("--belt-db", default="data/belt_items.db")
    parser.add_argument("--stream", action="store_true")
    parser.add_argument("--stream-host", default="127.0.0.1")
    parser.add_argument("--stream-port", type=int, default=None)
    parser.add_argument("--config-json", default=None)
    parser.add_argument("--test-mode", action="store_true")
    parser.add_argument("--no-loop", action="store_true")
    parser.add_argument("--max-frames", type=int, default=None)
    args = parser.parse_args(argv)

    source = args.source
    if not source:
        url, cam, info = resolve_camera_connection(args.camera, path=args.config_db, subtype=MAIN_SUBTYPE, scan=True)
        if cam is None:
            print(f"Camera {args.camera!r} not found in {args.config_db}", file=sys.stderr)
            return 1
        if not cam.mac and not cam.host:
            print(f"Camera {args.camera!r} has no MAC or Fixed IP configured", file=sys.stderr)
            return 1
        if url:
            source = url
        else:
            # Start in dynamic recovery wait mode so worker auto-recovers once Wi-Fi/router comes online
            source = cam.source(MAIN_SUBTYPE, host=cam.host or "0.0.0.0")
            log.warning(f"[{args.camera}] Camera initially offline ({info.get('error')}); entering dynamic MAC recovery loop")

    worker = UnifiedCameraWorker(
        slot=args.camera,
        source=source,
        config_db=Path(args.config_db),
        events_db=Path(args.events_db),
        belt_db=Path(args.belt_db),
        stream_port=args.stream_port if (args.stream or args.stream_port) else None,
        stream_host=args.stream_host,
        config_json_path=Path(args.config_json) if args.config_json else None,
        test_mode=args.test_mode,
        loop_file=not args.no_loop,
        max_frames=args.max_frames,
    )
    return worker.run()


if __name__ == "__main__":
    sys.exit(main())
