"""Line crossing -- stage D, where a track finally becomes a number.

Everything before this produces tracks. This turns a track into an *entry* or
an *exit*, which is the thing `events.py` never had: the old log recorded a
sighting, and a sighting is direction-free. A face at the door looks identical
whether the person is walking in or out.

**Direction comes from the track's history, never from a frame.** A single
observation cannot be an entry; two observations on opposite sides of a line
can.

**Why a band rather than a line.** A bare line double-counts anyone who pauses
on it, and people pause on it constantly -- holding the door for someone,
checking a phone, letting a trolley past. Each small oscillation across a
zero-width line is another entry. So the line is fattened into a band, and a
crossing is committed only when a track leaves the band on the *far side from
where it entered*. That single detail is worth more accuracy than any model
upgrade in this pipeline.

**The state machine** is three states and one remembered fact:

    OUT  (s < -b)  <-->  BAND  (|s| <= b)  <-->  IN  (s > b)

plus `committed`, the last side this track genuinely settled on. A crossing is
emitted when `committed` changes, not when the state does. One track may emit
several crossings over its life -- a real person going in, back out, and in
again -- and that is correct rather than a bug.

Two guards keep detector noise out of the count:

  * `min_hits` -- a track has to have been seen this many times before it can
    *emit* a crossing, so a two-frame flicker on a floor pattern cannot
    produce a visitor. Note the word emit: recording which side a track has
    settled on is not gated, because a track's origin has to be remembered
    from its very first observations or it is not there when the far side
    arrives. Gating that instead was a silent undercount -- see the long
    comment at the commit site.
  * `min_side_dwell` -- a side has to hold for this many consecutive
    observations before it is committed, so a single jittery box on the band
    edge does not register as settling.

**The case with no honest answer** is a track that settles on a side it was
never established on -- either first seen already inside the band, so the
detector missed the approach entirely, or seen briefly on the far side but
never for long enough to commit it. Either way there is no origin to compare
against when it leaves. Discarding it undercounts; inferring the direction
from where it exits is a guess that is usually right and sometimes badly
wrong (someone who turned around in the doorway looks identical). This module
does infer, and flags the result `provisional` so the two can be reported
apart and the guess never silently becomes the headline number.

That flag doubles as the install's own alarm. A provisional rate above a few
percent is not a threshold to tune -- it means the camera cannot see enough
floor either side of the line for tracks to establish, and the fix is a wider
lens or a higher mount. See the coverage table in the architecture notes.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np

IN, OUT, BAND = "in", "out", "band"

# Band half-width as a fraction of the frame's width. At a doorway camera the
# frame spans roughly 2.7 m of head plane, so 0.06 is about 0.16 m either side
# of the line -- a third of a body width, which is the scale of the wobble it
# exists to absorb. Wider costs you the floor a track needs to establish on
# (see the module docstring on provisional crossings); narrower stops absorbing
# the oscillation it is there for.
DEFAULT_BAND_FRACTION = 0.06

DEFAULT_MIN_HITS = 5
DEFAULT_MIN_SIDE_DWELL = 3

# How long a track's crossing state outlives the last sighting of that track.
#
# This exists because of a bug worth remembering: the tracker only hands over
# tracks it saw *this* tick, so treating "absent from the list" as "retired"
# deleted the state of any track that merely missed a frame. With detection
# flickering -- which is the normal case on a real doorway camera, not an edge
# case -- a track lost its memory of which side it came from every few frames,
# and could never accumulate an OUT->IN transition. Crossings silently
# vanished, and half-finished ones re-registered mid-band as `provisional`.
#
# Reaping on a clock instead is correct regardless of what the caller passes,
# and the window only has to outlast the tracker's own max_age (0.8s) for a
# coasting track to keep its state. Track ids are never reused, so a state
# that lingers past its track is harmless.
DEFAULT_STATE_TTL_SECONDS = 5.0


@dataclass(frozen=True)
class Crossing:
    """One committed transition. This is what becomes a row in the database."""

    track_id: int
    direction: str  # IN or OUT
    ts: float
    provisional: bool = False


class CountingLine:
    """A line across the doorway, in frame-relative coordinates.

    Endpoints are fractions of the frame (0-1 on each axis) so a configured
    line survives a resolution change, but all the geometry below runs in
    pixels -- signed distances in normalised coordinates are distorted by the
    frame's aspect ratio, which would make the band wider in one direction than
    the other.
    """

    def __init__(
        self,
        p1: tuple[float, float] = (0.5, 0.0),
        p2: tuple[float, float] = (0.5, 1.0),
        band: float = DEFAULT_BAND_FRACTION,
        flip: bool = False,
    ) -> None:
        self.p1 = p1
        self.p2 = p2
        self.band = band
        # Which side of the line counts as inside. With the endpoints given
        # top-to-bottom, "in" is to the right; flip it when the door faces the
        # other way rather than reordering the endpoints, which is easy to get
        # wrong and reads as a typo later.
        self.flip = flip

    def geometry(self, frame_shape: tuple[int, ...]) -> tuple[np.ndarray, np.ndarray, float]:
        """Endpoint, unit normal and band half-width, all in pixels."""
        height, width = frame_shape[0], frame_shape[1]
        a = np.array([self.p1[0] * width, self.p1[1] * height])
        b = np.array([self.p2[0] * width, self.p2[1] * height])

        direction = b - a
        length = float(np.linalg.norm(direction))
        if length == 0:
            raise ValueError("counting line endpoints are identical")

        # Of the two perpendiculars, this is the one that makes a line drawn
        # top-to-bottom treat left-to-right movement as "in" -- the reading
        # order, and the only defensible default when the real answer depends
        # on which way the door faces. `flip` covers the other half, and the
        # preview draws the resulting normal as an arrow labelled IN so the
        # question is settled by looking rather than by reasoning.
        normal = np.array([direction[1], -direction[0]]) / length
        if self.flip:
            normal = -normal
        # Scale band along the perpendicular axis: height for horizontal lines, width for vertical lines
        perpendicular = height if abs(normal[1]) > abs(normal[0]) else width
        return a, normal, self.band * perpendicular

    def signed_distance(self, point: np.ndarray, frame_shape: tuple[int, ...]) -> float:
        a, normal, _ = self.geometry(frame_shape)
        return float(np.dot(np.asarray(point) - a, normal))

    def endpoints_px(self, frame_shape: tuple[int, ...]) -> tuple[tuple[int, int], tuple[int, int]]:
        height, width = frame_shape[0], frame_shape[1]
        return (
            (int(self.p1[0] * width), int(self.p1[1] * height)),
            (int(self.p2[0] * width), int(self.p2[1] * height)),
        )


@dataclass
class _TrackState:
    state: str
    last_seen: float
    committed: str | None = None
    side_run: int = 0
    # The side this track was first observed on, which is not the same thing
    # as the first side it *settles* on. Kept as a side rather than a bare
    # "was it born in the band" flag because the interesting question at
    # commit time is three-way: did this track start where it settled
    # (nothing happened), start in the band (direction unknown), or start on
    # the far side without ever settling there (it crossed, and the only
    # record of that is this field).
    origin: str = BAND


class CrossingCounter:
    """Turns tracks into committed entries and exits."""

    def __init__(
        self,
        line: CountingLine,
        min_hits: int = DEFAULT_MIN_HITS,
        min_side_dwell: int = DEFAULT_MIN_SIDE_DWELL,
        anchor: str = "feet",
        state_ttl: float = DEFAULT_STATE_TTL_SECONDS,
    ) -> None:
        if anchor not in ("feet", "centroid"):
            raise ValueError("anchor must be 'feet' or 'centroid'")
        self.line = line
        self.min_hits = min_hits
        self.min_side_dwell = min_side_dwell
        self.anchor = anchor
        self.state_ttl = state_ttl

        self._states: dict[int, _TrackState] = {}
        self.entries = 0
        self.exits = 0
        self.provisional = 0
        self.recent: deque[Crossing] = deque(maxlen=50)

    @property
    def occupancy(self) -> int:
        """Entries minus exits.

        This is the most error-sensitive number the system produces: counting
        errors cancel within `entries`, but they accumulate here. It is also
        the one with a free daily check -- at closing it should return to zero.
        A non-zero residual proves something is wrong; a zero residual proves
        very little, because a missed entry and a missed exit cancel exactly.
        """
        return self.entries - self.exits

    @property
    def provisional_rate(self) -> float:
        total = self.entries + self.exits
        return self.provisional / total if total else 0.0

    def _side_of(self, distance: float, half_band: float) -> str:
        if distance > half_band:
            return IN
        if distance < -half_band:
            return OUT
        return BAND

    def update(self, tracks, frame_shape, now: float) -> list[Crossing]:
        """Fold this tick's tracks in. Returns any crossings committed now."""
        _, _, half_band = self.line.geometry(frame_shape)
        emitted: list[Crossing] = []

        for track in tracks:
            point = track.smooth_feet if self.anchor == "feet" else track.smooth_centroid
            distance = self.line.signed_distance(point, frame_shape)
            side = self._side_of(distance, half_band)

            state = self._states.get(track.track_id)
            if state is None:
                # Where a track is first seen decides whether it can ever be
                # counted honestly -- see the module docstring.
                state = _TrackState(
                    state=side, last_seen=now, side_run=1, origin=side
                )
                self._states[track.track_id] = state
                continue

            state.last_seen = now
            state.side_run = state.side_run + 1 if side == state.state else 1
            state.state = side

            if side == BAND:
                continue
            if state.side_run < self.min_side_dwell:
                continue

            if state.committed is None:
                # First settled side. For a track that settles where it
                # started this is simply its origin, and nothing has happened.
                #
                # `min_hits` deliberately does not gate that case, and the
                # distinction is load-bearing. Recording an origin is free --
                # it emits nothing. Gating it meant the first `min_hits`
                # observations of every track could not establish a side, so
                # anyone the detector picked up fewer than that many
                # observations before the band reached the line with no origin
                # at all. Their far side then became the "first settled side",
                # which emits nothing and is not even flagged provisional: a
                # real person walked through and the count silently did not
                # move. A doorway camera picks people up a few frames before
                # the line constantly, so that was not an edge case -- it was
                # the bulk of a live undercount.
                #
                # A track that has no origin to preserve gains nothing from an
                # early commitment, and its direction is inferred rather than
                # observed, so that one does wait for the evidence.
                inferred = state.origin != side
                if inferred and track.hits < self.min_hits:
                    continue
                state.committed = side
                if inferred:
                    # Two situations reach here, and both are the same claim:
                    # this track settled on a side it did not start on, so it
                    # crossed, but the approach was never established well
                    # enough to prove the direction.
                    #
                    #   origin BAND -- the detector missed the approach
                    #     entirely. The direction is a guess from where it
                    #     left, usually right and sometimes badly wrong.
                    #   origin the far side -- the track *was* seen over
                    #     there, just never for `min_side_dwell` consecutive
                    #     observations, so no origin was committed. Dropping
                    #     this used to be silent, and it is the same person
                    #     walking through the door as the case above.
                    #
                    # Both are flagged provisional so the guess never quietly
                    # becomes the headline number -- see the module docstring.
                    crossing = Crossing(track.track_id, side, now, provisional=True)
                    emitted.append(crossing)
                    self.provisional += 1
                    self._record(crossing)
            elif state.committed != side:
                # `min_hits` still gates the thing that actually costs
                # something -- emitting a crossing -- so a two-frame flicker on
                # a floor pattern still cannot produce a visitor. Deferring
                # rather than dropping: the side stays uncommitted and the same
                # test runs again next tick, so a crossing that is merely early
                # is emitted late instead of lost.
                if track.hits < self.min_hits:
                    continue
                crossing = Crossing(track.track_id, side, now)
                emitted.append(crossing)
                state.committed = side
                self._record(crossing)

        # Reap on a clock, never on absence from this tick's list -- see
        # DEFAULT_STATE_TTL_SECONDS for why that distinction is load-bearing.
        for track_id in [
            k for k, v in self._states.items() if now - v.last_seen > self.state_ttl
        ]:
            del self._states[track_id]

        return emitted

    def _record(self, crossing: Crossing) -> None:
        if crossing.direction == IN:
            self.entries += 1
        else:
            self.exits += 1
        self.recent.append(crossing)
