"""Go through the unknown faces the camera saved and decide what each one is.

    ./start.sh review

For each saved face: type a name to enrol that person, press ENTER to leave it
alone for later, `d` to delete it, `q` to stop. Naming someone moves their image
straight into known_faces/<Name>/ and rebuilds the gallery, so the next run
identifies them by name.

This closes the loop that --save-unknown-only opens: the camera collects the
faces it could not place, and this is where you tell it who they were.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path

import cv2

from .gallery import Gallery, next_index, person_dir
from .pipeline import FacePipeline
from .strangers import STRANGER_PREFIX, StrangerRegistry

WINDOW = "Review unknown faces"
PREVIEW_MIN_WIDTH = 360


def stranger_label(path: Path) -> str | None:
    """Recover the Unknown-NNN id a capture was filed under, if it has one."""
    _, _, tail = path.stem.partition("_")
    return tail if tail.startswith(STRANGER_PREFIX) else None


def unknown_faces(faces_dir: Path) -> list[Path]:
    """Every saved crop the pipeline could not put a name to."""
    if not faces_dir.exists():
        return []
    return sorted(p for p in faces_dir.rglob("*.jpg") if "_Unknown" in p.stem)


def seen_at(path: Path) -> str:
    """Recover the sighting time from data/faces/<date>/<HHMMSS>_Unknown.jpg."""
    try:
        stamp = datetime.strptime(f"{path.parent.name} {path.stem[:6]}", "%Y-%m-%d %H%M%S")
        return stamp.strftime("%a %d %b, %H:%M:%S")
    except ValueError:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%a %d %b, %H:%M:%S")


def show(path: Path) -> None:
    """Put the crop on screen, scaled up — saved faces are often small."""
    image = cv2.imread(str(path))
    if image is None:
        return
    if image.shape[1] < PREVIEW_MIN_WIDTH:
        scale = PREVIEW_MIN_WIDTH / image.shape[1]
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

    cv2.imshow(WINDOW, image)
    # The window only paints while the GUI loop is pumped, and we are about to
    # block on input(), so pump it a few times first.
    for _ in range(5):
        cv2.waitKey(30)


def main() -> int:
    parser = argparse.ArgumentParser(description="Name or discard the saved unknown faces.")
    parser.add_argument("--faces-dir", default="data/faces")
    parser.add_argument("--known-faces", default="known_faces")
    parser.add_argument("--models", default="models")
    parser.add_argument("--cache", default="data/gallery.npz")
    parser.add_argument("--strangers-db", default="data/strangers.db")
    parser.add_argument("--no-preview", action="store_true", help="don't open a window, just list paths")
    args = parser.parse_args()

    faces_dir = Path(args.faces_dir)
    candidates = unknown_faces(faces_dir)

    if not candidates:
        print(f"No unknown faces saved in {faces_dir}/")
        print("\nThe camera only keeps them if you ask it to:")
        print("    ./start.sh --save-faces --save-unknown-only")
        return 0

    print(f"\n{len(candidates)} unknown face(s) saved in {faces_dir}/\n")
    print("  type a name  enrol this person")
    print("  ENTER        leave it for later")
    print("  d            delete it")
    print("  q            stop here\n")

    enrolled = deleted = skipped = 0
    named: set[str] = set()

    for index, path in enumerate(candidates, 1):
        if not args.no_preview:
            show(path)
        print(f"[{index}/{len(candidates)}] {path}   seen {seen_at(path)}")

        try:
            answer = input("    name / ENTER / d / q > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if answer == "q":
            break
        if answer == "":
            skipped += 1
            continue
        if answer == "d":
            path.unlink()
            deleted += 1
            print("    deleted")
            label = stranger_label(path)
            if label:
                registry = StrangerRegistry(args.strangers_db)
                if registry.forget(label):
                    print(f"    {label} retired from the stranger register")
            continue

        destination_dir = person_dir(Path(args.known_faces), answer)
        destination = destination_dir / f"{next_index(destination_dir):03d}.jpg"
        label = stranger_label(path)
        shutil.move(str(path), destination)
        named.add(answer)
        enrolled += 1
        print(f"    enrolled as {answer} -> {destination}")

        # They have a name now, so they are no longer an unidentified person --
        # drop them from the register or the distinct-stranger count drifts.
        if label:
            registry = StrangerRegistry(args.strangers_db)
            if registry.forget(label):
                print(f"    {label} retired from the stranger register")

    cv2.destroyAllWindows()

    print(f"\n{enrolled} enrolled, {deleted} deleted, {skipped} left for later.")
    if enrolled:
        print(f"Now known: {', '.join(sorted(named))}")
        Gallery.build(args.known_faces, FacePipeline(args.models)).save(args.cache)
        print("Gallery rebuilt. Run ./start.sh and they'll be identified by name.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
