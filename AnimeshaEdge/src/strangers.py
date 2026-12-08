"""Telling one unidentified person from another.

Without this, every sighting of a stranger is just "Unknown" -- ten crops of the
same person loitering look exactly like ten different people, and the honest
answer to "how many people did you see?" is "no idea".

This gives each distinct stranger a stable label (Unknown-001, Unknown-002, ...)
by comparing their face embedding against the strangers already on file. Same
maths as the known-face gallery: unit-length vectors, one matrix multiply, best
score wins if it clears the threshold.

**Each stranger can have several stored embeddings, not just one** -- the same
fix that turned out to matter for named people (see clean_gallery.py / the
README section on it) applies just as much here. A single founding photo is
fragile: one angle, one lighting condition, one moment. The next sighting of
that same person from a different angle can easily miss it, minting a needless
new id. Matching against several representative embeddings per person, like
the known gallery already does, is far more forgiving.

Growing a cluster carries the same poisoning risk growing the known gallery
does, though: a wrong match, added as a new representative, makes the cluster
drift and the next wrong match more likely. `grow_margin` is the guard --
only a match that clears the threshold by a healthy margin gets to teach the
cluster a new look. `max_per_stranger` bounds how many representatives one
person accumulates, and growth is throttled per label so one three-second
walk-by doesn't spend the whole budget on near-identical consecutive frames.

**The register lives in SQLite so several cameras can share one identity.**
A customer who walks from the entrance camera to the billing camera should
come back as the same Unknown-NNN, which means every camera has to read and
write one register. The old flat .npz could not do that safely: each process
held its own copy in memory and rewrote the whole file on save, so two cameras
would both mint "Unknown-005" for two different people and then overwrite each
other. SQLite gives per-row writes, a real lock, and -- via BEGIN IMMEDIATE
around minting -- a guarantee that two processes cannot claim the same label.
An existing data/strangers.npz is imported automatically the first time.

Two more consequences fall out of the design:

  * A crop is saved only the first time a person appears. A new face is
    genuinely new, not the same visitor logged again half a minute later.
  * The event log names them apart, so `./start.sh who` can report how many
    distinct people were seen rather than a pile of identical "Unknown" rows.

The register persists, so restarting does not re-discover the same strangers.
"""

from __future__ import annotations

import sqlite3
import time as _time
from pathlib import Path

import numpy as np

from .pipeline import DEFAULT_UNKNOWN_THRESHOLD

STRANGER_PREFIX = "Unknown-"

EMBEDDING_DIMS = 128

SCHEMA = """
CREATE TABLE IF NOT EXISTS strangers (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    label     TEXT NOT NULL,
    embedding BLOB NOT NULL,
    created   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_strangers_label ON strangers(label);
"""

# How many representative embeddings one stranger can accumulate. Matching
# cost scales with the total number stored (one matrix multiply against all
# of them), which stays cheap even at a few hundred people -- this cap is
# about diminishing returns and disk size, not performance.
DEFAULT_MAX_PER_STRANGER = 10

# A match has to clear the matching threshold by this much before it is
# trusted enough to become a new representative for that cluster. The same
# lesson the gallery-poisoning problem taught for named people: a match that
# only just cleared the bar is exactly the kind that, if wrong, drags the
# cluster further off target with every future sighting.
DEFAULT_GROW_MARGIN = 0.08

# Minimum seconds between two growth events for the same label. Spacing growth
# across 8 seconds prevents a single 10-second walk-in from consuming every
# representative slot on near-identical frames, leaving headroom to learn
# different angles, lighting, and expressions over time.
DEFAULT_GROW_COOLDOWN = 8.0

