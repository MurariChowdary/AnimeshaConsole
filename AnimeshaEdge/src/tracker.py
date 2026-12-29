"""Multi-object tracking -- stage C of the counting chain.

The detector is stateless. Every tick it hands over a bag of boxes with no
memory: three boxes now, three boxes a moment ago, and nothing saying which is
which. This module answers that question, and it is not a nicety -- **direction
is impossible without it.** Knowing a box sits at x=400 says nothing; knowing
box #41 was at x=300 and is now at x=400 is an entry.

`track.py` already does something adjacent for faces, and deliberately stays
cheap: nearest-centroid within a movement budget, one camera, one or two people.
That is the right call there, where a wrong association costs a mislabelled
face. Here a wrong association costs a *miscount*, so this is the real thing --
predict, then IoU, then Hungarian.

**The prediction step is not optional, which is the part that surprises.** The
natural implementation compares each detection against the track's *last* box.
Measured against this deployment's own geometry -- 3 m ceiling, 90 degree lens,
711 px/m, a head about 128 px across -- that fails outright:

    detection rate     walking 1.4 m/s      hurrying 2.0 m/s
        5 fps           IoU 0.000            IoU 0.000
       10 fps           IoU 0.125            IoU 0.000
       15 fps           IoU 0.317            IoU 0.149
       30 fps           IoU 0.588            IoU 0.460

Against the usual 0.3 gate, a walking person is unmatchable below 15 fps and a
hurrying one below 30. The head simply travels further than its own width
between ticks, so there is no overlap left to measure. Lowering the gate is not
the fix -- that matches anything to anything. Comparing against where the track
is *predicted* to be is, because then only the prediction residual displaces
the box:

    residual  2 cm -> IoU 0.800      residual 10 cm -> IoU 0.286
    residual  5 cm -> IoU 0.565      residual 20 cm -> IoU 0.000

People walk through doorways in straight lines at steady speed, so a
constant-velocity model lands well inside 5 cm and the mechanism is healthy
again. A Kalman filter is the textbook choice; for straight-line doorway motion
it buys little over plain extrapolation, and plain extrapolation is auditable
at a glance.

**A track's first two observations have no velocity to predict with**, so they
get none of that and face the raw table above. Below roughly 11 fps a walking
person's boxes stop overlapping at all, and IoU is not merely small there --
it is exactly 0.000, with no gradient left to rank candidates by. That is the
one place a plain travel budget beats an overlap score, and the one place this
module uses one: see DEFAULT_BIRTH_TRAVEL_WIDTHS_PER_SECOND. It is not the
"lower the gate" the paragraph above rejects -- it is a different measurement,
applied only where IoU has stopped measuring anything, and only to newborns.

**Why Hungarian rather than taking the best match first.** Greedy assignment is
locally optimal and globally wrong. Two tracks, two detections:

        det1    det2
    A   0.90    0.85
    B   0.80    0.05

Greedy takes A->det1 because 0.90 is the largest number available. B is then
stuck with det2 at 0.05, under the gate -- so B goes unmatched and starts
dying, while det2 spawns a fresh track. One lost track, one phantom, from a
single greedy step. Hungarian optimises the total instead: A->1,B->2 scores
0.95 against A->2,B->1 at 1.65, so it takes the second and both tracks survive.
That asymmetric row for B is what a person clipped by the door frame looks
like, which is to say it is the normal case at a doorway rather than a corner
one. Hungarian is O(n^3) in the number of people at your door, so the cost is
irrelevant.

**Not every failure costs the same**, and this decides what is worth hardening:

  * A track lost mid-transit is a missed count. Nothing downstream recovers it.
  * A fragmented track is born inside the band with no origin side, which
    crossing.py has to discard or guess at.
  * An ID switch -- two people swapping identities as they pass -- is very
    nearly harmless. Both still cross the line, both still get counted.

So this tracker is tuned to never drop a track mid-transit, and spends no
effort at all on resolving crossing paths. That trade would be wrong for
re-identification and is right for counting.
"""

from __future__ import annotations

import time as _time
from collections import deque
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

from .detect import Detection

