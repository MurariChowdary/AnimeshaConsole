"""Ground truth -- how you find out whether any of the numbers are true.

    ./start.sh validate record --from "2026-09-18T09:00" --to "2026-09-18T11:00" \\
        --entries 214 --exits 198 --note "busy Saturday, hand-counted from video"
    ./start.sh validate report

Every accuracy figure in this project's documentation is an engineering
estimate derived from how the errors are structured. This module is how they
become measurements for *your* door, which is the only place the question is
actually settled.

**Why the occupancy closure check is not enough**, despite being free and
running every day. It measures **net** error: a missed entry and a missed exit
cancel exactly, and because the same failure modes produce both -- a person the
detector never saw going in is a person it never saw coming out -- they tend to.
A non-zero residual proves something is wrong. A zero residual proves very
little. So this reports both, and they are usually different by a factor of two
to four:

    gross error = (missed + phantom) / true      the honest figure
    net error   = |missed - phantom| / true      what closure shows

**How much counting you have to do.** Pinning a ~5% error rate to within two
percentage points takes roughly 450-500 hand-counted entries -- about nine
hours at 50 an hour. Split it across one busy day and one quiet one, because
the failure modes differ: busy hours fail through occlusion, quiet hours
through tracks that never establish. Count from *recorded video* rather than
live; being able to scrub back is worth more than it sounds, and a live count
has its own error rate that you cannot measure.

Re-validate after anything that changes what the camera sees: a lighting
change, a layout change, a new lens, and the turn of a season -- winter coats
change silhouettes enough to matter.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS ground_truth (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    from_ts   TEXT    NOT NULL,
    to_ts     TEXT    NOT NULL,
    camera_id TEXT,
    entries   INTEGER NOT NULL,
    exits     INTEGER NOT NULL,
    note      TEXT,
    recorded  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_truth_from ON ground_truth(from_ts);
"""


class GroundTruth:
    def __init__(self, db_path: str | Path = "data/events.db"):
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(db_path))
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    def record(
        self,
        start: datetime,
        end: datetime,
        entries: int,
        exits: int,
        camera_id: str | None = None,
        note: str | None = None,
    ) -> int:
        cursor = self.connection.execute(
            "INSERT INTO ground_truth (from_ts, to_ts, camera_id, entries, exits, note, recorded) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                start.isoformat(timespec="seconds"),
                end.isoformat(timespec="seconds"),
                camera_id,
                entries,
                exits,
                note,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def _measured(self, start: str, end: str, camera_id: str | None) -> tuple[int, int]:
        exists = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='crossings'"
        ).fetchone()
        if not exists:
            return 0, 0
        clauses, params = ["ts >= ?", "ts <= ?"], [start, end]
        if camera_id:
            clauses.append("camera_id = ?")
            params.append(camera_id)
        row = self.connection.execute(
            f"SELECT SUM(direction='in'), SUM(direction='out') FROM crossings "
            f"WHERE {' AND '.join(clauses)}", params,
        ).fetchone()
        return int(row[0] or 0), int(row[1] or 0)

    def report(self) -> dict:
        """Every recorded window, scored against what the system counted.

        `gross` treats a missed crossing and an invented one as equally wrong,
        which they are -- they just happen to cancel in a total. `net` is what
        the daily closure check would have shown, and is included so the gap
        between the two is visible rather than theoretical.
        """
        rows = self.connection.execute(
            "SELECT id, from_ts, to_ts, camera_id, entries, exits, note "
            "FROM ground_truth ORDER BY from_ts"
        ).fetchall()

        windows, true_total, gross_total, net_total = [], 0, 0, 0
        for row_id, start, end, camera_id, true_in, true_out, note in rows:
            got_in, got_out = self._measured(start, end, camera_id)
            truth = true_in + true_out
            # Direction by direction: a shortfall is a miss, a surplus is a
            # phantom. Summing the absolute gaps keeps them from cancelling,
            # which is the entire point of measuring gross separately.
            gross = abs(got_in - true_in) + abs(got_out - true_out)
            net = abs((got_in - got_out) - (true_in - true_out))
            true_total += truth
            gross_total += gross
            net_total += net
            windows.append({
                "id": row_id, "from": start, "to": end, "camera": camera_id,
                "true_entries": true_in, "measured_entries": got_in,
                "true_exits": true_out, "measured_exits": got_out,
                "gross_error": round(gross / truth, 4) if truth else None,
                "net_error": round(net / truth, 4) if truth else None,
                "note": note,
            })

        # Below this the confidence interval is wider than the thing being
        # measured -- see the module docstring on sample size.
        sufficient = true_total >= 450
        return {
            "windows": windows,
            "total_true_crossings": true_total,
            "gross_error": round(gross_total / true_total, 4) if true_total else None,
            "net_error": round(net_total / true_total, 4) if true_total else None,
            "sample_sufficient": sufficient,
            "detail": (
                "enough ground truth to quote an error rate"
                if sufficient
                else f"{true_total} of ~450 crossings needed before the figure means much"
            ),
        }

    def close(self) -> None:
        self.connection.close()


def main() -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description="Record hand-counted ground truth and score the system against it."
    )
    parser.add_argument("--db", default="data/events.db")
    sub = parser.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("record", help="log a hand-counted window")
    rec.add_argument("--from", dest="start", required=True, help="YYYY-MM-DDTHH:MM")
    rec.add_argument("--to", dest="end", required=True, help="YYYY-MM-DDTHH:MM")
    rec.add_argument("--entries", type=int, required=True, help="people you counted going in")
    rec.add_argument("--exits", type=int, required=True, help="people you counted coming out")
    rec.add_argument("--camera", default=None, help="restrict scoring to one camera")
    rec.add_argument("--note", default=None)

    sub.add_parser("report", help="score every recorded window")

    args = parser.parse_args()
    truth = GroundTruth(args.db)

    if args.command == "record":
        def parse(text: str) -> datetime:
            for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    return datetime.strptime(text.strip(), fmt)
                except ValueError:
                    continue
            raise ValueError(f"unparseable time: {text!r}")
        try:
            start, end = parse(args.start), parse(args.end)
        except ValueError as error:
            print(error, file=sys.stderr)
            return 1
        row_id = truth.record(start, end, args.entries, args.exits, args.camera, args.note)
        print(f"recorded window #{row_id}: {args.entries} in, {args.exits} out")
        truth.close()
        return 0

    report = truth.report()
    truth.close()

    if not report["windows"]:
        print("No ground truth recorded yet.\n")
        print("Count a busy couple of hours from recorded video, then:")
        print('  ./start.sh validate record --from "2026-09-18T09:00" '
              '--to "2026-09-18T11:00" --entries 214 --exits 198')
        return 0

    print(f"{'window':34} {'true in/out':>13} {'measured':>13} {'gross':>8} {'net':>7}")
    for w in report["windows"]:
        label = f"{w['from'][:16]} -> {w['to'][11:16]}"
        print(f"{label:34} {w['true_entries']:6d}/{w['true_exits']:<6d} "
              f"{w['measured_entries']:6d}/{w['measured_exits']:<6d} "
              f"{(w['gross_error'] or 0):7.1%} {(w['net_error'] or 0):6.1%}")

    print(f"\n{report['total_true_crossings']} true crossings recorded")
    if report["gross_error"] is not None:
        print(f"gross error  {report['gross_error']:.1%}   "
              f"(missed + phantom -- the honest figure)")
        print(f"net error    {report['net_error']:.1%}   "
              f"(what the daily occupancy closure would show)")
    print(f"\n{report['detail']}")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