# How far below the matching threshold a *recently seen* id may score and still
# be reused, rather than searching the whole register (see resolve()'s `prefer`
# and track.py's DEFAULT_RECENT_LABEL_SECONDS).
#
# The relaxation is justified by evidence the bare embedding does not carry:
# somebody with this id was on this camera moments ago, so "the same person
# turned their head" is a far better explanation of a near-miss than "a
# stranger who happens to resemble them". Measured here, same-person pairs
# score a median 0.349 against a 0.45 bar -- the majority of genuine returns
# land in exactly the band this reopens.
#
# 0.10 keeps the effective floor at 0.35, which is where different people
# reach their 90th percentile, so this does not drop below the point where the
# distributions start to overlap. It is applied only to ids seen in the last
# 90 seconds, never to the register at large.
DEFAULT_PREFER_RELAX = 0.10


def is_stranger_label(name: str) -> bool:
    """True for a generated stranger id, false for a person someone named."""
    return name.startswith(STRANGER_PREFIX)


def _label_number(label: str) -> int:
    """The NNN out of Unknown-NNN, or 0 if it doesn't parse."""
    try:
        return int(label[len(STRANGER_PREFIX):])
    except ValueError:
        return 0


class StrangerRegistry:
    def __init__(
        self,
        path: str | Path = "data/strangers.db",
        threshold: float = DEFAULT_UNKNOWN_THRESHOLD,
        max_per_stranger: int = DEFAULT_MAX_PER_STRANGER,
        grow_margin: float = DEFAULT_GROW_MARGIN,
        grow_cooldown: float = DEFAULT_GROW_COOLDOWN,
    ) -> None:
        self.path = Path(path)
        self.threshold = threshold
        self.max_per_stranger = max_per_stranger
        self.grow_margin = grow_margin
        self.grow_cooldown = grow_cooldown
        # One entry per stored embedding, in step with self.embeddings -- a
        # label can repeat (several representatives for the same person),
        # exactly parallel to how Gallery.names works for known people. This
        # is a *cache* of the table; _refresh() reloads it when another
        # process has written.
        self.labels: list[str] = []
        self.embeddings: np.ndarray = np.empty((0, EMBEDDING_DIMS), np.float32)
        self._last_grown: dict[str, float] = {}
        self._data_version: int | None = None

        self.path.parent.mkdir(parents=True, exist_ok=True)
        # A camera that has to wait its turn should wait, not crash: another
        # camera's write holds the lock for well under a millisecond.
        self.connection = sqlite3.connect(str(self.path), timeout=10.0, isolation_level=None)
        self.connection.executescript(SCHEMA)
        self._import_npz_if_present()
        self._refresh(force=True)

    # --- storage ---------------------------------------------------------

    def _import_npz_if_present(self) -> None:
        """One-time migration of a pre-SQLite data/strangers.npz."""
        if self.connection.execute("SELECT COUNT(*) FROM strangers").fetchone()[0]:
            return
        legacy = self.path.with_suffix(".npz")
        if not legacy.exists():
            return
        data = np.load(legacy, allow_pickle=True)
        labels, embeddings = list(data["labels"]), data["embeddings"]
        if not len(labels):
            return
        stamp = _time.strftime("%Y-%m-%dT%H:%M:%S")
        self.connection.executemany(
            "INSERT INTO strangers (label, embedding, created) VALUES (?, ?, ?)",
            [(str(l), np.asarray(e, np.float32).tobytes(), stamp) for l, e in zip(labels, embeddings)],
        )
        print(f"Imported {len(set(map(str, labels)))} stranger(s) from {legacy} into {self.path}")

    def _refresh(self, force: bool = False) -> None:
        """Reload the cache if anyone (including another camera) has written.

        PRAGMA data_version changes whenever a *different* connection commits,
        which is exactly the "has someone else touched this" signal needed to
        keep several camera processes in step without re-reading every frame.
        """
        version = self.connection.execute("PRAGMA data_version").fetchone()[0]
        if not force and version == self._data_version:
            return
        rows = self.connection.execute(
            "SELECT label, embedding FROM strangers ORDER BY id"
        ).fetchall()
        self.labels = [r[0] for r in rows]
        self.embeddings = (
            np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
            if rows
            else np.empty((0, EMBEDDING_DIMS), np.float32)
        )
        self._data_version = version

    def __len__(self) -> int:
        """Distinct people on file, not the number of stored embeddings."""
        self._refresh()
        return len(set(self.labels))

    def knows(self, label: str) -> bool:
        """Is this label still a live id, with embeddings behind it?

        Asked by a caller holding a label from somewhere other than the
        register -- the continuity tracker's position cache, chiefly -- before
        it logs a sighting under it. That label can go stale under the
        caller's feet: a merge folds it into another id, a reclaim retires it
        once the person is enrolled, and either can happen in *another
        camera's process*, where no in-process notification could reach this
        one. _refresh() is what makes this see those writes.

        Without the check, a stale label becomes an orphan in the event log:
        it names a person who owns no embeddings, so no later merge or reclaim
        pass can ever fold it back in, and the console counts it as somebody
        of its own.
        """
        self._refresh()
        return label in self.labels

    def save(self) -> None:
        """Kept for the autosave=False batch callers.

        Writes are per-row and immediate now, so there is nothing to flush
        for the normal path; what this does handle is a caller that built up
        labels/embeddings in memory (backfill_strangers) and wants them
        persisted in one go.
        """
        stored = self.connection.execute("SELECT COUNT(*) FROM strangers").fetchone()[0]
        if len(self.labels) <= stored:
            return
        stamp = _time.strftime("%Y-%m-%dT%H:%M:%S")
        pending = [
            (self.labels[i], self.embeddings[i].astype(np.float32).tobytes(), stamp)
            for i in range(stored, len(self.labels))
        ]
        self.connection.executemany(
            "INSERT INTO strangers (label, embedding, created) VALUES (?, ?, ?)", pending
        )
        self._refresh(force=True)

    # --- matching --------------------------------------------------------

    def resolve(
        self,
        embedding: np.ndarray,
        autosave: bool = True,
        allow_mint: bool = True,
        grow_with: np.ndarray | None = None,
        prefer: "list[str] | None" = None,
        prefer_relax: float = DEFAULT_PREFER_RELAX,
    ) -> tuple[str | None, bool]:
        """Label this stranger, and say whether we have seen them before.

        Returns (label, is_new). A `is_new` of True means this face matched
        nobody on file -- a genuinely new person worth capturing.

        `allow_mint=False` asks only "do we already know this face?", and
        returns (None, False) when the answer is no. That is what lets a
        caller look a face up on every frame while still refusing to *create*
        an identity until the evidence justifies one -- the fix for a register
        that grew to 200 minted ids for a household of four, most of them
        founded on a single blurred frame. Minting is the irreversible half of
        this operation; matching is free.

        `grow_with` is the vector stored if the match is comfortable enough to
        teach the cluster a new look, when that should differ from the vector
        matched on. A caller with a whole appearance to draw on wants to match
        on its *average* (far less noisy) but grow from a *single frame*, since
        a cluster of averages loses exactly the variety that makes it robust.

        `autosave=False` keeps a newly minted label in memory only, without
        touching disk -- what a dry-run preview needs (calling resolve() many
        times to see what *would* happen must not itself be the thing that
        makes it happen). The caller is then responsible for calling save()
        once, if anything is actually meant to stick.

        `prefer` is the ids seen on this camera in the last minute or so
        (track.py's recent_labels()). They are checked first, at a threshold
        relaxed by `prefer_relax`, before the register at large. This is what
        stops one visitor's label flipping between two of their own clusters:
        a global argmax re-picks the best-scoring id every frame, while this
        asks "is the person who was just here still the best explanation?"
        first. See DEFAULT_PREFER_RELAX for why relaxing the bar for them
        specifically is sound.
        """
        if autosave:
            self._refresh()
        representative = embedding if grow_with is None else grow_with

        if prefer and len(self.labels):
            wanted = set(prefer)
            rows = [i for i, label in enumerate(self.labels) if label in wanted]
            if rows:
                sims = self.embeddings[rows] @ embedding
                best_row = int(np.argmax(sims))
                score = float(sims[best_row])
                if score >= self.threshold - prefer_relax:
                    label = self.labels[rows[best_row]]
                    if score >= self.threshold + self.grow_margin:
                        self.grow(label, representative, autosave)
                    return label, False

        if len(self.labels):
            similarities = self.embeddings @ embedding
            best = int(np.argmax(similarities))
            score = float(similarities[best])
            if score >= self.threshold:
                label = self.labels[best]
                if score >= self.threshold + self.grow_margin:
                    self.grow(label, representative, autosave)
                return label, False

        if not allow_mint:
            return None, False

        if not autosave:
            label = f"{STRANGER_PREFIX}{len(set(self.labels)) + 1:03d}"
            self.labels.append(label)
            self.embeddings = np.vstack([self.embeddings, representative.astype(np.float32)])
            return label, True

        return self._mint(representative), True

    def _mint(self, embedding: np.ndarray) -> str:
        """Claim the next free Unknown-NNN, safely against other cameras.

        BEGIN IMMEDIATE takes the write lock before the number is read, so
        two cameras resolving a new face at the same instant cannot both walk
        away with the same label -- the second one waits, then reads a number
        that already includes the first one's row.

        The number counts up from the highest ever used rather than from how
        many exist now: after a forget(), counting live rows would hand a new
        and unrelated visitor the retired person's id.
        """
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            rows = self.connection.execute("SELECT DISTINCT label FROM strangers").fetchall()
            highest = max((_label_number(r[0]) for r in rows), default=0)
            label = f"{STRANGER_PREFIX}{highest + 1:03d}"
            self.connection.execute(
                "INSERT INTO strangers (label, embedding, created) VALUES (?, ?, ?)",
                (label, embedding.astype(np.float32).tobytes(), _time.strftime("%Y-%m-%dT%H:%M:%S")),
            )
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        self._refresh(force=True)
        return label

    def grow(self, label: str, embedding: np.ndarray, autosave: bool = True) -> bool:
        """Add another representative embedding to an existing stranger.

        Called both from a comfortably-clear resolve() match, and from the
        continuity tracker (track.py) when position and timing alone already
        confirm it is the same person, independent of this frame's score.
        Returns False (and does nothing) if the label doesn't exist yet, the
        cap is reached, or growth happened too recently for this label.
        """
        if label not in self.labels:
            return False
        if self.labels.count(label) >= self.max_per_stranger:
            return False
        now = _time.time()
        last = self._last_grown.get(label)
        if last is not None and now - last < self.grow_cooldown:
            return False
        self._last_grown[label] = now

        if not autosave:
            self.labels.append(label)
            self.embeddings = np.vstack([self.embeddings, embedding.astype(np.float32)])
            return True

        self.connection.execute(
            "INSERT INTO strangers (label, embedding, created) VALUES (?, ?, ?)",
            (label, embedding.astype(np.float32).tobytes(), _time.strftime("%Y-%m-%dT%H:%M:%S")),
        )
        self._refresh(force=True)
        return True

    def forget(self, label: str) -> bool:
        """Drop a stranger -- used once they have been named and enrolled."""
        cursor = self.connection.execute("DELETE FROM strangers WHERE label = ?", (label,))
        if not cursor.rowcount:
            return False
        # Any body appearance filed under this label goes too, or a future
        # sighting could be rejoined to an id that no longer exists. The table
        # may not exist at all when --body-reid has never been used.
        self._forget_bodies(label)
        self._last_grown.pop(label, None)
        self._refresh(force=True)
        return True

    def close(self) -> None:
        self.connection.close()

    def _forget_bodies(self, label: str) -> None:
        try:
            self.connection.execute("DELETE FROM stranger_bodies WHERE label = ?", (label,))
        except sqlite3.OperationalError:
            pass  # no body index has ever been created in this database

    def relabel(self, mapping: dict[str, str]) -> int:
        """Fold old labels into canonical ones, in one transaction.

        This is what a merge commits (see merge_strangers.py). It rewrites
        labels in place rather than replacing the whole table, so a second
        camera writing at the same moment keeps its rows -- the flat-file
        version could only rewrite everything, which is precisely what made
        sharing a register unsafe.
        """
        changes = {old: new for old, new in mapping.items() if old != new}
        if not changes:
            return 0
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.executemany(
                "UPDATE strangers SET label = ? WHERE label = ?",
                [(new, old) for old, new in changes.items()],
            )
            # Body appearances follow their label through a merge, so a
            # rejoined visitor keeps matching after two of their ids are
            # folded together.
            try:
                self.connection.executemany(
                    "UPDATE stranger_bodies SET label = ? WHERE label = ?",
                    [(new, old) for old, new in changes.items()],
                )
            except sqlite3.OperationalError:
                pass  # no body index in this database
            # A merged cluster can now hold more representatives than the cap
            # allows; keep the oldest, which are the ones each id was founded
            # on rather than whatever it happened to drift toward.
            for canonical in set(changes.values()):
                ids = [
                    r[0]
                    for r in self.connection.execute(
                        "SELECT id FROM strangers WHERE label = ? ORDER BY id", (canonical,)
                    ).fetchall()
                ]
                for extra in ids[self.max_per_stranger:]:
                    self.connection.execute("DELETE FROM strangers WHERE id = ?", (extra,))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        for old in changes:
            self._last_grown.pop(old, None)
        self._refresh(force=True)
        return len(changes)

    def close(self) -> None:
        self.connection.close()


