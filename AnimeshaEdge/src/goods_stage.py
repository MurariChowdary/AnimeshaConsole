"""Counting goods off a conveyor belt -- the counting chain, pointed at sacks.

    Camera -> goods detect -> track -> line crossing -> sacks received, by type

This is count_stage.py's chain with a different detector and a different
question. Nothing about how a crossing is decided changed: a sack is a tracked
box, the line has a hysteresis band, and a crossing is committed only when the
sack leaves the band on the far side from where it entered -- crossing.py and
tracker.py are used as they are, because a belt is the *easy* case for them.
Sacks go one way, at a steady speed, past a fixed camera, and nobody turns round
in the doorway.

Two things are new:

**Each counted sack is given a type.** Either the colour that covered most of its
box, voted across every frame it was tracked (`--type-by colour`, the default --
see goods_colour.py), or the class the detector named it
(`--type-by class`, for a model trained with one class per product). Colour needs
no retraining when a new colour turns up; class is right when two products look
alike and only the print tells them apart.

**Direction is kept.** `in` is received. A sack that crosses back is `out`, and
the figure that matters is net -- see goods_log.py for why both are stored.

**What it cannot do is count what the camera cannot see.** Sacks touching on the
belt merge into one box; one stacked on another is invisible from above. Those
are undercounts no later stage can recover, and the answer is to load the belt
with gaps, not to tune a threshold.
"""

from __future__ import annotations

import time
import uuid
from collections import deque
from pathlib import Path
from . import evidence as media_store

import cv2
import numpy as np

from .crossing import (
    DEFAULT_BAND_FRACTION,
    DEFAULT_MIN_HITS,
    DEFAULT_MIN_SIDE_DWELL,
    CountingLine,
    CrossingCounter,
)
from .draw import CYAN, FONT, draw_counting_line, draw_track
from .goods_colour import Vote, read_colour
from .goods_log import GoodsLog, KindTotal, format_totals
from .tracker import MultiObjectTracker, iou_matrix

TYPE_BY = ("colour", "class")

# Same floor as count_stage.py, for the same reason: the tracker's association
# degrades below roughly this many detections a second -- see tracker.py. Belts
# are slower than doorways, so this is a warning, not a cliff.
DETECTION_RATE_FLOOR = 10.0

# A detection is credited to a track, for class voting, only if their boxes
# overlap at least this much. The tracker does not expose which detection fed
# which track, and a label taken from a neighbouring sack would be a wrong type.
LABEL_MATCH_IOU = 0.30

UNKNOWN = "unknown"


