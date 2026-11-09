"""Group already-logged plain "Unknown" sightings into distinct people.

Before stranger ids existed (or with --no-stranger-ids), every unidentified
face was logged as the same plain "Unknown" -- ten crops of one visitor were
indistinguishable from ten different people. This walks the event log after
the fact and gives each of those rows the same Unknown-NNN id the live
pipeline would have assigned, using the saved face crop to recompute the
embedding.

    python -m src.backfill_strangers            # dry run -- just a preview
    python -m src.backfill_strangers --apply     # actually write it

Only rows with a saved image (--save-faces was on when they were logged) can
be regrouped -- there is no face to re-embed for a sighting with no crop, and
those stay plain "Unknown" forever. That's a real limit, not a bug: nothing
links a nameless row with no image to any other nameless row.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

import cv2

from .pipeline import DEFAULT_UNKNOWN_THRESHOLD, FacePipeline, UNKNOWN
from .strangers import StrangerRegistry


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="data/events.db")
    parser.add_argument("--strangers-db", default="data/strangers.db")
    parser.add_argument("--models", default="models")
    parser.add_argument("--threshold", type=float, default=DEFAULT_UNKNOWN_THRESHOLD,
                        help=f"default {DEFAULT_UNKNOWN_THRESHOLD}, only used if --unknown-threshold isn't set")
    parser.add_argument("--unknown-threshold", type=float, default=None,
                        help="similarity at which two faces count as the same person "
                             "(defaults to --threshold; should match what live runs used)")
    parser.add_argument("--apply", action="store_true",
                        help="write the changes. Without this, only prints what would happen.")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No event log at {db_path}.")
        return 1

    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT id, ts, image_path FROM events WHERE name = ? AND image_path IS NOT NULL ORDER BY ts",
        (UNKNOWN,),
    ).fetchall()

    if not rows:
        connection.close()
        print(f"\nNo plain \"{UNKNOWN}\" rows with a saved image in {db_path} -- nothing to group.")
        return 0

    print(f"\nLoading models and the current stranger register ...")
    pipeline = FacePipeline(args.models, match_threshold=args.threshold)
    strangers = StrangerRegistry(args.strangers_db, args.unknown_threshold or args.threshold)
    before = len(strangers)

    updates: list[tuple[int, str]] = []
    new_labels = 0
    skipped_missing = 0
    skipped_no_face = 0

    for row in rows:
        image_path = Path(row["image_path"])
        image = cv2.imread(str(image_path)) if image_path.is_file() else None
        if image is None:
            skipped_missing += 1
            continue

        faces = pipeline.detect(image)
        if not faces:
            skipped_no_face += 1
            continue
        # A saved crop is meant to hold one face, but a second face can catch
        # the edge of the frame -- the largest box is the one this row was
        # actually logged for.
        face = max(faces, key=lambda f: f.box[2] * f.box[3])
        embedding = pipeline.embed(image, face)

        # autosave=False: resolving must not itself be the thing that commits
        # a dry run. Applied for real, one explicit save() at the end is also
        # just fewer disk writes than saving after every single row.
        label, is_new = strangers.resolve(embedding, autosave=False)
        if is_new:
            new_labels += 1
        updates.append((row["id"], label))

    merged = len(updates) - new_labels

    print(f"\n{len(rows)} plain \"{UNKNOWN}\" row(s) with a saved image in {db_path}:")
    if skipped_missing:
        print(f"  {skipped_missing} skipped -- image file missing or unreadable")
    if skipped_no_face:
        print(f"  {skipped_no_face} skipped -- no face re-detected in the saved crop")
    print(f"  {len(updates)} can be grouped:")
    print(f"    {new_labels} new distinct id(s)")
    print(f"    {merged} matched a stranger already on file")
    print(f"  Strangers on file: {before} -> {before + new_labels}")

    if not updates:
        connection.close()
        print("\nNothing to write.")
        return 0

    if not args.apply:
        connection.close()
        print("\nDry run -- nothing written. Re-run with --apply to commit this.")
        return 0

    backup = db_path.with_suffix(db_path.suffix + ".bak")
    shutil.copy2(db_path, backup)
    print(f"\nBacked up {db_path} -> {backup}")

    connection.executemany("UPDATE events SET name = ? WHERE id = ?", [(label, event_id) for event_id, label in updates])
    connection.commit()
    connection.close()
    strangers.save()

    print(f"Updated {len(updates)} row(s) in {db_path}.")
    print("Re-run ./start.sh who or the dashboard to see the grouped counts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
