"""
Geometry Transformer for AnimeshaAI Unified Vision Platform.
Handles normalized [0.0, 1.0] and pixel coordinate projections,
aspect-ratio scaling, and nested ROI coordinate translations.
"""

from typing import Tuple, List, Optional
import numpy as np
try:
    from ..ai.base import BoundingBox
except ImportError:
    from ai.base import BoundingBox


class GeometryTransformer:
    """Coordinate transformation utilities across resolutions and ROIs."""

    @staticmethod
    def norm_to_pixel(norm_x: float, norm_y: float, img_w: int, img_h: int) -> Tuple[int, int]:
        px = int(round(norm_x * img_w))
        py = int(round(norm_y * img_h))
        return (max(0, min(img_w - 1, px)), max(0, min(img_h - 1, py)))

    @staticmethod
    def pixel_to_norm(pixel_x: float, pixel_y: float, img_w: int, img_h: int) -> Tuple[float, float]:
        if img_w <= 0 or img_h <= 0:
            return (0.0, 0.0)
        return (max(0.0, min(1.0, pixel_x / img_w)), max(0.0, min(1.0, pixel_y / img_h)))

    @staticmethod
    def roi_to_full_frame(box_in_roi: BoundingBox, roi: BoundingBox) -> BoundingBox:
        """Transforms a normalized box within an ROI back to full-frame normalized coords."""
        roi_w = roi.width
        roi_h = roi.height
        fx1 = roi.x1 + box_in_roi.x1 * roi_w
        fy1 = roi.y1 + box_in_roi.y1 * roi_h
        fx2 = roi.x1 + box_in_roi.x2 * roi_w
        fy2 = roi.y1 + box_in_roi.y2 * roi_h
        return BoundingBox(fx1, fy1, fx2, fy2)

    @staticmethod
    def full_frame_to_roi(box: BoundingBox, roi: BoundingBox) -> Optional[BoundingBox]:
        """Maps a full-frame normalized box into ROI-relative normalized coords."""
        roi_w = roi.width
        roi_h = roi.height
        if roi_w <= 0 or roi_h <= 0:
            return None
        rx1 = (box.x1 - roi.x1) / roi_w
        ry1 = (box.y1 - roi.y1) / roi_h
        rx2 = (box.x2 - roi.x1) / roi_w
        ry2 = (box.y2 - roi.y1) / roi_h
        return BoundingBox(max(0.0, rx1), max(0.0, ry1), min(1.0, rx2), min(1.0, ry2))
