"""
Hungarian Velocity Tracker for AnimeshaAI.
Incorporates constant-velocity extrapolation, birth travel budget,
class-aware assignment gating, and Hungarian global optimization.
"""

import time
from typing import List, Dict, Any, Optional, Tuple
import numpy as np
from scipy.optimize import linear_sum_assignment

try:
    from ..ai.base import BoundingBox, Detection
except ImportError:
    from ai.base import BoundingBox, Detection
from .base import BaseTracker, TrackedObject


class HungarianVelocityTracker(BaseTracker):
    """
    Hungarian assignment tracker with velocity prediction and newborn travel budget.
    Proven reliable for conveyor belts, doorways, and logistics items.
    """

    def __init__(self,
                 high_threshold: float = 0.50,
                 low_threshold: float = 0.20,
                 iou_gate: float = 0.20,
                 iou_gate_birth: float = 0.10,
                 birth_travel_widths_per_sec: float = 12.0,
                 max_lost_frames: int = 15,
                 min_hits_to_confirm: int = 2,
                 max_zero_iou_dist: float = 0.22):
        self.high_threshold = high_threshold
        self.low_threshold = low_threshold
        self.iou_gate = iou_gate
        self.iou_gate_birth = iou_gate_birth
        self.birth_travel_widths_per_sec = birth_travel_widths_per_sec
        self.max_lost_frames = max_lost_frames
        self.min_hits_to_confirm = min_hits_to_confirm
        self.max_zero_iou_dist = max_zero_iou_dist

        self._next_id = 1
        self._tracks: Dict[int, TrackedObject] = {}
        self._last_timestamp: Optional[float] = None

    def reset(self) -> None:
        self._next_id = 1
        self._tracks.clear()
        self._last_timestamp = None

    def get_info(self) -> Dict[str, Any]:
        return {
            "type": "HungarianVelocityTracker",
            "iou_gate": self.iou_gate,
            "max_lost_frames": self.max_lost_frames,
            "min_hits_to_confirm": self.min_hits_to_confirm
        }

    def _predict_box(self, track: TrackedObject, dt: float) -> BoundingBox:
        vx, vy = track.velocity
        dx = vx * dt
        dy = vy * dt
        b = track.box
        return BoundingBox(
            max(0.0, min(1.0, b.x1 + dx)),
            max(0.0, min(1.0, b.y1 + dy)),
            max(0.0, min(1.0, b.x2 + dx)),
            max(0.0, min(1.0, b.y2 + dy))
        )

    def update(self, detections: List[Detection], timestamp: Optional[float] = None) -> List[TrackedObject]:
        ts = timestamp if timestamp is not None else time.time()
        dt = (ts - self._last_timestamp) if (self._last_timestamp is not None and ts > self._last_timestamp) else (1.0 / 15.0)
        self._last_timestamp = ts

        # Age all tracks
        for t in self._tracks.values():
            t.age_frames += 1
            t.time_since_update += 1

        active_track_ids = list(self._tracks.keys())
        if not active_track_ids:
            for det in detections:
                if det.confidence >= self.high_threshold:
                    self._create_track(det, ts)
            return [t for t in self._tracks.values() if t.is_confirmed]

        # Predict current positions
        predicted_boxes = {
            tid: self._predict_box(self._tracks[tid], dt)
            for tid in active_track_ids
        }

        n_tracks = len(active_track_ids)
        n_dets = len(detections)

        if n_dets == 0:
            self._prune_lost_tracks()
            return [t for t in self._tracks.values() if t.is_confirmed]

        cost_matrix = np.full((n_tracks, n_dets), fill_value=1e5, dtype=np.float32)

        for i, tid in enumerate(active_track_ids):
            track = self._tracks[tid]
            pred_b = predicted_boxes[tid]
            gate = self.iou_gate if track.hits >= 2 else self.iou_gate_birth

            for j, det in enumerate(detections):
                if getattr(self, "class_aware", True):
                    # Class compatibility check (keep conveyor packaging synonyms compatible; never merge person with package)
                    t_cn = (track.class_name or "").lower()
                    d_cn = (det.class_name or "").lower()
                    _pkg_terms = ("sack", "box", "bag", "package", "parcel", "carton", "pillow")
                    t_is_pkg = any(k in t_cn for k in _pkg_terms)
                    d_is_pkg = any(k in d_cn for k in _pkg_terms)
                    same_family = (t_cn == d_cn) or (t_is_pkg and d_is_pkg)
                    if not same_family and track.class_id != det.class_id:
                        continue

                iou = max(pred_b.iou(det.box), track.box.iou(det.box))
                dist_pred = ((pred_b.center[0] - det.box.center[0])**2 + (pred_b.center[1] - det.box.center[1])**2)**0.5
                dist_raw = ((track.box.center[0] - det.box.center[0])**2 + (track.box.center[1] - det.box.center[1])**2)**0.5
                # A following sack can overlap the departing one while its center
                # jumps back towards the loader. Don't recycle a counted ID.
                if (track.is_counted and det.metadata.get("printed_sack")
                        and dist_raw > 0.09 and dist_pred > 0.09):
                    continue
                cap = float(getattr(self, "max_zero_iou_dist", 0.22))
                # Bidirectional subjects (people turning around at a doorway) compare against
                # both extrapolated and last raw position so velocity overshoot never breaks tracks.
                dist = min(dist_pred, dist_raw) if cap > 0.25 else dist_pred
                # Cap zero-IoU jump distance (tight 0.22 on conveyor belts; configurable higher for doorway walkers at ~1-2 FPS)
                max_allowed = min(cap, max(0.08, pred_b.width * self.birth_travel_widths_per_sec * dt))

                if iou >= gate:
                    cost_matrix[i, j] = 1.0 - iou
                elif track.hits < 2 and dist <= max_allowed:
                    cost_matrix[i, j] = 1.0 + dist
                elif dist <= (max_allowed if cap > 0.25 else max_allowed * 0.75):
                    # Allow distance-gated matching if IoU degraded due to rapid speed changes or turn-arounds
                    cost_matrix[i, j] = 2.0 + dist

        row_ind, col_ind = linear_sum_assignment(cost_matrix)

        matched_tracks = set()
        matched_dets = set()

        for r, c in zip(row_ind, col_ind):
            if cost_matrix[r, c] < 1e4:
                tid = active_track_ids[r]
                det = detections[c]
                self._update_track(self._tracks[tid], det, ts, dt)
                matched_tracks.add(tid)
                matched_dets.add(c)

        # Unmatched detections create new tracks
        for j, det in enumerate(detections):
            if j not in matched_dets and det.confidence >= self.high_threshold:
                self._create_track(det, ts)

        self._prune_lost_tracks()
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

    def _update_track(self, track: TrackedObject, det: Detection, ts: float, dt: float):
        old_cx, old_cy = track.box.center
        new_cx, new_cy = det.box.center
        
        # Velocity update: first real estimate sets velocity directly, subsequent uses alpha smoothing
        if dt > 0:
            inst_vx = (new_cx - old_cx) / dt
            inst_vy = (new_cy - old_cy) / dt
            if track.hits <= 1:
                track.velocity = (inst_vx, inst_vy)
            else:
                track.velocity = (
                    0.5 * track.velocity[0] + 0.5 * inst_vx,
                    0.5 * track.velocity[1] + 0.5 * inst_vy
                )

        track.box = det.box
        track.confidence = det.confidence
        _generic = {"moving_item", "moving_bright_item", "item", "object"}
        if (det.class_name or "").strip().lower() not in _generic or (track.class_name or "").strip().lower() in _generic:
            track.class_id = det.class_id
            track.class_name = det.class_name
        track.hits += 1
        track.time_since_update = 0
        track.history.append((ts, new_cx, new_cy))
        if len(track.history) > 60:
            track.history.pop(0)
        if track.hits >= self.min_hits_to_confirm:
            track.is_confirmed = True

    def _prune_lost_tracks(self):
        to_delete = [
            tid for tid, t in self._tracks.items()
            if t.time_since_update > self.max_lost_frames
        ]
        for tid in to_delete:
            del self._tracks[tid]
