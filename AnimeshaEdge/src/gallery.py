"""The known-face database and the matching step.

Section 2 of the architecture doc calls this out explicitly: Face Matching is
"plain vector math, not AI". That is literally all this is -- every embedding is
unit length, so one matrix multiply gives the cosine similarity against every
known *person* at once, and the best score wins if it clears the threshold.

"Person", not "photo": each person's enrolled images are averaged into a single
centroid and the comparison is made against that. See match() for why the
obvious alternative -- best score over every individual photo -- was quietly
responsible for wrong names being blamed on the threshold.

known_faces/ is the source of truth and is meant to be edited by hand:

    known_faces/Phani Adiraju/001.jpg   <- a folder per person, several angles
    known_faces/Alice.jpg               <- or a single loose photo per person

data/gallery.npz is only a cache of the embeddings computed from those images.
It is rebuilt automatically whenever the folder changes.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import cv2
import numpy as np

from .pipeline import UNKNOWN, FacePipeline

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

# Bumped whenever FacePipeline.embed() changes what it produces. It is folded
# into the cache fingerprint below so that data/gallery.npz -- which stores
# vectors, not images -- is re-embedded after such a change instead of serving
# vectors the new matching code cannot compare against. known_faces/ is
# untouched, so a rebuild costs one pass over the images and nothing else.
#   2: flip-TTA averaging added to embed()
EMBED_VERSION = 2


def _fingerprint(known_faces_dir: Path) -> str:
    """A short hash of every image path + size + mtime, to detect edits."""
    parts = []
    for path in sorted(known_faces_dir.rglob("*")):
        if path.suffix.lower() in IMAGE_SUFFIXES:
            stat = path.stat()
            parts.append(f"{path.relative_to(known_faces_dir)}:{stat.st_size}:{stat.st_mtime_ns}")
    parts.append(f"embed-version:{EMBED_VERSION}")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def person_dir(known_faces_dir: str | Path, name: str) -> Path:
    """The folder holding one person's images, created if needed."""
    safe = name.strip().replace("/", "-").lstrip(".")
    if not safe:
        raise ValueError("a person's name cannot be empty")
    directory = Path(known_faces_dir) / safe
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def next_index(directory: Path) -> int:
    """Next free NNN.jpg number in a person's folder."""
    existing = [int(p.stem) for p in directory.glob("*.jpg") if p.stem.isdigit()]
    return max(existing, default=0) + 1


def count_images(directory: Path) -> int:
    return sum(1 for p in directory.glob("*") if p.suffix.lower() in IMAGE_SUFFIXES)


def _person_name(image_path: Path, known_faces_dir: Path) -> str:
    """Folder name if the image sits in a per-person folder, else its filename."""
    relative = image_path.relative_to(known_faces_dir)
    return relative.parts[0] if len(relative.parts) > 1 else image_path.stem


