"""Where a captured face gets filed.

    recognised, --grow-gallery on   ->  known_faces/<Name>/NNN.jpg
                                         joins that person's images -- feeds matching
    recognised, otherwise           ->  data/faces/<date>/HHMMSS_<Name>.jpg
                                         audit copy only -- lets a match be checked later
    stranger                        ->  data/faces/<date>/HHMMSS_Unknown[-NNN].jpg
                                         waits for ./start.sh review

Only the first path feeds back into matching. Filing a recognised face into
known_faces/ means the system keeps collecting new angles and lighting for
people it already knows, which makes matching steadily more robust -- but
it's also a feedback loop: one wrong match puts a stranger in someone's
folder, and because matching takes the best score across every image, the
next stranger who resembles *them* now matches that name too. It's opt-in
(--grow-gallery) for exactly that reason, with two guards when it's on:

  * min_confidence -- a borderline match is never written. Without this, one
    wrong identification becomes a permanent part of that person's enrolment set
    and makes the same mistake more likely next time.
  * max_per_person -- stops a folder growing without limit. Every image in
    known_faces/ is re-embedded whenever the gallery rebuilds, so unbounded
    growth is a real startup cost, and the 30th photo of someone adds very
    little the first five did not.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from . import evidence as media_store

import cv2
import numpy as np

from .gallery import count_images, next_index, person_dir
from .pipeline import Face, crop_face

# Only a clearly-above-the-line match should ever be added to someone's
# enrolment set. This sits well above the naming threshold on purpose: a
# borderline match is exactly the kind that poisons a gallery permanently.
DEFAULT_MIN_CONFIDENCE = 0.6
DEFAULT_MAX_PER_PERSON = 25


def _safe_filename(name: str) -> str:
    cleaned = "".join(c if c.isalnum() or c in " -_" else "-" for c in name).strip()
    return cleaned or "Unknown"


class FaceArchive:
    def __init__(
        self,
        faces_dir: str | Path = "data/faces",
        known_faces_dir: str | Path = "known_faces",
        unknown_only: bool = False,
        min_confidence: float = DEFAULT_MIN_CONFIDENCE,
        max_per_person: int = DEFAULT_MAX_PER_PERSON,
        grow_gallery: bool = False,
    ) -> None:
        self.faces_dir = Path(faces_dir)
        self.known_faces_dir = Path(known_faces_dir)
        self.unknown_only = unknown_only
        # Filing recognised faces back into known_faces/ is a feedback loop:
        # one wrong match puts a stranger in someone's folder, and because
        # matching takes the best score across every image, the next stranger
        # who resembles *them* matches that name too. Off unless asked for.
        self.grow_gallery = grow_gallery
        self.min_confidence = min_confidence
        self.max_per_person = max_per_person
        self._capped: set[str] = set()  # people already reported as full

    def file(
        self, frame: np.ndarray, face: Face, when: datetime, label: str | None = None
    ) -> str | None:
        """Write the crop to wherever it belongs. Returns the path, or None."""
        image = crop_face(frame, face)
        if not image.size:
            return None
        if face.identified:
            if self.unknown_only:
                return None
            if self.grow_gallery:
                path = self._file_known(image, face)
                if path:
                    return path
            # Keep a lightweight audit crop of every named match either way,
            # in data/faces/ -- never known_faces/. This is what lets a
            # suspicious match ("why did it say Pranav?") actually be
            # checked afterwards, without any of the poisoning risk
            # _file_known carries -- it never feeds back into matching.
            return self._file_unknown(image, when, face.name)
        return self._file_unknown(image, when, label or "Unknown")

    def _file_known(self, image: np.ndarray, face: Face) -> str | None:
        if face.similarity < self.min_confidence:
            return None

        directory = person_dir(self.known_faces_dir, face.name)
        if count_images(directory) >= self.max_per_person:
            if face.name not in self._capped:
                self._capped.add(face.name)
                print(
                    f"  {face.name} already has {self.max_per_person} images "
                    f"-- not collecting more (raise --max-per-person to change)"
                )
            return None

        path = directory / f"{next_index(directory):03d}.jpg"
        media_store.imwrite(str(path), image)
        return str(path)

    def _file_unknown(self, image: np.ndarray, when: datetime, label: str) -> str | None:
        directory = self.faces_dir / f"{when:%Y-%m-%d}"
        directory.mkdir(parents=True, exist_ok=True)

        stem = f"{when:%H%M%S}_{_safe_filename(label)}"
        path = directory / f"{stem}.jpg"
        suffix = 2  # two strangers in the same second would otherwise collide
        while media_store.exists(path):
            path = directory / f"{stem}-{suffix}.jpg"
            suffix += 1

        media_store.imwrite(str(path), image)
        return str(path)
