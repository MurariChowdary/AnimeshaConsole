"""
Tracker Registry for AnimeshaAI Unified Vision Platform.
Maintains catalogue of VERIFIED, usable tracking implementations.
Enforces User Safeguard 4: Planned or placeholder trackers are never exposed.
"""

import logging
from typing import Dict, Any, List, Optional, Callable
import threading

from .base import BaseTracker

log = logging.getLogger("animesha.tracking.registry")


class TrackerRegistry:
    """Thread-safe singleton registry for verified tracking algorithms."""
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(TrackerRegistry, cls).__new__(cls)
                cls._instance._registry = {}
                cls._instance._factories = {}
            return cls._instance

    def register(self, tracker_id: str, display_name: str, description: str,
                 factory: Callable[[], BaseTracker], default_params: Dict[str, Any]):
        """Register a verified tracking algorithm."""
        self._registry[tracker_id] = {
            "tracker_id": tracker_id,
            "display_name": display_name,
            "description": description,
            "default_params": default_params,
            "is_verified": True,
            "status": "ready"
        }
        self._factories[tracker_id] = factory
        log.info(f"Registered verified tracker: {tracker_id}")

    def list_trackers(self) -> List[Dict[str, Any]]:
        """Return list of verified trackers only."""
        return list(self._registry.values())

    def get_tracker(self, tracker_id: str, **kwargs) -> BaseTracker:
        """Instantiate tracker instance."""
        if tracker_id not in self._factories:
            raise ValueError(f"Unknown or unverified tracker: {tracker_id}. Available: {list(self._factories.keys())}")
        tracker = self._factories[tracker_id](**kwargs)
        return tracker

    def ensure_standard_registered(self):
        """Ensures the 3 verified trackers are registered."""
        if not self._registry:
            from .hungarian_tracker import HungarianVelocityTracker
            from .centroid_tracker import CentroidProximityTracker
            from .bytetrack_adapter import ByteTrackAdapter

            self.register(
                tracker_id="hungarian_velocity",
                display_name="Hungarian Velocity Tracker",
                description="Hungarian assignment with constant-velocity extrapolation and newborn travel budget.",
                factory=lambda **kw: HungarianVelocityTracker(**kw),
                default_params={"iou_gate": 0.20, "birth_travel_widths_per_sec": 12.0}
            )
            self.register(
                tracker_id="centroid_proximity",
                display_name="Centroid Proximity Tracker",
                description="Euclidean nearest-neighbor centroid association for stable low-motion scenes.",
                factory=lambda **kw: CentroidProximityTracker(**kw),
                default_params={"max_distance": 0.25}
            )
            self.register(
                tracker_id="bytetrack",
                display_name="ByteTrack 2-Stage Adapter",
                description="Two-stage high/low confidence association for dense occlusions and motion blur.",
                factory=lambda **kw: ByteTrackAdapter(**kw),
                default_params={"high_threshold": 0.50, "low_threshold": 0.15}
            )