# --- body appearance, as a second key on the same labels --------------------

# How long a stored body appearance stays usable for matching. Body re-id is
# really *clothing* re-id (reid.py is explicit about this), so it carries
# identity for as long as somebody keeps their clothes on and no longer. An
# hour comfortably covers "walked out of frame and came back", which is the
# fragmentation this is here to fix, while refusing to claim that the person in
# a blue shirt yesterday is the person in a blue shirt today.
DEFAULT_BODY_WINDOW_MINUTES = 60.0

BODY_DIMS = 768

BODY_SCHEMA = """
CREATE TABLE IF NOT EXISTS stranger_bodies (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    label     TEXT NOT NULL,
    embedding BLOB NOT NULL,
    created   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bodies_created ON stranger_bodies(created);
"""


class BodyIndex:
    """Whole-body appearance for strangers, keyed by the same Unknown-NNN.

    A face carries identity only while it is pointed at the camera. Someone
    moving around near a doorway presents a usable face in bursts, and every
    gap between bursts is a chance for the register to decide it is looking at
    somebody new -- which is how one visitor becomes five.

    Body appearance covers exactly those gaps: it survives a turned head, it is
    a 768-d signal rather than 128-d, and reid.py measured it on this repo's own
    photos at 96.8% of same-person pairs merged with no wrong merges (different
    people topped out at 0.482 across 36 real pairs).

    This is consulted only when the face register is about to *invent* a
    person, never per frame. That is what keeps it affordable: the body model
    costs ~310ms per crop on this machine, which would be ruinous every frame
    and is irrelevant on a path that now runs a handful of times a day.

    It is deliberately not authoritative for *naming* anyone -- clothes are not
    identity. It only decides whether a new anonymous id is warranted.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        threshold: float,
        window_minutes: float = DEFAULT_BODY_WINDOW_MINUTES,
    ) -> None:
        self.connection = connection
        self.threshold = threshold
        self.window_minutes = window_minutes
        self.connection.executescript(BODY_SCHEMA)

    def lookup(self, embedding: np.ndarray) -> tuple[str | None, float]:
        """The label whose recent body appearance this matches, if any."""
        cutoff = _time.strftime(
            "%Y-%m-%dT%H:%M:%S", _time.localtime(_time.time() - self.window_minutes * 60)
        )
        rows = self.connection.execute(
            "SELECT label, embedding FROM stranger_bodies WHERE created >= ?", (cutoff,)
        ).fetchall()
        if not rows:
            return None, 0.0
        vectors = np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
        similarities = vectors @ embedding
        best = int(np.argmax(similarities))
        score = float(similarities[best])
        return (rows[best][0], score) if score >= self.threshold else (None, score)

    def add(self, label: str, embedding: np.ndarray) -> None:
        self.connection.execute(
            "INSERT INTO stranger_bodies (label, embedding, created) VALUES (?, ?, ?)",
            (label, embedding.astype(np.float32).tobytes(), _time.strftime("%Y-%m-%dT%H:%M:%S")),
        )

    def forget(self, label: str) -> None:
        self.connection.execute("DELETE FROM stranger_bodies WHERE label = ?", (label,))


def body_box_for_face(
    face_box: tuple[int, int, int, int], frame_shape: tuple[int, ...]
) -> tuple[int, int, int, int]:
    """A rough body box below a face box, for when person detection finds none.

    Standing adult proportions put the head at roughly one-seventh of height and
    about one-third of shoulder width, so this extends down and outward from the
    face. It is a crude stand-in for a real person box and is only ever used as
    a fallback -- a wrong box produces a body embedding of the wall behind
    somebody, which is why the caller treats a detector box as preferable.
    """
    x, y, w, h = face_box
    height, width = frame_shape[0], frame_shape[1]
    cx = x + w / 2.0
    body_w = w * 3.0
    body_h = h * 7.0
    x0 = int(max(cx - body_w / 2.0, 0))
    x1 = int(min(cx + body_w / 2.0, width))
    y0 = int(max(y - h * 0.3, 0))
    y1 = int(min(y + body_h, height))
    return (x0, y0, max(x1 - x0, 0), max(y1 - y0, 0))


def resolve_or_rejoin(
    registry: "StrangerRegistry",
    body_index: "BodyIndex | None",
    face_probe: np.ndarray,
    grow_with: np.ndarray,
    body_embedding_fn=None,
    allow_mint: bool = True,
    prefer: "list[str] | None" = None,
) -> tuple[str | None, bool, bool]:
    """Decide which stranger an unmatched face belongs to, body included.

    Returns (label, is_new, rejoined_by_body). A label of None means the
    evidence does not yet justify inventing anybody.

    The order is deliberate and is the whole point of the function. Face first,
    because it is already computed and costs nothing more. Body only if the
    face failed *and* minting is actually on the table -- consulting it is
    ~680ms, affordable only because this is the rare path. Minting last, once
    both signals have said they do not recognise this person.

    `body_embedding_fn` is called at most once, and only when it can change the
    answer, which is what keeps the body model off the per-frame path.
    """
    label, is_new = registry.resolve(
        face_probe, allow_mint=False, grow_with=grow_with, prefer=prefer
    )
    if label is not None:
        return label, False, False
    if not allow_mint:
        return None, False, False

    pending_body = None
    if body_index is not None and body_embedding_fn is not None:
        pending_body = body_embedding_fn()
        if pending_body is not None:
            matched, _score = body_index.lookup(pending_body)
            if matched is not None:
                registry.grow(matched, grow_with)
                # Re-stamp so a visit longer than the window does not age out
                # of it midway; the vector is already computed.
                body_index.add(matched, pending_body)
                return matched, False, True

    label, is_new = registry.resolve(face_probe, allow_mint=True, grow_with=grow_with)
    if is_new and body_index is not None and pending_body is not None:
        body_index.add(label, pending_body)
    return label, is_new, False
