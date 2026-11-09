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
from .stream import FrameStreamer
from .test_detect import DEFAULT_CONF_FLOOR, DEFAULT_INPUT_SIZE, ObjectDetector
from .tracker import MultiObjectTracker

log = logging.getLogger("test_mode")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
STATE_FILE = DATA_DIR / "test_state.json"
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
    "tv", "monitor / screen", "chair", "couch", "bed",
    "dining table", "table / desk", "refrigerator",
    "microwave", "sink", "cup", "potted plant", "toilet"
}
GOODS_LABELS = {"box / package", "bottle", "backpack", "suitcase", "handbag", "book", "mobile phone"}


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


class MovableCrossingCounter:
    """Strict movable object crossing counter across a defined margin band.

    Guarantees:
      1. NEVER counts stationary or idle objects (e.g. people sitting on a couch, idle boxes).
      2. NEVER counts objects that originate inside the band or on the exit side.
      3. Requires true traversal across the full margin area:
         A -> Margin -> B  => IN  (+1)
         B -> Margin -> A  => OUT (+1)
      4. Validates displacement vector magnitude across the normal >= 1.5 * band_half_width.
    """

    def __init__(
        self,
        line: CountingLine,
        min_hits: int = 3,
        min_side_dwell: int = 2,
        state_ttl: float = 5.0,
    ) -> None:
        self.line = line
        self.min_hits = min_hits
        self.min_side_dwell = min_side_dwell
        self.state_ttl = state_ttl

        self.states: dict[int, MovableTrackState] = {}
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
        self.entries = 0
        self.exits = 0
        self.recent.clear()

    def update(self, tracks, frame_shape: tuple[int, ...], now: float) -> list[tuple[int, str, np.ndarray]]:
        """Fold tracks in. Returns list of (track_id, direction, pt) for confirmed crossings."""
        a, normal, half_band = self.line.geometry(frame_shape)
        min_displacement = max(35.0, half_band * 1.5)
        emitted: list[tuple[int, str, np.ndarray]] = []

        for track in tracks:
            pt = track.smooth_centroid
            # Ceiling exclusion: ignore anything moving in the top 18% of frame (door frame, ceiling lights)
            if pt[1] < (frame_shape[0] * 0.18):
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
                # Brand new track: record origin side
                # If first seen inside band, origin is BAND (can never cross until firmly in A or B)
                st = MovableTrackState(
                    track_id=track.track_id,
                    origin=side,
                    current_side=side,
                    side_dwell=1,
                    last_seen=now,
                    entry_pt=np.copy(pt) if side != SIDE_BAND else None,
                    entered_band=(side == SIDE_BAND),
                    committed_side=side if side != SIDE_BAND else None,
                )
                self.states[track.track_id] = st
                continue

            # Update dwell and timing
            st.last_seen = now
            if side == st.current_side:
                st.side_dwell += 1
            else:
                st.current_side = side
                st.side_dwell = 1

            # Track progression through the margin
            if side == SIDE_BAND:
                st.entered_band = True
                if st.entry_pt is None and st.committed_side in (SIDE_A, SIDE_B):
                    st.entry_pt = np.copy(pt)
                continue

            # Check if track has settled on a defined side (A or B)
            if st.side_dwell < self.min_side_dwell:
                continue

            # If track had no previous established side, establish it now
            if st.committed_side is None:
                st.committed_side = side
                st.origin = side
                st.entry_pt = np.copy(pt)
                continue

            # Transition from one side to the other across the band!
            if st.committed_side != side and st.entered_band and (st.entry_pt is not None):
                # Never count stationary/furniture classes like tv/monitor, chair, couch
                track_label = getattr(track, "label", "object")
                if track_label in EXCLUDED_CROSSING_CLASSES:
                    continue

                if track.hits >= self.min_hits:
                    # Calculate true displacement vector across the line normal
                    displacement = float(np.dot(pt - st.entry_pt, normal))
                    travel_dist = float(np.linalg.norm(pt - st.entry_pt))

                    # A -> Margin -> B: IN (positive displacement)
                    if st.committed_side == SIDE_A and side == SIDE_B and displacement >= min_displacement:
                        direction = "in"
                        self.entries += 1
                        st.committed_side = SIDE_B
                        st.entered_band = False
                        st.entry_pt = np.copy(pt)
                        st.last_crossing_time = now
                        emitted.append((track, direction))
                    # B -> Margin -> A: OUT (negative displacement)
                    elif st.committed_side == SIDE_B and side == SIDE_A and (-displacement) >= min_displacement:
                        direction = "out"
                        self.exits += 1
                        st.committed_side = SIDE_A
                        st.entered_band = False
                        st.entry_pt = np.copy(pt)
                        st.last_crossing_time = now
                        emitted.append((track, direction))

        # Clean stale tracks
        stale = [tid for tid, s in self.states.items() if now - s.last_seen > self.state_ttl]
        for tid in stale:
            del self.states[tid]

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

        self.running = False
        self.lock = threading.RLock()
        self._ensure_db()

        # Metrics & Counting State
        self.unique_crossed_ids: set[int] = set()
        self.recent_crossings: deque = deque(maxlen=6)
        self.last_crossing_banner: str | None = None
        self.last_crossing_time: float = 0.0

        self.fps = 0.0
        self.det_fps = 0.0
        self.active_tracks_count = 0

        # Category occurrences: category -> {"in": count, "out": count}
        self.category_counts: dict[str, dict[str, int]] = {}

        # Track metadata mapping: track_id -> (label, score)
        self.track_labels: dict[int, tuple[str, float]] = {}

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
        with self.lock:
            self.counter.entries = 0
            self.counter.exits = 0
            self.counter.provisional = 0
            self.counter._states.clear()
            self.counter.recent.clear()
            self.unique_crossed_ids.clear()
            self.recent_crossings.clear()
            self.last_crossing_banner = None
            self.last_crossing_time = 0.0
            log.info("Test Mode counts reset to zero.")
            self._write_state()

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
                "categories": self.category_counts,
                "active_tracks": self.active_tracks_count,
                "fps": round(self.fps, 1),
                "det_fps": round(self.det_fps, 1),
                "recent": list(self.recent_crossings),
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

    
    def _save_snapshot(self, frame: np.ndarray, track_id: int, label: str, direction: str, box: tuple[int, int, int, int] | None = None) -> str | None:
        try:
            snap_dir = Path("data/snapshots/test")
            snap_dir.mkdir(parents=True, exist_ok=True)
            annotated = frame.copy()
            draw_counting_line(annotated, self.line, show_band=True)

            dir_text = "IN (A -> B)" if direction == "in" else "OUT (B -> A)"
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            blue_color = (255, 120, 0)  # Bright Blue in BGR

            # Draw prominent BLUE BOX encircling the crossed object
            if box is not None:
                x1, y1, x2, y2 = [int(v) for v in box]
                cv2.rectangle(annotated, (x1, y1), (x2, y2), blue_color, 4)

                # Corner accent brackets
                bw, bh = x2 - x1, y2 - y1
                clen = max(15, min(35, bw // 4, bh // 4))
                cv2.line(annotated, (x1, y1), (x1 + clen, y1), (255, 210, 60), 5)
                cv2.line(annotated, (x1, y1), (x1, y1 + clen), (255, 210, 60), 5)
                cv2.line(annotated, (x2, y1), (x2 - clen, y1), (255, 210, 60), 5)
                cv2.line(annotated, (x2, y1), (x2, y1 + clen), (255, 210, 60), 5)
                cv2.line(annotated, (x1, y2), (x1 + clen, y2), (255, 210, 60), 5)
                cv2.line(annotated, (x1, y2), (x1, y2 - clen), (255, 210, 60), 5)
                cv2.line(annotated, (x2, y2), (x2 - clen, y2), (255, 210, 60), 5)
                cv2.line(annotated, (x2, y2), (x2, y2 - clen), (255, 210, 60), 5)

                # Badge on top of object
                txt = f"#{track_id} {label.upper()} | {dir_text}"
                (tw, th), _ = cv2.getTextSize(txt, FONT, 0.65, 2)
                ty = max(y1 - 10, th + 8)
                cv2.rectangle(annotated, (x1, ty - th - 6), (x1 + tw + 12, ty + 4), blue_color, cv2.FILLED)
                cv2.putText(annotated, txt, (x1 + 6, ty - 2), FONT, 0.65, (255, 255, 255), 2, cv2.LINE_AA)

            # Draw top crossing banner
            banner = f"CROSSED: #{track_id} {label.upper()} | {dir_text} | {stamp}"
            (tw, th), _ = cv2.getTextSize(banner, FONT, 0.65, 2)
            cv2.rectangle(annotated, (15, 15), (25 + tw, 25 + th + 10), (0, 0, 0), cv2.FILLED)
            cv2.putText(annotated, banner, (20, 20 + th), FONT, 0.65, blue_color, 2, cv2.LINE_AA)

            filename = f"crossing_{track_id}_{direction}_{int(time.time()*1000)}.jpg"
            out_path = snap_dir / filename
            cv2.imwrite(str(out_path), annotated, [cv2.IMWRITE_JPEG_QUALITY, 85])
            return f"/media?path=data/snapshots/test/{filename}"
        except Exception as e:
            log.warning(f"Snapshot save failed: {e}")
            return None

    def _associate_labels(self, tracks, detections):
        """Map class labels and confidence to tracks based on closest detection."""
        for t in tracks:
            best_det = None
            min_dist = float("inf")

            tc = t.centroid
            for d in detections:
                dc = d.centroid
                dist = float(np.hypot(tc[0] - dc[0], tc[1] - dc[1]))
                if dist < min_dist and dist < 120:
                    min_dist = dist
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
        log.info(f"Opening video source: {self.source}")
        cap = ResilientCapture(self.source, drain=True)

        frame_count = 0
        t0 = time.time()
        det_t0 = time.time()
        det_frames = 0
        last_state_write = 0.0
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

                # Object Detection (run every 2nd frame for smooth 15-20 FPS)
                t_det = time.time()
                if frame_count % 2 == 0 or not detections:
                    detections = self.detector.detect(frame)
                    det_frames += 1
                    if now - det_t0 >= 1.0:
                        self.det_fps = det_frames / (now - det_t0)
                        det_frames = 0
                        det_t0 = now

                # Tracking Update
                tracks = self.tracker.update(detections)
                self.active_tracks_count = len(tracks)
                self._associate_labels(tracks, detections)

                # Line Crossing Detection
                crossings = self.counter.update(tracks, frame.shape, now)
                if crossings:
                    with self.lock:
                        for track_obj, direction in crossings:
                            tid = track_obj.track_id
                            self.unique_crossed_ids.add(tid)
                            label, score = self.track_labels.get(tid, ("object", 0.0))
                            box = track_obj.box.astype(int)

                            # Update category occurrences
                            cat_entry = self.category_counts.setdefault(label, {"in": 0, "out": 0, "total": 0})
                            cat_entry[direction] += 1
                            cat_entry["total"] += 1

                            # Save evidence snapshot with blue box encircling the object
                            snap_url = self._save_snapshot(frame, tid, label, direction, box=box)

                            # Persist every event immediately to SQLite database
                            self._record_event_db(tid, label, direction, score, box.tolist(), snap_url)

                            event = {
                                "track_id": tid,
                                "label": label,
                                "direction": direction,
                                "time": datetime.now().strftime("%H:%M:%S"),
                                "snapshot": snap_url,
                            }
                            self.recent_crossings.append(event)
                            self.last_crossing_banner = f"CROSSING: #{tid} {label.upper()} -> {direction.upper()}"
                            self.last_crossing_time = now
                            log.info(f"Validated crossing: #{tid} ({label}) {direction} [snap: {snap_url}]")

                # Draw Visualizations on Frame
                annotated = frame.copy()
                draw_counting_line(annotated, self.line, show_band=True)

                # Draw ONLY objects that have crossed or are in the crossing zone!
                a_line, norm_line, half_b = self.line.geometry(frame.shape)
                for t in tracks:
                    is_crossed = t.track_id in self.unique_crossed_ids
                    dist_to_line = abs(float(np.dot(t.smooth_centroid - a_line, norm_line)))
                    is_crossing = dist_to_line <= (half_b * 1.5)

                    # Do not track or box background objects (ceiling, furniture, reflections)
                    if not (is_crossed or is_crossing):
                        continue

                    x1, y1, x2, y2 = t.box.astype(int)
                    label, score = self.track_labels.get(t.track_id, ("object", 0.0))
                    blue_color = (255, 120, 0)  # Bright Blue in BGR

                    # Encircle with prominent blue box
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

                    # Label badge
                    status_badge = "CROSSED" if is_crossed else "CROSSING"
                    text = f"#{t.track_id} {label.upper()} [{status_badge}]"
                    (tw, th), _ = cv2.getTextSize(text, FONT, 0.55, 1)
                    ty = max(y1 - 6, th + 5)
                    cv2.rectangle(annotated, (x1, ty - th - 5), (x1 + tw + 8, ty + 3), blue_color, cv2.FILLED)
                    cv2.putText(annotated, text, (x1 + 4, ty - 2), FONT, 0.55, (255, 255, 255), 1, cv2.LINE_AA)

                    # Anchor point dot
                    cv2.circle(annotated, tuple(t.smooth_centroid.astype(int)), 4, (255, 210, 60), cv2.FILLED)

                # HUD Overlay
                stats = self.get_stats()
                hud_lines = [
                    "TEST MODE - AI Object Detection & Line Counting",
                    f"Unique Objects Counted: {stats['unique']}  |  Total Crossings: {stats['total']}",
                    f"Direction IN (A->B): {stats['in']}   |   OUT (B->A): {stats['out']}",
                    f"Active Tracks: {stats['active_tracks']}   |   FPS: {stats['fps']:.1f} (det: {stats['det_fps']:.1f})",
                ]

                # Flash crossing banner
                if self.last_crossing_banner and (now - self.last_crossing_time <= 2.0):
                    hud_lines.append(f">> {self.last_crossing_banner} <<")

                draw_hud(annotated, hud_lines)

                # Update Streamer
                if self.streamer:
                    self.streamer.update(annotated, raw=frame)

                # Periodic State File Sync
                if now - last_state_write >= 0.25:
                    self._write_state()
                    last_state_write = now

        finally:
            cap.release()
            if self.streamer:
                self.streamer.close()
            self._write_state()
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
        config = ConfigStore(Path(args.config_db))
        try:
            cam = config.camera(args.camera)
            if cam:
                source = cam.source(0, host=resolve_host(cam))
        finally:
            config.close()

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
    tracker = MultiObjectTracker(high_threshold=0.35, low_threshold=0.15, min_hits=2, max_age_seconds=1.5)
    counter = MovableCrossingCounter(
        line=counting_line,
        min_hits=3,
        min_side_dwell=2,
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

    runner.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
