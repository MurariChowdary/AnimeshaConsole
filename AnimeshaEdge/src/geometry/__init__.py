"""
AnimeshaAI Geometry Package.
Provides coordinate transformations, virtual line hysteresis, and directional counting.
"""

from .transformer import GeometryTransformer
from .virtual_line import VirtualLine
from .crossing_engine import DirectionalCountingEngine, CrossingEvent

__all__ = [
    "GeometryTransformer", "VirtualLine", "DirectionalCountingEngine", "CrossingEvent"
]
