"""Cheap continuity for one camera's live feed.

A full multi-object tracker -- proper box-to-box assignment (e.g. the
Hungarian algorithm over IoU), motion prediction, track lifecycles -- is real
complexity, and the right next step if this needs to hold up in a crowded
scene with several people crossing paths at once. But most of its practical
benefit for a single fixed camera, one or two people in frame at a time,
comes from something much simpler: a face in roughly the same screen position
as a fraction of a second ago is almost certainly the same physical person
still in view -- independent of what *this particular frame's* embedding
says. Motion blur, a half-turned head, a dropped RTSP frame breaking
continuity can each drop a single frame's embedding below the matching
threshold mid-appearance. That is exactly what fragments one real visitor
into several ids, and position + timing closes the gap for a fraction of the
cost of real tracking.

This only ever proposes a label for an *unidentified* face -- a named match
always comes from the gallery, never from here -- and it only shortcuts to an
already-resolved stranger id; it never invents one. A brand new appearance
still goes through StrangerRegistry.resolve() on its first frame.

The same position continuity does a second job, `observe()`: averaging the
embeddings of one appearance as it unfolds. A single frame off this camera is
noisy enough that a household member routinely misses the naming bar on it --
measured here, same-person similarity between two photos has a median around
0.49, which is why a 0.50 bar made naming close to a coin flip per frame (the
bar is 0.40 now, and matching is against person centroids rather than single
photos -- see gallery.py and pipeline.py). Averaging a handful of frames
from one appearance cancels most of that noise, and the average clears the bar
far more reliably than the frames behind it do. That matters beyond the label
on screen: every frame that misses the bar mints (or feeds) an Unknown-NNN,
and those fragments are what inflate the distinct-person count.
"""

from __future__ import annotations

import time as _time

import numpy as np

DEFAULT_MAX_GAP_SECONDS = 1.5
DEFAULT_MAX_MOVE_FRAC = 0.12

# How long a label stays worth *preferring* after it was last seen, which is a
# much weaker claim than continue_label()'s and so survives far longer.
#
# continue_label() says "this is the same person, keep the label" and must stay
# strict: it overrides the embedding entirely, so a generous budget would hand
# one visitor's id to whoever walks into that spot next. This window says only
# "somebody with this label was here recently, so check them first" -- the
# embedding still has to clear a bar before the label is reused, which is what
# makes a long window safe where a long continuity budget would not be.
#
# It exists because a face that turns away for more than max_gap_seconds loses
# continuity and goes back through a global search over every id on file. With
# a register that holds several clusters of the same person, that search picks
# whichever one scores highest *this frame*, and the label flips between them
# frame by frame. Measured on this repo's own register: the two ids one visitor
# was split across sit 0.370 apart, below the 0.45 merge bar, so neither
# merging nor the threshold fixes it -- but preferring the id that was on
# screen seconds ago does.
#
# 90s covers someone browsing a shelf with their back to the camera and
# turning round, without reaching so far back that a previous visitor is still
# a candidate.
DEFAULT_RECENT_LABEL_SECONDS = 90.0


def _center_frac(box: tuple[int, int, int, int], frame_shape: tuple[int, ...]) -> tuple[float, float]:
    x, y, w, h = box
    height, width = frame_shape[0], frame_shape[1]
    return ((x + w / 2) / width, (y + h / 2) / height)


