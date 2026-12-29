"""
Sequential Benchmark & Experiment Runner for AnimeshaAI.
Executes test video runs with immutable snapshot persistence,
sequential execution queue, and progress tracking.
"""

import time
import json
import logging
from typing import Dict, Any, Optional, Callable
import cv2
import numpy as np

from ai.model_registry import ModelRegistry
from ai.base import BoundingBox
from tracking.tracker_registry import TrackerRegistry
from geometry.virtual_line import VirtualLine
from geometry.crossing_engine import DirectionalCountingEngine
from .db import BenchmarkDatabase

log = logging.getLogger("animesha.benchmarking.runner")


class BenchmarkRunner:
    """Executes benchmark video runs sequentially to ensure consistent performance."""

    def __init__(self, db: BenchmarkDatabase, model_reg: ModelRegistry, tracker_reg: TrackerRegistry):
        self.db = db
        self.model_reg = model_reg
        self.tracker_reg = tracker_reg

    def run_benchmark(self, run_id: str, video_id: str,
                      model_id: str, tracker_id: str,
                      confidence_threshold: float = 0.25,
                      roi: Optional[BoundingBox] = None,
                      virtual_line_coords: Optional[Dict[str, Any]] = None,
                      containment_filter_enabled: bool = False,
                      class_masking_enabled: bool = False,
                      allowed_classes: Optional[list] = None,
                      stationary_suppression_enabled: bool = True,
                      detection_method: str = "ai",
                      experiment_id: Optional[str] = None,
                      max_frames: Optional[int] = None,
                      progress_callback: Optional[Callable[[int, int, float], None]] = None) -> Dict[str, Any]:
        """
        Executes a complete benchmark run on a test video and persists immutable snapshots.
        """
        v_meta = self.db.get_video(video_id)
        if not v_meta:
            raise ValueError(f"Video {video_id} not found in database!")

        video_path = v_meta["file_path"]
        
        # 1. Build immutable config snapshot
        vl_data = virtual_line_coords or {"p1": [0.1, 0.5], "p2": [0.9, 0.5], "margin": 0.05}
        roi_data = {"x1": roi.x1, "y1": roi.y1, "x2": roi.x2, "y2": roi.y2} if roi else None
        
        eff_method = (detection_method or "ai").strip().lower()
        if str(model_id or "").strip().lower() in ("conveyor_motion_assisted", "bright_belt_motion"):
            eff_method = "motion"

        config_snapshot = {
            "run_id": run_id,
            "video_id": video_id,
            "video_sha256": v_meta["sha256"],
            "model_id": model_id,
            "tracker_id": tracker_id,
            "detection_method": eff_method,
            "confidence_threshold": confidence_threshold,
            "roi": roi_data,
            "virtual_line": vl_data,
            "containment_filter_enabled": containment_filter_enabled,
            "class_masking_enabled": class_masking_enabled,
            "allowed_classes": allowed_classes,
            "stationary_suppression_enabled": stationary_suppression_enabled,
            "max_frames": max_frames,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ")
        }

        # Persist run entry in QUEUED/RUNNING state
        self.db.create_run(run_id, video_id, model_id, tracker_id, config_snapshot, experiment_id)
        self.db.update_run_status(run_id, "RUNNING")

        try:
            # 2. Instantiate pipeline components
            if eff_method == "motion":
                from ai.motion_detector import ConveyorMotionDetector
                detector = ConveyorMotionDetector()
            elif eff_method == "hybrid":
                from ai.hybrid_detector import HybridConveyorDetector
                from ai.motion_detector import ConveyorMotionDetector
                detector = HybridConveyorDetector(
                    ai_detector=self.model_reg.get_provider(model_id),
                    motion_detector=ConveyorMotionDetector(),
                )
            else:
                detector = self.model_reg.get_provider(model_id)
            tracker = self.tracker_reg.get_tracker(tracker_id)
            tracker.reset()

            line = VirtualLine(
                x1=vl_data["p1"][0], y1=vl_data["p1"][1],
                x2=vl_data["p2"][0], y2=vl_data["p2"][1],
                margin_norm=vl_data.get("margin", 0.05)
            )
            counting_engine = DirectionalCountingEngine(
                line=line,
                stationary_suppression_enabled=stationary_suppression_enabled
            )

            # 3. Process video frames
            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened():
                raise RuntimeError(f"Failed to open video file: {video_path}")

            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            fps = float(cap.get(cv2.CAP_PROP_FPS)) or 25.0
            
            frame_idx = 0
            t_start = time.perf_counter()
            inference_times = []

            while True:
                if max_frames is not None and frame_idx >= max_frames:
                    break
                ret, frame = cap.read()
                if not ret:
                    break

                video_ts = frame_idx / fps
                
                # Model Inference
                inf_res = detector.detect(
                    frame,
                    confidence_threshold=confidence_threshold,
                    roi=roi,
                    containment_filter_enabled=containment_filter_enabled,
                    class_masking_enabled=class_masking_enabled,
                    allowed_classes=allowed_classes
                )
                inference_times.append(inf_res.inference_time_ms)

                # Tracker Update
                active_tracks = tracker.update(inf_res.detections, timestamp=video_ts)

                # Directional Crossing Update
                new_crossings = counting_engine.update(active_tracks, timestamp=video_ts,
                                                      frame_width=frame.shape[1], frame_height=frame.shape[0])

                # Record crossing events
                for evt in new_crossings:
                    self.db.record_crossing_event(
                        event_id=f"{run_id}_{evt.event_id}",
                        run_id=run_id,
                        track_id=evt.track_id,
                        timestamp_sec=evt.timestamp,
                        frame_num=frame_idx,
                        direction=evt.direction,
                        class_name=evt.class_name,
                        confidence=evt.confidence,
                        bbox=evt.box
                    )

                frame_idx += 1
                if progress_callback and frame_idx % 20 == 0:
                    progress_callback(frame_idx, total_frames, frame_idx / total_frames)

            cap.release()
            t_end = time.perf_counter()
            exec_duration = t_end - t_start
            actual_fps = frame_idx / exec_duration if exec_duration > 0 else 0.0
            avg_latency = float(np.mean(inference_times)) if inference_times else 0.0

            # 4. Compute Metrics against Ground Truth
            gt = self.db.get_ground_truth(video_id)
            expected_count = gt["expected_total_count"] if gt else None
            predicted_count = counting_engine.total_count
            count_error = (predicted_count - expected_count) if expected_count is not None else None
            
            acc_pct = None
            if expected_count is not None:
                acc_pct = max(0.0, 100.0 - (abs(count_error) / expected_count * 100.0)) if expected_count > 0 else (100.0 if predicted_count == 0 else 0.0)

            # Update DB with metrics
            self.db.update_run_status(
                run_id=run_id,
                status="COMPLETED",
                execution_time_sec=round(exec_duration, 2),
                avg_fps=round(actual_fps, 1),
                avg_latency_ms=round(avg_latency, 1)
            )

            self.db.save_run_metrics(
                metric_id=f"metric_{run_id}",
                run_id=run_id,
                tp=None, fp=None, fn=None,
                precision=None, recall=None, f1=None,
                total_tracks=counting_engine.total_count,
                id_switches=0,
                expected_count=expected_count,
                predicted_count=predicted_count,
                count_error=count_error,
                count_acc_pct=acc_pct
            )

            return {
                "run_id": run_id,
                "status": "COMPLETED",
                "total_frames_processed": frame_idx,
                "execution_time_sec": round(exec_duration, 2),
                "avg_fps": round(actual_fps, 1),
                "expected_count": expected_count,
                "predicted_count": predicted_count,
                "count_error": count_error,
                "count_accuracy_pct": acc_pct
            }

        except Exception as e:
            log.error(f"Benchmark run {run_id} failed: {e}")
            self.db.update_run_status(run_id, "FAILED", error_message=str(e))
            raise e
