"""Worker attendance -- when each enrolled person arrived and left, per day.

    ./start.sh attendance                      today
    ./start.sh attendance --date 2026-10-09    one day
    ./start.sh attendance --days 7 --csv       the last week, as CSV

Written by any camera started with `--track-attendance` (see run.py), read by
this module's report and by the API's /v1/attendance.

**Only enrolled people appear here, and enrolment is the consent gate.** A face
that matches nobody in known_faces/ is never written to this table -- there is
no attendance for a stranger, by construction rather than by a filter someone
could forget. Enrol workers with their agreement; customers are never enrolled.

**Two kinds of evidence, kept apart.** A recognised face anywhere in a
camera's view is a *sighting* (first_seen / last_seen). A recognised person
crossing a counting line is a *crossing* (first_in / last_out), which is the
stronger claim about arriving and leaving. The report prefers a crossing and
says which one it used, because the two fail differently:

  * A camera inside the door, facing it, sees workers' faces as they arrive
    and their backs as they leave. With only that camera, `last_out` stays
    empty and departure falls back to `last_seen` -- the last time the camera
    saw their face, which is only close to when they left if the camera also
    covers where they work.
  * A second camera given `--direction out` sees leaving faces, and turns
    departure into a real crossing time.

One row per (day, person), updated in place: the table holds a day's answer,
not a log of every frame. A sighting is written at most once per
DEFAULT_WRITE_INTERVAL per person, which bounds last_seen's error to that
interval and keeps a worker standing in view from writing to disk at the frame
rate. Crossings are rare and always written immediately.

The day is the local calendar date of the sighting, so a shift that crosses
midnight appears as two rows.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS attendance (
    day        TEXT NOT NULL,
    person     TEXT NOT NULL,
    first_seen TEXT,
    last_seen  TEXT,
    first_in   TEXT,
    last_out   TEXT,
    cameras    TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (day, person)
);
"""

# How far a sighting may run past a crossing before the crossing stops being
# the answer. A face is in view for a few seconds either side of the moment its
# body crosses the line, so a sighting that close is the same event, and the
# crossing -- the stronger claim -- wins. A sighting well beyond it means
# something the line did not see: a worker who crossed out for a break, came
# back and left later by a door no camera counts, or whose entry was missed.
CROSSING_GRACE = timedelta(minutes=5)

# Seconds between writes of one person's sightings. The same figure as the
# event log's default cooldown, for the same reason: a person in view at 10 fps
# is 600 identical observations a minute, and only the first and the last of a
# day are worth keeping.
DEFAULT_WRITE_INTERVAL = 30.0

# Keeps first_seen/last_seen as the earliest/latest ever written, whichever
# camera or process wrote them, and adds a camera to the list only once.
_UPSERT_SEEN = """
INSERT INTO attendance (day, person, first_seen, last_seen, cameras)
VALUES (:day, :person, :first, :last, :camera)
ON CONFLICT(day, person) DO UPDATE SET
    first_seen = CASE WHEN first_seen IS NULL OR excluded.first_seen < first_seen
                      THEN excluded.first_seen ELSE first_seen END,
    last_seen  = CASE WHEN last_seen IS NULL OR excluded.last_seen > last_seen
                      THEN excluded.last_seen ELSE last_seen END,
    cameras    = CASE WHEN instr(',' || cameras || ',', ',' || excluded.cameras || ',') > 0
                      THEN cameras
                      WHEN cameras = '' THEN excluded.cameras
                      ELSE cameras || ',' || excluded.cameras END
"""

_UPSERT_IN = """
INSERT INTO attendance (day, person, first_in, cameras)
VALUES (:day, :person, :ts, :camera)
ON CONFLICT(day, person) DO UPDATE SET
    first_in = CASE WHEN first_in IS NULL OR excluded.first_in < first_in
                    THEN excluded.first_in ELSE first_in END,
    cameras  = CASE WHEN instr(',' || cameras || ',', ',' || excluded.cameras || ',') > 0
                    THEN cameras
                    WHEN cameras = '' THEN excluded.cameras
                    ELSE cameras || ',' || excluded.cameras END
"""