class ContinuityTracker:
    def __init__(
        self,
        max_gap_seconds: float = DEFAULT_MAX_GAP_SECONDS,
        max_move_frac: float = DEFAULT_MAX_MOVE_FRAC,
        recent_label_seconds: float = DEFAULT_RECENT_LABEL_SECONDS,
    ) -> None:
        self.max_gap_seconds = max_gap_seconds
        self.max_move_frac = max_move_frac
        self.recent_label_seconds = recent_label_seconds
        # label -> (center_x_frac, center_y_frac, last_seen_ts)
        self._last: dict[str, tuple[float, float, float]] = {}
        # label -> last_seen_ts, kept far longer than _last and without any
        # position at all -- see DEFAULT_RECENT_LABEL_SECONDS. Position is
        # deliberately not part of this: the whole point is to recognise
        # somebody who moved while their face was turned away.
        self._recent: dict[str, float] = {}
        # One entry per *appearance* rather than per label, because this has
        # to work before anything is known about who the face is:
        #   track_id -> [center_x_frac, center_y_frac, last_seen_ts, sum, count]
        # A running sum plus a count is all the averaging needs, so a long
        # appearance costs no more memory than a short one.
        self._tracks: dict[int, list] = {}
        self._next_track_id = 1

    def continue_label(
        self, box: tuple[int, int, int, int], frame_shape: tuple[int, ...], now: float | None = None
    ) -> str | None:
        """The label this box most plausibly continues, or None for a fresh face.

        Picks the closest recently-seen label within the movement budget --
        with more than one person in frame, the nearest one wins, which is
        the right call for a handful of people but degrades in a genuine
        crowd (see module docstring).
        """
        now = _time.time() if now is None else now
        cx, cy = _center_frac(box, frame_shape)
        best_label, best_dist = None, None
        for label, (lx, ly, ts) in self._last.items():
            if now - ts > self.max_gap_seconds:
                continue
            dist = ((cx - lx) ** 2 + (cy - ly) ** 2) ** 0.5
            if dist <= self.max_move_frac and (best_dist is None or dist < best_dist):
                best_label, best_dist = label, dist
        return best_label

    def observe(
        self,
        box: tuple[int, int, int, int],
        frame_shape: tuple[int, ...],
        embedding: np.ndarray,
        now: float | None = None,
    ) -> tuple[np.ndarray, int, int]:
        """Fold this frame into the appearance it belongs to.

        Returns (average, appearance_id, frames_so_far). The average is what
        should be matched against the gallery instead of `embedding` itself --
        on the first frame of an appearance the two are identical, and from
        the second frame on the average is steadily the better evidence.

        `frames_so_far` is how long this appearance has been accumulating,
        and it is the guard against a one-frame ghost becoming a person: a
        face seen in a single frame has produced exactly one noisy embedding,
        and nothing built on it -- a name or a new stranger id -- is worth
        trusting. A real visitor clears any small threshold within a second.

        Matching by position means an appearance is "the same face roughly
        where it was a moment ago", the same assumption continue_label()
        already runs on. Two people swapping places inside the movement
        budget would blend, which is the known limit of position-only
        tracking (see module docstring) rather than something new here.
        """
        now = _time.time() if now is None else now
        cx, cy = _center_frac(box, frame_shape)

        best_id, best_dist = None, None
        for track_id, (lx, ly, ts, _sum, _n) in self._tracks.items():
            if now - ts > self.max_gap_seconds:
                continue
            dist = ((cx - lx) ** 2 + (cy - ly) ** 2) ** 0.5
            if dist <= self.max_move_frac and (best_dist is None or dist < best_dist):
                best_id, best_dist = track_id, dist

        if best_id is None:
            best_id = self._next_track_id
            self._next_track_id += 1
            self._tracks[best_id] = [cx, cy, now, embedding.astype(np.float32).copy(), 1]
        else:
            track = self._tracks[best_id]
            track[0], track[1], track[2] = cx, cy, now
            track[3] = track[3] + embedding
            track[4] += 1

        stale_after = self.max_gap_seconds * 4
        self._tracks = {i: t for i, t in self._tracks.items() if now - t[2] <= stale_after}

        total, count = self._tracks[best_id][3], self._tracks[best_id][4]
        mean = total / count
        norm = np.linalg.norm(mean)
        return (mean / norm if norm else mean), best_id, count

    def update(
        self, label: str, box: tuple[int, int, int, int], frame_shape: tuple[int, ...], now: float | None = None
    ) -> None:
        now = _time.time() if now is None else now
        self._last[label] = (*_center_frac(box, frame_shape), now)
        self._recent[label] = now
        # Opportunistic cleanup so this doesn't grow across an entire run.
        stale_after = self.max_gap_seconds * 4
        self._last = {l: v for l, v in self._last.items() if now - v[2] <= stale_after}
        self._recent = {
            l: ts for l, ts in self._recent.items() if now - ts <= self.recent_label_seconds
        }

    def relabel(self, mapping: dict[str, str]) -> None:
        """Follow a merge: rename cached labels instead of stranding them.

        A merge pass (merge_strangers.apply_merges) folds Unknown-003 into
        Unknown-002 in the register and the event log, but this tracker holds
        its own copy of the label keyed by position, and nothing told it. The
        next frame of a person who was on screen *through* the merge then
        continues under an id the register no longer has: grow() silently
        refuses it, no merge pass can ever absorb it again because it owns no
        embeddings, and the event log gains a second person who is really the
        first one. That is exactly how one visitor became Unknown-002 *and*
        Unknown-003 here, three sightings apart.

        When two cached labels collapse onto the same canonical one, the more
        recent timestamp and its position win -- that is the entry that
        actually describes where the person is now.
        """
        changes = {old: new for old, new in mapping.items() if old != new}
        if not changes:
            return
        for cache in (self._last, self._recent):
            for old, new in changes.items():
                if old not in cache:
                    continue
                moved = cache.pop(old)
                existing = cache.get(new)
                stamp = moved[2] if isinstance(moved, tuple) else moved
                kept = None if existing is None else (
                    existing[2] if isinstance(existing, tuple) else existing
                )
                if kept is None or stamp >= kept:
                    cache[new] = moved

    def forget(self, labels) -> None:
        """Drop cached labels the register no longer has.

        The counterpart to relabel() for reclaim_named(), which does not
        rename a stranger id but retires it: the person is enrolled now, so
        the id is forgotten outright. Renaming the cache entry to their name
        would let position alone assert a *name*, which is a much stronger
        claim than this tracker is entitled to make -- dropping it instead
        sends the next frame back through the normal identify-then-resolve
        path, which is where naming decisions belong.
        """
        for label in labels:
            self._last.pop(label, None)
            self._recent.pop(label, None)

    def recent_labels(self, now: float | None = None) -> list[str]:
        """Labels seen in the last `recent_label_seconds`, most recent first.

        Offered to StrangerRegistry.resolve() as the ids worth checking before
        searching the whole register. Ordering matters only as a tie-break --
        the embedding still decides -- but "most recently on screen" is the
        better prior when two of them score alike.
        """
        now = _time.time() if now is None else now
        fresh = [(ts, l) for l, ts in self._recent.items() if now - ts <= self.recent_label_seconds]
        return [label for _ts, label in sorted(fresh, reverse=True)]
