"""Video upload and background conveyor-counting processor for Deliveries.

Enables uploading recorded conveyor-belt video clips (.mp4, .avi, .mov, etc.)
and processing them through either:
  1. Live Build (Production conveyor engine using ItemStage, Bright/Goods detector, LookModel)
  2. Test Build (AI neural detection engine using YOLO-World / YOLOX, MultiObjectTracker, MovableCrossingCounter)

Both builds record their counted items into data/belt_items.db under the delivery
reference, enabling immediate review in the Deliveries UI with item-by-item logs,
visual contact grids, and category breakdowns.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import sqlite3
import threading
import time
import uuid
import copy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from . import evidence as media_store
from typing import Any

import cv2
import numpy as np

from .video_pipeline_utils import (
    VideoTimestampClock,
    compute_counting_summary,
    resolve_roi_and_line,
)

log = logging.getLogger("video_processor")

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
MODELS_DIR = ROOT_DIR / "models"
UPLOADS_DIR = DATA_DIR / "uploads" / "videos"
BELT_DB_PATH = DATA_DIR / "belt_items.db"
BELT_PICTURES_DIR = DATA_DIR / "belt_items"
JOBS_STORE_PATH = DATA_DIR / "video_jobs.json"


def _build_diagnostic_message(job: VideoJob) -> str:
    """Return an actionable diagnostic summary when detections or crossings are zero."""
    if job.error:
        return f"Processing failed: {job.error}"
    if job.frames_decoded <= 0:
        return "Video decoding failed: no readable frames extracted."
    if job.total_crossings > 0:
        return (
            f"Pipeline healthy: {job.confirmed_tracks} confirmed track(s), "
            f"{job.total_crossings} crossing(s) (IN={job.forward_count}, OUT={job.reverse_count}, "
            f"Net={job.net_count})."
        )
    if job.raw_detections == 0 and job.motion_candidates == 0:
        return (
            f"Zero raw detections across {job.frames_processed} processed frames using model "
            f"'{job.loaded_model or job.model_id or 'default'}'. Try lowering confidence threshold "
            f"(e.g. 0.10-0.15), switching to an industrial sack model, or testing Motion Assisted / Hybrid mode."
        )
    if job.raw_detections > 0 and job.passed_class == 0 and job.rejected_reasons.get("rejected_class", 0) > 0:
        return (
            f"Blocked by class masking: {job.raw_detections} raw detection(s) rejected by allowed class filter. "
            f"Disable class masking or include the predicted classes."
        )
    if job.raw_detections > 0 and job.accepted_detections == 0:
        return (
            f"All {job.raw_detections} raw detection(s) filtered out (NMS/size/containment: "
            f"{job.rejected_reasons}). Adjust size/aspect or ROI bounds."
        )
    if job.accepted_detections > 0 and job.confirmed_tracks == 0:
        return (
            f"Tracking gap: {job.accepted_detections} accepted detection(s) failed to form confirmed tracks. "
            f"Lower tracker min_hits or check frame stride / intermittent detections."
        )
    if job.confirmed_tracks > 0 and job.total_crossings == 0:
        return (
            f"No directional line crossings: {job.confirmed_tracks} confirmed track(s) did not cross line "
            f"[{job.line}]. Verify counting line orientation intersects conveyor flow."
        )
    return "No counting events recorded."


@dataclass
class VideoJob:
    job_id: str
    video_name: str
    video_path: str
    ref: str
    build: str  # "live" | "test" | "roi_test"
    status: str = "queued"  # "queued" | "processing" | "completed" | "error"
    current_frame: int = 0
    total_frames: int = 0
    progress_percent: float = 0.0
    fps: float = 0.0
    in_count: int = 0
    out_count: int = 0
    total_count: int = 0
    categories_count: int = 0
    error: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    finished_at: str | None = None
    line: str = "0.5,0.0,0.5,1.0"
    roi: str | None = None
    roi_enabled: bool = False
    flip: bool = False
    both_ways: bool = True
    pacing: str = "realtime"
    show_directions: bool = False
    active_items_count: int = 0
    preset_id: str | None = None
    ai_config: dict[str, Any] | None = None
    loaded_model: str = ""
    model_id: str = ""
    model_version: str = ""
    detection_method: str = "ai"  # "ai" | "motion" | "hybrid"
    confidence_threshold: float | None = None
    class_masking_enabled: bool | None = None
    counting_direction: str = "both"
    counting_mode: str = "line"
    production_direction: str = "both"
    video_width: int = 0
    video_height: int = 0
    video_fps: float = 0.0
    video_duration_sec: float = 0.0
    orientation: str = ""
    decode_status: str = ""
    frames_decoded: int = 0
    frames_processed: int = 0
    raw_detections: int = 0
    passed_confidence: int = 0
    passed_class: int = 0
    passed_roi: int = 0
    accepted_detections: int = 0
    rejected_detections: int = 0
    rejected_reasons: dict[str, int] = field(default_factory=dict)
    last_raw_detections: int = 0
    last_accepted_detections: int = 0
    motion_candidates: int = 0
    validated_motion_candidates: int = 0
    fused_detections: int = 0
    confirmed_tracks: int = 0
    forward_count: int = 0
    reverse_count: int = 0
    total_crossings: int = 0
    net_count: int = 0
    unique_products: int = 0
    production_count: int = 0
    avg_latency_ms: float = 0.0
    peak_latency_ms: float = 0.0
    diagnostic_message: str = ""
    job_config: dict[str, Any] = field(default_factory=dict)
    stop_requested: threading.Event = field(default_factory=threading.Event, repr=False)
    delivery_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        has_live = (BELT_PICTURES_DIR / self.ref / "live_annotated.jpg").exists()
        live_rel = f"data/belt_items/{self.ref}/live_annotated.jpg"
        return {
            "job_id": self.job_id,
            "video_name": self.video_name,
            "ref": self.ref,
            "build": self.build,
            "preset_id": self.preset_id,
            "loaded_model": self.loaded_model,
            "model_id": self.model_id,
            "model_version": self.model_version,
            "detection_method": self.detection_method,
            "confidence_threshold": self.confidence_threshold,
            "class_masking_enabled": self.class_masking_enabled,
            "counting_direction": self.counting_direction,
            "counting_mode": self.counting_mode,
            "production_direction": self.production_direction,
            "status": self.status,
            "stopping": self.stop_requested.is_set() and self.status in ("processing", "queued"),
            "current_frame": self.current_frame,
            "total_frames": self.total_frames,
            "progress_percent": round(self.progress_percent, 1),
            "fps": round(self.fps, 1),
            "in_count": self.in_count,
            "out_count": self.out_count,
            "total_count": self.total_count,
            "forward_count": self.forward_count,
            "reverse_count": self.reverse_count,
            "total_crossings": self.total_crossings,
            "net_count": self.net_count,
            "unique_products": self.unique_products,
            "production_count": self.production_count,
            "categories_count": self.categories_count,
            "error": self.error,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "line": self.line,
            "roi": self.roi,
            "roi_enabled": self.roi_enabled,
            "flip": self.flip,
            "both_ways": self.both_ways,
            "pacing": self.pacing,
            "show_directions": self.show_directions,
            "active_items_count": self.active_items_count,
            "video_width": self.video_width,
            "video_height": self.video_height,
            "video_fps": round(self.video_fps, 2),
            "video_duration_sec": round(self.video_duration_sec, 2),
            "orientation": self.orientation,
            "decode_status": self.decode_status,
            "frames_decoded": self.frames_decoded,
            "frames_processed": self.frames_processed,
            "raw_detections": self.raw_detections,
            "passed_confidence": self.passed_confidence,
            "passed_class": self.passed_class,
            "passed_roi": self.passed_roi,
            "accepted_detections": self.accepted_detections,
            "rejected_detections": self.rejected_detections,
            "rejected_reasons": self.rejected_reasons,
            "last_raw_detections": self.last_raw_detections,
            "last_accepted_detections": self.last_accepted_detections,
            "motion_candidates": self.motion_candidates,
            "validated_motion_candidates": self.validated_motion_candidates,
            "fused_detections": self.fused_detections,
            "confirmed_tracks": self.confirmed_tracks,
            "avg_latency_ms": round(self.avg_latency_ms, 2),
            "peak_latency_ms": round(self.peak_latency_ms, 2),
            "diagnostic_message": self.diagnostic_message,
            "job_config": self.job_config,
            "live_frame_url": f"{live_rel}?t={int(time.time()*1000)}" if has_live else None,
        }


class VideoDeliveryProcessor:
    """Singleton manager for conveyor video upload and processing jobs."""

    _instance = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        BELT_PICTURES_DIR.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, VideoJob] = {}
        self.active_thread: threading.Thread | None = None
        self._load_jobs()

    def _load_jobs(self) -> None:
        """Load persisted video jobs from disk on startup."""
        try:
            if JOBS_STORE_PATH.exists():
                with open(JOBS_STORE_PATH, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                    for item in raw:
                        in_c = int(item.get("in_count", 0))
                        out_c = int(item.get("out_count", 0))
                        fwd_c = int(item.get("forward_count", in_c))
                        rev_c = int(item.get("reverse_count", out_c))
                        tot_x = int(item.get("total_crossings", fwd_c + rev_c))
                        tot_c = int(item.get("total_count", tot_x))
                        job = VideoJob(
                            job_id=item["job_id"],
                            video_name=item.get("video_name", ""),
                            video_path=item.get("video_path", ""),
                            ref=item.get("ref", ""),
                            build=item.get("build", "live"),
                            status=item.get("status", "queued"),
                            current_frame=item.get("current_frame", 0),
                            total_frames=item.get("total_frames", 0),
                            progress_percent=item.get("progress_percent", 0.0),
                            fps=item.get("fps", 0.0),
                            in_count=in_c,
                            out_count=out_c,
                            total_count=tot_c,
                            categories_count=item.get("categories_count", 0),
                            error=item.get("error"),
                            created_at=item.get("created_at", ""),
                            finished_at=item.get("finished_at"),
                            line=item.get("line", "0.5,0.0,0.5,1.0"),
                            roi=item.get("roi"),
                            roi_enabled=bool(item.get("roi_enabled", False)),
                            flip=bool(item.get("flip", False)),
                            both_ways=bool(item.get("both_ways", True)),
                            pacing=item.get("pacing", "realtime"),
                            show_directions=bool(item.get("show_directions", False)),
                            active_items_count=int(item.get("active_items_count", 0)),
                            preset_id=item.get("preset_id"),
                            loaded_model=item.get("loaded_model", ""),
                            model_id=item.get("model_id", ""),
                            model_version=item.get("model_version", ""),
                            detection_method=item.get("detection_method", "ai"),
                            confidence_threshold=item.get("confidence_threshold"),
                            class_masking_enabled=item.get("class_masking_enabled"),
                            counting_direction=item.get("counting_direction", "both"),
                            counting_mode=item.get("counting_mode", "line"),
                            production_direction=item.get("production_direction", "both"),
                            video_width=int(item.get("video_width", 0)),
                            video_height=int(item.get("video_height", 0)),
                            video_fps=float(item.get("video_fps", 0.0)),
                            video_duration_sec=float(item.get("video_duration_sec", 0.0)),
                            orientation=item.get("orientation", ""),
                            decode_status=item.get("decode_status", ""),
                            frames_decoded=int(item.get("frames_decoded", 0)),
                            frames_processed=int(item.get("frames_processed", 0)),
                            raw_detections=int(item.get("raw_detections", 0)),
                            passed_confidence=int(item.get("passed_confidence", 0)),
                            passed_class=int(item.get("passed_class", 0)),
                            passed_roi=int(item.get("passed_roi", 0)),
                            accepted_detections=int(item.get("accepted_detections", 0)),
                            rejected_detections=int(item.get("rejected_detections", 0)),
                            rejected_reasons=dict(item.get("rejected_reasons") or {}),
                            last_raw_detections=int(item.get("last_raw_detections", 0)),
                            last_accepted_detections=int(item.get("last_accepted_detections", 0)),
                            motion_candidates=int(item.get("motion_candidates", 0)),
                            validated_motion_candidates=int(item.get("validated_motion_candidates", 0)),
                            fused_detections=int(item.get("fused_detections", 0)),
                            confirmed_tracks=int(item.get("confirmed_tracks", 0)),
                            forward_count=fwd_c,
                            reverse_count=rev_c,
                            total_crossings=tot_x,
                            net_count=int(item.get("net_count", fwd_c - rev_c)),
                            unique_products=int(item.get("unique_products", tot_x)),
                            production_count=int(item.get("production_count", tot_c)),
                            avg_latency_ms=float(item.get("avg_latency_ms", 0.0)),
                            peak_latency_ms=float(item.get("peak_latency_ms", 0.0)),
                            diagnostic_message=item.get("diagnostic_message", ""),
                            job_config=dict(item.get("job_config") or {}),
                        )
                        # If a job was left in "processing" state when server died/restarted, mark as error
                        if job.status in ("processing", "queued"):
                            job.status = "error"
                            job.error = "Interrupted by server restart"
                        self.jobs[job.job_id] = job
        except Exception as e:
            log.warning(f"Could not load jobs store: {e}")

    def _save_jobs(self) -> None:
        """Persist jobs cache to disk."""
        try:
            JOBS_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
            sorted_jobs = sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)[:50]
            with open(JOBS_STORE_PATH, "w", encoding="utf-8") as f:
                json.dump([j.to_dict() for j in sorted_jobs], f, indent=2)
        except Exception as e:
            log.warning(f"Could not save jobs store: {e}")

    def get_active_or_latest_job(self) -> dict[str, Any] | None:
        """Return the currently processing job, or the most recent job."""
        with self._lock:
            for job in self.jobs.values():
                if job.status in ("processing", "queued"):
                    return job.to_dict()
            if self.jobs:
                sorted_jobs = sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)
                return sorted_jobs[0].to_dict()
            return None

    @classmethod
    def instance(cls) -> VideoDeliveryProcessor:
        with cls._lock:
            if cls._instance is None:
                cls._instance = VideoDeliveryProcessor()
            return cls._instance

    def list_uploaded_videos(self) -> list[dict[str, Any]]:
        """List previously uploaded video files available for re-processing."""
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        videos = []
        for p in sorted(UPLOADS_DIR.glob("*.*"), key=os.path.getmtime, reverse=True):
            if p.suffix.lower() in (".mp4", ".avi", ".mkv", ".mov", ".webm", ".m4v"):
                try:
                    stat = p.stat()
                    videos.append({
                        "name": p.name,
                        "path": str(p),
                        "size_mb": round(stat.st_size / (1024 * 1024), 2),
                        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                    })
                except Exception:
                    pass
        return videos

    def request_stop(self, job_id: str) -> dict:
        with self._lock:
            job = self.jobs.get(job_id)
            if not job:
                raise ValueError("Video job not found. Refresh and try again.")
            if job.status in ("queued", "processing"):
                job.stop_requested.set()
            return {"status": job.status, "job_id": job_id}

    def active_videos(self):
        with self._lock:
            return [dict(job_id=j.job_id, ref=j.ref, percent=round(j.progress_percent, 1),
                         stopping=j.stop_requested.is_set())
                    for j in self.jobs.values() if j.status in ("queued", "processing")]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self.jobs.get(job_id)
            return job.to_dict() if job else None

    def list_recent_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            sorted_jobs = sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)
            return [j.to_dict() for j in sorted_jobs[:limit]]

    def create_and_start_job(
        self,
        video_path: Path | str,
        ref: str,
        build: str = "live",
        line: str = "0.5,0.0,0.5,1.0",
        flip: bool = False,
        both_ways: bool = True,
        pacing: str = "realtime",
        show_directions: bool = False,
        preset_id: str | None = None,
        ai_config: dict[str, Any] | None = None,
        roi: str | None = None,
        roi_enabled: bool | None = None,
        detection_method: str | None = None,
        confidence_threshold: float | None = None,
        class_masking_enabled: bool | None = None,
        model_id: str | None = None,
        counting_direction: str | None = None,
        counting_mode: str | None = None,
        frame_stride: int | None = None,
    ) -> VideoJob:
        vpath = Path(video_path)
        if not vpath.exists():
            raise FileNotFoundError(f"Video file does not exist: {vpath}")

        # Resolve unified AI configuration when preset_id is passed
        resolved_cfg = copy.deepcopy(ai_config) if ai_config is not None else None
        if resolved_cfg is None and preset_id:
            try:
                from .config_store import ConfigStore
                from .camera_ai_config import BUILTIN_PRESETS
                cs = ConfigStore(DATA_DIR / "config.db")
                presets = {p["preset_id"]: p["config"] for p in cs.list_ai_presets()}
                cs.close()
                if preset_id in presets:
                    resolved_cfg = copy.deepcopy(presets[preset_id])
                elif preset_id in BUILTIN_PRESETS:
                    resolved_cfg = copy.deepcopy(BUILTIN_PRESETS[preset_id]["config"])
            except Exception:
                pass

        # Apply explicit per-job overrides onto resolved_cfg cleanly without mutating stored presets
        has_explicit_ai_override = any(
            v is not None for v in (confidence_threshold, class_masking_enabled, model_id, detection_method)
        )
        req_method = (detection_method or "").strip().lower()
        if resolved_cfg is None and has_explicit_ai_override:
            try:
                from .camera_ai_config import BUILTIN_PRESETS
                if req_method == "motion":
                    fallback_pid = "conveyor_motion_assisted"
                elif req_method == "hybrid":
                    fallback_pid = "conveyor_hybrid_experimental"
                else:
                    fallback_pid = "conveyor_standard_neural"
                resolved_cfg = copy.deepcopy(BUILTIN_PRESETS[fallback_pid]["config"])
            except Exception:
                resolved_cfg = None

        if resolved_cfg is not None:
            if req_method in ("ai", "motion", "hybrid"):
                resolved_cfg.setdefault("detection", {})["detection_method"] = req_method
                if req_method == "motion" and not preset_id and not model_id:
                    resolved_cfg.setdefault("model", {})["model_id"] = "conveyor_motion_assisted"
                    resolved_cfg["model"]["file_name"] = "conveyor_motion_detector"
            if model_id:
                resolved_cfg.setdefault("model", {})["model_id"] = str(model_id).strip()
                resolved_cfg["model"].pop("file_name", None)
            if frame_stride is not None and int(frame_stride) >= 1:
                resolved_cfg.setdefault("model", {})["frame_stride"] = int(frame_stride)
            if confidence_threshold is not None:
                resolved_cfg.setdefault("detection", {})["confidence_threshold"] = float(confidence_threshold)
            if class_masking_enabled is not None:
                resolved_cfg.setdefault("detection", {})["class_masking_enabled"] = bool(class_masking_enabled)
            if roi_enabled is not None:
                resolved_cfg.setdefault("roi", {})["enabled"] = bool(roi_enabled)
            if roi:
                try:
                    rp = [float(x.strip()) for x in str(roi).split(",")]
                    if len(rp) == 4:
                        resolved_cfg.setdefault("roi", {})["bounds"] = rp
                        if roi_enabled is None:
                            resolved_cfg["roi"]["enabled"] = True
                except Exception:
                    pass
            if counting_direction:
                resolved_cfg.setdefault("counting", {})["direction"] = str(counting_direction).lower()
            if counting_mode and str(counting_mode).strip().lower() in ("line", "roi_zone"):
                resolved_cfg.setdefault("counting", {})["mode"] = str(counting_mode).strip().lower()

        eff_method = (detection_method or "").strip().lower()
        if not eff_method:
            if resolved_cfg is not None:
                cfg_det_m = (resolved_cfg.get("detection", {}).get("detection_method") or "").strip().lower()
                mot_m = (resolved_cfg.get("motion", {}).get("mode") or "off").lower()
                mod_m = (resolved_cfg.get("model", {}).get("model_id") or "").lower()
                if cfg_det_m in ("ai", "motion", "hybrid"):
                    eff_method = cfg_det_m
                elif mot_m in ("bright_belt", "conveyor_motion") or mod_m in ("bright_belt_motion", "conveyor_motion_assisted"):
                    eff_method = "motion"
                elif mot_m in ("hybrid", "mog2_assist"):
                    eff_method = "hybrid"
                else:
                    eff_method = "ai"
            elif build.lower() == "live":
                eff_method = "motion"
            else:
                eff_method = "ai"

        eff_roi_enabled = bool(roi_enabled) if roi_enabled is not None else (
            bool((resolved_cfg or {}).get("roi", {}).get("enabled", False)) if not roi else True
        )
        eff_dir = (counting_direction or (resolved_cfg or {}).get("counting", {}).get("direction") or ("both" if both_ways else "in")).lower()
        eff_cnt_mode = (counting_mode or (resolved_cfg or {}).get("counting", {}).get("mode") or ("roi_zone" if (build.lower() == "roi_test" and (roi_enabled or roi)) else "line")).strip().lower()

        # Ensure unique job id
        job_id = f"job-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        safe_ref = (ref or f"VIDEO-{vpath.stem}-{datetime.now():%Y%m%d-%H%M%S}").strip().replace(" ", "_")

        job = VideoJob(
            job_id=job_id,
            video_name=vpath.name,
            video_path=str(vpath),
            ref=safe_ref,
            build=build.lower(),
            line=line,
            roi=roi,
            roi_enabled=eff_roi_enabled,
            flip=flip,
            both_ways=both_ways,
            pacing=pacing.lower(),
            show_directions=show_directions,
            preset_id=preset_id,
            ai_config=resolved_cfg,
            detection_method=eff_method,
            confidence_threshold=confidence_threshold,
            class_masking_enabled=class_masking_enabled,
            model_id=str(model_id or (resolved_cfg or {}).get("model", {}).get("model_id") or ""),
            counting_direction=eff_dir,
            counting_mode=eff_cnt_mode,
            production_direction=eff_dir if eff_dir in ("in", "out") else "in",
            job_config={
                "build": build.lower(),
                "preset_id": preset_id,
                "detection_method": eff_method,
                "line": line,
                "roi": roi,
                "roi_enabled": eff_roi_enabled,
                "flip": flip,
                "counting_direction": eff_dir,
                "confidence_threshold": confidence_threshold,
                "class_masking_enabled": class_masking_enabled,
                "model_id": str(model_id or (resolved_cfg or {}).get("model", {}).get("model_id") or ""),
            },
        )

        with self._lock:
            if any(j.ref == job.ref and j.status in ("queued", "processing") for j in self.jobs.values()):
                raise ValueError("This delivery is already processing a video.")
            self.jobs[job_id] = job
            self._save_jobs()

        worker = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        worker.start()
        return job

    def _run_job(self, job: VideoJob) -> None:
        """Background worker executing the chosen pipeline on the video."""
        job.status = "processing"
        log.info(
            f"Starting video processing job {job.job_id} on {job.video_name} "
            f"(Build: {job.build}, Method: {job.detection_method}, Preset: {job.preset_id})"
        )
        self._save_jobs()

        cap = cv2.VideoCapture(job.video_path)
        if not cap.isOpened():
            job.status = "error"
            job.decode_status = "failed"
            job.error = f"OpenCV could not open video: {job.video_name}"
            job.diagnostic_message = job.error
            log.error(job.error)
            self._save_jobs()
            return

        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        video_fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
        if video_fps <= 0 or not math.isfinite(video_fps):
            video_fps = 25.0
        vw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        vh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        job.total_frames = max(1, total_frames)
        job.video_width = vw
        job.video_height = vh
        job.video_fps = video_fps
        job.video_duration_sec = (total_frames / video_fps) if total_frames > 0 else 0.0
        job.orientation = "Portrait" if vh > vw else "Landscape"
        job.decode_status = "ok"

        try:
            if job.ai_config is not None:
                mot_mode = (job.ai_config.get("motion", {}).get("mode") or "off").lower()
                mod_id = (job.ai_config.get("model", {}).get("model_id") or "").lower()
                if mot_mode == "bright_belt" or mod_id == "bright_belt_motion":
                    job.loaded_model = "bright_belt_motion"
                    self._process_live_build(cap, job, video_fps)
                else:
                    self._process_unified_ai_config(cap, job, video_fps)
            elif job.detection_method in ("motion", "hybrid"):
                from .camera_ai_config import BUILTIN_PRESETS
                pid_map = {"motion": "conveyor_motion_assisted", "hybrid": "conveyor_hybrid_experimental"}
                job.ai_config = copy.deepcopy(BUILTIN_PRESETS[pid_map[job.detection_method]]["config"])
                self._process_unified_ai_config(cap, job, video_fps)
            elif job.build == "live":
                self._process_live_build(cap, job, video_fps)
            elif job.build in ("roi_test", "roi-test", "roi"):
                self._process_roi_test_build(cap, job, video_fps)
            else:
                self._process_test_build(cap, job, video_fps)

            if job.stop_requested.is_set():
                job.status = "stopped"
                job.finished_at = datetime.now().isoformat(timespec="seconds")
                job.diagnostic_message = "Stopped by operator. Counts already recorded were saved."
                return
            self._generate_stitched_sheet(job.ref)
            job.status = "completed"
            job.progress_percent = 100.0
            job.finished_at = datetime.now().isoformat(timespec="seconds")
            if not job.diagnostic_message:
                job.diagnostic_message = _build_diagnostic_message(job)
            log.info(
                f"Video job {job.job_id} completed: {job.total_crossings} crossings "
                f"(IN={job.forward_count}, OUT={job.reverse_count}, Net={job.net_count}) into {job.ref}"
            )

        except Exception as e:
            job.status = "error"
            job.error = str(e)
            job.diagnostic_message = _build_diagnostic_message(job)
            job.finished_at = datetime.now().isoformat(timespec="seconds")
            log.exception(f"Error during video processing job {job.job_id}: {e}")
        finally:
            cap.release()
            self._save_jobs()
            # An error may have skipped normal cleanup. Never close a camera's
            # delivery just because it has the same display name as this video.
            if job.status == "error" and job.delivery_id is not None:
                self._close_failed_delivery(job.delivery_id)

    @staticmethod
    def _close_failed_delivery(delivery_id):
        try:
            from contextlib import closing
            with closing(sqlite3.connect(BELT_DB_PATH)) as db, db:
                db.execute("UPDATE deliveries SET ended=? WHERE id=? AND ended IS NULL",
                           (datetime.now().isoformat(timespec="seconds"), delivery_id))
        except sqlite3.Error:
            log.exception("Could not close video delivery %s", delivery_id)

    # --------------------------------------------------------------------------
    # Unified Config-Driven AI Pipeline (Camera / Preset Execution)
    # --------------------------------------------------------------------------

    def _process_unified_ai_config(self, cap: cv2.VideoCapture, job: VideoJob, video_fps: float) -> None:
        from .ai.base import BoundingBox
        from .ai.model_registry import ModelRegistry
        from .camera_ai_config import validate_ai_config
        from .geometry.crossing_engine import DirectionalCountingEngine
        from .geometry.virtual_line import VirtualLine
        from .item_groups import GroupStore
        from .item_fingerprint import LookModel, fingerprint
        from .tracking.tracker_registry import TrackerRegistry

        mreg = ModelRegistry()
        mreg.set_models_dir(str(MODELS_DIR))
        mreg.ensure_standard_registered()
        mreg.discover_models_dir()
        treg = TrackerRegistry()
        treg.ensure_standard_registered()

        val = validate_ai_config(job.ai_config or {}, model_reg=mreg, tracker_reg=treg)
        if not val["ok"]:
            raise RuntimeError("Invalid AI configuration: " + "; ".join(val["errors"]))
        cfg = val["config"]
        mod_cfg = cfg["model"]
        det_cfg = cfg["detection"]
        trk_cfg = cfg["tracking"]
        cnt_cfg = cfg["counting"]
        roi_cfg = cfg["roi"]

        eff_method = (job.detection_method or det_cfg.get("detection_method") or "ai").strip().lower()
        printed = eff_method == "motion" and mod_cfg["model_id"] == "conveyor_printed_sacks"
        if printed:
            from .ai.printed_sacks import PrintedSackDetector
            detector = PrintedSackDetector()
            job.loaded_model = "printed_sacks"
            job.model_id = mod_cfg["model_id"]
        elif eff_method == "motion":
            from .ai.motion_detector import ConveyorMotionDetector
            detector = ConveyorMotionDetector(work_width=int(mod_cfg.get("input_size") or 420))
            job.loaded_model = "conveyor_motion_detector"
            job.model_id = "conveyor_motion_assisted"
        elif eff_method == "hybrid":
            from .ai.hybrid_detector import HybridConveyorDetector
            from .ai.motion_detector import ConveyorMotionDetector
            ai_prov = mreg.get_provider(mod_cfg["model_id"], input_size=int(mod_cfg.get("input_size") or 640))
            detector = HybridConveyorDetector(ai_detector=ai_prov, motion_detector=ConveyorMotionDetector())
            job.loaded_model = f"hybrid:{mod_cfg['file_name'] or mod_cfg['model_id']}"
            job.model_id = mod_cfg["model_id"]
        else:
            detector = mreg.get_provider(mod_cfg["model_id"], input_size=int(mod_cfg.get("input_size") or 640))
            job.loaded_model = mod_cfg["file_name"] or mod_cfg["model_id"]
            job.model_id = mod_cfg["model_id"]
        tracker = treg.get_tracker(trk_cfg["tracker_id"])
        if hasattr(tracker, "reset"):
            tracker.reset()

        for attr in ("high_threshold", "low_threshold", "iou_gate", "max_age_seconds"):
            if hasattr(tracker, attr) and attr in trk_cfg:
                setattr(tracker, attr, float(trk_cfg[attr]))
        conf_floor_val = float(det_cfg.get("confidence_threshold", 0.25))
        if hasattr(tracker, "high_threshold"):
            tracker.high_threshold = min(float(tracker.high_threshold), conf_floor_val)
        if hasattr(tracker, "low_threshold"):
            tracker.low_threshold = min(float(tracker.low_threshold), conf_floor_val * 0.6)
        if "min_hits" in trk_cfg:
            if hasattr(tracker, "min_hits"):
                setattr(tracker, "min_hits", int(trk_cfg["min_hits"]))
            if hasattr(tracker, "min_hits_to_confirm"):
                setattr(tracker, "min_hits_to_confirm", int(trk_cfg["min_hits"]))
        if hasattr(tracker, "class_aware") and "class_aware" in trk_cfg:
            setattr(tracker, "class_aware", bool(trk_cfg["class_aware"]))

        # Resolve independent ROI and counting line (never overwrite vertical/diagonal user lines)
        legacy_2d = job.build in ("roi_test", "roi-test", "roi") and not job.roi
        roi_tuple, (p1, p2), _ = resolve_roi_and_line(
            job.line,
            roi_raw=job.roi,
            roi_enabled=job.roi_enabled if job.roi else None,
            ai_config=cfg,
            flip=job.flip,
            legacy_roi_mode=legacy_2d,
        )
        roi_box = BoundingBox(*roi_tuple) if roi_tuple else None
        job.roi_enabled = roi_box is not None
        if roi_tuple:
            job.roi = f"{roi_tuple[0]:.4f},{roi_tuple[1]:.4f},{roi_tuple[2]:.4f},{roi_tuple[3]:.4f}"

        eff_cnt_mode = (getattr(job, "counting_mode", None) or cnt_cfg.get("mode") or "line").strip().lower()
        vl = VirtualLine(float(p1[0]), float(p1[1]), float(p2[0]), float(p2[1]), margin_norm=0.025)
        counting_engine = DirectionalCountingEngine(
            line=vl,
            settle_hits=4 if printed else 1,
            stationary_suppression_enabled=bool(trk_cfg.get("stationary_suppression_enabled", True)),
            min_displacement_norm=float(trk_cfg.get("min_displacement_norm", 0.03)),
            min_hits_before_crossing=int(cnt_cfg.get("min_hits_before_crossing", 2 if eff_cnt_mode == "roi_zone" else 3)),
        )

        look_model = None
        try:
            look_model = LookModel(MODELS_DIR)
        except Exception:
            pass

        store = GroupStore(BELT_DB_PATH)
        delivery_id, _ = store.start_delivery(job.ref, f"unified-{mod_cfg['model_id']}", None)
        job.delivery_id = delivery_id
        picture_dir = BELT_PICTURES_DIR / job.ref
        picture_dir.mkdir(parents=True, exist_ok=True)

        frame_idx = 0
        t0 = time.time()
        last_progress_update = 0.0
        last_live_update = 0.0
        last_save = 0.0
        stride = max(1, int(mod_cfg.get("frame_stride", 1)))
        if printed:
            tracker.max_lost_frames = int(trk_cfg.get("max_lost_frames", 15))
        elif hasattr(tracker, "max_lost_frames") and "max_age_seconds" in trk_cfg:
            eff_hz = max(1.0, float(video_fps) / float(stride))
            tracker.max_lost_frames = max(3, min(30, int(round(float(trk_cfg["max_age_seconds"]) * eff_hz))))
        cached_dets = []
        tracks = []
        clock = VideoTimestampClock(fps=video_fps, prefer_decoder_pts=True)
        confirmed_tids: set[int] = set()
        counted_tids: set[int] = set()
        retired_tids: set[int] = set()
        recent_crossings: list[tuple[float, str, BoundingBox]] = []
        latencies: list[float] = []
        masking_on = bool(det_cfg.get("class_masking_enabled", True)) and bool(det_cfg.get("target_classes"))
        alias_fallback = bool(det_cfg.get("conveyor_alias_fallback", False))
        job.confidence_threshold = float(det_cfg.get("confidence_threshold", 0.25))
        job.class_masking_enabled = masking_on

        try:
            while not job.stop_requested.is_set():
                frame_t0 = time.time()
                ok, frame = cap.read()
                if not ok or frame is None:
                    break

                frame_idx += 1
                job.frames_decoded = frame_idx
                video_ts = clock.next_timestamp(cap.get(cv2.CAP_PROP_POS_MSEC), frame_idx)
                fh, fw = frame.shape[:2]

                ran_inference = (frame_idx == 1 or frame_idx % stride == 0)
                if ran_inference:
                    # Feed down to tracker.low_threshold for two-stage ByteTrack association so moving sacks
                    # survive brief mid-belt confidence dips while newborn tracks still require high_threshold.
                    eff_det_conf = conf_floor_val
                    if eff_method in ("ai", "hybrid") and hasattr(tracker, "low_threshold") and hasattr(tracker, "high_threshold"):
                        eff_det_conf = min(conf_floor_val, max(0.05, float(getattr(tracker, "low_threshold", conf_floor_val))))

                    inf_res = detector.detect(
                        frame,
                        confidence_threshold=eff_det_conf,
                        roi=roi_box,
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
                        conveyor_alias_fallback=alias_fallback,
                    )
                    job.frames_processed += 1
                    lat = float(inf_res.inference_time_ms or 0.0)
                    latencies.append(lat)
                    job.peak_latency_ms = max(job.peak_latency_ms, lat)
                    job.avg_latency_ms = sum(latencies) / len(latencies)

                    cached_dets = inf_res.detections
                    if roi_box is not None and eff_method in ("ai", "hybrid"):
                        roi_w = max(0.05, roi_box.x2 - roi_box.x1)
                        roi_h = max(0.05, roi_box.y2 - roi_box.y1)
                        roi_area = roi_w * roi_h
                        if roi_area >= 0.25:
                            filtered_roi = []
                            for d_item in cached_dets:
                                bw_d = max(0.0, d_item.box.x2 - d_item.box.x1)
                                bh_d = max(0.0, d_item.box.y2 - d_item.box.y1)
                                rel_area = (bw_d * bh_d) / roi_area
                                if ((bh_d / roi_h) > 0.78 and (bw_d / roi_w) > 0.65 and d_item.confidence < 0.30) or (rel_area > 0.62 and d_item.confidence < 0.35):
                                    continue
                                filtered_roi.append(d_item)
                            cached_dets = filtered_roi
                    diag = inf_res.diagnostics or {}
                    raw_n = int(diag.get("raw_candidates", len(cached_dets)))
                    pass_conf = int(diag.get("passed_confidence", raw_n))
                    pass_cls = int(diag.get("passed_class", len(cached_dets)))
                    acc_n = len(cached_dets)
                    job.last_raw_detections = raw_n
                    job.last_accepted_detections = acc_n
                    job.raw_detections += raw_n
                    job.motion_candidates += int(diag.get("motion_raw", raw_n if eff_method == "motion" else 0))
                    job.passed_confidence += pass_conf
                    job.passed_class += pass_cls
                    job.passed_roi += acc_n
                    job.accepted_detections += acc_n
                    job.rejected_detections += max(0, raw_n - acc_n)
                    for k in ("rejected_class", "rejected_nms", "rejected_size", "rejected_containment"):
                        job.rejected_reasons[k] = job.rejected_reasons.get(k, 0) + int(diag.get(k, 0))

                    det_for_track = cached_dets
                    if det_cfg.get("exclude_people_from_counts"):
                        det_for_track = [d for d in cached_dets if d.class_name.lower() != "person"]

                    tracks = [t for t in tracker.update(det_for_track, timestamp=video_ts) if t.track_id not in retired_tids]
                    visible_tracks = [t for t in tracks if getattr(t, "time_since_update", 0) == 0]
                    job.active_items_count = len(visible_tracks)
                    for t in tracks:
                        if getattr(t, "hits", 0) >= int(trk_cfg.get("min_hits", 2)):
                            confirmed_tids.add(t.track_id)
                    job.confirmed_tracks = len(confirmed_tids)

                    if cnt_cfg.get("enabled", True):
                        if eff_cnt_mode == "roi_zone" and roi_tuple is not None:
                            crossings = counting_engine.update_roi_zone(tracks, roi_tuple, timestamp=video_ts)
                        else:
                            crossings = counting_engine.update(tracks, timestamp=video_ts, frame_width=fw, frame_height=fh)
                        recent_crossings = [(ts_c, dir_c, bx_c) for (ts_c, dir_c, bx_c) in recent_crossings if (video_ts - ts_c) <= 0.85]
                        for evt in crossings:
                            evt_box = BoundingBox(*evt.box)
                            ex_cx, ex_cy = evt.center
                            if not printed and any(
                                dir_c == evt.direction and (evt_box.iou(pb) >= 0.15 or math.hypot(ex_cx - pb.center[0], ex_cy - pb.center[1]) < 0.10)
                                for _, dir_c, pb in recent_crossings
                            ):
                                continue
                            recent_crossings.append((video_ts, evt.direction, evt_box))
                            d_low = evt.direction.lower()
                            bx1, by1, bx2, by2 = [int(round(evt.box[i] * (fw if i % 2 == 0 else fh))) for i in range(4)]
                            bx1, by1 = max(0, bx1), max(0, by1)
                            bx2, by2 = min(fw, bx2), min(fh, by2)

                            crop = frame[by1:by2, bx1:bx2] if (bx2 - bx1 >= 20 and by2 - by1 >= 20) else None
                            if crop is not None:
                                crop_fname = f"crop_{evt.track_id}_{d_low}_{int(video_ts*1000)}.jpg"
                                media_store.imwrite(str(picture_dir / crop_fname), crop, [cv2.IMWRITE_JPEG_QUALITY, 85])

                            annotated_snap = frame.copy()
                            if roi_box:
                                rx1_px, ry1_px, rx2_px, ry2_px = roi_box.to_pixel(fw, fh)
                                cv2.rectangle(annotated_snap, (rx1_px, ry1_px), (rx2_px, ry2_px), (34, 197, 94), 2)
                            cv2.line(annotated_snap, (int(vl.x1 * fw), int(vl.y1 * fh)), (int(vl.x2 * fw), int(vl.y2 * fh)), (0, 140, 255), 2)
                            cv2.rectangle(annotated_snap, (bx1, by1), (bx2, by2), (0, 200, 100), 3)
                            cv2.putText(annotated_snap, f"#{evt.track_id} {evt.class_name} | {evt.direction}", (bx1, max(by1 - 8, 16)),
                                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 200, 100), 2, cv2.LINE_AA)
                            snap_fname = f"snap_{evt.track_id}_{d_low}_{int(video_ts*1000)}.jpg"
                            media_store.imwrite(str(picture_dir / snap_fname), annotated_snap, [cv2.IMWRITE_JPEG_QUALITY, 85])
                            snap_rel = f"data/belt_items/{job.ref}/{snap_fname}"

                            fp = None
                            if look_model and crop is not None:
                                try:
                                    fp = fingerprint(crop, float((bx2 - bx1) * (by2 - by1)), look_model)
                                except Exception:
                                    fp = None

                            self._insert_test_item(
                                store, delivery_id, evt.track_id, d_low, snap_rel, fp,
                                evt.class_name, camera_id="unified-video", video_time=round(video_ts, 2)
                            )
                            counted_tids.add(evt.track_id)
                            if d_low == "in":
                                job.in_count += 1
                            else:
                                job.out_count += 1
                            summary = compute_counting_summary(
                                job.in_count, job.out_count, len(counted_tids), job.production_direction
                            )
                            job.forward_count = summary["forward_count"]
                            job.reverse_count = summary["reverse_count"]
                            job.total_crossings = summary["total_crossings"]
                            job.net_count = summary["net_count"]
                            job.unique_products = summary["unique_products"]
                            job.production_count = summary["production_count"]
                            job.total_count = summary["total_crossings"]

                        # Retire counted tracks well downstream of the counting boundary so they cannot
                        # linger and swallow subsequent sacks on the conveyor.
                        for tr_obj in list(tracks):
                            if not printed and getattr(tr_obj, "is_counted", False):
                                curr_dist = abs(vl.signed_distance(tr_obj.center[0], tr_obj.center[1]))
                                ct_ts = float(getattr(tr_obj, "counted_timestamp", None) or video_ts)
                                since_cnt = max(0.0, video_ts - ct_ts)
                                if (curr_dist >= 0.14 and since_cnt >= 0.35) or (since_cnt >= 1.2 and curr_dist >= 0.06):
                                    retired_tids.add(tr_obj.track_id)
                                    if hasattr(tracker, "_tracks"):
                                        tracker._tracks.pop(tr_obj.track_id, None)

                cur_t = time.time()
                if cur_t - last_live_update >= 0.05:
                    last_live_update = cur_t
                    ann = frame.copy()
                    if roi_box:
                        rx1_px, ry1_px, rx2_px, ry2_px = roi_box.to_pixel(fw, fh)
                        cv2.rectangle(ann, (rx1_px, ry1_px), (rx2_px, ry2_px), (34, 197, 94), 2)
                    if cnt_cfg.get("enabled", True):
                        cv2.line(ann, (int(vl.x1 * fw), int(vl.y1 * fh)), (int(vl.x2 * fw), int(vl.y2 * fh)), (0, 140, 255), 2)
                    # Draw only actively matched tracks (hide coasting lost tracks so stale motion ghosts
                    # never stack a second box over active semantic tracks).
                    active_draw = [t for t in tracks if getattr(t, "time_since_update", 0) == 0]
                    for t in active_draw:
                        bx1, by1, bx2, by2 = t.box.to_pixel(fw, fh)
                        cv2.rectangle(ann, (bx1, by1), (bx2, by2), (220, 30, 15), 2)
                        cv2.putText(ann, f"#{t.track_id} {t.class_name} {t.confidence:.2f}", (bx1, max(by1 - 6, 16)),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.48, (56, 189, 248), 2, cv2.LINE_AA)
                    hud_w, hud_h = 250, 52
                    cv2.rectangle(ann, (16, fh - hud_h - 16), (16 + hud_w, fh - 16), (24, 24, 27), -1)
                    cv2.rectangle(ann, (16, fh - hud_h - 16), (16 + hud_w, fh - 16), (0, 230, 100), 2)
                    cv2.putText(ann, f"COUNT: {job.total_count}", (30, fh - 32), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
                    top_txt = f"FRAME {frame_idx}/{job.total_frames} | RAW:{job.raw_detections} ACC:{job.accepted_detections} | {job.fps:.1f} FPS"
                    cv2.rectangle(ann, (12, 10), (min(fw - 12, 560), 38), (15, 23, 42), -1)
                    cv2.putText(ann, top_txt, (18, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (224, 242, 254), 1, cv2.LINE_AA)
                    if fw > 960:
                        scale = 960.0 / fw
                        ann = cv2.resize(ann, (960, int(fh * scale)), interpolation=cv2.INTER_AREA)
                    tmp_path = picture_dir / "live_annotated_tmp.jpg"
                    media_store.imwrite(str(tmp_path), ann, [cv2.IMWRITE_JPEG_QUALITY, 80])
                    try:
                        tmp_path.replace(picture_dir / "live_annotated.jpg")
                    except Exception:
                        pass

                if job.pacing != "max":
                    target_dt = 1.0 / max(10.0, min(30.0, video_fps))
                    if job.pacing == "fast":
                        target_dt /= 2.5
                    actual_dt = time.time() - frame_t0
                    if actual_dt < target_dt:
                        time.sleep(target_dt - actual_dt)

                cur_t = time.time()
                if cur_t - last_progress_update >= 0.25:
                    last_progress_update = cur_t
                    elapsed = max(0.001, cur_t - t0)
                    job.current_frame = frame_idx
                    job.fps = frame_idx / elapsed
                    job.progress_percent = min(99.0, (frame_idx / job.total_frames) * 100.0)
                    if cur_t - last_save >= 1.0:
                        last_save = cur_t
                        self._save_jobs()

            store.end_delivery(delivery_id)
            counts = store.counts(delivery_id)
            summary = compute_counting_summary(
                job.in_count, job.out_count, len(counted_tids), job.production_direction
            )
            job.forward_count = summary["forward_count"]
            job.reverse_count = summary["reverse_count"]
            job.total_crossings = summary["total_crossings"]
            job.net_count = summary["net_count"]
            job.unique_products = summary["unique_products"]
            job.production_count = summary["production_count"]
            job.total_count = summary["total_crossings"]
            job.categories_count = len(counts)
        finally:
            store.close()

    # --------------------------------------------------------------------------
    # Live Build (Production Conveyor Engine - item_groups)
    # --------------------------------------------------------------------------

    def _process_live_build(self, cap: cv2.VideoCapture, job: VideoJob, video_fps: float) -> None:
        from .item_groups import BrightItemDetector, CountingLine, GroupStore, ItemStage
        from .item_fingerprint import LookModel

        # Parse counting line independently from ROI
        _, (p1, p2), _ = resolve_roi_and_line(job.line, flip=job.flip, legacy_roi_mode=False)
        counting_line = CountingLine(p1, p2, band=0.08, flip=job.flip)
        store = GroupStore(BELT_DB_PATH)
        delivery_id, _ = store.start_delivery(job.ref, "video-live", None)
        job.delivery_id = delivery_id
        picture_dir = BELT_PICTURES_DIR / job.ref
        picture_dir.mkdir(parents=True, exist_ok=True)

        # Initialize detector & fingerprint model
        detector = None
        try:
            from .goods_detect import GoodsDetector
            yolox_model = MODELS_DIR / "object_detection_yolox_2022nov.onnx"
            classes_file = MODELS_DIR / "goods_classes.txt"
            if yolox_model.exists() and classes_file.exists():
                detector = GoodsDetector(MODELS_DIR, model_file=yolox_model.name, classes_file=classes_file.name, conf_floor=0.18, input_size=416)
        except Exception:
            detector = None

        if detector is None:
            detector = BrightItemDetector()

        # Learn conveyor belt motion from video opening frames
        # This isolates the moving conveyor ramp and masks out static warehouse stacks, walls, lamps, and workers!
        learner = detector if callable(getattr(detector, "learn", None)) else None
        frame_shape = None
        if learner is not None:
            log.info(f"Learning conveyor belt motion from opening frames for job {job.job_id}...")
            while not job.stop_requested.is_set():
                ok, lframe = cap.read()
                if not ok or lframe is None:
                    learner.stop_learning()
                    break
                frame_shape = lframe.shape
                if learner.learn(lframe):
                    break
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            if learner.ready:
                log.info(f"Conveyor belt learned: {learner.belt_fraction:.1%} of frame.")

        look_model = None
        try:
            look_model = LookModel(MODELS_DIR)
        except Exception:
            pass

        stage = ItemStage(
            detector=detector,
            model=look_model,
            line=counting_line,
            store=store,
            delivery_id=delivery_id,
            camera_id="video-live",
            picture_dir=picture_dir,
            both_ways=job.both_ways,
            verbose=False,
        )

        if learner is not None and learner.ready and frame_shape is not None:
            from .item_groups import _orient
            _orient(stage.line, learner, frame_shape, job.both_ways)

        frame_idx = 0
        t0 = time.time()
        clock = VideoTimestampClock(fps=video_fps, prefer_decoder_pts=True)
        last_progress_update = 0.0
        last_live_update = 0.0
        last_save = 0.0

        try:
            while not job.stop_requested.is_set():
                frame_t0 = time.time()
                ok, frame = cap.read()
                if not ok or frame is None:
                    break

                frame_idx += 1
                now = clock.next_timestamp(cap.get(cv2.CAP_PROP_POS_MSEC), frame_idx)
                job.frames_decoded = frame_idx
                job.frames_processed = frame_idx

                stage.track(frame, now)
                stage.cross(frame.shape, now)

                # Live annotated monitor frame
                cur_t = time.time()
                if cur_t - last_live_update >= 0.05:
                    last_live_update = cur_t
                    annotated_live = frame.copy()
                    fh, fw = frame.shape[:2]
                    from .draw import draw_counting_line
                    draw_counting_line(annotated_live, counting_line, show_band=True)

                    # Bottom-left Count HUD Badge
                    hud_w, hud_h = 240, 56
                    hud_x, hud_y = 20, fh - 76
                    cv2.rectangle(annotated_live, (hud_x, hud_y), (hud_x + hud_w, hud_y + hud_h), (24, 24, 27), -1)
                    cv2.rectangle(annotated_live, (hud_x, hud_y), (hud_x + hud_w, hud_y + hud_h), (0, 230, 100), 2)
                    cv2.putText(annotated_live, f"COUNT: {job.total_count}", (hud_x + 16, hud_y + 38), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (255, 255, 255), 2, cv2.LINE_AA)

                    # Top status bar
                    status_w = min(fw - 40, 520)
                    cv2.rectangle(annotated_live, (16, 12), (16 + status_w, 42), (15, 23, 42), -1)
                    cv2.rectangle(annotated_live, (16, 12), (16 + status_w, 42), (56, 189, 248), 1)
                    pct_int = int((frame_idx / max(1, job.total_frames)) * 100)
                    top_txt = f"FRAME {frame_idx}/{job.total_frames} ({pct_int}%) | IN: {job.in_count} | {job.fps:.1f} FPS"
                    cv2.putText(annotated_live, top_txt, (24, 33), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (224, 242, 254), 1, cv2.LINE_AA)

                    if fw > 960:
                        scale = 960.0 / fw
                        annotated_live = cv2.resize(annotated_live, (960, int(fh * scale)), interpolation=cv2.INTER_AREA)

                    live_path = picture_dir / "live_annotated.jpg"
                    tmp_path = picture_dir / "live_annotated_tmp.jpg"
                    media_store.imwrite(str(tmp_path), annotated_live, [cv2.IMWRITE_JPEG_QUALITY, 80])
                    try:
                        tmp_path.replace(live_path)
                    except Exception:
                        pass
                    job.active_items_count = len(getattr(stage, "items", []))

                # Pacing control
                if job.pacing != "max":
                    target_dt = 1.0 / max(10.0, min(30.0, video_fps))
                    if job.pacing == "fast":
                        target_dt /= 2.5
                    actual_dt = time.time() - frame_t0
                    if actual_dt < target_dt:
                        time.sleep(target_dt - actual_dt)

                # Update live job progress
                cur_t = time.time()
                if cur_t - last_progress_update >= 0.25:
                    last_progress_update = cur_t
                    elapsed = max(0.001, cur_t - t0)
                    job.current_frame = frame_idx
                    job.fps = frame_idx / elapsed
                    job.progress_percent = min(99.0, (frame_idx / job.total_frames) * 100.0)
                    if cur_t - last_save >= 1.0:
                        last_save = cur_t
                        self._save_jobs()

                    # Tally counts from store
                    try:
                        counts = store.counts(delivery_id)
                        job.in_count = sum(c.received for c in counts)
                        job.out_count = sum(c.returned for c in counts)
                        summary = compute_counting_summary(
                            job.in_count, job.out_count, job.in_count + job.out_count, job.production_direction
                        )
                        job.forward_count = summary["forward_count"]
                        job.reverse_count = summary["reverse_count"]
                        job.total_crossings = summary["total_crossings"]
                        job.net_count = summary["net_count"]
                        job.unique_products = summary["unique_products"]
                        job.production_count = summary["production_count"]
                        job.total_count = summary["total_crossings"]
                        job.categories_count = len(counts)
                    except Exception:
                        job.total_count = len(stage.counted)

                    if cur_t - last_save >= 1.0:
                        last_save = cur_t
                        self._save_jobs()

            # Finalize delivery
            finish_now = clock.next_timestamp(None, frame_idx + 1)
            stage.finish(finish_now)
            store.end_delivery(delivery_id)
            job.frames_decoded = frame_idx
            job.frames_processed = frame_idx

            # Link full count pictures (which have the virtual counting line drawn) to items in store
            if stage.count_pictures:
                try:
                    item_rows = store.connection.execute(
                        "SELECT id FROM items WHERE delivery_id = ? ORDER BY id ASC",
                        (delivery_id,)
                    ).fetchall()
                    for idx, row in enumerate(item_rows):
                        if idx < len(stage.count_pictures):
                            pic_path = stage.count_pictures[idx]
                            rel_path = f"data/belt_items/{job.ref}/{pic_path.name}"
                            store.connection.execute(
                                "UPDATE items SET image = ? WHERE id = ?",
                                (rel_path, row[0])
                            )
                    store.connection.commit()
                except Exception as e:
                    log.warning(f"Could not link count pictures with line in store: {e}")

            # Final count tally
            counts = store.counts(delivery_id)
            job.in_count = sum(c.received for c in counts)
            job.out_count = sum(c.returned for c in counts)
            summary = compute_counting_summary(
                job.in_count, job.out_count, job.in_count + job.out_count, job.production_direction
            )
            job.forward_count = summary["forward_count"]
            job.reverse_count = summary["reverse_count"]
            job.total_crossings = summary["total_crossings"]
            job.net_count = summary["net_count"]
            job.unique_products = summary["unique_products"]
            job.production_count = summary["production_count"]
            job.total_count = summary["total_crossings"]
            job.categories_count = len(counts)

        finally:
            store.close()

    # --------------------------------------------------------------------------
    # Conveyor Detection & Instance Suppression Helper
    # --------------------------------------------------------------------------

    @staticmethod
    def _suppress_conveyor_duplicates(dets: list[Any], rh: int = 1080, rw: int = 1920, min_area: int | None = None) -> list[Any]:
        """Ensure strictly ONE clean bounding box per physical item using resolution-relative thresholds.
        1. Resolution-relative minimum size (default ~0.25% of frame/ROI area, min 320px).
        2. Reject giant conveyor ramp boxes (> 75% of ROI height).
        3. Containment suppression (IoS >= 0.40): suppress sub-boxes.
        4. Overlap NMS (IoU >= 0.30): suppress duplicate competing candidate boxes.
        """
        eff_min_area = min_area if min_area is not None else max(320, int(rw * rh * 0.0025))
        eff_min_dim = max(16, int(min(rw, rh) * 0.04))
        valid = []
        for d in dets:
            x, y, w, h = d.box
            area = w * h
            if w < eff_min_dim or h < eff_min_dim or area < eff_min_area:
                continue
            if h > (rh * 0.78):
                continue
            asp = w / max(1.0, float(h))
            if asp > 4.2 or asp < 0.22:
                continue
            valid.append(d)

        if len(valid) <= 1:
            return valid

        # Sort descending by area so larger enclosing sack boxes take precedence
        valid.sort(key=lambda d: d.box[2] * d.box[3], reverse=True)

        suppressed = set()
        n = len(valid)
        for i in range(n):
            if i in suppressed:
                continue
            ax, ay, aw, ah = valid[i].box
            a_area = aw * ah
            ax2, ay2 = ax + aw, ay + ah

            for j in range(i + 1, n):
                if j in suppressed:
                    continue
                bx, by, bw, bh = valid[j].box
                b_area = bw * bh
                bx2, by2 = bx + bw, by + bh

                ix1 = max(ax, bx)
                iy1 = max(ay, by)
                ix2 = min(ax2, bx2)
                iy2 = min(ay2, by2)
                iw = max(0, ix2 - ix1)
                ih = max(0, iy2 - iy1)
                inter = iw * ih

                if inter <= 0:
                    continue

                ios = inter / float(min(a_area, b_area))
                iou = inter / float(a_area + b_area - inter)

                # Sub-box containment (IoS >= 0.40) or duplicate overlap (IoU >= 0.30)
                if ios >= 0.40 or iou >= 0.30:
                    suppressed.add(j)
                    valid[i].score = max(valid[i].score, valid[j].score)

        return [valid[i] for i in range(n) if i not in suppressed]

    # --------------------------------------------------------------------------
    # Test Build (Neural Detection & Tracking Engine - test_mode)
    # --------------------------------------------------------------------------

    def _process_test_build(self, cap: cv2.VideoCapture, job: VideoJob, video_fps: float) -> None:
        from .test_detect import ObjectDetector
        from .tracker import MultiObjectTracker
        from .test_mode import CountingLine as TestCountingLine, MovableCrossingCounter
        from .item_groups import Group, GroupStore
        from .item_fingerprint import LookModel, Fingerprint

        # Parse independent ROI and counting line
        roi_tuple, (p1, p2), used_legacy_2d = resolve_roi_and_line(
            job.line,
            roi_raw=job.roi,
            roi_enabled=job.roi_enabled,
            flip=job.flip,
            legacy_roi_mode=False,
        )
        is_roi = roi_tuple is not None
        min_nx, min_ny, max_nx, max_ny = roi_tuple if roi_tuple else (0.0, 0.0, 1.0, 1.0)
        exit_ny = p1[1]
        test_line = TestCountingLine(p1=p1, p2=p2, band=0.08, flip=job.flip)

        detector = ObjectDetector(
            models_dir=MODELS_DIR,
            conf_floor=float(job.confidence_threshold) if job.confidence_threshold is not None else 0.08,
            input_size=640,
        )
        job.loaded_model = getattr(detector, "model_filename", "")

        tracker = MultiObjectTracker(
            high_threshold=0.14,
            low_threshold=0.08,
            iou_gate=0.15,
            min_hits=3,
            max_age_seconds=0.6,
            class_aware=False,
        )

        counter = MovableCrossingCounter(
            line=test_line,
            min_hits=2,
            min_side_dwell=1,
            target_mode="objects_only",
        )

        look_model = None
        try:
            look_model = LookModel(MODELS_DIR)
        except Exception:
            pass

        # Create record in belt_items.db so Test Build results render in Deliveries!
        store = GroupStore(BELT_DB_PATH)
        delivery_id, _ = store.start_delivery(job.ref, "video-test", None)
        job.delivery_id = delivery_id
        picture_dir = BELT_PICTURES_DIR / job.ref
        picture_dir.mkdir(parents=True, exist_ok=True)

        frame_idx = 0
        t0 = time.time()
        clock = VideoTimestampClock(fps=video_fps, prefer_decoder_pts=True)
        last_progress_update = 0.0
        last_live_update = 0.0
        last_save = 0.0
        crossed_tids = set()
        confirmed_tids = set()
        masking_on = True if job.class_masking_enabled is None else bool(job.class_masking_enabled)

        try:
            while not job.stop_requested.is_set():
                frame_t0 = time.time()
                ok, frame = cap.read()
                if not ok or frame is None:
                    break

                frame_idx += 1
                job.frames_decoded = frame_idx
                job.frames_processed = frame_idx
                video_ts = clock.next_timestamp(cap.get(cv2.CAP_PROP_POS_MSEC), frame_idx)
                fh, fw = frame.shape[:2]

                # Neural detection (respect independent ROI crop when configured)
                if is_roi:
                    rx1_px, rx2_px = int(fw * min_nx), int(fw * max_nx)
                    ry1_px, ry2_px = int(fh * min_ny), int(fh * max_ny)
                    rw_px, rh_px = max(10, rx2_px - rx1_px), max(10, ry2_px - ry1_px)
                    roi_tuple_px = (rx1_px, ry1_px, rw_px, rh_px)
                    raw_dets = detector.detect(frame, roi=roi_tuple_px)
                    clean_dets = self._suppress_conveyor_duplicates(raw_dets, rh=rh_px, rw=rw_px)
                else:
                    raw_dets = detector.detect(frame)
                    clean_dets = self._suppress_conveyor_duplicates(raw_dets, rh=fh, rw=fw)

                if masking_on:
                    filtered_dets = [
                        d for d in clean_dets if d.label in (
                            "box / package", "sack / bag", "sack", "bag",
                            "package", "carton", "cardboard box"
                        )
                    ]
                else:
                    filtered_dets = [d for d in clean_dets if d.label != "person"]

                raw_n = len(raw_dets)
                acc_n = len(filtered_dets)
                job.last_raw_detections = raw_n
                job.last_accepted_detections = acc_n
                job.raw_detections += raw_n
                job.passed_confidence += raw_n
                job.passed_class += acc_n
                job.passed_roi += acc_n
                job.accepted_detections += acc_n
                job.rejected_detections += max(0, raw_n - acc_n)

                tracks = tracker.update(filtered_dets, video_ts)
                for tr in tracks:
                    if getattr(tr, "hits", 0) >= 3:
                        confirmed_tids.add(tr.track_id)
                job.confirmed_tracks = len(confirmed_tids)
                crossings = counter.update(tracks, frame, video_ts)

                # Process crossings
                if crossings:
                    for item in crossings:
                        if len(item) == 4:
                            track_obj, direction, snap_frame, snap_box = item
                        else:
                            track_obj, direction = item[:2]
                            snap_frame = frame.copy()
                            snap_box = track_obj.box.astype(int)

                        tid = track_obj.track_id
                        if tid in crossed_tids:
                            continue
                        crossed_tids.add(tid)

                        # Extract clean item crop
                        bx1, by1, bx2, by2 = track_obj.box.astype(int)
                        fh, fw = frame.shape[:2]
                        bx1, by1 = max(0, bx1), max(0, by1)
                        bx2, by2 = min(fw, bx2), min(fh, by2)

                        crop_rel_path = None
                        crop = None
                        if (bx2 - bx1) >= 20 and (by2 - by1) >= 20:
                            crop = frame[by1:by2, bx1:bx2]
                            crop_fname = f"crop_{tid}_{direction}_{int(video_ts*1000)}.jpg"
                            crop_out = picture_dir / crop_fname
                            media_store.imwrite(str(crop_out), crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
                            crop_rel_path = f"data/belt_items/{job.ref}/{crop_fname}"

                        # Save full annotated evidence photo with virtual counting line clearly drawn!
                        annotated_snap = snap_frame.copy() if snap_frame is not None else frame.copy()
                        from .draw import draw_counting_line
                        if is_roi:
                            cv2.rectangle(annotated_snap, (int(fw * min_nx), int(fh * min_ny)), (int(fw * max_nx), int(fh * max_ny)), (0, 255, 0), 2)
                        draw_counting_line(annotated_snap, test_line, show_band=True)

                        # Draw bounding box and label badge around item
                        box_color = (0, 200, 100) if direction == "in" else (255, 120, 0)
                        cv2.rectangle(annotated_snap, (bx1, by1), (bx2, by2), box_color, 3)
                        lbl_txt = f"#{tid} {getattr(track_obj, 'label', 'item').upper()} | {direction.upper()}"
                        cv2.putText(annotated_snap, lbl_txt, (bx1, max(by1 - 8, 15)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, box_color, 2, cv2.LINE_AA)

                        snap_fname = f"snap_{tid}_{direction}_{int(video_ts*1000)}.jpg"
                        snap_out = picture_dir / snap_fname
                        media_store.imwrite(str(snap_out), annotated_snap, [cv2.IMWRITE_JPEG_QUALITY, 85])
                        snap_rel_path = f"data/belt_items/{job.ref}/{snap_fname}"

                        # Insert into belt_items.db items table (using snap_rel_path so UI shows the virtual line!)
                        fp = None
                        if look_model and crop is not None:
                            try:
                                from .item_fingerprint import fingerprint
                                fp = fingerprint(crop, float((bx2 - bx1) * (by2 - by1)), look_model)
                            except Exception:
                                fp = None
                        video_sec = round(video_ts, 2)
                        self._insert_test_item(store, delivery_id, tid, direction, snap_rel_path, fp, getattr(track_obj, "label", "item"), video_time=video_sec)

                        if direction == "in":
                            job.in_count += 1
                        else:
                            job.out_count += 1
                        summary = compute_counting_summary(
                            job.in_count, job.out_count, len(crossed_tids), job.production_direction
                        )
                        job.forward_count = summary["forward_count"]
                        job.reverse_count = summary["reverse_count"]
                        job.total_crossings = summary["total_crossings"]
                        job.net_count = summary["net_count"]
                        job.unique_products = summary["unique_products"]
                        job.production_count = summary["production_count"]
                        job.total_count = summary["total_crossings"]

                # Live annotated monitor frame (simultaneous video & detection)
                cur_t = time.time()
                if cur_t - last_live_update >= 0.05:
                    last_live_update = cur_t
                    annotated_live = frame.copy()

                    if is_roi:
                        rx1, rx2 = int(fw * min_nx), int(fw * max_nx)
                        ry1, ry2 = int(fh * min_ny), int(fh * max_ny)
                        cv2.rectangle(annotated_live, (rx1, ry1), (rx2, ry2), (0, 255, 0), 2)
                    from .draw import draw_counting_line
                    draw_counting_line(annotated_live, test_line, show_band=True)

                    # Highlight active detections
                    for t in tracks:
                        bx1, by1, bx2, by2 = t.box.astype(int)
                        bx1, by1 = max(0, bx1), max(0, by1)
                        bx2, by2 = min(fw, bx2), min(fh, by2)
                        cv2.rectangle(annotated_live, (bx1, by1), (bx2, by2), (220, 30, 15), 2)
                        lbl = f"#{t.track_id} {getattr(t, 'label', 'item')}"
                        cv2.putText(annotated_live, lbl, (bx1, max(by1 - 6, 16)), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (220, 30, 15), 2, cv2.LINE_AA)

                    # Bottom-left Count HUD Badge
                    hud_w, hud_h = 240, 56
                    hud_x, hud_y = 20, fh - 76
                    cv2.rectangle(annotated_live, (hud_x, hud_y), (hud_x + hud_w, hud_y + hud_h), (24, 24, 27), -1)
                    cv2.rectangle(annotated_live, (hud_x, hud_y), (hud_x + hud_w, hud_y + hud_h), (0, 230, 100), 2)
                    cv2.putText(annotated_live, f"COUNT: {job.total_count}", (hud_x + 16, hud_y + 38), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (255, 255, 255), 2, cv2.LINE_AA)

                    # Top status bar
                    status_w = min(fw - 40, 520)
                    cv2.rectangle(annotated_live, (16, 12), (16 + status_w, 42), (15, 23, 42), -1)
                    cv2.rectangle(annotated_live, (16, 12), (16 + status_w, 42), (56, 189, 248), 1)
                    pct_int = int((frame_idx / max(1, job.total_frames)) * 100)
                    top_txt = f"FRAME {frame_idx}/{job.total_frames} ({pct_int}%) | IN: {job.in_count} | {job.fps:.1f} FPS"
                    cv2.putText(annotated_live, top_txt, (24, 33), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (224, 242, 254), 1, cv2.LINE_AA)

                    if fw > 960:
                        scale = 960.0 / fw
                        annotated_live = cv2.resize(annotated_live, (960, int(fh * scale)), interpolation=cv2.INTER_AREA)

                    live_path = picture_dir / "live_annotated.jpg"
                    tmp_path = picture_dir / "live_annotated_tmp.jpg"
                    media_store.imwrite(str(tmp_path), annotated_live, [cv2.IMWRITE_JPEG_QUALITY, 80])
                    try:
                        tmp_path.replace(live_path)
                    except Exception:
                        pass
                    job.active_items_count = len(tracks)

                # Pacing control
                if job.pacing != "max":
                    target_dt = 1.0 / max(10.0, min(30.0, video_fps))
                    if job.pacing == "fast":
                        target_dt /= 2.5
                    actual_dt = time.time() - frame_t0
                    if actual_dt < target_dt:
                        time.sleep(target_dt - actual_dt)

                # Update live job progress
                cur_t = time.time()
                if cur_t - last_progress_update >= 0.25:
                    last_progress_update = cur_t
                    elapsed = max(0.001, cur_t - t0)
                    job.current_frame = frame_idx
                    job.fps = frame_idx / elapsed
                    job.progress_percent = min(99.0, (frame_idx / job.total_frames) * 100.0)
                    if cur_t - last_save >= 1.0:
                        last_save = cur_t
                        self._save_jobs()

            # End delivery in store
            store.end_delivery(delivery_id)
            counts = store.counts(delivery_id)
            summary = compute_counting_summary(
                job.in_count, job.out_count, job.in_count + job.out_count, job.production_direction
            )
            job.forward_count = summary["forward_count"]
            job.reverse_count = summary["reverse_count"]
            job.total_crossings = summary["total_crossings"]
            job.net_count = summary["net_count"]
            job.unique_products = summary["unique_products"]
            job.production_count = summary["production_count"]
            job.total_count = summary["total_crossings"]
            job.categories_count = len(counts)

        finally:
            store.close()

    # --------------------------------------------------------------------------
    # ROI-TestBuild (2D ROI Zone Gate & Multi-Instance High-Speed Pouch Counter)
    # --------------------------------------------------------------------------

    def _process_roi_test_build(self, cap: cv2.VideoCapture, job: VideoJob, video_fps: float) -> None:
        """Decoupled 3-Stage Pipeline:
        1. Object Detection: Calibrated conveyor belt ROI crop, neural detection on every frame (no caching)
        2. Object Tracking: Multi-instance identity tracking across frames with velocity prediction & Hungarian association
        3. Crossing-Based Counting: Directional virtual line crossing with signed distance debounce
        """
        from .item_groups import GroupStore
        from .item_fingerprint import LookModel, Fingerprint
        from .test_detect import ObjectDetector, Detection
        from .tracker import MultiObjectTracker
        from .crossing import CountingLine

        # 1. Primary neural detector, look model & tracker
        look_model = None
        try:
            look_model = LookModel(MODELS_DIR)
        except Exception:
            pass

        detector = ObjectDetector(
            models_dir=MODELS_DIR,
            conf_floor=float(job.confidence_threshold) if job.confidence_threshold is not None else 0.08,
            input_size=640,
        )
        job.loaded_model = getattr(detector, "model_filename", "")

        tracker = MultiObjectTracker(
            high_threshold=0.14,
            low_threshold=0.08,
            iou_gate=0.15,
            min_hits=3,
            max_age_seconds=0.6,
            class_aware=False,
        )

        # Store setup
        store = GroupStore(BELT_DB_PATH)
        delivery_id, _ = store.start_delivery(job.ref, "video-roi", None)
        job.delivery_id = delivery_id
        picture_dir = BELT_PICTURES_DIR / job.ref
        picture_dir.mkdir(parents=True, exist_ok=True)

        # Read first frame to establish frame geometry
        ok, first_frame = cap.read()
        if not ok or first_frame is None:
            store.end_delivery(delivery_id)
            store.close()
            return
        fh, fw = first_frame.shape[:2]
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

        roi_tuple, (p1, p2), _ = resolve_roi_and_line(
            job.line,
            roi_raw=job.roi,
            roi_enabled=True if (job.roi or job.roi_enabled) else None,
            flip=job.flip,
            legacy_roi_mode=True,
        )
        if roi_tuple is not None:
            roi_nx1, roi_ny1, roi_nx2, roi_ny2 = roi_tuple
        else:
            roi_nx1, roi_nx2 = 0.15, 0.85
            roi_ny1, roi_ny2 = (0.12, 0.88) if fh > fw else (0.15, 0.85)

        rx1, rx2 = int(fw * roi_nx1), int(fw * roi_nx2)
        ry1, ry2 = int(fh * roi_ny1), int(fh * roi_ny2)
        rw, rh = max(10, rx2 - rx1), max(10, ry2 - ry1)
        exit_y_global = int(round(((p1[1] + p2[1]) * 0.5) * fh))

        counting_line = CountingLine(p1=p1, p2=p2, band=0.06, flip=job.flip)

        crossed_tids: set[int] = set()
        confirmed_tids: set[int] = set()
        track_prev_dist: dict[int, float] = {}
        recent_crossings: list[tuple[float, np.ndarray]] = []
        masking_on = True if job.class_masking_enabled is None else bool(job.class_masking_enabled)

        frame_idx = 0
        t0 = time.time()
        clock = VideoTimestampClock(fps=video_fps, prefer_decoder_pts=True)
        last_progress_update = 0.0
        last_live_update = 0.0
        last_save = 0.0

        try:
            while not job.stop_requested.is_set():
                frame_t0 = time.time()
                ok, frame = cap.read()
                if not ok or frame is None:
                    break

                frame_idx += 1
                job.frames_decoded = frame_idx
                job.frames_processed = frame_idx
                now = clock.next_timestamp(cap.get(cv2.CAP_PROP_POS_MSEC), frame_idx)

                # STAGE 1: Object Detection inside independent ROI crop
                roi_crop = frame[ry1:ry2, rx1:rx2]
                frame_dets: list[Detection] = []
                raw_n = 0

                if roi_crop is not None and roi_crop.size > 0:
                    crop_dets = detector.detect(roi_crop)
                    raw_n = len(crop_dets)
                    clean_crop = self._suppress_conveyor_duplicates(crop_dets, rh=rh, rw=rw)
                    for d in clean_crop:
                        if masking_on and d.label not in (
                            "box / package", "sack / bag", "sack", "bag",
                            "package", "carton", "cardboard box"
                        ):
                            continue
                        if d.label == "person":
                            continue
                        lx, ly, lw, lh = d.box
                        frame_dets.append(
                            Detection(
                                box=(rx1 + lx, ry1 + ly, lw, lh),
                                score=d.score,
                                class_id=d.class_id,
                                label=d.label,
                            )
                        )

                acc_n = len(frame_dets)
                job.last_raw_detections = raw_n
                job.last_accepted_detections = acc_n
                job.raw_detections += raw_n
                job.passed_confidence += raw_n
                job.passed_class += acc_n
                job.passed_roi += acc_n
                job.accepted_detections += acc_n
                job.rejected_detections += max(0, raw_n - acc_n)

                # STAGE 2: Multi-Object Tracking
                tracks = tracker.update(frame_dets, now)
                for tr in tracks:
                    if getattr(tr, "hits", 0) >= 3:
                        confirmed_tids.add(tr.track_id)
                job.confirmed_tracks = len(confirmed_tids)

                # STAGE 3: Per-track directional crossing with spatial-overlap duplicate guard
                retire_tids: set[int] = set()
                retire_margin_px = max(80.0, float(fh) * 0.14)
                recent_crossings = [(ts_c, bx_c) for (ts_c, bx_c) in recent_crossings if (now - ts_c) <= 1.0]
                for t in tracks:
                    scx, scy = t.smooth_centroid
                    curr_dist = counting_line.signed_distance(np.array([scx, scy]), (fh, fw))
                    prev_dist = track_prev_dist.get(t.track_id)
                    track_prev_dist[t.track_id] = curr_dist

                    if prev_dist is not None and t.track_id not in crossed_tids:
                        crossed = (prev_dist < 0 and curr_dist >= 0) if not job.flip else (prev_dist > 0 and curr_dist <= 0)
                        if crossed and t.hits >= 3:
                            t_box = t.box.astype(float)
                            is_spatial_dup = False
                            for _, prev_box in recent_crossings:
                                ix1 = max(t_box[0], prev_box[0])
                                iy1 = max(t_box[1], prev_box[1])
                                ix2 = min(t_box[2], prev_box[2])
                                iy2 = min(t_box[3], prev_box[3])
                                inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
                                union = max(1.0, (t_box[2] - t_box[0]) * (t_box[3] - t_box[1]) + (prev_box[2] - prev_box[0]) * (prev_box[3] - prev_box[1]) - inter)
                                pcx = (prev_box[0] + prev_box[2]) * 0.5
                                pcy = (prev_box[1] + prev_box[3]) * 0.5
                                cdist = math.hypot(scx - pcx, scy - pcy)
                                ref_dim = max(36.0, min(abs(t_box[2] - t_box[0]), abs(t_box[3] - t_box[1])) * 0.45)
                                if (inter / union) >= 0.25 or cdist < ref_dim:
                                    is_spatial_dup = True
                                    break
                            crossed_tids.add(t.track_id)
                            if is_spatial_dup:
                                continue
                            recent_crossings.append((now, t_box))
                            job.in_count += 1
                            summary = compute_counting_summary(
                                job.in_count, job.out_count, job.in_count + job.out_count, job.production_direction
                            )
                            job.forward_count = summary["forward_count"]
                            job.reverse_count = summary["reverse_count"]
                            job.total_crossings = summary["total_crossings"]
                            job.net_count = summary["net_count"]
                            job.unique_products = summary["unique_products"]
                            job.production_count = summary["production_count"]
                            job.total_count = summary["total_crossings"]

                            annotated_snap = frame.copy()
                            cv2.rectangle(annotated_snap, (rx1, ry1), (rx2, ry2), (34, 197, 94), 2)
                            cv2.line(
                                annotated_snap,
                                (int(p1[0] * fw), int(p1[1] * fh)),
                                (int(p2[0] * fw), int(p2[1] * fh)),
                                (0, 140, 255),
                                2,
                            )
                            if getattr(job, "show_directions", False):
                                mid_x = int(((p1[0] + p2[0]) * 0.5) * fw)
                                mid_y = int(((p1[1] + p2[1]) * 0.5) * fh)
                                arrow_dir = -1 if job.flip else 1
                                tip_y = mid_y + arrow_dir * 46
                                cv2.arrowedLine(annotated_snap, (mid_x, mid_y), (mid_x, tip_y), (0, 140, 255), 3, tipLength=0.35)
                                cv2.putText(annotated_snap, "IN", (mid_x + 12, mid_y + arrow_dir * 32), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 140, 255), 2, cv2.LINE_AA)
                            bx1, by1, bx2, by2 = t.box.astype(int)
                            bx1, by1 = max(0, bx1), max(0, by1)
                            bx2, by2 = min(fw, bx2), min(fh, by2)
                            cv2.rectangle(annotated_snap, (bx1, by1), (bx2, by2), (220, 30, 15), 2)
                            lbl = f"#{t.track_id} {t.label.split(' / ')[0]} {t.score:.2f}"
                            cv2.rectangle(annotated_snap, (bx1, max(0, by1 - 22)), (bx1 + 130, max(22, by1)), (15, 23, 42), -1)
                            cv2.putText(annotated_snap, lbl, (bx1 + 4, max(16, by1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (56, 189, 248), 1, cv2.LINE_AA)
                            banner_w, banner_h = 240, 50
                            banner_x, banner_y = 20, fh - banner_h - 25
                            cv2.rectangle(annotated_snap, (banner_x, banner_y), (banner_x + banner_w, banner_y + banner_h), (89, 25, 97), -1)
                            cv2.putText(annotated_snap, f"COUNT = {job.total_count}", (banner_x + 20, banner_y + 35), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2, cv2.LINE_AA)

                            snap_fname = f"snap_{t.track_id}_in_{int(now*1000)}.jpg"
                            snap_out = picture_dir / snap_fname
                            media_store.imwrite(str(snap_out), annotated_snap, [cv2.IMWRITE_JPEG_QUALITY, 85])
                            snap_rel_path = f"data/belt_items/{job.ref}/{snap_fname}"

                            crop = frame[by1:by2, bx1:bx2]
                            if crop is not None and crop.size > 0:
                                crop_fname = f"crop_{t.track_id}_in_{int(now*1000)}.jpg"
                                crop_out = picture_dir / crop_fname
                                media_store.imwrite(str(crop_out), crop, [cv2.IMWRITE_JPEG_QUALITY, 85])

                            fp = None
                            if look_model and crop is not None and crop.size > 0:
                                try:
                                    from .item_fingerprint import fingerprint
                                    fp = fingerprint(crop, float((bx2 - bx1) * (by2 - by1)), look_model)
                                except Exception:
                                    fp = None

                            video_sec = round(now, 2)
                            self._insert_test_item(
                                store, delivery_id, t.track_id, "in",
                                snap_rel_path, fp, getattr(t, "label", "Conveyor Sack / Item"),
                                camera_id="video-roi",
                                video_time=video_sec
                            )

                    # If a track has already crossed and moved well past the line, retire it so it cannot steal next sacks
                    if t.track_id in crossed_tids and curr_dist > retire_margin_px:
                        retire_tids.add(t.track_id)

                if retire_tids:
                    tracker.tracks = [t for t in tracker.tracks if t.track_id not in retire_tids]

                # Clean up track_prev_dist for dead tracks
                active_tids = {t.track_id for t in tracks}
                for tid in list(track_prev_dist.keys()):
                    if tid not in active_tids and tid not in crossed_tids:
                        del track_prev_dist[tid]

                # -------------------------------------------------------------
                # Simultaneous Live Video & Detection Monitor
                # -------------------------------------------------------------
                cur_t = time.time()
                if cur_t - last_live_update >= 0.05:
                    last_live_update = cur_t
                    annotated_live = frame.copy()

                    # 1. Green Conveyor ROI Box
                    cv2.rectangle(annotated_live, (rx1, ry1), (rx2, ry2), (34, 197, 94), 2)
                    # 2. Virtual Counting Line
                    cv2.line(
                        annotated_live,
                        (int(p1[0] * fw), int(p1[1] * fh)),
                        (int(p2[0] * fw), int(p2[1] * fh)),
                        (0, 140, 255),
                        2,
                    )
                    if getattr(job, "show_directions", False):
                        mid_x = int(((p1[0] + p2[0]) * 0.5) * fw)
                        mid_y = int(((p1[1] + p2[1]) * 0.5) * fh)
                        arrow_dir = -1 if job.flip else 1
                        tip_y = mid_y + arrow_dir * 46
                        cv2.arrowedLine(annotated_live, (mid_x, mid_y), (mid_x, tip_y), (0, 140, 255), 3, tipLength=0.35)
                        cv2.putText(annotated_live, "IN", (mid_x + 12, mid_y + arrow_dir * 32), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 140, 255), 2, cv2.LINE_AA)

                    # 3. Royal blue boxes with rich diagnostics (#<id> <class> <conf>)
                    for t in tracks:
                        bx1, by1, bx2, by2 = t.box.astype(int)
                        bx1, by1 = max(0, bx1), max(0, by1)
                        bx2, by2 = min(fw, bx2), min(fh, by2)
                        cv2.rectangle(annotated_live, (bx1, by1), (bx2, by2), (220, 30, 15), 2)
                        lbl = f"#{t.track_id} {t.label.split(' / ')[0]} {t.score:.2f}"
                        tw = len(lbl) * 8 + 8
                        cv2.rectangle(annotated_live, (bx1, max(0, by1 - 20)), (bx1 + tw, max(20, by1)), (15, 23, 42), -1)
                        cv2.putText(annotated_live, lbl, (bx1 + 4, max(15, by1 - 5)), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (56, 189, 248), 1, cv2.LINE_AA)

                    # 4. Purple COUNT Banner
                    banner_w, banner_h = 240, 50
                    banner_x, banner_y = 20, fh - banner_h - 25
                    cv2.rectangle(annotated_live, (banner_x, banner_y), (banner_x + banner_w, banner_y + banner_h), (89, 25, 97), -1)
                    cv2.putText(annotated_live, f"COUNT = {job.total_count}", (banner_x + 20, banner_y + 35), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2, cv2.LINE_AA)

                    # Top status bar
                    status_w = min(fw - 40, 520)
                    cv2.rectangle(annotated_live, (16, 12), (16 + status_w, 42), (15, 23, 42), -1)
                    cv2.rectangle(annotated_live, (16, 12), (16 + status_w, 42), (56, 189, 248), 1)
                    pct_int = int((frame_idx / max(1, job.total_frames)) * 100)
                    top_txt = f"FRAME {frame_idx}/{job.total_frames} ({pct_int}%) | COUNT: {job.total_count} | {job.fps:.1f} FPS"
                    cv2.putText(annotated_live, top_txt, (24, 33), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (224, 242, 254), 1, cv2.LINE_AA)

                    if fw > 960:
                        scale = 960.0 / fw
                        annotated_live = cv2.resize(annotated_live, (960, int(fh * scale)), interpolation=cv2.INTER_AREA)

                    live_path = picture_dir / "live_annotated.jpg"
                    tmp_path = picture_dir / "live_annotated_tmp.jpg"
                    media_store.imwrite(str(tmp_path), annotated_live, [cv2.IMWRITE_JPEG_QUALITY, 80])
                    try:
                        tmp_path.replace(live_path)
                    except Exception:
                        pass
                    job.active_items_count = len(tracks)

                # Pacing control
                if job.pacing != "max":
                    target_dt = 1.0 / max(10.0, min(30.0, video_fps))
                    if job.pacing == "fast":
                        target_dt /= 2.5
                    actual_dt = time.time() - frame_t0
                    if actual_dt < target_dt:
                        time.sleep(target_dt - actual_dt)

                cur_t = time.time()
                if cur_t - last_progress_update >= 0.25:
                    last_progress_update = cur_t
                    elapsed = max(0.001, cur_t - t0)
                    job.current_frame = frame_idx
                    job.fps = frame_idx / elapsed
                    job.progress_percent = min(99.0, (frame_idx / job.total_frames) * 100.0)
                    if cur_t - last_save >= 1.0:
                        last_save = cur_t
                        self._save_jobs()

            store.end_delivery(delivery_id)
            counts = store.counts(delivery_id)
            summary = compute_counting_summary(
                job.in_count, job.out_count, job.in_count + job.out_count, job.production_direction
            )
            job.forward_count = summary["forward_count"]
            job.reverse_count = summary["reverse_count"]
            job.total_crossings = summary["total_crossings"]
            job.net_count = summary["net_count"]
            job.unique_products = summary["unique_products"]
            job.production_count = summary["production_count"]
            job.total_count = summary["total_crossings"]
            job.categories_count = len(counts)

        finally:
            store.close()

    def _insert_test_item(
        self,
        store: Any,
        delivery_id: int,
        track_id: int,
        direction: str,
        image_path: str | None,
        fp: Any | None,
        label: str,
        camera_id: str = "video-test",
        video_time: float | None = None,
    ) -> None:
        """Insert a test-build crossed item into belt_items.db items table."""
        try:
            # Check or find matching item_group
            group_name = label.title() if label and label != "item" else "Type 1"
            cursor = store.connection.execute(
                "SELECT id FROM item_groups WHERE name = ? LIMIT 1", (group_name,)
            )
            row = cursor.fetchone()
            if row:
                group_id = row[0]
            else:
                look_bytes = (
                    fp.look.tobytes()
                    if (fp and hasattr(fp, "look") and fp.look is not None)
                    else np.zeros(1280, dtype=np.float32).tobytes()
                )
                hue_bytes = (
                    fp.hue.tobytes()
                    if (fp and hasattr(fp, "hue") and fp.hue is not None)
                    else np.zeros(32, dtype=np.float32).tobytes()
                )
                c2 = store.connection.execute(
                    "INSERT INTO item_groups (name, created, n, look_sum, hue_sum, sample) "
                    "VALUES (?, ?, 1, ?, ?, ?)",
                    (group_name, datetime.now().isoformat(), look_bytes, hue_bytes, image_path),
                )
                group_id = c2.lastrowid

            cols = [col[1] for col in store.connection.execute("PRAGMA table_info(items)").fetchall()]
            if "video_time" not in cols:
                try:
                    store.connection.execute("ALTER TABLE items ADD COLUMN video_time REAL")
                    store.connection.commit()
                except Exception:
                    pass

            store.connection.execute(
                "INSERT INTO items (delivery_id, group_id, ts, camera_id, track_id, direction, "
                "provisional, look_score, colour_score, size_ratio, area, printed, look, hue, image, event_uuid, counted_by, video_time) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, 0.88, NULL, 1.0, 1000, 0, NULL, NULL, ?, ?, 'line', ?)",
                (
                    delivery_id,
                    group_id,
                    datetime.now().isoformat(),
                    camera_id,
                    track_id,
                    direction,
                    image_path,
                    str(uuid.uuid4()),
                    video_time,
                ),
            )
            store.connection.commit()
        except Exception as e:
            log.warning(f"Failed inserting test item into belt_items.db: {e}")

    # --------------------------------------------------------------------------
    # Stitched Contact Grid Sheet Generator
    # --------------------------------------------------------------------------

    def _generate_stitched_sheet(self, delivery_ref: str) -> None:
        """Generate a visual contact grid sheet (delivery_report_grid.jpg) for the delivery."""
        try:
            deliv_dir = BELT_PICTURES_DIR / delivery_ref
            if not media_store.ACTIVE and not deliv_dir.exists():
                return

            crops = media_store.images(deliv_dir,"crop_*.jpg")
            if not crops:
                return

            # Read thumbnails (max 48)
            thumbs = []
            target_sz = (160, 160)
            for c_path in crops[:48]:
                im = media_store.imread(str(c_path))
                if im is not None:
                    im_resized = cv2.resize(im, target_sz, interpolation=cv2.INTER_AREA)
                    # Add small border & track badge
                    cv2.rectangle(im_resized, (0, 0), (target_sz[0] - 1, target_sz[1] - 1), (50, 50, 50), 1)
                    badge_txt = c_path.stem.replace("crop_", "").split("_")[0]
                    cv2.putText(im_resized, f"#{badge_txt}", (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1, cv2.LINE_AA)
                    thumbs.append(im_resized)

            if not thumbs:
                return

            cols = min(8, len(thumbs))
            rows = math.ceil(len(thumbs) / cols)
            grid_h = rows * target_sz[1] + 60
            grid_w = cols * target_sz[0]

            grid = np.zeros((grid_h, grid_w, 3), dtype=np.uint8)
            grid[:] = (20, 24, 33)  # Dark slate background

            # Draw header banner
            header_txt = f"DELIVERY VERIFICATION GRID: {delivery_ref.upper()} ({len(crops)} items recorded)"
            cv2.putText(grid, header_txt, (15, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)

            for idx, th in enumerate(thumbs):
                r = idx // cols
                c = idx % cols
                y = 60 + r * target_sz[1]
                x = c * target_sz[0]
                grid[y : y + target_sz[1], x : x + target_sz[0]] = th

            out_sheet = deliv_dir / "delivery_report_grid.jpg"
            media_store.imwrite(str(out_sheet), grid, [cv2.IMWRITE_JPEG_QUALITY, 90])
            log.info(f"Generated stitched report sheet at {out_sheet}")
        except Exception as e:
            log.warning(f"Could not generate stitched sheet for {delivery_ref}: {e}")