class GoodsStage:
    """Detect sacks, track them, and record each line crossing once, with a type."""

    def __init__(
        self,
        detector,
        line: CountingLine,
        camera_id: str,
        log: GoodsLog | None = None,
        delivery_id: int | None = None,
        type_by: str = "colour",
        anchor: str = "centroid",
        min_hits: int = DEFAULT_MIN_HITS,
        min_side_dwell: int = DEFAULT_MIN_SIDE_DWELL,
        roi: tuple[float, float, float, float] | None = None,
        evidence_dir: str | Path | None = None,
    ) -> None:
        if type_by not in TYPE_BY:
            raise ValueError(f"type_by must be one of {TYPE_BY}, got {type_by!r}")
        if log is not None and delivery_id is None:
            raise ValueError("a log needs a delivery_id to write counts against")
        # Injectable so the tests can drive this with scripted detections.
        self.detector = detector
        self.line = line
        self.camera_id = camera_id
        self.log = log
        self.delivery_id = delivery_id
        self.type_by = type_by
        self.anchor = anchor
        self.roi = roi
        self.evidence_dir = Path(evidence_dir) if evidence_dir else None
        if self.evidence_dir is not None:
            self.evidence_dir.mkdir(parents=True, exist_ok=True)

        self.tracker = MultiObjectTracker()
        self.counter = CrossingCounter(
            line, min_hits=min_hits, min_side_dwell=min_side_dwell, anchor=anchor)

        self.roi_px = None
        self.tracks: list = []
        self.detect_times: deque[float] = deque(maxlen=30)
        self.votes: dict[int, Vote] = {}
        # The largest crop each live track has offered -- the evidence picture.
        # A bigger crop shows more of the sack, and the best one is wanted for
        # a disputed shortage, not the last blurred one.
        self.best_crops: dict[int, np.ndarray] = {}
        self.totals: dict[str, KindTotal] = {}
        self.last_kind: dict[int, str] = {}

    # -- per frame ----------------------------------------------------------

    def track(self, frame: np.ndarray, now: float) -> list:
        """Detect sacks, advance the tracks and fold this frame into each one's vote."""
        if self.roi is not None and self.roi_px is None:
            height, width = frame.shape[:2]
            rx, ry, rw, rh = self.roi
            self.roi_px = (int(rx * width), int(ry * height), int(rw * width), int(rh * height))

        started = time.perf_counter()
        detections = self.detector.detect(frame, roi=self.roi_px)
        self.detect_times.append(time.perf_counter() - started)
        self.tracks = self.tracker.update(detections, now=now)

        labels = self._labels_for(detections) if self.type_by == "class" else {}
        for track in self.tracks:
            x1, y1, x2, y2 = (int(v) for v in track.box)
            x1, y1 = max(x1, 0), max(y1, 0)
            crop = frame[y1:y2, x1:x2]
            if crop.size == 0:
                continue
            vote = self.votes.setdefault(track.track_id, Vote())
            if self.type_by == "colour":
                vote.add_reading(read_colour(crop))
            elif track.track_id in labels:
                label, score = labels[track.track_id]
                vote.add(label, score)
            held = self.best_crops.get(track.track_id)
            if held is None or crop.size > held.size:
                self.best_crops[track.track_id] = crop.copy()
        return self.tracks

    def _labels_for(self, detections: list) -> dict[int, tuple[str, float]]:
        """The class the detector gave each track, matched by box overlap."""
        if not self.tracks or not detections:
            return {}
        overlaps = iou_matrix(
            np.array([t.box for t in self.tracks], dtype=np.float32),
            np.array([d.xyxy for d in detections], dtype=np.float32))
        labels = {}
        for row, track in enumerate(self.tracks):
            column = int(overlaps[row].argmax())
            if overlaps[row, column] >= LABEL_MATCH_IOU:
                detection = detections[column]
                labels[track.track_id] = (getattr(detection, "label", "") or UNKNOWN,
                                          detection.score)
        return labels

    def kind_for(self, track_id: int) -> tuple[str, float]:
        """What this sack is called, and how much of the vote that name won."""
        vote = self.votes.get(track_id)
        won = vote.winner() if vote else None
        return won if won else (UNKNOWN, 0.0)

    def cross(self, frame_shape, now: float) -> list:
        """Record the crossings this frame committed. Returns them."""
        recorded = []
        for crossing in self.counter.update(self.tracks, frame_shape, now):
            kind, confidence = self.kind_for(crossing.track_id)
            total = self.totals.setdefault(kind, KindTotal(kind))
            if crossing.direction == "in":
                total.received += 1
            else:
                total.returned += 1
            if crossing.provisional:
                total.provisional += 1
            recorded.append(crossing)

            image = self._save_evidence(crossing.track_id, kind)
            flag = "  [provisional]" if crossing.provisional else ""
            print(f"[{time.strftime('%H:%M:%S')}] sack #{crossing.track_id:<4} "
                  f"{crossing.direction.upper():<3} {kind:<8} "
                  f"({confidence:.0%})  {kind} total {total.net}{flag}")
            if self.log is not None:
                self.log.record(
                    self.delivery_id, crossing.track_id, kind, crossing.direction,
                    self.camera_id, provisional=crossing.provisional,
                    confidence=round(confidence, 3), image=image)

        live = {t.track_id for t in self.tracker.tracks}
        for table in (self.votes, self.best_crops):
            for stale in [k for k in table if k not in live]:
                del table[stale]
        return recorded

    def _save_evidence(self, track_id: int, kind: str) -> str | None:
        """One picture per counted sack, so a disputed shortage can be looked at."""
        crop = self.best_crops.get(track_id)
        if self.evidence_dir is None or crop is None:
            return None
        path = self.evidence_dir / f"{kind}-{track_id}-{uuid.uuid4().hex[:8]}.jpg"
        media_store.imwrite(str(path), crop)
        return str(path)

    # -- display ------------------------------------------------------------

    def draw(self, frame: np.ndarray) -> None:
        draw_counting_line(frame, self.line)
        for track in self.tracks:
            draw_track(frame, track, anchor=self.anchor)
            kind, _ = self.kind_for(track.track_id)
            x1, _, _, y2 = track.box.astype(int)
            cv2.putText(frame, kind, (x1 + 4, y2 + 18), FONT, 0.6, CYAN, 2, cv2.LINE_AA)

    def detect_fps(self) -> float:
        if not self.detect_times:
            return 0.0
        return 1.0 / (sum(self.detect_times) / len(self.detect_times))

    def hud_lines(self, loop_fps: float, delivery_ref: str | None = None) -> list[str]:
        received = sum(t.net for t in self.totals.values())
        lines = [f"RECEIVED {received}" + (f"    delivery {delivery_ref}" if delivery_ref else "")]
        for kind in sorted(self.totals):
            lines.append(f"  {kind}  {self.totals[kind].net}")
        lines.append(f"tracks {len(self.tracks)}   loop {loop_fps:4.1f} fps   "
                     f"detect {self.detect_fps():4.1f} fps")
        if loop_fps and loop_fps < DETECTION_RATE_FLOOR:
            lines.append(f"LOW DETECTION RATE -- association degrades below "
                         f"{DETECTION_RATE_FLOOR:.0f} fps")
        provisional = sum(t.provisional for t in self.totals.values())
        crossings = sum(t.received + t.returned for t in self.totals.values())
        if provisional:
            lines.append(f"provisional {provisional} of {crossings} -- check coverage")
        return lines

    def summary(self, expected: dict[str, int] | None = None) -> None:
        for line in format_totals(self.totals, expected, indent=""):
            print(line)
        crossings = sum(t.received + t.returned for t in self.totals.values())
        provisional = sum(t.provisional for t in self.totals.values())
        if provisional:
            print(f"provisional {provisional} of {crossings} -- sacks first seen inside the "
                  f"band, direction inferred; a high share means the camera sees too little "
                  f"belt either side of the line")

    def close(self) -> None:
        if self.log is not None:
            self.log.close()