# A detection at or above this is trusted enough to start a track on its own.
# Set to 0.60 to reject inanimate objects (office chairs, coat racks, furniture)
# which occasionally produce spurious detections around 0.50-0.58.
DEFAULT_HIGH_THRESHOLD = 0.60

# ByteTrack's idea, and it earns its place here specifically: a weak detection
# is usually a real person who is motion-blurred or half-behind the door frame,
# not noise. Associating those against *already established* tracks in a second
# pass keeps a track alive through the middle of its transit, which is exactly
# the failure that costs a crossing. A weak detection never starts a track --
# that is what keeps the noise out while still using the evidence.
DEFAULT_LOW_THRESHOLD = 0.20

# Maximum consecutive ticks a track may be sustained solely by weak detections.
# Real humans in motion only have weak scores during transient blur/occlusion
# (1-3 ticks). Stationary background clutter (like chairs) scores weak indefinitely.
DEFAULT_MAX_WEAK_STREAK = 6

# Gate for a track with an established velocity: below this IoU a match is
# rejected however good it looked relative to the alternatives.
DEFAULT_IOU_GATE = 0.30

# A newborn track has no velocity yet, so its "prediction" is just its current
# box -- precisely the unpredicted case the docstring shows failing. Rather
# than let every track die on its second tick, newborns are gated looser; by
# the third tick the velocity estimate has converged and the normal gate
# applies.
DEFAULT_IOU_GATE_BIRTH = 0.15

# ...but IoU alone cannot carry a newborn, and the table above says why more
# plainly than this constant ever did. IoU does not decay towards zero as a
# box moves away -- it *reaches* zero, exactly, the moment displacement
# exceeds the box width, and stays there. Past that point every candidate
# scores 0.000 and the metric has no gradient and no ranking left: it cannot
# say which detection is nearest, only that none of them overlap.
#
# For a 128 px head box that cliff arrives at an ordinary walking pace
# somewhere around 11 fps:
#
#     fps      px moved      IoU vs the last box     newborn survives?
#      15        66               0.324                    yes
#      12        83               0.221                    yes
#      10       100               0.133                    no
#       8       124               0.022                    no
#
# The old comment here claimed 0.15 "covers a walking person down to about
# 10 fps", and the module's own measurement table on the same page says 0.125
# at 10 fps. The constant contradicted the table, and the failure was silent
# and speed-dependent: someone strolling formed a track and was counted,
# someone walking normally never got past their second observation, so never
# confirmed, never drew a box, and never counted. That reads as a random
# miss rather than as a rate problem.
#
# So a newborn is also allowed a plain travel budget: a detection within this
# many box-widths per second of where the track was last seen is a candidate
# even when the boxes no longer overlap at all. Unlike IoU this degrades
# gracefully, and it is in physical units -- at a doorway mount the box is
# roughly a head, about 0.18 m, so 12 box-widths per second is about 2.2 m/s,
# a brisk walk and a fair ceiling on how fast someone crosses a doorway.
#
# This only ever *adds* candidates that IoU rejected, so it cannot break an
# association that already worked. What stops it matching anything to
# anything is that it is a gate, not a score: Hungarian still optimises on
# IoU, the budget is capped below, and a newborn that pairs wrongly here
# costs an id switch, which the module docstring notes is very nearly
# harmless for counting.
DEFAULT_BIRTH_TRAVEL_WIDTHS_PER_SECOND = 12.0

# Hard ceiling on that budget however long the gap, so a track that has been
# absent for a while cannot claim a detection on the far side of the frame.
DEFAULT_BIRTH_TRAVEL_MAX_WIDTHS = 2.0

# Consecutive detections before a track is trusted enough to be reported.
# Detector flicker on a floor pattern is the thing this rejects.
DEFAULT_MIN_HITS = 3

# How long a track survives with no detection at all. Long enough to ride out
# a couple of missed ticks mid-transit, short enough that a departed visitor
# does not linger to steal a later detection.
DEFAULT_MAX_AGE_SECONDS = 0.8

