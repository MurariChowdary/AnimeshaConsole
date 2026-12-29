"""
ByteTrack Two-Stage Association Tracker Adapter for AnimeshaAI.
Maintains tracks through severe occlusions and motion blur by matching
low-confidence detections in a secondary assignment pass.
"""

from typing import List, Dict, Any, Optional
try:
    from ..ai.base import Detection
except ImportError:
    from ai.base import Detection
from .base import BaseTracker, TrackedObject
from .hungarian_tracker import HungarianVelocityTracker


class ByteTrackAdapter(BaseTracker):
    """ByteTrack adapter providing 2-pass association."""

    def __init__(self,
                 high_threshold: float = 0.50,
                 low_threshold: float = 0.15,
                 iou_gate: float = 0.25,
                 max_lost_frames: int = 20):
        self.core = HungarianVelocityTracker(
            high_threshold=high_threshold,
            low_threshold=low_threshold,
            iou_gate=iou_gate,
            max_lost_frames=max_lost_frames
        )

    def reset(self) -> None:
        self.core.reset()

    def get_info(self) -> Dict[str, Any]:
        return {
            "type": "ByteTrackAdapter",
            "high_threshold": self.core.high_threshold,
            "low_threshold": self.core.low_threshold,
            "iou_gate": self.core.iou_gate
        }

    def update(self, detections: List[Detection], timestamp: Optional[float] = None) -> List[TrackedObject]:
        # Uses the dual-threshold Hungarian velocity implementation
        return self.core.update(detections, timestamp)
