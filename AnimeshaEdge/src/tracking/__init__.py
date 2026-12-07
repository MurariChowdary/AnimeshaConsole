"""
AnimeshaAI Tracking Package.
Provides verified multi-object tracking adapters and registry.
"""

from .base import TrackedObject, BaseTracker
from .tracker_registry import TrackerRegistry
from .hungarian_tracker import HungarianVelocityTracker
from .centroid_tracker import CentroidProximityTracker
from .bytetrack_adapter import ByteTrackAdapter

__all__ = [
    "TrackedObject", "BaseTracker",
    "TrackerRegistry",
    "HungarianVelocityTracker", "CentroidProximityTracker", "ByteTrackAdapter"
]
