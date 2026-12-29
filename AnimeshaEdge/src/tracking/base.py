"""
Base Tracking Abstractions for AnimeshaAI Unified Vision Platform.
Provides standardized TrackedObject representations and BaseTracker interface.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Tuple, Deque
from collections import deque
import time

try:
    from ..ai.base import BoundingBox, Detection
except ImportError:
    from ai.base import BoundingBox, Detection


@dataclass
class TrackedObject:
    """Individual tracked entity across video frames."""
    track_id: int
    box: BoundingBox
    class_id: int
    class_name: str
    confidence: float
    history: List[Tuple[float, float, float]] = field(default_factory=list)  # (t, cx, cy)
    velocity: Tuple[float, float] = (0.0, 0.0)  # (vx, vy) in normalized units/sec
    hits: int = 1
    age_frames: int = 1
    time_since_update: int = 0
    is_confirmed: bool = False
    
    # User Safeguard 2: Track-specific crossing state validation
    is_counted: bool = False
    counted_direction: Optional[str] = None
    counted_timestamp: Optional[float] = None
    last_crossing_side: Optional[int] = None  # -1, 0, or 1 relative to virtual line
    
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def center(self) -> Tuple[float, float]:
        return self.box.center

    @property
    def total_displacement(self) -> float:
        """Total Euclidean distance traveled from birth to current position."""
        if len(self.history) < 2:
            return 0.0
        x0, y0 = self.history[0][1], self.history[0][2]
        x1, y1 = self.history[-1][1], self.history[-1][2]
        return float(((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5)

    @property
    def active_duration_sec(self) -> float:
        if len(self.history) < 2:
            return 0.0
        return max(0.0, self.history[-1][0] - self.history[0][0])


class BaseTracker(ABC):
    """Abstract interface for multi-object trackers."""

    @abstractmethod
    def reset(self) -> None:
        """Reset internal track states and counter IDs."""
        pass

    @abstractmethod
    def update(self, detections: List[Detection], timestamp: Optional[float] = None) -> List[TrackedObject]:
        """
        Ingest current frame detections and return active confirmed tracks.
        """
        pass

    @abstractmethod
    def get_info(self) -> Dict[str, Any]:
        """Return tracker configuration, algorithm type, and parameters."""
        pass
