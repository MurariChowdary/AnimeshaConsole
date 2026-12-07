"""Shared video timing, independent ROI/line geometry, and counting summary utilities."""

from __future__ import annotations

import math
from typing import Any, Optional, Tuple


class VideoTimestampClock:
    """Monotonic video-time clock preferring decoder PTS (ms) with FPS fallback."""

    def __init__(self, fps: float = 25.0, prefer_decoder_pts: bool = True) -> None:
        clean_fps = float(fps) if (fps and math.isfinite(fps) and 1.0 <= fps <= 240.0) else 25.0
        self.fps = clean_fps
        self.frame_dt = 1.0 / clean_fps
        self.prefer_decoder_pts = prefer_decoder_pts
        self._last_raw_pts: Optional[float] = None
        self._last_emitted: Optional[float] = None
        self._loop_offset: float = 0.0
        self._pts_reliable_streak: int = 0

    def reset(self) -> None:
        self._last_raw_pts = None
        self._last_emitted = None
        self._loop_offset = 0.0
        self._pts_reliable_streak = 0

    def on_loop(self) -> None:
        """Advance base offset smoothly when looping a file source so timestamps never rewind."""
        if self._last_emitted is not None:
            self._loop_offset = self._last_emitted + self.frame_dt
        self._last_raw_pts = None
        self._pts_reliable_streak = 0

    def next_timestamp(self, pos_msec: Optional[float], frame_index: int) -> float:
        """Return strictly non-decreasing video timestamp in seconds."""
        fallback = max(0, frame_index - 1) * self.frame_dt
        if self._last_emitted is not None:
            fallback_step = (self._last_emitted - self._loop_offset) + self.frame_dt
            if fallback < fallback_step:
                fallback = fallback_step

        raw_pts: Optional[float] = None
        if self.prefer_decoder_pts and pos_msec is not None:
            try:
                ms = float(pos_msec)
                if math.isfinite(ms) and ms >= 0.0:
                    cand = ms / 1000.0
                    # Reject frozen/0ms decoder PTS on frames > 1 or unreasonable >10s jumps without seek
                    if self._last_raw_pts is None:
                        if frame_index <= 2 or cand > 0.0:
                            raw_pts = cand
                    else:
                        dt = cand - self._last_raw_pts
                        if 0.001 <= dt <= 5.0:
                            raw_pts = cand
            except (TypeError, ValueError):
                raw_pts = None

        if raw_pts is not None:
            self._last_raw_pts = raw_pts
            self._pts_reliable_streak += 1
            ts = self._loop_offset + raw_pts
        else:
            ts = self._loop_offset + fallback

        if self._last_emitted is not None and ts <= self._last_emitted:
            ts = self._last_emitted + self.frame_dt
        self._last_emitted = ts
        return ts


def _parse_four_floats(raw: Any) -> Optional[Tuple[float, float, float, float]]:
    if raw is None:
        return None
    try:
        if isinstance(raw, (list, tuple)) and len(raw) == 4:
            vals = [float(v) for v in raw]
        else:
            parts = [p.strip() for p in str(raw).split(",") if p.strip()]
            if len(parts) != 4:
                return None
            vals = [float(v) for v in parts]
        if not all(math.isfinite(v) for v in vals):
            return None
        return (
            max(0.0, min(1.0, vals[0])),
            max(0.0, min(1.0, vals[1])),
            max(0.0, min(1.0, vals[2])),
            max(0.0, min(1.0, vals[3])),
        )
    except (TypeError, ValueError):
        return None


def resolve_roi_and_line(
    line_raw: Any,
    roi_raw: Any = None,
    roi_enabled: Optional[bool] = None,
    ai_config: Optional[dict[str, Any]] = None,
    flip: bool = False,
    legacy_roi_mode: bool = False,
) -> Tuple[Optional[Tuple[float, float, float, float]], Tuple[Tuple[float, float], Tuple[float, float]], bool]:
    """Resolve independent detection ROI rectangle and virtual counting line.

    Returns (roi_bounds_or_None, (p1, p2), used_legacy_2d_roi).
    User-specified diagonal/vertical/horizontal lines are preserved instead of
    being overwritten into horizontal lines when ROI is active.
    """
    roi_cfg = (ai_config or {}).get("roi") or {}
    parsed_line = _parse_four_floats(line_raw)
    parsed_roi = _parse_four_floats(roi_raw)

    eff_roi_enabled = bool(roi_enabled) if roi_enabled is not None else bool(roi_cfg.get("enabled", False))
    if parsed_roi is None and eff_roi_enabled:
        parsed_roi = _parse_four_floats(roi_cfg.get("bounds"))

    roi_box: Optional[Tuple[float, float, float, float]] = None
    if eff_roi_enabled and parsed_roi is not None:
        rx1, ry1 = min(parsed_roi[0], parsed_roi[2]), min(parsed_roi[1], parsed_roi[3])
        rx2, ry2 = max(parsed_roi[0], parsed_roi[2]), max(parsed_roi[1], parsed_roi[3])
        if (rx2 - rx1) >= 0.05 and (ry2 - ry1) >= 0.05:
            roi_box = (rx1, ry1, rx2, ry2)

    used_legacy_2d = False
    if parsed_line is not None:
        x1, y1, x2, y2 = parsed_line
        # Only interpret line_raw as a 2D ROI rectangle if caller explicitly asked for legacy_roi_mode
        # AND no separate roi_raw was provided.
        is_box_coords = abs(x2 - x1) >= 0.05 and abs(y2 - y1) >= 0.05
        if legacy_roi_mode and parsed_roi is None and is_box_coords:
            rx1, ry1 = min(x1, x2), min(y1, y2)
            rx2, ry2 = max(x1, x2), max(y1, y2)
            if roi_box is None:
                roi_box = (rx1, ry1, rx2, ry2)
            ey = ry1 + (ry2 - ry1) * (0.35 if flip else 0.55)
            p1, p2 = (rx1, ey), (rx2, ey)
            used_legacy_2d = True
        else:
            # Preserve exact user line (vertical, horizontal, or diagonal)
            p1, p2 = (x1, y1), (x2, y2)
            dx = p2[0] - p1[0]
            dy = p2[1] - p1[1]
            if (dx * dx + dy * dy) < 1e-4:
                p1, p2 = (0.5, 0.0), (0.5, 1.0)
    else:
        p1, p2 = (0.5, 0.0), (0.5, 1.0)

    if flip and not used_legacy_2d:
        p1, p2 = p2, p1

    return roi_box, (p1, p2), used_legacy_2d


def compute_counting_summary(
    in_count: int,
    out_count: int,
    unique_count: int,
    production_direction: str = "both",
) -> dict[str, int]:
    """Maintain forward, reverse, total crossings, net, unique, and configured production count."""
    fwd = max(0, int(in_count))
    rev = max(0, int(out_count))
    total_crossings = fwd + rev
    net_count = fwd - rev
    unique = max(0, int(unique_count))
    d = (production_direction or "both").strip().lower()
    if d == "in":
        prod = fwd
    elif d == "out":
        prod = rev
    else:
        prod = total_crossings
    return {
        "forward_count": fwd,
        "reverse_count": rev,
        "total_crossings": total_crossings,
        "net_count": net_count,
        "unique_products": unique,
        "production_count": prod,
    }