_UPSERT_OUT = """
INSERT INTO attendance (day, person, last_out, cameras)
VALUES (:day, :person, :ts, :camera)
ON CONFLICT(day, person) DO UPDATE SET
    last_out = CASE WHEN last_out IS NULL OR excluded.last_out > last_out
                    THEN excluded.last_out ELSE last_out END,
    cameras  = CASE WHEN instr(',' || cameras || ',', ',' || excluded.cameras || ',') > 0
                    THEN cameras
                    WHEN cameras = '' THEN excluded.cameras
                    ELSE cameras || ',' || excluded.cameras END
"""


def _stamp(when: datetime | None) -> datetime:
    # Same convention as events.py: timezone-aware local time, so every
    # timestamp in events.db compares and sorts the same way.
    return datetime.now().astimezone() if when is None else when


@dataclass
class _Pending:
    first: datetime
    last: datetime
    camera: str


class AttendanceLog:
    """Writes each enrolled person's first and last sighting and crossing per day."""

    def __init__(
        self, db_path: str | Path = "data/events.db",
        write_interval: float = DEFAULT_WRITE_INTERVAL,
    ) -> None:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # Several cameras -- separate processes -- write the same rows, so wait
        # for a lock rather than failing on one.
        self.connection = sqlite3.connect(str(db_path), timeout=10.0)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.executescript(SCHEMA)
        self.connection.commit()
        self.write_interval = timedelta(seconds=write_interval)
        self._pending: dict[tuple[str, str], _Pending] = {}
        self._written: dict[tuple[str, str], datetime] = {}

    def seen(self, person: str, camera_id: str, when: datetime | None = None) -> None:
        """A recognised sighting. Written now if it is the first of the day or the
        interval has passed; otherwise held until the next write or close()."""
        when = _stamp(when)
        key = (when.date().isoformat(), person)
        pending = self._pending.get(key)
        if pending is None:
            pending = self._pending[key] = _Pending(when, when, camera_id)
        else:
            pending.first = min(pending.first, when)
            pending.last = max(pending.last, when)
            pending.camera = camera_id
        written = self._written.get(key)
        if written is None or when - written >= self.write_interval:
            self._write_seen(key, pending)
            self._written[key] = when
            del self._pending[key]

    def crossed(
        self, person: str, direction: str, camera_id: str, when: datetime | None = None
    ) -> None:
        """A recognised person crossed a counting line."""
        when = _stamp(when)
        params = {"day": when.date().isoformat(), "person": person,
                  "ts": when.isoformat(timespec="seconds"), "camera": camera_id}
        self.connection.execute(_UPSERT_IN if direction == "in" else _UPSERT_OUT, params)
        self.connection.commit()

    def _write_seen(self, key: tuple[str, str], pending: _Pending) -> None:
        day, person = key
        self.connection.execute(_UPSERT_SEEN, {
            "day": day, "person": person,
            "first": pending.first.isoformat(timespec="seconds"),
            "last": pending.last.isoformat(timespec="seconds"),
            "camera": pending.camera,
        })
        self.connection.commit()

    def flush(self) -> None:
        """Write every held sighting -- without this, the last few seconds of a
        day's last_seen would be lost when the camera stops."""
        for key, pending in list(self._pending.items()):
            self._write_seen(key, pending)
        self._pending.clear()

    def close(self) -> None:
        self.flush()
        self.connection.close()


# -- reading ----------------------------------------------------------------

