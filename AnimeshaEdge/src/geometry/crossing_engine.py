"""
Directional Counting & Configurable Stationary Suppression Engine.
Enforces User Safeguard 1: Stationary suppression accounts for resolution, elapsed time,
and track history rather than hardcoded pixels. Slow-moving objects are preserved.
Enforces User Safeguard 2: Track-specific crossing state validation prevents duplicate
events without mutual suppression of consecutive objects.
"""

from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass, field
import time
import logging

try:
    from ..tracking.base import TrackedObject
except ImportError:
    from tracking.base import TrackedObject
from .virtual_line import VirtualLine

log = logging.getLogger("animesha.geometry.crossing")


@dataclass
class CrossingEvent:
    event_id: str
    track_id: int
    timestamp: float
    direction: str  # "IN" or "OUT"
    class_name: str
    confidence: float
    center: Tuple[float, float]
    box: Tuple[float, float, float, float]
    metadata: Dict[str, Any] = field(default_factory=dict)


class DirectionalCountingEngine:
    """
    Evaluates tracked objects against virtual lines with hysteresis,
    configurable stationary suppression, and track-specific crossing validation.
    """

    def __init__(self, line: VirtualLine,
                 # User Safeguard 1: Configurable stationary suppression
                 stationary_suppression_enabled: bool = True,
                 min_displacement_norm: float = 0.03,  # Minimum displacement over track lifetime
                 min_velocity_norm_per_sec: float = 0.015,  # Slow movement floor (e.g. 1.5% frame / sec)
                 min_active_time_sec: float = 0.20,  # Minimum track existence time before crossing
                 min_hits_before_crossing: int = 3,
                 in_direction_side: int = 1,  # Crossing from -1 to +1 is defined as "IN"
                 allow_reverse_recross: bool = False,
                 recross_cooldown_sec: float = 1.5):
        self.line = line
        self.stationary_suppression_enabled = stationary_suppression_enabled
        self.min_displacement_norm = min_displacement_norm
        self.min_velocity_norm_per_sec = min_velocity_norm_per_sec
        self.min_active_time_sec = min_active_time_sec
        self.min_hits_before_crossing = min_hits_before_crossing
        self.in_direction_side = in_direction_side
        self.allow_reverse_recross = allow_reverse_recross
        self.recross_cooldown_sec = recross_cooldown_sec

        self.total_count = 0
        self.in_count = 0
        self.out_count = 0
        self.events: List[CrossingEvent] = []

    def reset(self):
        self.total_count = 0
        self.in_count = 0
        self.out_count = 0
        self.events.clear()

    def update(self, tracks: List[TrackedObject], timestamp: Optional[float] = None,
               frame_width: int = 1920, frame_height: int = 1080) -> List[CrossingEvent]:
        """
        Evaluates tracks and returns newly triggered CrossingEvents.
        """
        ts = timestamp if timestamp is not None else time.time()
        new_crossings: List[CrossingEvent] = []

        for track in tracks:
            # 1. Track-specific crossing gate:
            # Conveyor mode counts each track once; doorway people counting allows
            # a continuous person track that later walks back across the line
            # (after recross_cooldown_sec) to trigger the opposite direction.
            if track.is_counted:
                if not self.allow_reverse_recross:
                    continue
                if track.counted_timestamp is not None and (ts - float(track.counted_timestamp)) < self.recross_cooldown_sec:
                    continue

            # Must have minimum history
            if track.hits < self.min_hits_before_crossing:
                continue

            # 2. User Safeguard 1: Configurable Stationary Suppression
            if self.stationary_suppression_enabled:
                disp = track.total_displacement
                dur = track.active_duration_sec
                
                # Check displacement
                if disp < self.min_displacement_norm:
                    # Not enough spatial displacement to be a genuine transit
                    continue
                
                # Calculate velocity accounting for frame resolution and track history
                if dur > 0:
                    eff_velocity = disp / dur
                    # Check velocity floor (slow-moving objects with consistent displacement are preserved)
                    if eff_velocity < self.min_velocity_norm_per_sec and dur > 1.5:
                        # Stalled or stationary object lingering indefinitely
                        continue

            # 3. Virtual Line Signed Distance and Margin Band Transition
            cx, cy = track.center
            curr_side = self.line.get_side(cx, cy)

            # Initialize track's origin side from history; NEVER lock origin_side to 0 inside deadband
            if track.last_crossing_side in (None, 0):
                origin = 0
                for _, hx, hy in track.history:
                    s = self.line.get_side(hx, hy)
                    if s != 0:
                        origin = s
                        break
                if origin == 0 and track.history:
                    first_d = self.line.signed_distance(track.history[0][1], track.history[0][2])
                    if abs(first_d) >= 0.01:
                        origin = -1 if first_d < 0 else 1
                track.last_crossing_side = origin if origin != 0 else None
                if track.last_crossing_side is None:
                    continue

            # If current centroid is inside the band, allow clean cross if displacement confirms clear side flip
            eff_curr = curr_side
            if eff_curr == 0 and self.line.margin_norm > 0:
                curr_d = self.line.signed_distance(cx, cy)
                if abs(curr_d) >= 0.015:
                    eff_curr = -1 if curr_d < 0 else 1

            # Check if track transitioned across the line from one side to the opposite side
            origin_side = track.last_crossing_side
            if origin_side != 0 and eff_curr != 0 and eff_curr != origin_side:
                # A crossing occurred!
                direction = "IN" if eff_curr == self.in_direction_side else "OUT"
                
                # Mark track as counted (Track-specific validation!)
                track.is_counted = True
                track.counted_direction = direction
                track.counted_timestamp = ts
                track.last_crossing_side = eff_curr

                self.total_count += 1
                if direction == "IN":
                    self.in_count += 1
                else:
                    self.out_count += 1

                event = CrossingEvent(
                    event_id=f"evt_{track.track_id}_{int(ts*1000)}",
                    track_id=track.track_id,
                    timestamp=ts,
                    direction=direction,
                    class_name=track.class_name,
                    confidence=track.confidence,
                    center=(cx, cy),
                    box=(track.box.x1, track.box.y1, track.box.x2, track.box.y2),
                    metadata={
                        "displacement_norm": track.total_displacement,
                        "duration_sec": track.active_duration_sec,
                        "origin_side": origin_side,
                        "destination_side": eff_curr
                    }
                )
                self.events.append(event)
                new_crossings.append(event)
                log.info(f"Crossed line: Track {track.track_id} ({track.class_name}) -> {direction} (Total: {self.total_count})")

        return new_crossings

    def update_roi_zone(
        self,
        tracks: List[TrackedObject],
        roi_bounds: Tuple[float, float, float, float],
        timestamp: Optional[float] = None,
        min_transit_norm: float = 0.07,
    ) -> List[CrossingEvent]:
        """2D ROI Zone Gate detector: evaluates tracks completing transit inside an ROI rectangle
        in addition to virtual line transitions, preventing fast/tilted bags from being missed."""
        events = self.update(tracks, timestamp=timestamp)
        ts = timestamp if timestamp is not None else time.time()
        rx1, ry1, rx2, ry2 = roi_bounds
        rw = max(0.05, rx2 - rx1)
        rh = max(0.05, ry2 - ry1)

        for track in tracks:
            if track.is_counted or track.hits < self.min_hits_before_crossing or not track.history:
                continue
            disp = track.total_displacement
            if disp < max(self.min_displacement_norm, min_transit_norm):
                continue
            fx, fy = track.history[0][1], track.history[0][2]
            cx, cy = track.center
            if not (rx1 <= cx <= rx2 and ry1 <= cy <= ry2):
                continue

            # Check dominant travel across ROI zone midpoint along active flow axis
            dx = cx - fx
            dy = cy - fy
            crossed_mid = False
            if abs(dy) >= abs(dx) and abs(dy) >= rh * 0.20:
                mid_y = ry1 + rh * 0.50
                crossed_mid = (fy < mid_y <= cy) or (fy > mid_y >= cy)
            elif abs(dx) > abs(dy) and abs(dx) >= rw * 0.20:
                mid_x = rx1 + rw * 0.50
                crossed_mid = (fx < mid_x <= cx) or (fx > mid_x >= cx)

            if not crossed_mid:
                continue

            curr_side = self.line.get_side(cx, cy)
            if curr_side == 0:
                curr_d = self.line.signed_distance(cx, cy)
                curr_side = -1 if curr_d < 0 else 1
            direction = "IN" if curr_side == self.in_direction_side else "OUT"

            track.is_counted = True
            track.counted_direction = direction
            track.counted_timestamp = ts
            track.last_crossing_side = curr_side

            self.total_count += 1
            if direction == "IN":
                self.in_count += 1
            else:
                self.out_count += 1

            evt = CrossingEvent(
                event_id=f"evt_{track.track_id}_{int(ts*1000)}",
                track_id=track.track_id,
                timestamp=ts,
                direction=direction,
                class_name=track.class_name,
                confidence=track.confidence,
                center=(cx, cy),
                box=(track.box.x1, track.box.y1, track.box.x2, track.box.y2),
                metadata={
                    "mode": "roi_zone",
                    "displacement_norm": disp,
                    "duration_sec": track.active_duration_sec,
                },
            )
            self.events.append(evt)
            events.append(evt)
            log.info(f"ROI Zone transit: Track {track.track_id} ({track.class_name}) -> {direction} (Total: {self.total_count})")

        return events
