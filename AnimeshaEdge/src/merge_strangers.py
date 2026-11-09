"""Merge near-duplicate Unknown-NNN ids into one another.

A distinct stranger id is only as good as the single embedding that created
it. If the same real visitor drifted across a few different ids -- a dropped
RTSP connection breaking frame continuity, a different angle, different
lighting at a different time of day -- this is what fixes it: group each
id's *centroid* (the average of every representative embedding it has
accumulated, not just its first) against every other id's centroid, and fold
the ones that agree.

Centroids matter because live matching only ever compares a brand-new face
against whatever representatives already existed at that moment -- a single
noisy or unlucky founding photo can miss a real match forever. Averaging in
everything a cluster has collected since denoises that single-shot guess,
which can catch a real merge *without* loosening the threshold below what
live capture already uses -- unlike lowering the threshold, which would also
invite more false merges (two different people folded into one id).

    python -m src.merge_strangers                       # preview, live threshold
    python -m src.merge_strangers --apply                # commit it
    python -m src.merge_strangers --unknown-threshold 0.30 --apply

`apply_merges()` is also called automatically by `watch` (see app.py) at
startup and every few minutes while it runs, so this file rarely needs to be
run by hand -- it stays here for a manual look or a one-off different
threshold. It is still exactly as fallible as any embedding matching is:
try a preview at a different threshold if the automatic pass folds two
people you know are different into one id (raise the threshold) or leaves
two ids you know are the same person apart (lower it).
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

from .pipeline import DEFAULT_MATCH_THRESHOLD, DEFAULT_UNKNOWN_THRESHOLD, UNKNOWN
from .strangers import StrangerRegistry


def _centroids(labels: list[str], embeddings: np.ndarray) -> tuple[list[str], dict[str, np.ndarray]]:
    """Each label's representatives averaged into one unit-length vector.

    Order preserved (first appearance) so the canonical survivor of a merge
    is always whichever id existed first -- merges stay recognisable instead
    of getting a fresh, meaningless number.
    """
    order: list[str] = []
    vectors: dict[str, list[np.ndarray]] = defaultdict(list)
    for label, embedding in zip(labels, embeddings):
        if label not in vectors:
            order.append(label)
        vectors[label].append(embedding)

    centroids: dict[str, np.ndarray] = {}
    for label in order:
        centroid = np.mean(vectors[label], axis=0)
        norm = np.linalg.norm(centroid)
        centroids[label] = centroid / norm if norm else centroid
    return order, centroids


def reclaim_named(
    registry: StrangerRegistry,
    gallery,
    db_path: Path,
    threshold: float = DEFAULT_MATCH_THRESHOLD,
    quiet: bool = False,
) -> dict[str, str]:
    """Give a stranger back their name once the evidence is good enough.

    This closes the biggest hole in the distinct-person count. A face that
    misses the naming bar in *one* frame becomes an Unknown-NNN, and nothing
    ever looked at it again -- so a household member who was recognised most
    of the day also accumulated a stranger id (sometimes several), and the
    footfall number counted them once per id on top of their name. Measured
    on this repo's own data: 22 of 26 stranger ids were enrolled people, and
    the day's "24 unique visitors" was really 4.

    What makes the second look better than the first is the same thing that
    makes merging work: a cluster's centroid averages several sightings, so
    it is far less noisy than the single unlucky frame that minted the id.
    Those centroids score 0.50-0.62 against the gallery -- comfortably named
    -- while the individual frames behind them scored under the bar.

    The bar stays at the *naming* threshold rather than something looser.
    gallery.match() scores against each person's centroid, and
    DEFAULT_MATCH_THRESHOLD is calibrated against exactly that comparison --
    so a looser bar here would not be measuring the same thing the live path
    measures. Putting a wrong name on a real visitor is worse than leaving
    them Unknown, which is the same trade `--threshold` already makes.

    This pass matters much more now than the numbers above suggest. Measured
    when the bar was 0.50 and matching was best-of-N, *none* of the 59 stranger
    clusters on file cleared it, though 35 of them sat between 0.40 and 0.50
    against somebody enrolled -- so the reclaim that was supposed to be the
    safety net never once fired, and the ids it should have absorbed are what
    the distinct-person count kept counting.
    """
    if not len(registry.labels):
        return {}

    _, centroids = _centroids(registry.labels, registry.embeddings)
    reclaimed: dict[str, str] = {}
    for label, centroid in centroids.items():
        name, score = gallery.match(centroid, threshold)
        if name != UNKNOWN:
            reclaimed[label] = name

    if not reclaimed:
        return {}

    if db_path.exists():
        connection = sqlite3.connect(str(db_path), timeout=10.0)
        connection.executemany(
            "UPDATE events SET name = ? WHERE name = ?",
            [(name, label) for label, name in reclaimed.items()],
        )
        connection.commit()
        connection.close()

    for label in reclaimed:
        registry.forget(label)

    if not quiet:
        print("Recognised " + ", ".join(f"{l} as {n}" for l, n in list(reclaimed.items())[:8]) +
              (f", +{len(reclaimed) - 8} more" if len(reclaimed) > 8 else ""))
    return reclaimed


def recluster(labels: list[str], embeddings: np.ndarray, threshold: float) -> dict[str, str]:
    """Old label -> canonical label, grouping centroids at `threshold`."""
    order, centroids = _centroids(labels, embeddings)

    canonical: list[str] = []
    canonical_vectors: list[np.ndarray] = []
    mapping: dict[str, str] = {}
    for label in order:
        vector = centroids[label]
        if canonical_vectors:
            similarities = np.array(canonical_vectors) @ vector
            best = int(np.argmax(similarities))
            if similarities[best] >= threshold:
                mapping[label] = canonical[best]
                continue
        canonical.append(label)
        canonical_vectors.append(vector)
        mapping[label] = label
    return mapping


def apply_merges(
    registry: StrangerRegistry,
    db_path: Path,
    backup: bool = True,
    quiet: bool = False,
) -> dict[str, str]:
    """Recluster `registry` **in place**, at its own threshold, and save it.

    Takes the live registry object itself rather than a path to reload, so a
    caller holding it for a whole session (watch) sees the merged state
    immediately rather than drifting from what is on disk.

    The event-log rename is deliberately **not** scoped to one camera. Every
    camera shares one register (see strangers.py), so Unknown-005 is one
    person wherever they were seen -- folding them into Unknown-002 is a
    statement about that person, and has to apply to the entrance camera's
    rows and the billing camera's rows alike. Scoping it per camera would
    leave half the history pointing at an id the register no longer has.

    Returns the old-label -> canonical-label mapping actually applied (empty
    if there was nothing to merge). Safe to call often: a run that finds
    nothing to do touches neither file.
    """
    if not len(registry.labels):
        return {}

    mapping = recluster(registry.labels, registry.embeddings, registry.threshold)
    merges = {old: canon for old, canon in mapping.items() if old != canon}
    if not merges:
        return {}

    if backup and registry.path.exists():
        shutil.copy2(registry.path, registry.path.with_suffix(registry.path.suffix + ".bak"))
        if db_path.exists():
            shutil.copy2(db_path, db_path.with_suffix(db_path.suffix + ".bak"))

    if db_path.exists():
        connection = sqlite3.connect(str(db_path), timeout=10.0)
        connection.executemany(
            "UPDATE events SET name = ? WHERE name = ?",
            [(canon, old) for old, canon in merges.items()],
        )
        connection.commit()
        connection.close()

    # Rewrite the labels in place rather than replacing the register wholesale:
    # another camera may be writing to the same one, and its rows have to
    # survive this. relabel() also trims each merged cluster back to the cap.
    registry.relabel(merges)

    if not quiet:
        print(f"Merged {len(merges)} stranger id(s): " +
              ", ".join(f"{old}->{canon}" for old, canon in list(merges.items())[:8]) +
              (f", +{len(merges) - 8} more" if len(merges) > 8 else ""))
    return merges


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="data/events.db")
    parser.add_argument("--strangers-db", default="data/strangers.db")
    parser.add_argument("--unknown-threshold", type=float, default=DEFAULT_UNKNOWN_THRESHOLD,
                        help=f"centroid similarity for two ids to count as the same person "
                             f"(default {DEFAULT_UNKNOWN_THRESHOLD}; lower merges more aggressively)")
    parser.add_argument("--apply", action="store_true",
                        help="write the changes. Without this, only prints a preview -- "
                             "note that `watch` already applies this automatically at the "
                             "default threshold, so a plain preview here will usually be empty")
    args = parser.parse_args()

    strangers_path = Path(args.strangers_db)
    if not strangers_path.exists():
        print(f"No stranger register at {strangers_path} -- nothing to merge.")
        return 1

    current = StrangerRegistry(strangers_path, args.unknown_threshold)
    if not len(current):
        print("No strangers on file -- nothing to merge.")
        return 0

    mapping = recluster(current.labels, current.embeddings, args.unknown_threshold)
    merges = {old: canon for old, canon in mapping.items() if old != canon}
    canonical_labels = sorted(set(mapping.values()), key=current.labels.index)

    print(f"\n{len(current)} stranger id(s) on file, threshold {args.unknown_threshold}:")
    print(f"  {len(canonical_labels)} after merging  ({len(merges)} id(s) folded into another)")

    if merges:
        preview = list(merges.items())[:15]
        print("\n  merges:")
        for old, canon in preview:
            print(f"    {old}  ->  {canon}")
        if len(merges) > len(preview):
            print(f"    ... and {len(merges) - len(preview)} more")

    if not merges:
        print("\nNothing would change at this threshold.")
        return 0

    if not args.apply:
        print("\nDry run -- nothing written. Re-run with --apply to commit this,")
        print("or try a different --unknown-threshold first.")
        return 0

    before = len(current)
    applied = apply_merges(current, Path(args.db), quiet=True)
    print(f"\n{strangers_path} now holds {len(canonical_labels)} id(s) (was {before}).")
    print(f"Updated event rows for {len(applied)} merged id(s) in {args.db}.")
    print("Re-run ./start.sh who or the dashboard to see the merged counts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