# Centroid smoothing window. crossing.py tests a signed distance against a band
# edge, and raw box jitter is enough to rattle that test across the boundary
# and back. Three observations is enough to settle it without adding real lag.
DEFAULT_SMOOTHING = 3

# Velocity is an exponential moving average rather than the last frame's
# difference, which would inherit all of the box jitter it exists to smooth.
VELOCITY_ALPHA = 0.5


def iou_matrix(tracks_xyxy: np.ndarray, dets_xyxy: np.ndarray) -> np.ndarray:
    """Pairwise IoU between predicted track boxes and detections, (T, D)."""
    if len(tracks_xyxy) == 0 or len(dets_xyxy) == 0:
        return np.zeros((len(tracks_xyxy), len(dets_xyxy)), dtype=np.float32)

    t = tracks_xyxy[:, None, :]  # (T, 1, 4)
    d = dets_xyxy[None, :, :]    # (1, D, 4)

    x1 = np.maximum(t[..., 0], d[..., 0])
    y1 = np.maximum(t[..., 1], d[..., 1])
    x2 = np.minimum(t[..., 2], d[..., 2])
    y2 = np.minimum(t[..., 3], d[..., 3])

    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area_t = (t[..., 2] - t[..., 0]) * (t[..., 3] - t[..., 1])
    area_d = (d[..., 2] - d[..., 0]) * (d[..., 3] - d[..., 1])
    union = area_t + area_d - inter
    return np.where(union > 0, inter / union, 0.0).astype(np.float32)


def centroid_distance_matrix(tracks_xyxy: np.ndarray, dets_xyxy: np.ndarray) -> np.ndarray:
    """Pairwise centroid distance in pixels, (T, D)."""
    if len(tracks_xyxy) == 0 or len(dets_xyxy) == 0:
        return np.zeros((len(tracks_xyxy), len(dets_xyxy)), dtype=np.float32)
    tc = np.stack([(tracks_xyxy[:, 0] + tracks_xyxy[:, 2]) / 2.0,
                   (tracks_xyxy[:, 1] + tracks_xyxy[:, 3]) / 2.0], axis=1)
    dc = np.stack([(dets_xyxy[:, 0] + dets_xyxy[:, 2]) / 2.0,
                   (dets_xyxy[:, 1] + dets_xyxy[:, 3]) / 2.0], axis=1)
    return np.linalg.norm(tc[:, None, :] - dc[None, :, :], axis=2).astype(np.float32)


def mean_width_matrix(tracks_xyxy: np.ndarray, dets_xyxy: np.ndarray) -> np.ndarray:
    """Mean of each pair's box widths, (T, D) -- the unit the budget is in."""
    if len(tracks_xyxy) == 0 or len(dets_xyxy) == 0:
        return np.zeros((len(tracks_xyxy), len(dets_xyxy)), dtype=np.float32)
    tw = (tracks_xyxy[:, 2] - tracks_xyxy[:, 0])[:, None]
    dw = (dets_xyxy[:, 2] - dets_xyxy[:, 0])[None, :]
    return ((tw + dw) / 2.0).astype(np.float32)


