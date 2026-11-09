"""Deliveries and the goods counted into them -- storage for the belt counter.

    ./start.sh deliveries                      # recent deliveries, counted vs expected
    ./start.sh deliveries --delivery INV-1042  # one delivery in full

A footfall number is a count per day. A stock receipt is a count per
*consignment*: "the truck that came with invoice INV-1042 delivered 40 white
and 25 red", checked against what was billed. So the unit of storage here is a
delivery, and every counted sack belongs to one.

**A delivery is keyed by (reference, camera), and starting one that exists
resumes it.** The capture process will be stopped and restarted in the middle
of an unload -- a Ctrl-C, a reboot, the console's Stop button -- and a restart
that opened a second row for the same invoice would split one truck's count
across two deliveries, each of which would then look short against the invoice.
Resuming keeps what was already counted. Two belts feeding one invoice are two
rows (one per camera), added together by whoever reads them.

**Direction is stored, not collapsed.** A sack that rolls back off the belt, or
is lifted off and put back, crosses the line the other way. `in` is received;
`out` takes one back off, so the figure that matters is `net` -- in minus out.
Both are kept so a belt that is miscounting backwards is visible rather than
quietly netting to something plausible.

**`provisional` is the same honesty flag as in crossings** (see crossing.py):
the sack was first seen already inside the band, so its direction was inferred
rather than observed. They are counted -- a sack that arrived did arrive -- but
reported apart, because a high rate means the camera cannot see enough belt
either side of the line, which is a mounting problem and not a threshold.

This writes to the same events.db as everything else, in two new tables. It is
purely additive: nothing here touches an existing table or row.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ref       TEXT    NOT NULL,
    camera_id TEXT    NOT NULL,
    started   TEXT    NOT NULL,
    ended     TEXT,
    expected  TEXT,
    UNIQUE (ref, camera_id)
);
CREATE TABLE IF NOT EXISTS goods_counts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id INTEGER NOT NULL REFERENCES deliveries(id),
    ts          TEXT    NOT NULL,
    camera_id   TEXT    NOT NULL,
    track_id    INTEGER NOT NULL,
    kind        TEXT    NOT NULL,
    direction   TEXT    NOT NULL,
    provisional INTEGER NOT NULL DEFAULT 0,
    confidence  REAL,
    image       TEXT,
    event_uuid  TEXT
);
CREATE INDEX IF NOT EXISTS idx_goods_delivery ON goods_counts(delivery_id);
"""


def parse_expected(text: str) -> dict[str, int]:
    """"white=40,red=25" -> {"white": 40, "red": 25}. Raises ValueError with the reason."""
    expected: dict[str, int] = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        kind, sep, number = part.partition("=")
        kind = kind.strip().lower()
        if not sep or not kind:
            raise ValueError(f"expected wants kind=count pairs like white=40,red=25, got {part!r}")
        try:
            count = int(number)
        except ValueError:
            raise ValueError(f"expected count for {kind!r} must be a whole number, "
                             f"got {number.strip()!r}") from None
        if count < 0:
            raise ValueError(f"expected count for {kind!r} cannot be negative")
        if kind in expected:
            raise ValueError(f"{kind!r} is given twice in --expected")
        expected[kind] = count
    if not expected:
        raise ValueError("--expected is empty; give kind=count pairs like white=40,red=25")
    return expected


@dataclass
class KindTotal:
    kind: str
    received: int = 0       # crossed in
    returned: int = 0       # crossed back out
    provisional: int = 0

    @property
    def net(self) -> int:
        return self.received - self.returned


@dataclass
class Reconciliation:
    kind: str
    expected: int | None    # None: counted, but nobody said to expect it
    counted: int            # net

    @property
    def difference(self) -> int | None:
        return None if self.expected is None else self.counted - self.expected

    @property
    def status(self) -> str:
        if self.expected is None:
            return "NOT EXPECTED"
        if self.counted == self.expected:
            return "ok"
        return "SHORT" if self.counted < self.expected else "OVER"


