"""
Live IP Camera & RTSP Testing Harness for AnimeshaAI.
Enables testing live RTSP camera streams, virtual lines, and tracking
with complete isolation from production database and Stock2Track ERP sync.
"""

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

import time
import logging
import threading
from typing import Optional, Dict, Any, List
import cv2
import numpy as np

from ai.model_registry import ModelRegistry
from ai.base import BoundingBox
from tracking.tracker_registry import TrackerRegistry
from geometry.virtual_line import VirtualLine
from geometry.crossing_engine import DirectionalCountingEngine

log = logging.getLogger("animesha.test_camera")


class TestCameraSession:
    """Manages an isolated live RTSP camera test session."""

    def __init__(self, rtsp_url: str,
                 model_id: str = "yolox_s_coco",
                 tracker_id: str = "hungarian_velocity",
                 confidence_threshold: float = 0.25,
                 virtual_line: Optional[VirtualLine] = None):
        self.rtsp_url = rtsp_url
        self.model_id = model_id
        self.tracker_id = tracker_id
        self.confidence_threshold = confidence_threshold
        self.line = virtual_line or VirtualLine(0.1, 0.5, 0.9, 0.5)

        self._model_reg = ModelRegistry()
        self._model_reg.set_models_dir(r"C:\Animesha\models")
        self._model_reg.ensure_standard_registered()
        self._tracker_reg = TrackerRegistry()
        self._tracker_reg.ensure_standard_registered()
        self._counting_engine = DirectionalCountingEngine(self.line)

        self.is_running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._latest_annotated_frame: Optional[np.ndarray] = None
        self.fps = 0.0
        self.total_frames = 0
        self.in_count = 0
        self.out_count = 0

    def start(self):
        with self._lock:
            if self.is_running:
                return
            self.is_running = True
            self._thread = threading.Thread(target=self._run_loop, daemon=True)
            self._thread.start()
            log.info(f"Started TestCameraSession on {self.rtsp_url}")

    def stop(self):
        with self._lock:
            self.is_running = False
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        log.info("Stopped TestCameraSession")

    def get_latest_frame_jpeg(self) -> Optional[bytes]:
        with self._lock:
            if self._latest_annotated_frame is None:
                return None
            ret, buf = cv2.imencode(".jpg", self._latest_annotated_frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            return buf.tobytes() if ret else None

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "rtsp_url": self.rtsp_url,
                "is_running": self.is_running,
                "model_id": self.model_id,
                "tracker_id": self.tracker_id,
                "fps": round(self.fps, 1),
                "total_frames": self.total_frames,
                "in_count": self._counting_engine.in_count,
                "out_count": self._counting_engine.out_count,
                "total_count": self._counting_engine.total_count
            }

    def _run_loop(self):
        cap = cv2.VideoCapture(self.rtsp_url)
        if not cap.isOpened():
            log.error(f"Cannot open RTSP stream: {self.rtsp_url}")
            self.is_running = False
            return

        detector = self._model_reg.get_provider(self.model_id)
        tracker = self._tracker_reg.get_tracker(self.tracker_id)
        tracker.reset()

        frame_times = []
        t_last = time.perf_counter()

        while self.is_running:
            ret, frame = cap.read()
            if not ret:
                time.sleep(0.05)
                continue

            t_curr = time.perf_counter()
            dt = t_curr - t_last
            t_last = t_curr
            frame_times.append(dt)
            if len(frame_times) > 30:
                frame_times.pop(0)
            self.fps = 1.0 / (sum(frame_times) / len(frame_times)) if frame_times else 0.0

            # 1. Detection
            inf = detector.detect(frame, confidence_threshold=self.confidence_threshold)

            # 2. Tracking
            tracks = tracker.update(inf.detections, timestamp=t_curr)

            # 3. Crossing
            crossings = self._counting_engine.update(tracks, timestamp=t_curr,
                                                    frame_width=frame.shape[1], frame_height=frame.shape[0])

            # 4. Draw annotations for live debug view
            annotated = frame.copy()
            h, w = frame.shape[:2]
            
            # Virtual Line
            lx1, ly1 = int(self.line.x1 * w), int(self.line.y1 * h)
            lx2, ly2 = int(self.line.x2 * w), int(self.line.y2 * h)
            cv2.line(annotated, (lx1, ly1), (lx2, ly2), (0, 165, 255), 2)

            # Tracks
            for t in tracks:
                px1, py1, px2, py2 = t.box.to_pixel(w, h)
                cv2.rectangle(annotated, (px1, py1), (px2, py2), (255, 128, 0), 2)
                lbl = f"#{t.track_id} {t.class_name} ({t.confidence:.2f})"
                cv2.putText(annotated, lbl, (px1, max(15, py1 - 5)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 128, 0), 2)

            with self._lock:
                self._latest_annotated_frame = annotated
                self.total_frames += 1

            time.sleep(0.01)

        cap.release()
