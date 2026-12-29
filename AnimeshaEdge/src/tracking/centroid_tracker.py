"""
Centroid Proximity Tracker for AnimeshaAI.
Matches tracks strictly based on Euclidean centroid distance.
Ideal for low-velocity camera perspectives and lightweight compute.
"""

import time
from typing import List, Dict, Any, Optional, Tuple
import numpy as np

try:
    from ..ai.base import BoundingBox, Detection
except ImportError:
    from ai.base import BoundingBox, Detection
from .base import BaseTracker, TrackedObject


class CentroidProximityTracker(BaseTracker):
    """Euclidean distance centroid proximity tracker."""

    def __init__(self, max_distance: float = 0.25, max_lost_frames: int = 10, min_hits_to_confirm: int = 2):
        self.max_distance = max_distance
        self.max_lost_frames = max_lost_frames
        self.min_hits_to_confirm = min_hits_to_confirm
        self._next_id = 1
        self._tracks: Dict[int, TrackedObject] = {}

    def reset(self) -> None:
        self._next_id = 1
        self._tracks.clear()

    def get_info(self) -> Dict[str, Any]:
        return {
            "type": "CentroidProximityTracker",
            "max_distance": self.max_distance,
            "max_lost_frames": self.max_lost_frames
        }

    def update(self, detections: List[Detection], timestamp: Optional[float] = None) -> List[TrackedObject]:
        ts = timestamp if timestamp is not None else time.time()
        for t in self._tracks.values():
            t.age_frames += 1
            t.time_since_update += 1

        active_tids = list(self._tracks.keys())
        if not active_tids:
            for det in detections:
                self._create_track(det, ts)
            return [t for t in self._tracks.values() if t.is_confirmed]

        if not detections:
            self._prune()
            return [t for t in self._tracks.values() if t.is_confirmed]

        # Centroid distance matrix
        track_centers = [self._tracks[tid].box.center for tid in active_tids]
        det_centers = [d.box.center for d in detections]

        used_tracks = set()
        used_dets = set()

        # Greedy nearest neighbor match
        for d_idx, d_center in enumerate(det_centers):
            best_t_idx = -1
            best_dist = self.max_distance
            for t_idx, t_center in enumerate(track_centers):
                if t_idx in used_tracks:
                    continue
                dist = ((t_center[0] - d_center[0])**2 + (t_center[1] - d_center[1])**2)**0.5
                if dist <= best_dist:
                    best_dist = dist
                    best_t_idx = t_idx

            if best_t_idx != -1:
                used_tracks.add(best_t_idx)
                used_dets.add(d_idx)
                tid = active_tids[best_t_idx]
                self._update_track(self._tracks[tid], detections[d_idx], ts)

        # Unmatched detections spawn tracks
        for d_idx, det in enumerate(detections):
            if d_idx not in used_dets:
                self._create_track(det, ts)

        self._prune()
        return [t for t in self._tracks.values() if t.is_confirmed]

    def _create_track(self, det: Detection, ts: float):
        tid = self._next_id
        self._next_id += 1
        t = TrackedObject(
            track_id=tid,
            box=det.box,
            class_id=det.class_id,
            class_name=det.class_name,
            confidence=det.confidence,
            history=[(ts, det.box.center[0], det.box.center[1])],
            hits=1,
            age_frames=1,
            time_since_update=0,
            is_confirmed=(self.min_hits_to_confirm <= 1)
        )
        self._tracks[tid] = t

    def _update_track(self, track: TrackedObject, det: Detection, ts: float):
        track.box = det.box
        track.confidence = det.confidence
        track.hits += 1
        track.time_since_update = 0
        track.history.append((ts, det.box.center[0], det.box.center[1]))
        if len(track.history) > 60:
            track.history.pop(0)
        if track.hits >= self.min_hits_to_confirm:
            track.is_confirmed = True

    def _prune(self):
        to_del = [tid for tid, t in self._tracks.items() if t.time_since_update > self.max_lost_frames]
        for tid in to_del:
            del self._tracks[tid]