def report(db_path: str | Path, first_day: date, last_day: date) -> list[dict]:
    """One row per person per day between two dates, inclusive.

    `arrived` is the first IN crossing and `left` the last OUT crossing,
    unless the person was seen more than CROSSING_GRACE beyond it -- earlier
    than their first entry, or later than their last exit -- in which case
    the sighting is the better answer. `arrived_by` and `left_by` say which
    evidence each came from: "crossing" is a person seen crossing the line,
    "sighting" only their face in view (see the module docstring on why
    departure is the weaker of the two with one camera).
    """
    db_path = Path(db_path)
    if not db_path.exists():
        return []
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    has_table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='attendance'"
    ).fetchone()
    if not has_table:
        connection.close()
        return []
    rows = connection.execute(
        "SELECT * FROM attendance WHERE day >= ? AND day <= ? ORDER BY day, person",
        (first_day.isoformat(), last_day.isoformat()),
    ).fetchall()
    connection.close()

    def parse(ts: str | None) -> datetime | None:
        return datetime.fromisoformat(ts) if ts else None

    result = []
    for row in rows:
        first_in, first_seen = parse(row["first_in"]), parse(row["first_seen"])
        last_out, last_seen = parse(row["last_out"]), parse(row["last_seen"])
        if first_in and (first_seen is None or first_in <= first_seen + CROSSING_GRACE):
            arrived, arrived_by = row["first_in"], "crossing"
        else:
            arrived, arrived_by = row["first_seen"], "sighting" if first_seen else None
        if last_out and (last_seen is None or last_out >= last_seen - CROSSING_GRACE):
            left, left_by = row["last_out"], "crossing"
        else:
            left, left_by = row["last_seen"], "sighting" if last_seen else None
        hours = None
        if arrived and left:
            span = datetime.fromisoformat(left) - datetime.fromisoformat(arrived)
            hours = round(max(span.total_seconds(), 0.0) / 3600.0, 2)
        result.append({
            "day": row["day"],
            "person": row["person"],
            "arrived": arrived,
            "arrived_by": arrived_by,
            "left": left,
            "left_by": left_by,
            "hours_on_site": hours,
            "first_seen": row["first_seen"],
            "last_seen": row["last_seen"],
            "first_in": row["first_in"],
            "last_out": row["last_out"],
            "cameras": [c for c in row["cameras"].split(",") if c],
        })
    return result


def _clock(ts: str | None) -> str:
    return datetime.fromisoformat(ts).strftime("%H:%M") if ts else "--:--"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Worker attendance from cameras run with --track-attendance.")
    when = parser.add_mutually_exclusive_group()
    when.add_argument("--date", help="one day, YYYY-MM-DD (default today)")
    when.add_argument("--days", type=int, help="the last N days, including today")
    parser.add_argument("--csv", action="store_true", help="print CSV instead of a table")
    parser.add_argument("--db", default="data/events.db")
    args = parser.parse_args(argv)

    today = date.today()
    if args.date:
        try:
            first_day = last_day = date.fromisoformat(args.date)
        except ValueError:
            print(f"--date wants YYYY-MM-DD, got {args.date!r}", file=sys.stderr)
            return 2
    elif args.days:
        first_day, last_day = today - timedelta(days=args.days - 1), today
    else:
        first_day = last_day = today

    rows = report(args.db, first_day, last_day)
    if args.csv:
        fields = ["day", "person", "arrived", "arrived_by", "left", "left_by",
                  "hours_on_site", "cameras"]
        writer = csv.DictWriter(sys.stdout, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({**row, "cameras": " ".join(row["cameras"])})
        return 0

    span = (first_day.isoformat() if first_day == last_day
            else f"{first_day.isoformat()} to {last_day.isoformat()}")
    if not rows:
        print(f"No attendance recorded for {span}.")
        print("Attendance is written by a camera started with --track-attendance, "
              "for people enrolled in known_faces/.")
        return 0

    width = max(12, max(len(r["person"]) for r in rows))
    print(f"Attendance, {span}\n")
    print(f"{'Day':<11} {'Person':<{width}}  {'Arrived':<7} {'how':<9} "
          f"{'Left':<7} {'how':<9} {'On site':>7}")
    for row in rows:
        hours = f"{row['hours_on_site']:.1f}h" if row["hours_on_site"] is not None else "--"
        print(f"{row['day']:<11} {row['person']:<{width}}  {_clock(row['arrived']):<7} "
              f"{row['arrived_by'] or '':<9} {_clock(row['left']):<7} "
              f"{row['left_by'] or '':<9} {hours:>7}")
    if any(r["left_by"] == "sighting" for r in rows):
        print("\n'sighting' under Left is the last time the face was in view, not a "
              "crossing out -- see src/attendance.py on when that is close to departure.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
