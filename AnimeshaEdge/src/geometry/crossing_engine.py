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
                 in_direction_side: int = 1):  # Crossing from -1 to +1 is defined as "IN"
        self.line = line
        self.stationary_suppression_enabled = stationary_suppression_enabled
        self.min_displacement_norm = min_displacement_norm
        self.min_velocity_norm_per_sec = min_velocity_norm_per_sec
        self.min_active_time_sec = min_active_time_sec
        self.min_hits_before_crossing = min_hits_before_crossing
        self.in_direction_side = in_direction_side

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
            # 1. User Safeguard 2: Track-specific crossing state check
            # If this specific track has already been counted in this transit, ignore it
            if track.is_counted:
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

            # Initialize track's origin side if not set
            if track.last_crossing_side is None:
                if len(track.history) >= 2:
                    first_x, first_y = track.history[0][1], track.history[0][2]
                    track.last_crossing_side = self.line.get_side(first_x, first_y)
                else:
                    track.last_crossing_side = curr_side
                    continue

            # Check if track transitioned across the line from one side to the opposite side
            origin_side = track.last_crossing_side
            if origin_side != 0 and curr_side != 0 and curr_side != origin_side:
                # A crossing occurred!
                direction = "IN" if curr_side == self.in_direction_side else "OUT"
                
                # Mark track as counted (Track-specific validation!)
                track.is_counted = True
                track.counted_direction = direction
                track.counted_timestamp = ts
                track.last_crossing_side = curr_side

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
                        "destination_side": curr_side
                    }
                )
                self.events.append(event)
                new_crossings.append(event)
                log.info(f"Crossed line: Track {track.track_id} ({track.class_name}) -> {direction} (Total: {self.total_count})")

        return new_crossings
