"""Test Mode -- Belt-independent object detection, tracking, and virtual-line counting.

Runs an office desk or camera test with YOLOX-s object detection across all everyday
items (boxes, packages, bottles, phones, etc.) without requiring a conveyor belt.

Usage:
    python -m src.test_mode --camera cp-unc-ta21l3b-lq --line 0.5,0.0,0.5,1.0 --stream-port 8791
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from . import evidence as media_store
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from .camera import ResilientCapture
from .config_store import ConfigStore, resolve_host
from .crossing import (
    DEFAULT_BAND_FRACTION,
    CountingLine,
    CrossingCounter,
)
from .draw import draw_counting_line, draw_hud
from .platform_compat import pid_alive, terminate_tree
from .stream import FrameStreamer
from .test_config import TestConfigManager
from .test_detect import DEFAULT_CONF_FLOOR, DEFAULT_INPUT_SIZE, DEFAULT_MODELS_DIR, ObjectDetector, box_iou
from .tracker import MultiObjectTracker

log = logging.getLogger("test_mode")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
STATE_FILE = DATA_DIR / "test_state.json"
PID_FILE = DATA_DIR / "test_mode.pid"
RESET_FLAG = DATA_DIR / "test_reset.flag"
CYAN = (255, 200, 0)
GREEN = (74, 222, 128)
AMBER = (0, 165, 255)
GOLD = (36, 191, 251)
WHITE = (255, 255, 255)
FONT = cv2.FONT_HERSHEY_SIMPLEX


def parse_line(text: str) -> tuple[tuple[float, float], tuple[float, float]]:
    """'x1,y1,x2,y2' as fractions of the frame."""
    if not text or not str(text).strip():
        return (0.5, 0.0), (0.5, 1.0)
    try:
        x1, y1, x2, y2 = (float(v) for v in str(text).split(","))
    except ValueError:
        return (0.5, 0.0), (0.5, 1.0)
    return (x1, y1), (x2, y2)


class TestModeStreamer(FrameStreamer):
    """Extends FrameStreamer with /counts and /reset JSON endpoints."""

    def __init__(self, port: int, host: str = "127.0.0.1", state_holder=None) -> None:
        self.state_holder = state_holder
        super().__init__(port=port, host=host)

    def _make_handler(self):
        parent_handler_cls = super()._make_handler()
        state_holder = self.state_holder

        class ExtendedHandler(parent_handler_cls):
            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path == "/counts":
                    stats = state_holder.get_stats() if state_holder else {}
                    body = json.dumps(stats).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                elif parsed.path == "/reset":
                    if state_holder:
                        state_holder.reset()
                    body = json.dumps({"ok": True}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                super().do_GET()

            def do_POST(self):
                parsed = urlparse(self.path)
                if parsed.path == "/reset":
                    if state_holder:
                        state_holder.reset()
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

        return ExtendedHandler



SIDE_A = "A"        # OUT side (signed distance < -half_band)
SIDE_B = "B"        # IN side  (signed distance > half_band)
SIDE_BAND = "BAND"
EXCLUDED_CROSSING_CLASSES = {
    "tv", "monitor / screen", "couch", "bed",
    "dining table", "table / desk", "refrigerator",
    "microwave", "sink", "cup", "potted plant", "toilet"
}
GOODS_LABELS = {"box / package", "bottle", "backpack", "suitcase", "handbag", "book", "mobile phone", "chair"}


@dataclass
class MovableTrackState:
    track_id: int
    origin: str                     # Initial established side ("A", "B", or "BAND")
    current_side: str               # "A", "B", or "BAND"
    side_dwell: int                 # Consecutive ticks on current_side
    last_seen: float
    entry_pt: np.ndarray | None     # Pixel coordinate where it entered the margin
    entered_band: bool = False
    committed_side: str | None = None
    last_crossing_time: float = 0.0
    transit_frame: np.ndarray | None = None
    transit_box: list | None = None
    transit_dist: float = 9999.0
    last_pt: np.ndarray | None = None
    origin_pt: np.ndarray | None = None
    max_displacement: float = 0.0


class MovableCrossingCounter:
    """Strict movable object crossing counter across a defined margin band.

    Guarantees:
      1. NEVER counts stationary or idle objects (e.g. people sitting on a couch, idle boxes).
      2. Captures evidence snapshots at the virtual line / as the object exits the yellow margin band (NOT when idle).
      3. Requires true traversal across the margin area:
         A -> Margin -> B  => IN  (+1)
         B -> Margin -> A  => OUT (+1)
      4. Bridges tracklets across brief occlusion when carried by hand.
    """

    def __init__(
        self,
        line: CountingLine,
        min_hits: int = 2,
        min_side_dwell: int = 1,
        state_ttl: float = 5.0,
        target_mode: str = "objects_only",
    ) -> None:
        self.line = line
        self.min_hits = min_hits
        self.min_side_dwell = min_side_dwell
        self.state_ttl = state_ttl
        self.target_mode = target_mode

        self.states: dict[int, MovableTrackState] = {}
        self.recent_band_entries: deque = deque(maxlen=20)
        self.entries = 0
        self.exits = 0
        self.recent: deque = deque(maxlen=50)

    def _ensure_db(self) -> None:
        try:
            self.events_db_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(str(self.events_db_path), timeout=10.0) as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS test_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        track_id INTEGER NOT NULL,
                        label TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        score REAL DEFAULT 0.0,
                        box_json TEXT,
                        snapshot_path TEXT,
                        camera_slot TEXT,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_test_events_created ON test_events(created_at DESC);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_test_events_label ON test_events(label);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_test_events_dir ON test_events(direction);")
        except Exception as e:
            log.warning(f"Could not ensure test_events schema: {e}")

    def _record_event_db(self, track_id: int, label: str, direction: str, score: float, box: list | None, snap_url: str | None) -> int | None:
        try:
            box_json = json.dumps(box) if box is not None else None
            raw_path = snap_url or ""
            if raw_path.startswith("/media?path="):
                raw_path = raw_path[len("/media?path="):]
            with sqlite3.connect(str(self.events_db_path), timeout=10.0) as conn:
                cur = conn.execute(
                    """
                    INSERT INTO test_events (track_id, label, direction, score, box_json, snapshot_path, camera_slot, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))
                    """,
                    (track_id, label, direction, float(score or 0.0), box_json, raw_path, self.camera_slot or str(self.source)),
                )
                return cur.lastrowid
        except Exception as e:
            log.warning(f"Failed to record crossing event to DB: {e}")
            return None

    def reset(self) -> None:
        self.states.clear()
        self.recent_band_entries.clear()
        self.entries = 0
        self.exits = 0
        self.recent.clear()

    def update(self, tracks, frame: np.ndarray, now: float) -> list[tuple[Any, str, np.ndarray, list]]:
        """Fold tracks in. Returns list of (track, direction, transit_frame, transit_box) for confirmed crossings."""
        frame_shape = frame.shape
        a, normal, half_band = self.line.geometry(frame_shape)
        emitted = []

        for track in tracks:
            pt = track.smooth_centroid
            # Ceiling exclusion: ignore anything moving in top 12% of frame
            if pt[1] < (frame_shape[0] * 0.12):
                continue

            # Signed distance from the line: positive on side B (IN), negative on side A (OUT)
            distance = float(np.dot(pt - a, normal))

            if distance > half_band:
                side = SIDE_B
            elif distance < -half_band:
                side = SIDE_A
            else:
                side = SIDE_BAND

            st = self.states.get(track.track_id)
            if st is None:
                # If newborn inside margin band, use sign of distance (positive = Side B, negative = Side A)
                # so an item picked up on Side B close to the line knows it originated on Side B
                if side != SIDE_BAND:
                    inferred_committed = side
                else:
                    inferred_committed = SIDE_B if distance >= 0 else SIDE_A
                inferred_band = (side == SIDE_BAND)

                st = MovableTrackState(
                    track_id=track.track_id,
                    origin=side,
                    current_side=side,
                    side_dwell=1,
                    last_seen=now,
                    entry_pt=np.copy(pt),
                    entered_band=inferred_band,
                    committed_side=inferred_committed,
                    transit_frame=frame.copy() if side == SIDE_BAND else None,
                    transit_box=[int(v) for v in track.box] if side == SIDE_BAND else None,
                    transit_dist=abs(distance),
                    last_pt=np.copy(pt),
                    origin_pt=np.copy(pt),
                    max_displacement=0.0,
                )
                self.states[track.track_id] = st
                continue

            prev_pt = st.last_pt if st.last_pt is not None else pt
            step_dist = float(np.linalg.norm(pt - prev_pt))
            st.last_pt = np.copy(pt)

            # Accumulate maximum spatial displacement from where this track was first seen
            if st.origin_pt is not None:
                disp = float(np.linalg.norm(pt - st.origin_pt))
                if disp > st.max_displacement:
                    st.max_displacement = disp

            # Teleport guard: reject impossible cross-frame jumps (>55% of frame width or >700 px/s)
            dt_step = max(now - st.last_seen, 0.5)
            max_allowed_step = max(frame_shape[1] * 0.55, 700.0 * dt_step)
            if step_dist > max_allowed_step:
                st.committed_side = side if side in (SIDE_A, SIDE_B) else st.committed_side
                st.current_side = side
                st.entered_band = False
                st.transit_frame = None
                st.transit_box = None
                st.transit_dist = 9999.0
                st.entry_pt = np.copy(pt)
                st.origin_pt = np.copy(pt)
                st.max_displacement = 0.0
                st.last_seen = now
                continue

            # Update dwell and timing
            st.last_seen = now
            if side == st.current_side:
                st.side_dwell += 1
            else:
                st.current_side = side
                st.side_dwell = 1

            # Expanded transit corridor (±2.5 * half_band) around the virtual line
            in_corridor = (side == SIDE_BAND or abs(distance) <= (half_band * 2.5))

            # Continuous trajectory line-segment crossing check for brisk motion at ~1 FPS
            trajectory_crossed = False
            if prev_pt is not None and not np.array_equal(prev_pt, pt):
                # Anti-jump guard: a single-tick jump across the line cannot exceed 20% of frame width (384 px)
                # (prevents cross-room teleports between Couch and Desk from qualifying as crossings)
                if step_dist <= (frame_shape[1] * 0.20):
                    d_prev = float(np.dot(prev_pt - a, normal))
                    d_cur = distance
                    if (d_prev < -0.1 and d_cur > 0.1) or (d_prev > 0.1 and d_cur < -0.1):
                        denom = d_cur - d_prev
                        if abs(denom) > 1e-6:
                            t_cross = -d_prev / denom
                            if 0.0 <= t_cross <= 1.0:
                                ix = prev_pt + t_cross * (pt - prev_pt)
                                p1_px, p2_px = self.line.endpoints_px(frame_shape)
                                min_y, max_y = min(p1_px[1], p2_px[1]), max(p1_px[1], p2_px[1])
                                margin_y = max(80.0, (max_y - min_y) * 0.15)
                                if (min_y - margin_y) <= ix[1] <= (max_y + margin_y):
                                    trajectory_crossed = True

            # Transit corridor snapshot guard: ONLY capture transit evidence box when the object
            # is strictly within the near line corridor (<= 2.0 * half_band).
            # Objects far away on desks or couches (e.g. locks at 370 px) can NEVER be recorded as transit boxes.
            in_near_corridor = abs(distance) <= (half_band * 2.0)
            if in_near_corridor:
                st.entered_band = True
                if abs(distance) < st.transit_dist:
                    st.transit_dist = abs(distance)
                    st.transit_frame = frame.copy()
                    st.transit_box = [int(v) for v in track.box]
            elif in_corridor or trajectory_crossed:
                st.entered_band = True

            # If track had no previous established side, establish it when on A or B
            if st.committed_side is None:
                if side in (SIDE_A, SIDE_B):
                    st.committed_side = side
                    st.origin = side
                    st.entry_pt = np.copy(pt)
                continue

            # Transition from one side to the other through the transit corridor or trajectory intersection!
            if st.committed_side != side and side in (SIDE_A, SIDE_B) and st.entered_band:
                track_label = getattr(track, "label", "object")
                if track_label in EXCLUDED_CROSSING_CLASSES:
                    continue

                # OBJECT-ONLY MODE: Ignore person tracks when counting objects crossing the virtual line
                if self.target_mode == "objects_only" and (track_label == "person" or getattr(track, "class_id", -1) == 0):
                    continue

                # Debounce: prevent rapid phantom bounce on the line boundary within 1.2 seconds
                if (now - getattr(st, "last_crossing_time", 0.0)) < 1.2:
                    continue

                # Stationary Clutter Filter: an object must have moved across space (total displacement >= 65 px)
                # This guarantees motionless items on couch armrest or desk never emit crossing events
                if st.max_displacement < 65.0:
                    continue

                # Physical travel check across the line normal:
                # normal points from Side A (Desk) to Side B (Couch)
                ref_pt = st.entry_pt if st.entry_pt is not None else a
                travel_vector = float(np.dot(pt - ref_pt, normal))
                if abs(travel_vector) < (half_band * 0.65):
                    continue

                # Transit evidence requirement: the object MUST have been observed in the near line corridor
                # (<= 2.5 * half_band), guaranteeing no idle desk/couch item without corridor transit can cross
                if st.transit_frame is None or st.transit_dist > (half_band * 2.5):
                    continue

                if track.hits >= self.min_hits or st.entered_band:
                    # Direction determination based on actual physical travel across the line:
                    # travel_vector > 0 means physical motion from Side A towards Side B -> IN
                    # travel_vector < 0 means physical motion from Side B towards Side A -> OUT
                    direction = "in" if travel_vector > 0 else "out"
                    if direction == "in":
                        self.entries += 1
                    else:
                        self.exits += 1

                    # Take the transit frame captured AT THE YELLOW LINE in motion!
                    best_snap = st.transit_frame if st.transit_frame is not None else frame.copy()
                    best_box = st.transit_box if st.transit_box is not None else [int(v) for v in track.box]

                    st.committed_side = side
                    st.entered_band = False
                    st.transit_dist = 9999.0
                    st.transit_frame = None
                    st.transit_box = None
                    st.entry_pt = np.copy(pt)
                    st.origin_pt = np.copy(pt)
                    st.max_displacement = 0.0
                    st.last_crossing_time = now

                    emitted.append((track, direction, best_snap, best_box))

        # Clean stale tracks
        stale = [tid for tid, s in self.states.items() if now - s.last_seen > self.state_ttl]
        for tid in stale:
            del self.states[tid]

        return emitted

        return emitted


class TestModeRunner:
    def __init__(
        self,
        source: str,
        line: CountingLine,
        detector: ObjectDetector,
        tracker: MultiObjectTracker,
        counter: CrossingCounter,
        stream_port: int | None = 8791,
        stream_host: str = "127.0.0.1",
        events_db: str | Path | None = None,
        camera_slot: str = "",
    ) -> None:
        self.source = source
        self.line = line
        self.detector = detector
        self.tracker = tracker
        self.counter = counter
        self.stream_port = stream_port
        self.stream_host = stream_host
        self.camera_slot = camera_slot
        self.events_db_path = Path(events_db) if events_db else (DATA_DIR / "events.db")
        self.belt_db_path = DATA_DIR / "belt_items.db"

        # Product Identification & Item Matching Engine
        self.look_model = None
        try:
            from .item_fingerprint import LookModel
            self.look_model = LookModel(DEFAULT_MODELS_DIR)
            log.info("Initialized LookModel for Test Mode product identification.")
        except Exception as e:
            log.warning(f"LookModel initialization deferred: {e}")

        self.running = False
        self.lock = threading.RLock()
        self._ensure_db()

        self.config_mgr = TestConfigManager()
        self.frame_stride = 1
        self.active_dets_count = 0
        self.det_latency_ms = 0.0
        self.target_mode: str = "objects_only"
        self.active_config = self.config_mgr.load_config()
        self.apply_config(self.active_config, initial=True)

        # Metrics & Counting State
        self.unique_crossed_ids: set[int] = set()
        self.recent_crossings: deque = deque(maxlen=6)
        self.last_crossing_banner: str | None = None
        self.last_crossing_time: float = 0.0

        self.fps = 0.0
        self.det_fps = 0.0
        self.active_tracks_count = 0
        self.current_active_tracks: list[dict[str, Any]] = []

        # Category occurrences: category -> {"in": count, "out": count}
        self.category_counts: dict[str, dict[str, int]] = {}

        # Enrolled Product occurrences: product_name -> {"in": count, "out": count, "total": count, ...}
        self.product_counts: dict[str, dict[str, Any]] = {}

        # Track metadata mapping: track_id -> (label, score)
        self.track_labels: dict[int, tuple[str, float]] = {}

        # Per-instance live product tag cache: track_id -> {"name", "status", "sim", "checked_frame"}
        self.track_products: dict[int, dict[str, Any]] = {}

        self.streamer: TestModeStreamer | None = None
        if stream_port:
            self.streamer = TestModeStreamer(
                port=stream_port, host=stream_host, state_holder=self
            )

    def _ensure_db(self) -> None:
        try:
            self.events_db_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(str(self.events_db_path), timeout=10.0) as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS test_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        track_id INTEGER NOT NULL,
                        label TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        score REAL DEFAULT 0.0,
                        box_json TEXT,
                        snapshot_path TEXT,
                        camera_slot TEXT,
                        product_id INTEGER,
                        product_name TEXT,
                        match_similarity REAL DEFAULT 0.0,
                        match_status TEXT DEFAULT 'untagged',
                        matched_angle TEXT,
                        crop_path TEXT,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    );
                """)
                # Additive migration if table was already created with fewer columns:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(test_events)").fetchall()}
                if "product_id" not in cols:
                    conn.execute("ALTER TABLE test_events ADD COLUMN product_id INTEGER")
                if "product_name" not in cols:
                    conn.execute("ALTER TABLE test_events ADD COLUMN product_name TEXT")
                if "match_similarity" not in cols:
                    conn.execute("ALTER TABLE test_events ADD COLUMN match_similarity REAL DEFAULT 0.0")
                if "match_status" not in cols:
                    conn.execute("ALTER TABLE test_events ADD COLUMN match_status TEXT DEFAULT 'untagged'")
                if "matched_angle" not in cols:
                    conn.execute("ALTER TABLE test_events ADD COLUMN matched_angle TEXT")
                if "crop_path" not in cols:
                    conn.execute("ALTER TABLE test_events ADD COLUMN crop_path TEXT")

                conn.execute("CREATE INDEX IF NOT EXISTS idx_test_events_created ON test_events(created_at DESC);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_test_events_label ON test_events(label);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_test_events_dir ON test_events(direction);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_test_events_prod ON test_events(product_name);")
        except Exception as e:
            log.warning(f"Could not ensure test_events schema: {e}")

    def _record_event_db(
        self,
        track_id: int,
        label: str,
        direction: str,
        score: float,
        box: list | None,
        snap_url: str | None,
        product_id: int | None = None,
        product_name: str | None = None,
        match_similarity: float = 0.0,
        match_status: str = "untagged",
        matched_angle: str | None = None,
        crop_path: str | None = None,
    ) -> int | None:
        try:
            box_json = json.dumps(box) if box is not None else None
            raw_path = snap_url or ""
            if raw_path.startswith("/media?path="):
                raw_path = raw_path[len("/media?path="):]
            raw_crop = crop_path or ""
            if raw_crop.startswith("/media?path="):
                raw_crop = raw_crop[len("/media?path="):]
            with sqlite3.connect(str(self.events_db_path), timeout=10.0) as conn:
                cur = conn.execute(
                    """
                    INSERT INTO test_events (
                        track_id, label, direction, score, box_json, snapshot_path, camera_slot,
                        product_id, product_name, match_similarity, match_status, matched_angle, crop_path, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))
                    """,
                    (
                        track_id, label, direction, float(score or 0.0), box_json, raw_path, self.camera_slot or str(self.source),
                        product_id, product_name or "Untagged", float(match_similarity or 0.0), match_status, matched_angle, raw_crop,
                    ),
                )
                return cur.lastrowid
        except Exception as e:
            log.warning(f"Failed to record crossing event to DB: {e}")
            return None

    def reset(self) -> None:
        with self.lock:
            self.counter.entries = 0
            self.counter.exits = 0
            self.counter.provisional = 0
            self.counter._states.clear()
            self.counter.recent.clear()
            self.unique_crossed_ids.clear()
            self.recent_crossings.clear()
            self.category_counts.clear()
            self.product_counts.clear()
            self.last_crossing_banner = None
            self.last_crossing_time = 0.0
            log.info("Test Mode counts reset to zero.")
            self._write_state()

    def apply_config(self, cfg: dict, initial: bool = False) -> None:
        """Apply test configuration updates to detector and tracker at runtime."""
        with self.lock:
            import copy
            self.active_config = copy.deepcopy(cfg)
            det_cfg = cfg.get("detection", {})
            mod_cfg = cfg.get("model", {})
            trk_cfg = cfg.get("tracking", {})

            # Update detector parameters
            if self.detector is not None:
                self.detector.update_params(
                    input_size=det_cfg.get("input_size", 416),
                    conf_floor=det_cfg.get("confidence_floor", 0.25),
                    nms_threshold=det_cfg.get("nms_threshold", 0.45),
                    allowed_classes=det_cfg.get("allowed_classes"),
                    enable_motion=cfg.get("motion", {}).get("enabled", False),
                )
                sel_model = mod_cfg.get("selected_file")
                if sel_model and getattr(self.detector, "model_filename", None) != sel_model:
                    switched = self.detector.switch_model(sel_model)
                    if switched:
                        log.info(f"Model switched to {sel_model}")

            # Target counting mode (objects_only vs all_entities)
            self.target_mode = det_cfg.get("target_mode", "objects_only")
            if hasattr(self.counter, "target_mode"):
                self.counter.target_mode = self.target_mode

            # Update stride
            self.frame_stride = max(1, min(4, int(det_cfg.get("frame_stride", 2))))

            # Update tracker parameters
            if self.tracker is not None:
                if hasattr(self.tracker, "class_aware"):
                    self.tracker.class_aware = bool(trk_cfg.get("class_aware", True))
                if "high_threshold" in trk_cfg:
                    self.tracker.high_threshold = float(trk_cfg["high_threshold"])
                if "low_threshold" in trk_cfg:
                    self.tracker.low_threshold = float(trk_cfg["low_threshold"])
                if "max_age_seconds" in trk_cfg:
                    self.tracker.max_age_seconds = float(trk_cfg["max_age_seconds"])
                if "max_weak_streak" in trk_cfg:
                    self.tracker.max_weak_streak = int(trk_cfg["max_weak_streak"])
                else:
                    self.tracker.max_weak_streak = 30

            if not initial:
                log.info(f"Applied live test configuration: input_size={self.detector.input_size}, stride={self.frame_stride}, conf={self.detector.conf_floor}")

    def get_stats(self) -> dict:
        with self.lock:
            in_count = self.counter.entries
            out_count = self.counter.exits
            total = in_count + out_count
            unique = len(self.unique_crossed_ids)
            return {
                "in": in_count,
                "out": out_count,
                "total": total,
                "unique": unique,
                "pid": os.getpid(),
                "camera": self.camera_slot,
                "stream_port": self.stream_port,
                "categories": self.category_counts,
                "products": self.product_counts,
                "active_tracks": self.active_tracks_count,
                "active_detections": self.active_dets_count,
                "raw_detections": self.active_dets_count,
                "rejected_detections": 0,
                "rejected_reasons": {},
                "init_error": None,
                "fps": round(self.fps, 1),
                "det_fps": round(self.det_fps, 1),
                "det_latency_ms": round(self.det_latency_ms, 1),
                "model": getattr(self.detector, "model_filename", "object_detection_yolox_2022nov.onnx"),
                "input_size": getattr(self.detector, "input_size", 416),
                "conf_floor": getattr(self.detector, "conf_floor", 0.25),
                "frame_stride": self.frame_stride,
                "target_mode": self.target_mode,
                "recent": list(self.recent_crossings),
                "active_track_list": list(self.current_active_tracks),
                "updated": time.time(),
            }

    def _write_state(self) -> None:
        try:
            stats = self.get_stats()
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(stats, indent=2), encoding="utf-8")
            tmp.replace(STATE_FILE)
        except Exception as e:
            log.debug(f"State write failed: {e}")

    
    def _save_crop(self, frame: np.ndarray, track_id: int, direction: str, box: tuple | list | np.ndarray) -> tuple[np.ndarray | None, str | None]:
        try:
            crops_dir = Path("data/snapshots/crops")
            crops_dir.mkdir(parents=True, exist_ok=True)
            x1, y1, x2, y2 = [int(v) for v in box]
            h, w = frame.shape[:2]
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(w, x2), min(h, y2)
            if (x2 - x1) < 15 or (y2 - y1) < 15:
                return None, None
            crop = frame[y1:y2, x1:x2].copy()
            filename = f"crop_{track_id}_{direction}_{int(time.time()*1000)}.jpg"
            out_path = crops_dir / filename
            media_store.imwrite(str(out_path), crop, [cv2.IMWRITE_JPEG_QUALITY, 90])
            return crop, f"/media?path=data/snapshots/crops/{filename}"
        except Exception as e:
            log.warning(f"Crop save failed: {e}")
            return None, None

    def match_product(self, crop: np.ndarray | None) -> tuple[int | None, str, float, str, str | None]:
        """Match object crop against enrolled products in belt_items.db.
        
        Returns:
            (product_id, product_name, match_similarity, match_status, matched_angle)
        """
        if self.look_model is None or crop is None or crop.shape[0] < 15 or crop.shape[1] < 15:
            return (None, "Untagged", 0.0, "untagged", None)

        try:
            from .item_fingerprint import fingerprint
            from .item_groups import GroupStore, decide

            area = float(crop.shape[0] * crop.shape[1])
            fp = fingerprint(crop, area, self.look_model)

            if not self.belt_db_path.exists():
                return (None, "Untagged", 0.0, "untagged", None)

            store = GroupStore(self.belt_db_path)
            try:
                enrolled_groups = [g for g in store.groups.values() if g.name or g.positions]
                if not enrolled_groups:
                    return (None, "Untagged", 0.0, "untagged", None)

                sim_thresh = float(self.active_config.get("detection", {}).get("product_similarity_threshold", 0.85))
                decision = decide(fp, enrolled_groups, look_min=sim_thresh, colour_min=0.25, size_tolerance=0.0)

                if decision.group is not None:
                    p_id = decision.group.id
                    p_name = decision.group.name or f"Type {p_id}"
                    sim = round(float(decision.look), 3)
                    matched_angle = "enrolled"
                    for pos in decision.group.positions:
                        if pos.look.shape == fp.look.shape and float(fp.look @ pos.look) == decision.look:
                            matched_angle = pos.position
                            break
                    return (p_id, p_name, sim, "matched", matched_angle)
                else:
                    nearest_sim = round(float(decision.look), 3) if decision.nearest else 0.0
                    return (None, "Untagged", nearest_sim, "untagged", None)
            finally:
                store.close()
        except Exception as e:
            log.warning(f"Product matching exception: {e}")
            return (None, "Untagged", 0.0, "untagged", None)

    def _save_snapshot(
        self,
        frame: np.ndarray,
        track_id: int,
        label: str,
        direction: str,
        box: tuple[int, int, int, int] | None = None,
        product_name: str | None = None,
        match_status: str = "untagged",
        match_similarity: float = 0.0,
    ) -> str | None:
        try:
            snap_dir = Path("data/snapshots/test")
            snap_dir.mkdir(parents=True, exist_ok=True)
            annotated = frame.copy()
            draw_counting_line(annotated, self.line, show_band=True)

            dir_text = "IN (A -> B)" if direction == "in" else "OUT (B -> A)"
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            is_matched = (match_status == "matched" and product_name and product_name != "Untagged")
            box_color = (0, 200, 100) if is_matched else (255, 120, 0)  # Green for matched product, Blue for untagged
            display_name = product_name if is_matched else f"[Untagged] {label}"

            # Draw prominent BOX encircling the crossed object
            if box is not None:
                x1, y1, x2, y2 = [int(v) for v in box]
                cv2.rectangle(annotated, (x1, y1), (x2, y2), box_color, 4)

                # Corner accent brackets
                bw, bh = x2 - x1, y2 - y1
                clen = max(15, min(35, bw // 4, bh // 4))
                accent_color = (255, 255, 255) if is_matched else (255, 210, 60)
                cv2.line(annotated, (x1, y1), (x1 + clen, y1), accent_color, 5)
                cv2.line(annotated, (x1, y1), (x1 + clen, y1), accent_color, 5)
                cv2.line(annotated, (x2, y1), (x2 - clen, y1), accent_color, 5)
                cv2.line(annotated, (x2, y1), (x2, y1 + clen), accent_color, 5)
                cv2.line(annotated, (x1, y2), (x1 + clen, y2), accent_color, 5)
                cv2.line(annotated, (x1, y2), (x1, y2 - clen), accent_color, 5)
                cv2.line(annotated, (x2, y2), (x2 - clen, y2), accent_color, 5)
                cv2.line(annotated, (x2, y2), (x2, y2 - clen), accent_color, 5)

                # Badge on top of object
                txt = f"#{track_id} {display_name} | {dir_text}"
                (tw, th), _ = cv2.getTextSize(txt, FONT, 0.65, 2)
                ty = max(y1 - 10, th + 8)
                cv2.rectangle(annotated, (x1, ty - th - 6), (x1 + tw + 12, ty + 4), box_color, cv2.FILLED)
                cv2.putText(annotated, txt, (x1 + 6, ty - 2), FONT, 0.65, (255, 255, 255), 2, cv2.LINE_AA)

            # Draw top crossing banner
            if is_matched:
                banner = f"CROSSED: #{track_id} {product_name.upper()} ({label.upper()}) | {dir_text} | sim {match_similarity:.2f} | {stamp}"
            else:
                banner = f"CROSSED: #{track_id} [UNTAGGED {label.upper()}] | {dir_text} | {stamp}"

            (tw, th), _ = cv2.getTextSize(banner, FONT, 0.65, 2)
            cv2.rectangle(annotated, (15, 15), (25 + tw, 25 + th + 10), (0, 0, 0), cv2.FILLED)
            cv2.putText(annotated, banner, (20, 20 + th), FONT, 0.65, box_color, 2, cv2.LINE_AA)

            filename = f"crossing_{track_id}_{direction}_{int(time.time()*1000)}.jpg"
            out_path = snap_dir / filename
            media_store.imwrite(str(out_path), annotated, [cv2.IMWRITE_JPEG_QUALITY, 85])
            return f"/media?path=data/snapshots/test/{filename}"
        except Exception as e:
            log.warning(f"Snapshot save failed: {e}")
            return None

    def _associate_labels(self, tracks, detections):
        """Sync class labels and confidence from class-aware tracks without centroid swapping."""
        for t in tracks:
            # 1. Prefer track's own intrinsic class label established by class-aware tracking
            t_label = getattr(t, "label", None)
            t_score = getattr(t, "score", 0.0)
            if t_label and t_label not in ("object", ""):
                self.track_labels[t.track_id] = (t_label, t_score)
                continue

            # 2. Strict IoU fallback only if track has no label yet
            best_det = None
            best_iou = 0.0
            t_box = (int(t.box[0]), int(t.box[1]), int(t.box[2] - t.box[0]), int(t.box[3] - t.box[1]))
            for d in detections:
                iou = box_iou(t_box, d.box)
                if iou > 0.35 and iou > best_iou:
                    best_iou = iou
                    best_det = d

            if best_det is not None:
                self.track_labels[t.track_id] = (best_det.label, best_det.score)
                setattr(t, "label", best_det.label)
            elif t.track_id in self.track_labels:
                setattr(t, "label", self.track_labels[t.track_id][0])
            else:
                self.track_labels[t.track_id] = ("object", 0.50)
                setattr(t, "label", "object")

    def run(self) -> None:
        self.running = True
        log.info(f"Opening test video source for camera={self.camera_slot or 'custom'}")
        is_file_source = Path(str(self.source)).is_file()
        hooks = None
        if self.camera_slot and not is_file_source:
            from .config_store import build_camera_recovery_hooks
            def _reset_test_tracks():
                if hasattr(self, "counter") and hasattr(self.counter, "_states"):
                    self.counter._states.clear()
                if self.streamer:
                    self.streamer.clear()
            hooks = build_camera_recovery_hooks(
                self.camera_slot,
                on_tracker_reset=_reset_test_tracks,
                log_logger=log,
            )
        cap = ResilientCapture(
            self.source,
            drain=not is_file_source,
            source_resolver=hooks["source_resolver"] if hooks else None,
            on_reconnect=hooks["on_reconnect"] if hooks else None,
            on_failure=hooks["on_failure"] if hooks else None,
            allow_initial_offline=bool(hooks),
        )

        frame_count = 0
        t0 = time.time()
        det_t0 = time.time()
        det_frames = 0
        last_state_write = 0.0
        last_config_check = 0.0
        detections: list = []

        try:
            while self.running:
                # Check for external reset flag
                if RESET_FLAG.exists():
                    try:
                        RESET_FLAG.unlink()
                        self.reset()
                    except Exception:
                        pass

                ret, frame = cap.read()
                if not ret or frame is None:
                    if self.streamer:
                        self.streamer.clear()
                    log.warning("Frame read failed, retrying in 0.5s...")
                    time.sleep(0.5)
                    cap.open(self.source)
                    continue

                now = time.time()
                frame_count += 1
                if now - t0 >= 1.0:
                    self.fps = frame_count / (now - t0)
                    frame_count = 0
                    t0 = now

                # Check for config updates every 0.5s (live hot-reloading)
                if now - last_config_check >= 0.5:
                    last_config_check = now
                    try:
                        latest_cfg = self.config_mgr.load_config()
                        if latest_cfg != self.active_config:
                            self.apply_config(latest_cfg)
                    except Exception as e:
                        log.debug(f"Config check failed: {e}")

                # Object Detection (run according to configured frame_stride)
                t_det = time.time()
                if frame_count % self.frame_stride == 0 or not detections:
                    detections = self.detector.detect(frame)
                    self.det_latency_ms = (time.time() - t_det) * 1000.0
                    self.active_dets_count = len(detections)
                    det_frames += 1
                    if now - det_t0 >= 1.0:
                        self.det_fps = det_frames / (now - det_t0)
                        det_frames = 0
                        det_t0 = now

                # Tracking Update
                tracks = self.tracker.update(detections)
                self.active_tracks_count = len(tracks)
                self._associate_labels(tracks, detections)

                # Active tracks telemetry & per-instance live product tagging
                try:
                    a_line, normal_vec, half_b = self.line.geometry(frame.shape)
                    fh_cur, fw_cur = frame.shape[:2]
                    cur_active = []
                    live_tids = set()
                    for tr in tracks:
                        tr_id = tr.track_id
                        live_tids.add(tr_id)
                        t_lbl, t_sc = self.track_labels.get(tr_id, ("object", 0.50))
                        if self.target_mode == "objects_only" and (t_lbl == "person" or getattr(tr, "class_id", -1) == 0):
                            continue

                        # Periodic per-instance crop matching against enrolled Items & Tags
                        prod_info = self.track_products.get(tr_id)
                        if tr.hits >= 2 and (
                            prod_info is None or (frame_count - prod_info.get("checked_frame", -999)) >= 25
                        ):
                            bx1, by1, bx2, by2 = tr.box.astype(int)
                            bx1, by1 = max(0, bx1), max(0, by1)
                            bx2, by2 = min(fw_cur, bx2), min(fh_cur, by2)
                            if (bx2 - bx1) >= 20 and (by2 - by1) >= 20:
                                crop_inst = frame[by1:by2, bx1:bx2]
                                _, p_name_i, sim_i, status_i, _ = self.match_product(crop_inst)
                                prod_info = {
                                    "name": p_name_i if status_i == "matched" else "Untagged",
                                    "status": status_i,
                                    "sim": round(float(sim_i), 2),
                                    "checked_frame": frame_count,
                                }
                                self.track_products[tr_id] = prod_info
                        if prod_info is None:
                            prod_info = {"name": "Untagged", "status": "untagged", "sim": 0.0}

                        pt = tr.smooth_centroid
                        dist = float(np.dot(pt - a_line, normal_vec))
                        speed = float(np.linalg.norm(tr.velocity))
                        if dist > half_b:
                            side_str = "Side B (Right)"
                        elif dist < -half_b:
                            side_str = "Side A (Left)"
                        else:
                            side_str = "Crossing Line" if (speed >= 25.0 or tr.hits < 3) else "In Band (Near Line)"
                        cur_active.append({
                            "track_id": tr_id,
                            "label": t_lbl,
                            "score": round(float(t_sc), 2),
                            "box": [int(v) for v in tr.box],
                            "hits": int(tr.hits),
                            "side": side_str,
                            "product_name": prod_info["name"],
                            "match_status": prod_info["status"],
                            "match_similarity": prod_info["sim"],
                        })
                    # Prune expired track product cache entries
                    for old_tid in list(self.track_products.keys()):
                        if old_tid not in live_tids:
                            del self.track_products[old_tid]
                    self.current_active_tracks = cur_active

                    # In objects_only mode, report active tracks and detections matching target objects
                    if self.target_mode == "objects_only":
                        self.active_tracks_count = len(cur_active)
                        self.active_dets_count = sum(
                            1 for d in detections
                            if getattr(d, "label", "") != "person" and getattr(d, "class_id", -1) != 0
                        )
                    else:
                        self.active_tracks_count = len(tracks)
                        self.active_dets_count = len(detections)
                except Exception:
                    pass

                # Line Crossing Detection
                crossings = self.counter.update(tracks, frame, now)
                if crossings:
                    with self.lock:
                        for item in crossings:
                            if len(item) == 4:
                                track_obj, direction, snap_frame, snap_box = item
                            else:
                                track_obj, direction = item
                                snap_frame, snap_box = frame, track_obj.box.astype(int)
                            tid = track_obj.track_id
                            label, score = self.track_labels.get(tid, ("object", 0.0))

                            # OBJECT-ONLY MODE: Never count person crossings, never record person events, never save person snapshots
                            if self.target_mode == "objects_only" and (label == "person" or getattr(track_obj, "class_id", -1) == 0):
                                continue

                            self.unique_crossed_ids.add(tid)
                            box = np.array(snap_box, dtype=int) if snap_box is not None else track_obj.box.astype(int)

                            # Extract clean object crop for visual matching & enrolment from transit frame!
                            crop_img, crop_url = self._save_crop(snap_frame, tid, direction, box)

                            # Match object crop against enrolled customer products in belt_items.db
                            p_id, p_name, sim, status, angle = self.match_product(crop_img)

                            # Update category occurrences (generic AI detection class)
                            cat_entry = self.category_counts.setdefault(label, {"in": 0, "out": 0, "total": 0})
                            cat_entry[direction] += 1
                            cat_entry["total"] += 1

                            # Update product occurrences (customer product identity)
                            prod_key = p_name if status == "matched" else "Untagged"
                            prod_entry = self.product_counts.setdefault(prod_key, {
                                "in": 0,
                                "out": 0,
                                "total": 0,
                                "product_id": p_id,
                                "status": status,
                                "ai_class": label,
                            })
                            prod_entry[direction] += 1
                            prod_entry["total"] += 1

                            # Save evidence snapshot at the virtual line in motion!
                            snap_url = self._save_snapshot(
                                snap_frame, tid, label, direction, box=box,
                                product_name=p_name, match_status=status, match_similarity=sim
                            )

                            # Persist every event immediately to SQLite database
                            self._record_event_db(
                                tid, label, direction, score, box.tolist(), snap_url,
                                product_id=p_id, product_name=p_name, match_similarity=sim,
                                match_status=status, matched_angle=angle, crop_path=crop_url
                            )

                            event = {
                                "track_id": tid,
                                "label": label,
                                "direction": direction,
                                "time": datetime.now().strftime("%H:%M:%S"),
                                "snapshot": snap_url,
                                "crop": crop_url,
                                "product_id": p_id,
                                "product_name": p_name,
                                "match_status": status,
                                "similarity": sim,
                            }
                            self.recent_crossings.append(event)
                            if status == "matched":
                                self.last_crossing_banner = f"CROSSED: #{tid} {p_name.upper()} ({label.upper()}) -> {direction.upper()} ({sim:.2f})"
                            else:
                                self.last_crossing_banner = f"CROSSED: #{tid} [UNTAGGED {label.upper()}] -> {direction.upper()}"
                            self.last_crossing_time = now
                            log.info(f"Validated crossing: #{tid} ({label} -> {p_name} [{status}]) {direction} [snap: {snap_url}]")

                # Draw Visualizations on Frame
                annotated = frame.copy()
                draw_counting_line(annotated, self.line, show_band=True)

                a_line, norm_line, half_b = self.line.geometry(frame.shape)
                instance_palette = [
                    (0, 210, 255),   # Amber/Gold
                    (0, 240, 120),   # Mint Green
                    (255, 190, 0),   # Sky Cyan
                    (230, 120, 255), # Magenta
                    (80, 255, 210),  # Aqua
                    (120, 160, 255), # Coral
                ]
                for t in tracks:
                    is_crossed = t.track_id in self.unique_crossed_ids
                    dist_to_line = float(np.dot(t.smooth_centroid - a_line, norm_line))
                    is_crossing = abs(dist_to_line) <= (half_b * 1.5)
                    side_tag = "B" if dist_to_line > half_b else ("A" if dist_to_line < -half_b else "LINE")

                    label, score = self.track_labels.get(t.track_id, ("object", 0.0))
                    # In Object-Only mode, do not draw crossing boxes or badges on people
                    if self.target_mode == "objects_only" and (label == "person" or getattr(t, "class_id", -1) == 0):
                        continue

                    x1, y1, x2, y2 = t.box.astype(int)
                    p_info = self.track_products.get(t.track_id) or {}
                    p_matched = p_info.get("status") == "matched" and p_info.get("name") and p_info.get("name") != "Untagged"
                    tag_str = p_info["name"] if p_matched else "Untagged"

                    if is_crossed or is_crossing:
                        # Prominent bold blue box with corner brackets for crossing/crossed items
                        blue_color = (255, 120, 0)  # Bright Blue in BGR
                        cv2.rectangle(annotated, (x1, y1), (x2, y2), blue_color, 3)

                        # Corner brackets
                        bw, bh = x2 - x1, y2 - y1
                        clen = max(12, min(30, bw // 4, bh // 4))
                        cv2.line(annotated, (x1, y1), (x1 + clen, y1), (255, 210, 60), 4)
                        cv2.line(annotated, (x1, y1), (x1, y1 + clen), (255, 210, 60), 4)
                        cv2.line(annotated, (x2, y1), (x2 - clen, y1), (255, 210, 60), 4)
                        cv2.line(annotated, (x2, y1), (x2, y1 + clen), (255, 210, 60), 4)
                        cv2.line(annotated, (x1, y2), (x1 + clen, y2), (255, 210, 60), 4)
                        cv2.line(annotated, (x1, y2), (x1, y2 - clen), (255, 210, 60), 4)
                        cv2.line(annotated, (x2, y2), (x2 - clen, y2), (255, 210, 60), 4)
                        cv2.line(annotated, (x2, y2), (x2, y2 - clen), (255, 210, 60), 4)

                        status_badge = "CROSSED" if is_crossed else "CROSSING"
                        text = f"#{t.track_id} [{tag_str}] {label.upper()} {score:.0%} [{status_badge}]"
                        (tw, th), _ = cv2.getTextSize(text, FONT, 0.52, 1)
                        ty = max(y1 - 6, th + 5)
                        cv2.rectangle(annotated, (x1, ty - th - 5), (x1 + tw + 8, ty + 3), blue_color, cv2.FILLED)
                        cv2.putText(annotated, text, (x1 + 4, ty - 2), FONT, 0.52, (255, 255, 255), 1, cv2.LINE_AA)
                    else:
                        # Independent tracked instance: Emerald Green if tagged, distinct per-track color if untagged
                        track_color = (0, 210, 90) if p_matched else instance_palette[t.track_id % len(instance_palette)]
                        cv2.rectangle(annotated, (x1, y1), (x2, y2), track_color, 2)
                        text = f"#{t.track_id} {tag_str} | {label.upper()} {score:.0%} [{side_tag}]"
                        (tw, th), _ = cv2.getTextSize(text, FONT, 0.46, 1)
                        ty = max(y1 - 5, th + 4)
                        cv2.rectangle(annotated, (x1, ty - th - 4), (x1 + tw + 6, ty + 2), track_color, cv2.FILLED)
                        txt_fg = (255, 255, 255) if p_matched else (0, 0, 0)
                        cv2.putText(annotated, text, (x1 + 3, ty - 2), FONT, 0.46, txt_fg, 1, cv2.LINE_AA)

                    # Anchor point dot
                    cv2.circle(annotated, tuple(t.smooth_centroid.astype(int)), 4, (255, 210, 60), cv2.FILLED)

                # HUD Overlay
                stats = self.get_stats()
                model_name = (
                    stats.get("model", "YOLOX")
                    .replace("object_detection_", "")
                    .replace("_2022nov.onnx", "")
                    .replace(".onnx", "")
                    .replace("_", " ")
                    .upper()
                )
                hud_lines = [
                    f"TEST MODE - {model_name} ({stats.get('input_size', 416)}p, stride {stats.get('frame_stride', 2)}) | Target: {stats.get('target_mode', 'objects_only').replace('_', ' ').title()}",
                    f"Unique Objects Counted: {stats['unique']}  |  Total Crossings: {stats['total']}",
                    f"Direction IN (A->B): {stats['in']}   |   OUT (B->A): {stats['out']}",
                    f"Active: {stats['active_tracks']} tracks, {stats.get('active_detections', 0)} dets | FPS: {stats['fps']:.1f} (det: {stats['det_fps']:.1f}, {stats.get('det_latency_ms', 0):.0f}ms)",
                ]

                # Flash crossing banner
                if self.last_crossing_banner and (now - self.last_crossing_time <= 2.0):
                    hud_lines.append(f">> {self.last_crossing_banner} <<")

                draw_hud(annotated, hud_lines)

                # Update Streamer (downscale live MJPEG preview to 720p max to save CPU for AI detection)
                if self.streamer:
                    stream_view = annotated
                    if annotated.shape[1] > 1280:
                        scale_s = 1280.0 / float(annotated.shape[1])
                        stream_view = cv2.resize(
                            annotated,
                            (1280, int(round(annotated.shape[0] * scale_s))),
                            interpolation=cv2.INTER_LINEAR,
                        )
                    self.streamer.update(stream_view, raw=frame)

                # Periodic State File Sync
                if now - last_state_write >= 0.25:
                    self._write_state()
                    last_state_write = now

        finally:
            cap.release()
            if self.streamer:
                self.streamer.close()
            self._write_state()
            try:
                if PID_FILE.is_file() and PID_FILE.read_text().strip() == str(os.getpid()):
                    PID_FILE.unlink(missing_ok=True)
            except Exception:
                pass
            log.info("Test Mode runner stopped.")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Test Mode AI object detection and counting.")
    parser.add_argument("--camera", help="camera slot in config.db")
    parser.add_argument("--source", help="direct RTSP URL or video path")
    parser.add_argument("--line", type=parse_line, default="0.5,0.0,0.5,1.0", help="x1,y1,x2,y2 frame fractions")
    parser.add_argument("--band", type=float, default=DEFAULT_BAND_FRACTION, help="band fraction")
    parser.add_argument("--flip", action="store_true", help="flip IN/OUT direction")
    parser.add_argument("--conf", type=float, default=DEFAULT_CONF_FLOOR, help="confidence threshold")
    parser.add_argument("--input-size", type=int, default=DEFAULT_INPUT_SIZE, help="YOLOX input size")
    parser.add_argument("--stream-port", type=int, default=8791, help="loopback stream port")
    parser.add_argument("--stream-host", default="127.0.0.1", help="loopback stream host")
    parser.add_argument("--config-db", default="data/config.db", help="path to config.db")
    parser.add_argument("--events-db", default="data/events.db", help="path to events.db")
    parser.add_argument("--models-dir", default="models", help="models directory")

    args = parser.parse_args(argv)

    # Determine video source
    source = args.source
    if not source and args.camera:
        from .config_store import resolve_camera_connection
        url, cam, info = resolve_camera_connection(args.camera, path=args.config_db, scan=True)
        if url:
            source = url
        elif cam is not None and (cam.mac or cam.host):
            # Allow offline recovery loop instead of falling back to hardcoded IPs
            source = cam.source(0, host=cam.host or "0.0.0.0")

    if not source:
        print("Error: either --camera or --source is required", file=sys.stderr)
        return 1

    (p1, p2) = args.line
    counting_line = CountingLine(p1=p1, p2=p2, band=args.band, flip=args.flip)

    detector = ObjectDetector(
        models_dir=args.models_dir,
        conf_floor=args.conf,
        input_size=args.input_size,
    )
    tracker = MultiObjectTracker(
        high_threshold=0.17,
        low_threshold=0.10,
        iou_gate=0.15,
        iou_gate_birth=0.10,
        min_hits=2,
        max_age_seconds=5.0,
        birth_travel_widths_per_second=3.5,
        birth_travel_max_widths=2.2,
        class_aware=True,
        max_weak_streak=30,
    )
    counter = MovableCrossingCounter(
        line=counting_line,
        min_hits=2,
        min_side_dwell=1,
    )

    runner = TestModeRunner(
        source=source,
        line=counting_line,
        detector=detector,
        tracker=tracker,
        counter=counter,
        stream_port=args.stream_port,
        stream_host=args.stream_host,
        events_db=args.events_db,
        camera_slot=args.camera or "",
    )

    def handle_sig(sig, frame):
        log.info("Shutdown signal received")
        runner.running = False

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    # Terminate any previous orphaned test_mode instance
    if PID_FILE.is_file():
        try:
            old_pid = int(PID_FILE.read_text().strip())
            if old_pid != os.getpid() and pid_alive(old_pid):
                log.info(f"Terminating older test_mode process {old_pid}")
                terminate_tree(old_pid, 2.0)
        except Exception:
            pass
    try:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass

    runner.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
