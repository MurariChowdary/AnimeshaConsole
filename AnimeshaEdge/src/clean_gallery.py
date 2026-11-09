"""Find and quarantine gallery images that aren't the person they're filed under.

`--save-faces` files every recognised sighting back into `known_faces/<Name>/`
so matching improves over time. When a match is wrong, that feedback loop runs
in reverse: a stranger lands in someone's folder, and because Gallery.match()
takes the best score across *every* image, the next stranger who resembles
*them* now matches that name too. A handful of bad files is enough to make
recognition look completely broken.

This checks each folder against a trusted anchor -- the hand-enrolled
`known_faces/<Name>.jpg` sitting next to it -- and quarantines anything that
isn't convincingly the same person:

    python -m src.clean_gallery                 # dry run -- just a report
    python -m src.clean_gallery --apply         # move the bad ones out

Quarantined files are *moved*, not deleted: they land in data/quarantine/<Name>/
so you can look through them and put anything back that the check got wrong.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np

from .gallery import IMAGE_SUFFIXES
from .pipeline import DEFAULT_MIN_FACE_PX, FacePipeline

DEFAULT_MIN_SIMILARITY = 0.40


def _embed_file(pipeline: FacePipeline, path: Path):
    """(embedding, face height in px) for the largest face, or (None, reason)."""
    image = cv2.imread(str(path))
    if image is None:
        return None, "unreadable"
    faces = pipeline.detect(image)
    if not faces:
        return None, "no face found"
    face = max(faces, key=lambda f: f.box[2] * f.box[3])
    return pipeline.embed(image, face), int(face.box[3])


def _anchor_for(person_dir: Path) -> Path | None:
    """The hand-enrolled photo next to the folder: known_faces/<Name>.jpg."""
    for suffix in IMAGE_SUFFIXES:
        candidate = person_dir.parent / f"{person_dir.name}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--known-faces", default="known_faces")
    parser.add_argument("--models", default="models")
    parser.add_argument("--quarantine", default="data/quarantine")
    parser.add_argument("--min-similarity", type=float, default=DEFAULT_MIN_SIMILARITY,
                        help=f"how close a gallery image must be to the enrolled photo to stay "
                             f"(default {DEFAULT_MIN_SIMILARITY})")
    parser.add_argument("--min-face-px", type=int, default=DEFAULT_MIN_FACE_PX,
                        help=f"drop images whose face is shorter than this many pixels -- too "
                             f"small to embed reliably (default {DEFAULT_MIN_FACE_PX})")
    parser.add_argument("--apply", action="store_true",
                        help="move the flagged files. Without this, only prints a report.")
    args = parser.parse_args()

    known_faces = Path(args.known_faces)
    if not known_faces.is_dir():
        print(f"No {known_faces}/ directory.")
        return 1

    pipeline = FacePipeline(args.models)
    doomed: list[tuple[Path, str, str]] = []  # (path, person, reason)
    kept = 0

    for person_dir in sorted(p for p in known_faces.iterdir() if p.is_dir()):
        images = sorted(p for p in person_dir.glob("*") if p.suffix.lower() in IMAGE_SUFFIXES)
        if not images:
            continue

        anchor = _anchor_for(person_dir)
        if anchor is None:
            print(f"\n=== {person_dir.name} ===")
            print(f"  no enrolled photo at {known_faces}/{person_dir.name}.jpg -- skipped")
            print(f"  (nothing trustworthy to compare {len(images)} image(s) against)")
            continue

        anchor_embedding, anchor_info = _embed_file(pipeline, anchor)
        if anchor_embedding is None:
            print(f"\n=== {person_dir.name} ===")
            print(f"  enrolled photo {anchor.name} has no usable face ({anchor_info}) -- skipped")
            continue

        print(f"\n=== {person_dir.name}  (vs {anchor.name}) ===")
        for image_path in images:
            embedding, info = _embed_file(pipeline, image_path)
            if embedding is None:
                doomed.append((image_path, person_dir.name, str(info)))
                print(f"  {image_path.name}: {info}  -> quarantine")
                continue
            face_px = info
            similarity = float(anchor_embedding @ embedding)
            if face_px < args.min_face_px:
                doomed.append((image_path, person_dir.name, f"face only {face_px}px tall"))
                print(f"  {image_path.name}: {similarity:.3f}  face {face_px}px -- too small -> quarantine")
            elif similarity < args.min_similarity:
                doomed.append((image_path, person_dir.name, f"scores {similarity:.3f} vs enrolled photo"))
                print(f"  {image_path.name}: {similarity:.3f}  NOT {person_dir.name} -> quarantine")
            else:
                kept += 1

    print(f"\n{'-' * 60}")
    print(f"{kept} image(s) keep their place.")
    print(f"{len(doomed)} image(s) flagged for quarantine.")

    if not doomed:
        print("\nGallery looks clean -- nothing to do.")
        return 0

    if not args.apply:
        print("\nDry run -- nothing moved. Re-run with --apply to quarantine these.")
        return 0

    quarantine = Path(args.quarantine)
    for path, person, _reason in doomed:
        destination = quarantine / person
        destination.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(destination / path.name))

    print(f"\nMoved {len(doomed)} image(s) into {quarantine}/ -- nothing was deleted.")
    print("Rebuild the gallery so the change takes effect:")
    print("    ./start.sh --rebuild ...    (or delete data/gallery.npz)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
