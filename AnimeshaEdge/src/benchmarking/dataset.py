"""
Video Dataset Manager for AnimeshaAI Benchmark Suite.
Discovers, indexes, and extracts metadata from test videos with SHA-256 calculation.
"""

import os
import hashlib
import logging
from typing import Dict, Any, List, Optional
import cv2

from .db import BenchmarkDatabase

log = logging.getLogger("animesha.benchmarking.dataset")


class VideoDatasetManager:
    """Manages the catalog of benchmark videos."""

    def __init__(self, db: BenchmarkDatabase, videos_dir: Optional[str] = None):
        self.db = db
        self.videos_dir = videos_dir or r"C:\Animesha\data\uploads\videos"
        os.makedirs(self.videos_dir, exist_ok=True)

    def scan_and_index_videos(self) -> List[Dict[str, Any]]:
        """Scans videos directory and registers all valid video files."""
        indexed = []
        if not os.path.exists(self.videos_dir):
            return indexed

        for fname in sorted(os.listdir(self.videos_dir)):
            if fname.lower().endswith(('.mp4', '.avi', '.mov', '.mkv')):
                fpath = os.path.join(self.videos_dir, fname)
                try:
                    meta = self.index_single_video(fpath)
                    indexed.append(meta)
                except Exception as e:
                    log.error(f"Failed to index video {fpath}: {e}")

        return indexed

    def index_single_video(self, file_path: str, tags: str = "") -> Dict[str, Any]:
        """Indexes an individual video file and registers it in the catalog."""
        meta = self.extract_video_metadata(file_path)
        vid_id = f"vid_{meta['sha256'][:12]}"
        fname = os.path.basename(file_path)
        final_tags = tags or ("conveyor" if "conveyor" in fname.lower() or "sack" in fname.lower() else "general")
        self.db.register_video(
            video_id=vid_id,
            filename=fname,
            file_path=file_path,
            file_size_bytes=meta["file_size_bytes"],
            sha256=meta["sha256"],
            duration_sec=meta["duration_sec"],
            total_frames=meta["total_frames"],
            fps=meta["fps"],
            width=meta["width"],
            height=meta["height"],
            tags=final_tags
        )
        meta["video_id"] = vid_id
        meta["tags"] = final_tags
        return meta

    @staticmethod
    def extract_video_metadata(file_path: str) -> Dict[str, Any]:
        """Calculates SHA-256 and extracts resolution, fps, duration via OpenCV."""
        sz = os.path.getsize(file_path)
        with open(file_path, "rb") as f:
            h = hashlib.sha256(f.read()).hexdigest()

        cap = cv2.VideoCapture(file_path)
        if not cap.isOpened():
            raise ValueError(f"Could not open video file {file_path}")

        fps = float(cap.get(cv2.CAP_PROP_FPS)) or 25.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h_px = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        duration = float(total_frames / fps) if fps > 0 else 0.0
        cap.release()

        return {
            "filename": os.path.basename(file_path),
            "file_path": file_path,
            "file_size_bytes": sz,
            "sha256": h,
            "duration_sec": round(duration, 2),
            "total_frames": total_frames,
            "fps": round(fps, 2),
            "width": w,
            "height": h_px
        }