class GoodsLog:
    def __init__(self, db_path: str | Path = "data/events.db") -> None:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(db_path))
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    # -- deliveries ---------------------------------------------------------

    def start_delivery(
        self, ref: str, camera_id: str, expected: dict[str, int] | None = None
    ) -> tuple[int, bool]:
        """Open a delivery, or resume it. Returns (id, resumed).

        Resuming clears `ended`, so a delivery stopped and restarted reads as
        in progress again, and keeps every count already written.
        """
        row = self.connection.execute(
            "SELECT id FROM deliveries WHERE ref = ? AND camera_id = ?", (ref, camera_id)
        ).fetchone()
        encoded = json.dumps(expected) if expected else None
        if row is not None:
            if encoded is not None:
                self.connection.execute(
                    "UPDATE deliveries SET ended = NULL, expected = ? WHERE id = ?",
                    (encoded, row[0]))
            else:
                self.connection.execute(
                    "UPDATE deliveries SET ended = NULL WHERE id = ?", (row[0],))
            self.connection.commit()
            return row[0], True
        cursor = self.connection.execute(
            "INSERT INTO deliveries (ref, camera_id, started, expected) VALUES (?, ?, ?, ?)",
            (ref, camera_id, datetime.now().astimezone().isoformat(timespec="seconds"), encoded),
        )
        self.connection.commit()
        return cursor.lastrowid, False

    def end_delivery(self, delivery_id: int) -> None:
        self.connection.execute(
            "UPDATE deliveries SET ended = ? WHERE id = ?",
            (datetime.now().astimezone().isoformat(timespec="seconds"), delivery_id))
        self.connection.commit()

    def expected(self, delivery_id: int) -> dict[str, int] | None:
        row = self.connection.execute(
            "SELECT expected FROM deliveries WHERE id = ?", (delivery_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def find(self, ref: str) -> list[tuple]:
        """Every (id, ref, camera_id, started, ended) row for this reference."""
        return self.connection.execute(
            "SELECT id, ref, camera_id, started, ended FROM deliveries WHERE ref = ? "
            "ORDER BY id", (ref,)).fetchall()

    def recent_deliveries(self, limit: int = 20) -> list[tuple]:
        return self.connection.execute(
            "SELECT id, ref, camera_id, started, ended FROM deliveries "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    # -- counts -------------------------------------------------------------

    def record(
        self,
        delivery_id: int,
        track_id: int,
        kind: str,
        direction: str,
        camera_id: str,
        provisional: bool = False,
        confidence: float | None = None,
        image: str | None = None,
        when: datetime | None = None,
    ) -> str:
        """Write one counted sack. Returns its event_uuid.

        Timezone-aware for the same reason crossings are: whatever eventually
        carries this to Stock2Track will need an unambiguous UTC offset.
        """
        when = datetime.now().astimezone() if when is None else when
        event_uuid = str(uuid.uuid4())
        self.connection.execute(
            "INSERT INTO goods_counts (delivery_id, ts, camera_id, track_id, kind, direction, "
            "                          provisional, confidence, image, event_uuid) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (delivery_id, when.isoformat(timespec="seconds"), camera_id, track_id, kind,
             direction, int(provisional), confidence, image, event_uuid))
        self.connection.commit()
        return event_uuid

    def totals(self, delivery_id: int) -> dict[str, KindTotal]:
        totals: dict[str, KindTotal] = {}
        rows = self.connection.execute(
            "SELECT kind, direction, COUNT(*), SUM(provisional) FROM goods_counts "
            "WHERE delivery_id = ? GROUP BY kind, direction", (delivery_id,))
        for kind, direction, count, provisional in rows:
            entry = totals.setdefault(kind, KindTotal(kind))
            if direction == "in":
                entry.received += count
            else:
                entry.returned += count
            entry.provisional += provisional or 0
        return totals

    def reconcile(self, delivery_id: int) -> list[Reconciliation]:
        """Counted against expected, one row per kind either side mentions."""
        return reconcile(self.totals(delivery_id), self.expected(delivery_id))

    def close(self) -> None:
        self.connection.close()


def reconcile(
    totals: dict[str, KindTotal], expected: dict[str, int] | None
) -> list[Reconciliation]:
    """Counted against expected, one row per kind either side mentions.

    With no expectation there is nothing to reconcile against and this returns
    the counts alone, each marked as having no expected figure -- the caller
    decides whether that is worth printing as a warning.
    """
    kinds = list(dict.fromkeys([*(expected or {}), *sorted(totals)]))
    return [
        Reconciliation(
            kind,
            None if expected is None else expected.get(kind, None),
            totals[kind].net if kind in totals else 0,
        )
        for kind in kinds
    ]


def format_totals(
    totals: dict[str, KindTotal], expected: dict[str, int] | None, indent: str = "  "
) -> list[str]:
    """The lines a person reads. Shared by the live summary and the report."""
    if not totals and not expected:
        return [f"{indent}nothing counted"]
    lines = []
    rows = reconcile(totals, expected)
    width = max(len(row.kind) for row in rows)
    for row in rows:
        total = totals.get(row.kind, KindTotal(row.kind))
        extras = []
        if total.returned:
            extras.append(f"{total.returned} came back off the belt")
        if total.provisional:
            extras.append(f"{total.provisional} direction inferred")
        note = f"   ({'; '.join(extras)})" if extras else ""
        if expected is None:
            lines.append(f"{indent}{row.kind:<{width}}  {row.counted:>4}{note}")
        else:
            want = "-" if row.expected is None else str(row.expected)
            diff = "" if row.difference is None else f"  {row.difference:+d}"
            lines.append(f"{indent}{row.kind:<{width}}  counted {row.counted:>4}   "
                         f"expected {want:>4}   {row.status}{diff}{note}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Show deliveries counted by the belt camera, against what was expected.")
    parser.add_argument("--db", default="data/events.db")
    parser.add_argument("--delivery", help="show one delivery by its reference")
    parser.add_argument("--limit", type=int, default=10, help="how many recent deliveries to list")
    args = parser.parse_args(argv)

    if not Path(args.db).exists():
        print(f"No database at {args.db} -- nothing has been counted yet.")
        return 0
    log = GoodsLog(args.db)
    try:
        rows = log.find(args.delivery) if args.delivery else log.recent_deliveries(args.limit)
        if not rows:
            print(f"No delivery {args.delivery!r}." if args.delivery
                  else "No deliveries yet.")
            return 1 if args.delivery else 0
        for delivery_id, ref, camera_id, started, ended in rows:
            state = f"ended {ended}" if ended else "in progress"
            print(f"{ref}   camera {camera_id}   started {started}   {state}")
            for line in format_totals(log.totals(delivery_id), log.expected(delivery_id)):
                print(line)
            print()
    finally:
        log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
