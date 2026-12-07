"""
Virtual Counting Line with Margin Band Hysteresis.
Calculates signed distance, directional side, and band transitions.
"""

from typing import Tuple, Dict, Any
import numpy as np


class VirtualLine:
    """
    Directional counting line defined in normalized coordinates [0.0, 1.0].
    p1 = (x1, y1), p2 = (x2, y2).
    """

    def __init__(self, x1: float, y1: float, x2: float, y2: float, 
                 margin_norm: float = 0.05,
                 name: str = "main_line"):
        self.x1 = float(x1)
        self.y1 = float(y1)
        self.x2 = float(x2)
        self.y2 = float(y2)
        self.margin_norm = float(margin_norm)
        self.name = name

        dx = self.x2 - self.x1
        dy = self.y2 - self.y1
        self._length = (dx * dx + dy * dy) ** 0.5
        if self._length < 1e-6:
            self._length = 1e-6

        # Unit normal vector (pointing towards side +1)
        self.nx = -dy / self._length
        self.ny = dx / self._length

    @property
    def length(self) -> float:
        return self._length

    def signed_distance(self, x: float, y: float) -> float:
        """
        Computes signed perpendicular distance from (x, y) to line segment.
        Returns positive on side +1, negative on side -1.
        """
        # Distance formula: ((x2 - x1)*(y1 - y) - (x1 - x)*(y2 - y1)) / length
        num = (self.x2 - self.x1) * (y - self.y1) - (self.y2 - self.y1) * (x - self.x1)
        return float(num / self._length)

    def get_side(self, x: float, y: float) -> int:
        """
        Returns:
          -1 if point is on the negative side beyond margin band
          +1 if point is on the positive side beyond margin band
           0 if point is inside the neutral margin band
        """
        d = self.signed_distance(x, y)
        if d < -self.margin_norm:
            return -1
        elif d > self.margin_norm:
            return 1
        return 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "p1": [self.x1, self.y1],
            "p2": [self.x2, self.y2],
            "margin_norm": self.margin_norm
        }