class Gallery:
    """Embeddings of every known face, and the name attached to each one."""

    def __init__(self, names: list[str] | None = None, embeddings: np.ndarray | None = None):
        self.names: list[str] = list(names or [])
        self.embeddings: np.ndarray = (
            embeddings if embeddings is not None and len(embeddings) else np.empty((0, 128), np.float32)
        )
        self.fingerprint = ""
        self._centroids: tuple[list[str], np.ndarray] | None = None

    def __len__(self) -> int:
        return len(self.names)

    @property
    def people(self) -> list[str]:
        """Distinct names, each of which may have several enrolled images."""
        return sorted(set(self.names))

    def add(self, name: str, embedding: np.ndarray) -> None:
        self.names.append(name)
        self.embeddings = np.vstack([self.embeddings, embedding.astype(np.float32)])
        self._centroids = None  # this person's average has moved

    def centroids(self) -> tuple[list[str], np.ndarray]:
        """One averaged, unit-length vector per person, cached.

        Rebuilt whenever add() changes the contents, which is the only way
        names/embeddings move after construction.
        """
        if self._centroids is None:
            groups: dict[str, list[np.ndarray]] = {}
            for name, embedding in zip(self.names, self.embeddings):
                groups.setdefault(name, []).append(embedding)
            people = sorted(groups)
            vectors = []
            for name in people:
                centroid = np.mean(groups[name], axis=0)
                norm = np.linalg.norm(centroid)
                vectors.append(centroid / norm if norm else centroid)
            self._centroids = (
                people,
                np.stack(vectors) if vectors else np.empty((0, self.embeddings.shape[1]), np.float32),
            )
        return self._centroids

    def match_detail(
        self, embedding: np.ndarray, threshold: float, min_margin: float = 0.0
    ) -> tuple[str, float, bool, str | None]:
        """match(), plus *why* it declined.

        Returns (name, score, ambiguous, candidate). `candidate` is the
        best-scoring person whatever the verdict, so a caller can say *who* a
        declined face nearly was -- which is the difference between a review
        queue of anonymous crops and one that says "this is probably Akshaya,
        enrol it". `ambiguous` is True when somebody
        cleared the threshold but not the margin -- the face looks like an
        enrolled person, we just cannot say which one. That is a completely
        different situation from a face that resembles nobody, and the caller
        must not treat them alike: minting a brand-new stranger id for a
        housemate whose frame came out ambiguous is precisely how one person
        becomes several.
        """
        if not len(self.names):
            return UNKNOWN, 0.0, False, None
        people, vectors = self.centroids()
        similarities = vectors @ embedding
        order = np.argsort(-similarities)
        best = int(order[0])
        score = float(similarities[best])
        candidate = people[best]
        if score < threshold:
            return UNKNOWN, score, False, candidate
        if min_margin > 0 and len(people) > 1:
            runner_up = float(similarities[order[1]])
            if score - runner_up < min_margin:
                return UNKNOWN, score, True, candidate
        return candidate, score, False, candidate

    def match(
        self, embedding: np.ndarray, threshold: float, min_margin: float = 0.0
    ) -> tuple[str, float]:
        """Best-scoring known *person*, or Unknown if nobody clears the threshold.

        Scored against each person's centroid -- the average of every photo
        enrolled for them -- rather than against their single best-matching
        photo. Best-of-N was the quiet cause of the wrong names this repo kept
        blaming on the threshold: taking a maximum over N photos rewards a
        lucky outlier, and the luckiest outlier is just as often somebody
        *else's* photo. Measured over this gallery's 42 images, the worst
        impostor pair scored 0.516 under best-of-N -- above the 0.50 bar that
        was supposed to exclude it -- and 0.473 against centroids, while the
        genuine median rose from 0.594 to 0.616.

        Averaging is what buys that: a photo only pulls the centroid toward
        itself by 1/N, so one bad enrolment image degrades a person's anchor
        instead of becoming a trapdoor into their name. The cost is that a
        genuinely multi-modal person (glasses on and off, beard and none) is
        blurred into one point rather than kept as distinct looks -- which is
        the right trade at household scale, and the reason clean_gallery.py
        exists for when it isn't.

        `min_margin` additionally requires the winner to beat the runner-up by
        that much. Clearing the threshold says "this looks like Anil"; clearing
        the margin says "and it doesn't look equally like Vikram". Two enrolled
        people who genuinely resemble each other break the first test and not
        the second -- see DEFAULT_MIN_MARGIN for the measurement. With only one
        person enrolled there is no runner-up and the margin cannot apply.

        See match_detail() when the caller needs to tell "looks like nobody"
        apart from "looks like two people equally".
        """
        name, score, _, _ = self.match_detail(embedding, threshold, min_margin)
        return name, score

    # --- persistence -----------------------------------------------------

    def save(self, cache_path: str | Path) -> None:
        cache_path = Path(cache_path)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(
            cache_path,
            names=np.array(self.names, dtype=object),
            embeddings=self.embeddings,
            fingerprint=self.fingerprint,
        )

    @classmethod
    def build(cls, known_faces_dir: str | Path, pipeline: FacePipeline, verbose: bool = True) -> "Gallery":
        """Embed every image under known_faces/ and index it by person."""
        known_faces_dir = Path(known_faces_dir)
        known_faces_dir.mkdir(parents=True, exist_ok=True)
        gallery = cls()

        images = sorted(p for p in known_faces_dir.rglob("*") if p.suffix.lower() in IMAGE_SUFFIXES)
        for image_path in images:
            image = cv2.imread(str(image_path))
            if image is None:
                if verbose:
                    print(f"  skipped (unreadable): {image_path.name}")
                continue
            face = pipeline.largest(pipeline.detect(image))
            if face is None:
                if verbose:
                    print(f"  skipped (no face found): {image_path.name}")
                continue
            gallery.add(_person_name(image_path, known_faces_dir), pipeline.embed(image, face))

        gallery.fingerprint = _fingerprint(known_faces_dir)
        if verbose:
            print(f"Gallery: {len(gallery)} image(s) across {len(gallery.people)} person(s).")
        return gallery

    @classmethod
    def load_or_build(
        cls,
        known_faces_dir: str | Path,
        cache_path: str | Path,
        pipeline: FacePipeline,
        force_rebuild: bool = False,
        verbose: bool = True,
    ) -> "Gallery":
        """Use the cached embeddings unless known_faces/ has changed since."""
        known_faces_dir, cache_path = Path(known_faces_dir), Path(cache_path)
        known_faces_dir.mkdir(parents=True, exist_ok=True)
        current = _fingerprint(known_faces_dir)

        if not force_rebuild and cache_path.exists():
            data = np.load(cache_path, allow_pickle=True)
            if str(data["fingerprint"]) == current:
                gallery = cls(list(data["names"]), data["embeddings"])
                gallery.fingerprint = current
                if verbose:
                    print(f"Gallery (cached): {len(gallery)} image(s), {len(gallery.people)} person(s).")
                return gallery
            if verbose:
                print("known_faces/ changed -- re-embedding.")

        gallery = cls.build(known_faces_dir, pipeline, verbose=verbose)
        gallery.save(cache_path)
        return gallery
