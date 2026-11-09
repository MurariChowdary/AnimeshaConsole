"""Putting names to tracks -- Stage 3, and the only consent-gated stage.

This is the face pipeline demoted to what it is good at. `pipeline.py` and
`gallery.py` do the work unchanged; what changes is their standing. They no
longer produce a number. They annotate tracks that stage D has already counted,
and removing this module costs you names and changes no count by one.

**The track is the unit of identity, not the frame.** This is the fix for the
failure the README documents at length: a single frame off a doorway camera
puts same-person similarity right on top of the matching threshold, so naming
is close to a coin flip per frame, and every frame that misses the bar used to
mint another `Unknown-NNN`. Here every face seen during a track's life is a
*vote*, the votes are summed, and one decision is made when the track crosses.
Measured in the README: the correct name is applied 77-92% of the time from one
frame and 100% from an average of three.

**This never invents an identity.** There is no stranger-id minting here and
there deliberately never will be. A face that matches nobody enrolled leaves
the track anonymous, and an anonymous track still counts exactly the same. That
is what makes the whole stage optional: recognising a customer who has not
opted in is consent-gated biometric processing under GDPR Art. 9, Illinois
BIPA, Texas CUBI and India's DPDP Act 2023, while counting anonymous bodies is
not. Enrolment *is* the consent gate -- no enrolment, no identity, no exposure.

**Single camera only.** A face is associated to a track by being inside that
track's box in the same frame. Correlating a face on one camera with a body on
another is a genuinely hard problem that this does not attempt and does not
pretend to: run this on the camera that can see faces, which is the tilted one
(see the architecture notes on why a nadir mount sees none).
"""

from __future__ import annotations

from collections import defaultdict

import numpy as np

from .pipeline import UNKNOWN

# Summed similarity a name needs before it is attached to a track. Roughly
# three confident frames, or more weak ones -- the point is that no single
# frame can name a track on its own, which is exactly what per-frame naming got
# wrong. Raising it trades named visitors for wrong names.
DEFAULT_MIN_VOTE = 1.5

# Frames a name must appear in, independent of how strong those frames were.
# Guards against one very confident outlier carrying a whole track.
DEFAULT_MIN_FRAMES = 2


def face_centre(box: tuple[int, int, int, int]) -> tuple[float, float]:
    x, y, w, h = box
    return (x + w / 2.0, y + h / 2.0)


def contains(person_box: np.ndarray, point: tuple[float, float]) -> bool:
    """Whether a face centre falls inside a track's body box."""
    x1, y1, x2, y2 = person_box
    return bool(x1 <= point[0] <= x2 and y1 <= point[1] <= y2)


class TrackIdentifier:
    """Accumulates face evidence per track, and names it once.

    Holds no frames and no crops -- only a running tally per track id, which is
    a few floats each. Tracks that the tracker retires are dropped on the next
    update, so this does not grow across a run.
    """

    def __init__(
        self,
        pipeline=None,
        gallery=None,
        min_vote: float = DEFAULT_MIN_VOTE,
        min_frames: int = DEFAULT_MIN_FRAMES,
    ) -> None:
        self.pipeline = pipeline
        self.gallery = gallery
        self.min_vote = min_vote
        self.min_frames = min_frames
        # track_id -> name -> [summed similarity, frames]
        self._votes: dict[int, dict[str, list]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
        self.faces_seen = 0
        self.faces_matched = 0

    def observe(self, frame: np.ndarray, tracks, min_face_px: int = 0) -> int:
        """Detect faces in this frame and credit them to the tracks holding them.

        Returns how many faces were attributed to a track. A face inside no
        track is dropped rather than tracked separately -- it belongs to
        somebody the person detector missed, and inventing an identity for
        someone who was never counted would put the two stages out of step.
        """
        if not tracks:
            return 0

        faces = self.pipeline.detect(frame)
        if min_face_px:
            faces = [f for f in faces if f.box[3] >= min_face_px]
        if not faces:
            return 0

        attributed = 0
        for face in faces:
            self.faces_seen += 1
            holder = self._holder(face, tracks)
            if holder is None:
                continue

            embedding = self.pipeline.embed(frame, face)
            name, similarity = self.gallery.match(embedding, self.pipeline.match_threshold)
            if name == UNKNOWN:
                continue
            self._vote(holder.track_id, name, similarity)
            attributed += 1
        return attributed

    def credit(self, faces, tracks) -> int:
        """Credit faces the face stage has *already* named to the tracks holding them.

        The path a camera running both jobs takes (see run.py): the face stage
        has detected, size- and quality-gated, embedded and matched every face
        once, with the runner-up margin and its own frame averaging, so this
        only has to decide which track each named face belongs to. Running a
        second, weaker face pass here -- no size floor, no quality floor, no
        margin -- would be both slower and less careful than the one that has
        already happened.

        Unnamed faces are counted as seen and otherwise ignored, exactly as in
        observe(): this stage never invents an identity.
        """
        if not tracks:
            return 0
        attributed = 0
        for face in faces:
            self.faces_seen += 1
            if face.name == UNKNOWN:
                continue
            holder = self._holder(face, tracks)
            if holder is None:
                continue
            self._vote(holder.track_id, face.name, face.similarity)
            attributed += 1
        return attributed

    @staticmethod
    def _holder(face, tracks):
        centre = face_centre(face.box)
        for track in tracks:
            if contains(track.box, centre):
                return track
        return None

    def _vote(self, track_id: int, name: str, similarity: float) -> None:
        tally = self._votes[track_id][name]
        tally[0] += similarity
        tally[1] += 1
        self.faces_matched += 1

    def label_for(self, track_id: int) -> tuple[str | None, float]:
        """The name this track has earned, or (None, 0.0).

        Whichever name has the most accumulated evidence wins, provided it
        clears both bars. Returning None is the normal case and not a failure:
        most people walking through a door never present a usable face, and the
        count does not care.
        """
        votes = self._votes.get(track_id)
        if not votes:
            return None, 0.0
        name, (total, frames) = max(votes.items(), key=lambda kv: kv[1][0])
        if total >= self.min_vote and frames >= self.min_frames:
            return name, round(total / frames, 4)
        return None, 0.0

    def forget(self, live_track_ids) -> None:
        """Drop tallies for tracks the tracker has retired."""
        live = set(live_track_ids)
        for track_id in [k for k in self._votes if k not in live]:
            del self._votes[track_id]