@dataclass
class Track:
    """One person or object, followed across detections."""

    track_id: int
    box: np.ndarray                      # xyxy, float
    velocity: np.ndarray                 # (dx, dy) px per second
    last_seen: float
    hits: int = 1
    misses: int = 0
    confirmed: bool = False
    consecutive_weak: int = 0
    history: deque = field(default_factory=lambda: deque(maxlen=DEFAULT_SMOOTHING))
    class_id: int = -1
    label: str = "object"
    score: float = 0.0

    @property
    def centroid(self) -> np.ndarray:
        return np.array(
            [(self.box[0] + self.box[2]) / 2.0, (self.box[1] + self.box[3]) / 2.0]
        )

    @property
    def smooth_box(self) -> np.ndarray:
        """Mean of the recent boxes -- what crossing.py should measure against.

        Using the instantaneous box there lets one jittery detection flip the
        signed distance across a band edge and back, which reads as a crossing
        that never happened.
        """
        if not self.history:
            return self.box
        return np.mean(np.asarray(self.history), axis=0)

    @property
    def smooth_centroid(self) -> np.ndarray:
        box = self.smooth_box
        return np.array([(box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0])

    @property
    def smooth_feet(self) -> np.ndarray:
        """Bottom-centre of the smoothed box -- the ground contact point.

        For a camera looking straight down the centroid is the right anchor:
        the body has no vertical extent in the image. For a tilted camera it is
        not, because a standing person's box centre floats at chest height and
        shifts with their distance from the lens, while their feet are where
        they actually are on the floor. Since the recommended install tilts
        15-25 degrees off nadir, this is the anchor that install wants.
        """
        box = self.smooth_box
        return np.array([(box[0] + box[2]) / 2.0, box[3]])

    def predict(self, dt: float) -> np.ndarray:
        """Where this track's box should be `dt` seconds after it was last seen."""
        speed = float(np.linalg.norm(self.velocity))
        if speed < 20.0:
            shift = np.zeros(2, dtype=np.float32)
        else:
            shift = self.velocity * dt
        return self.box + np.array([shift[0], shift[1], shift[0], shift[1]])

    def update(
        self,
        box: np.ndarray,
        dt: float,
        now: float,
        label: str | None = None,
        class_id: int | None = None,
        score: float | None = None,
    ) -> None:
        previous = self.centroid
        self.box = box
        self.hits += 1
        self.misses = 0
        self.last_seen = now
        self.history.append(self.box.copy())
        if label is not None and label:
            self.label = label
        if class_id is not None and class_id >= 0:
            self.class_id = class_id
        if score is not None and score > 0:
            self.score = score

        if dt > 0:
            instant = (self.centroid - previous) / dt
            if self.hits == 2:
                self.velocity = instant  # first real estimate, nothing to blend
            else:
                self.velocity = (
                    VELOCITY_ALPHA * instant + (1 - VELOCITY_ALPHA) * self.velocity
                )


class MultiObjectTracker:
    """Predict, then IoU, then Hungarian -- with ByteTrack's second pass."""

    def __init__(
        self,
        high_threshold: float = DEFAULT_HIGH_THRESHOLD,
        low_threshold: float = DEFAULT_LOW_THRESHOLD,
        iou_gate: float = DEFAULT_IOU_GATE,
        iou_gate_birth: float = DEFAULT_IOU_GATE_BIRTH,
        min_hits: int = DEFAULT_MIN_HITS,
        max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS,
        birth_travel_widths_per_second: float = DEFAULT_BIRTH_TRAVEL_WIDTHS_PER_SECOND,
        birth_travel_max_widths: float = DEFAULT_BIRTH_TRAVEL_MAX_WIDTHS,
        max_weak_streak: int = DEFAULT_MAX_WEAK_STREAK,
        class_aware: bool = False,
    ) -> None:
        self.high_threshold = high_threshold
        self.low_threshold = low_threshold
        self.iou_gate = iou_gate
        self.iou_gate_birth = iou_gate_birth
        self.min_hits = min_hits
        self.max_age_seconds = max_age_seconds
        self.birth_travel_widths_per_second = birth_travel_widths_per_second
        self.birth_travel_max_widths = birth_travel_max_widths
        self.max_weak_streak = max_weak_streak
        self.class_aware = class_aware

        self.tracks: list[Track] = []
        self._next_id = 1
        self._last_update: float | None = None

    def _associate(
        self,
        tracks: list[Track],
        detections: list[Detection],
        now: float,
    ) -> tuple[list[tuple[Track, Detection]], list[Track], list[Detection]]:
        """One Hungarian pass. Returns (matches, unmatched tracks, unmatched dets).

        Each track is predicted forward by the time since *it* was last seen,
        not by the time since the last tick. Those differ precisely when a
        track has been coasting through missed detections -- which is the case
        the prediction exists to survive. Using the tick interval there
        advances a coasting track by one frame's motion when it needs several,
        and the track is dropped exactly where losing it is most expensive.
        """
        if not tracks or not detections:
            return [], list(tracks), list(detections)

        predicted = np.array(
            [t.predict(now - t.last_seen) for t in tracks], dtype=np.float32
        )
        observed = np.array([d.xyxy for d in detections], dtype=np.float32)
        ious = iou_matrix(predicted, observed)

        # Travel budget for the newborns, in pixels, per (track, detection)
        # pair. Each track gets the gap since *it* was last seen, for the same
        # reason the prediction does. See the constants for why IoU alone is
        # not enough here.
        gaps = np.array([max(now - t.last_seen, 0.0) for t in tracks], dtype=np.float32)
        widths = mean_width_matrix(predicted, observed)
        distances = centroid_distance_matrix(predicted, observed)

        # Baseline budget for person tracking
        budget = np.minimum(
            self.birth_travel_widths_per_second * gaps[:, None],
            self.birth_travel_max_widths,
        ) * widths

        if self.class_aware:
            # Distinguish stationary background clutter, newborn tracks, and moving carried objects
            for ti, t in enumerate(tracks):
                speed = float(np.linalg.norm(t.velocity))
                if t.hits >= 3 and speed < 25.0:
                    # 1. Stationary track: firmly bound to immediate pixel neighborhood
                    budget[ti, :] = np.maximum(widths[ti, :] * 0.45, 60.0)
                elif t.hits < 3:
                    # 2. Newborn track: localized budget (cannot jump across the room)
                    budget[ti, :] = np.clip(160.0 * max(gaps[ti], 1.0), 80.0, 180.0)
                else:
                    # 3. Confirmed moving track: allow walking speed projection along velocity
                    walking_budget = np.clip(400.0 * gaps[ti], 120.0, 500.0)
                    budget[ti, :] = np.maximum(budget[ti, :], walking_budget)

        within_budget = distances <= budget

        # Hungarian minimises, and it will happily pair a track with a detection
        # on the far side of the frame to complete an assignment -- so solve
        # first and apply the gate afterwards, rather than trying to express
        norm_dist = distances / np.maximum(widths * 3.0, 1.0)
        cost = (1.0 - ious) + 0.3 * np.clip(norm_dist, 0.0, 2.0)

        # Class-aware penalty: prevent matching across different incompatible classes
        # Allow package family (box / package, suitcase, backpack, handbag, book) to match seamlessly
        pkg_family = {"box / package", "box", "package", "suitcase", "backpack", "handbag", "book"}
        def _compat(l1, l2):
            if not l1 or not l2 or l1 == "object" or l2 == "object" or l1 == l2:
                return True
            if l1 in pkg_family and l2 in pkg_family:
                return True
            return False

        if self.class_aware:
            for ti, t in enumerate(tracks):
                speed = float(np.linalg.norm(t.velocity))
                is_stationary = (t.hits >= 3 and speed < 25.0)
                is_newborn = (t.hits < 3)
                t_lbl = getattr(t, "label", None)
                for di, d in enumerate(detections):
                    d_lbl = getattr(d, "label", None)
                    # 1. Incompatible class penalty
                    if t_lbl and t_lbl != "object" and d_lbl and not _compat(t_lbl, d_lbl):
                        cost[ti, di] += 1000.0
                    # 2. Clutter hijacking shield: prevent stationary items from stealing moving detections
                    if is_stationary and ious[ti, di] < 0.10 and distances[ti, di] > 70.0:
                        cost[ti, di] += 800.0
                    # 3. Anti-teleport penalty: prevent newborn tracks from jumping across the room
                    if is_newborn and distances[ti, di] > 180.0:
                        cost[ti, di] += 1000.0
                    # 4. Long-range jump penalty for any unpredicted cross-room association
                    if distances[ti, di] > 220.0 and ious[ti, di] < 0.05:
                        cost[ti, di] += 800.0

        track_idx, det_idx = linear_sum_assignment(cost)

        matches: list[tuple[Track, Detection]] = []
        matched_tracks: set[int] = set()
        matched_dets: set[int] = set()
        for ti, di in zip(track_idx, det_idx):
            # Class-aware gate: reject match if classes conflict
            if self.class_aware:
                t_lbl = getattr(tracks[ti], "label", None)
                d_lbl = getattr(detections[di], "label", None)
                if not _compat(t_lbl, d_lbl):
                    continue
                # Stationary gate: reject matching stationary tracks to distant detections
                speed = float(np.linalg.norm(tracks[ti].velocity))
                if tracks[ti].hits >= 3 and speed < 25.0:
                    if ious[ti, di] < 0.10 and distances[ti, di] > 70.0:
                        continue
                # Newborn gate: reject matching newborn tracks to distant cross-room detections
                if tracks[ti].hits < 3 and distances[ti, di] > 180.0:
                    continue

            newborn = tracks[ti].hits < 2
            gate = self.iou_gate_birth if newborn else self.iou_gate
            accepted = ious[ti, di] >= gate or within_budget[ti, di]
            if accepted:
                matches.append((tracks[ti], detections[di]))
                matched_tracks.add(int(ti))
                matched_dets.add(int(di))

        unmatched_tracks = [t for i, t in enumerate(tracks) if i not in matched_tracks]
        unmatched_dets = [d for i, d in enumerate(detections) if i not in matched_dets]
        return matches, unmatched_tracks, unmatched_dets

    def update(self, detections: list[Detection], now: float | None = None) -> list[Track]:
        """Advance the tracker one detection tick. Returns the confirmed tracks."""
        now = _time.time() if now is None else now
        self._last_update = now

        strong = [d for d in detections if d.score >= self.high_threshold]
        weak = [
            d for d in detections
            if self.low_threshold <= d.score < self.high_threshold
        ]

        # --- pass 1: every track against the confident detections ---
        matches, unmatched_tracks, unmatched_strong = self._associate(
            self.tracks, strong, now
        )
        for track, _ in matches:
            track.consecutive_weak = 0

        # --- pass 2: established tracks only, against the weak detections ---
        # Restricted to confirmed tracks on purpose: a weak detection should be
        # able to *sustain* a track that already has evidence behind it, never
        # to prop up a tentative one that may be noise in the first place.
        # Furthermore, limit consecutive weak matches: if a track gets only weak
        # detections for more than max_weak_streak frames without any strong
        # observation, it is background clutter (e.g. an office chair), not a person.
        recoverable = [
            t for t in unmatched_tracks
            if t.confirmed and t.consecutive_weak < self.max_weak_streak
        ]
        still_unmatched = [t for t in unmatched_tracks if t not in recoverable]
        weak_matches, unmatched_recoverable, _ = self._associate(recoverable, weak, now)
        for track, _ in weak_matches:
            track.consecutive_weak += 1
        matches.extend(weak_matches)
        unmatched_tracks = still_unmatched + unmatched_recoverable

        for track, detection in matches:
            # Again per-track rather than per-tick: the velocity estimate has to
            # divide by the interval this track actually spans.
            d_lbl = getattr(detection, "label", track.label)
            d_cid = getattr(detection, "class_id", track.class_id)
            d_score = getattr(detection, "score", track.score)
            track.update(
                np.array(detection.xyxy, dtype=np.float32),
                now - track.last_seen,
                now,
                label=d_lbl,
                class_id=d_cid,
                score=d_score,
            )
            if not track.confirmed and track.hits >= self.min_hits:
                track.confirmed = True

        for track in unmatched_tracks:
            track.misses += 1

        # A weak detection never starts a track -- see DEFAULT_LOW_THRESHOLD.
        for detection in unmatched_strong:
            box = np.array(detection.xyxy, dtype=np.float32)
            track = Track(
                track_id=self._next_id,
                box=box,
                velocity=np.zeros(2, dtype=np.float32),
                last_seen=now,
                class_id=getattr(detection, "class_id", -1),
                label=getattr(detection, "label", "object"),
                score=getattr(detection, "score", 0.0),
            )
            track.history.append(box.copy())
            self.tracks.append(track)
            self._next_id += 1

        self.tracks = [
            t for t in self.tracks if now - t.last_seen <= self.max_age_seconds
        ]
        return [
            t for t in self.tracks
            if t.confirmed and (t.misses == 0 or now - t.last_seen <= self.max_age_seconds)
        ]

    @property
    def active(self) -> list[Track]:
        return [t for t in self.tracks if t.confirmed]
