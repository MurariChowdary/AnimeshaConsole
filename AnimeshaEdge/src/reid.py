"""Visit de-duplication -- Stage 2, turning entries into visits.

Stage 1 counts *crossings*. A customer who steps out to take a phone call and
comes back three minutes later is two entries, and for most purposes that is
one visit. This module decides which entries belong to the same person, using
whole-body appearance rather than faces.

**Body re-identification is really clothing re-identification**, and being
clear-eyed about that sets the whole design. Two people in black jackets and
blue jeans genuinely collide in embedding space, and the same person in a coat
they later take off genuinely does not match. So this is scoped to what the
signal can actually carry:

  * **Bounded by time.** Only visits seen within the last `window_minutes` are
    candidates. This is not an optimisation, it is the definition: a visit is a
    continuous presence, and re-entry inside the window rejoins it. Someone
    returning six hours later is a second visit, which is both defensible as a
    business rule and the only claim the evidence supports.
  * **Bounded in scale.** All-pairs matching over a day is quadratic, and its
    accuracy requirement scales the same way -- holding false merges under 5%
    needs a pairwise error rate below 0.1% at 100 visitors a day but 0.02% at
    500. The window turns that back into a linear problem.
  * **Never load-bearing.** Entries and exits come from crossing.py and are
    unaffected by anything here. If this module is switched off, the count is
    identical; only the visit figure disappears.

**The threshold, measured rather than guessed.** Cosine similarity over the
768-d YoutuReID embedding, on this repo's own photos (9 people, real person
crops from the detector). Same-person pairs were produced by degrading a crop
the way a second sighting degrades it -- horizontal flip, heavy dimming, blown
exposure, upper-body-only framing, distance plus blur, rotation, crop shift:

    threshold   same-person merged   different people wrongly merged
       0.45           100.0%                    11.1%
       0.50            98.4%                     0.0%
       0.55            96.8%                     0.0%      <- default
       0.60            92.1%                     0.0%
       0.70            84.1%                     0.0%

Different people topped out at 0.482 across 36 real pairs, so 0.55 keeps a
0.068 margin above anything actually observed while still merging almost every
same-person pair. 0.50 merges slightly more and leaves almost no margin, which
is the wrong trade: a wrong merge silently *removes* a visitor, and there is no
later stage that can notice.

**What this test does not prove.** The different-person figure is real evidence
-- 36 pairs of genuinely different people. The same-person figure is a proxy: a
degraded copy of one photograph, not two independent sightings. Real re-entries
will score lower. Both `upper body only` (min 0.533) and `blown exposure`
(min 0.491) already brush the threshold, so a badly framed or badly exposed
second sighting will split a visit rather than merge it -- which is the failure
direction to prefer, but it means the visit count is a floor on re-entries, not
an exact figure. Re-validate on real footage before quoting a number to anyone.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

MODEL_FILE = "person_reid_youtu_2021nov.onnx"

# Fixed by the network: 128 wide, 256 tall. A person-shaped crop, which is why
# the box handed in should be the whole body and not a square around it.
INPUT_SIZE = (128, 256)
EMBEDDING_DIMS = 768

# ImageNet normalisation, RGB. The zoo's reference does this and then calls
# blobFromImage with no size argument -- it never resizes, so the caller must.
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)

# See the module docstring for the measurements behind this.
DEFAULT_REID_THRESHOLD = 0.55

# What "a visit" means. Re-entry inside this window rejoins the same visit;
# outside it, the same person starts a second one.
DEFAULT_WINDOW_MINUTES = 30.0

# Representatives kept per visit, and the margin a match must clear before it
# is allowed to become one. Same lesson strangers.py learned: a match that
# barely scraped past the bar is exactly the one that, if wrong, drags the
# cluster off target and makes the next wrong match easier.
DEFAULT_MAX_PER_VISIT = 4
DEFAULT_GROW_MARGIN = 0.10

SCHEMA = """
CREATE TABLE IF NOT EXISTS visits (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    camera_id  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS visit_embeddings (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_id  INTEGER NOT NULL,
    embedding BLOB NOT NULL,
    created   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_visits_last ON visits(last_seen);
CREATE INDEX IF NOT EXISTS idx_visit_emb ON visit_embeddings(visit_id);
"""


class BodyEmbedder:
    """YoutuReID -- a 768-number appearance fingerprint for a person crop."""

    def __init__(self, models_dir: str | Path = "models") -> None:
        path = Path(models_dir) / MODEL_FILE
        if not path.exists():
            raise FileNotFoundError(
                f"Model not found: {path}\nRun: python -m src.download_models"
            )
        self.net = cv2.dnn.readNet(str(path))

    def embed(self, crop: np.ndarray) -> np.ndarray | None:
        """Unit-length embedding of one body crop, or None if it is unusable."""
        if crop is None or crop.size == 0 or crop.shape[0] < 16 or crop.shape[1] < 8:
            return None
        image = cv2.resize(crop, INPUT_SIZE)[:, :, ::-1]
        image = (image / 255.0 - MEAN) / STD
        self.net.setInput(cv2.dnn.blobFromImage(image.astype(np.float32)))
        vector = self.net.forward().flatten()
        norm = np.linalg.norm(vector)
        return vector / norm if norm else None


class VisitRegistry:
    """Which visit an entry belongs to, within the dedup window.

    SQLite-backed for the same reason the stranger register is (see
    strangers.py): several doors on one store should agree about who is already
    inside, and a flat file rewritten wholesale by two processes cannot do that.
    """

    def __init__(
        self,
        db_path: str | Path = "data/events.db",
        threshold: float = DEFAULT_REID_THRESHOLD,
        window_minutes: float = DEFAULT_WINDOW_MINUTES,
        max_per_visit: int = DEFAULT_MAX_PER_VISIT,
        grow_margin: float = DEFAULT_GROW_MARGIN,
    ) -> None:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(db_path))
        self.connection.executescript(SCHEMA)
        self.connection.commit()
        self.threshold = threshold
        self.window = timedelta(minutes=window_minutes)
        self.max_per_visit = max_per_visit
        self.grow_margin = grow_margin

    def _candidates(self, now: datetime) -> tuple[list[int], np.ndarray]:
        """Every stored embedding for visits still inside the window."""
        cutoff = (now - self.window).isoformat(timespec="seconds")
        rows = self.connection.execute(
            "SELECT e.visit_id, e.embedding FROM visit_embeddings e "
            "JOIN visits v ON v.id = e.visit_id WHERE v.last_seen >= ?",
            (cutoff,),
        ).fetchall()
        if not rows:
            return [], np.empty((0, EMBEDDING_DIMS), dtype=np.float32)
        ids = [int(r[0]) for r in rows]
        matrix = np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
        return ids, matrix

    def resolve(
        self, embedding: np.ndarray, camera_id: str, now: datetime | None = None
    ) -> tuple[int, bool, float]:
        """Return (visit_id, is_new_visit, similarity).

        A new visit is minted when nothing inside the window is close enough.
        `similarity` is the best score seen, which is 0.0 for a new visit and
        worth logging either way -- a run whose matches cluster just above the
        threshold is a run whose threshold is about to be wrong.
        """
        now = datetime.now() if now is None else now
        stamp = now.isoformat(timespec="seconds")

        ids, matrix = self._candidates(now)
        best_id, best_score = None, 0.0
        if len(matrix):
            scores = matrix @ embedding.astype(np.float32)
            index = int(np.argmax(scores))
            if scores[index] >= self.threshold:
                best_id, best_score = ids[index], float(scores[index])
            else:
                best_score = float(scores[index])

        if best_id is None:
            cursor = self.connection.execute(
                "INSERT INTO visits (first_seen, last_seen, camera_id) VALUES (?, ?, ?)",
                (stamp, stamp, camera_id),
            )
            visit_id = int(cursor.lastrowid)
            self._store(visit_id, embedding, stamp)
            self.connection.commit()
            return visit_id, True, 0.0

        self.connection.execute(
            "UPDATE visits SET last_seen = ? WHERE id = ?", (stamp, best_id)
        )
        # Only a comfortably-clear match earns the right to teach this visit a
        # new look -- see DEFAULT_GROW_MARGIN.
        if best_score >= self.threshold + self.grow_margin:
            held = self.connection.execute(
                "SELECT COUNT(*) FROM visit_embeddings WHERE visit_id = ?", (best_id,)
            ).fetchone()[0]
            if held < self.max_per_visit:
                self._store(best_id, embedding, stamp)
        self.connection.commit()
        return best_id, False, best_score

    def _store(self, visit_id: int, embedding: np.ndarray, stamp: str) -> None:
        self.connection.execute(
            "INSERT INTO visit_embeddings (visit_id, embedding, created) VALUES (?, ?, ?)",
            (visit_id, embedding.astype(np.float32).tobytes(), stamp),
        )

    def count(self, since: datetime | None = None, until: datetime | None = None) -> int:
        """Distinct visits whose first sighting falls in the window."""
        clauses, params = [], []
        if since is not None:
            clauses.append("first_seen >= ?")
            params.append(since.isoformat(timespec="seconds"))
        if until is not None:
            clauses.append("first_seen <= ?")
            params.append(until.isoformat(timespec="seconds"))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return int(
            self.connection.execute(
                f"SELECT COUNT(*) FROM visits {where}", params
            ).fetchone()[0]
        )

    def close(self) -> None:
        self.connection.close()
