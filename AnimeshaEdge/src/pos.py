"""Transactions and conversion -- Stage 4, the number that pays for the rest.

    ./start.sh pos import tills.csv
    ./start.sh pos conversion --days 14

A store owner asking for "unique visitors" usually wants **conversion**: of the
people who came in, how many bought something. That needs an accurate entry
count joined to the till, and no identity whatsoever -- which makes it the
cheapest thing in the whole system and the one that sidesteps the biometric
question entirely.

**The denominator matters, and this is explicit about which one it used.**
Conversion against *entries* counts a customer who stepped out for a phone call
twice, deflating the rate. Against *visits* (Stage 2) it counts them once. When
visit data exists for a day this reports both, because the gap between them is
itself informative: a large one means a lot of re-entry, which is a real thing
to know about a door.

**No transaction detail is stored.** A timestamp, an amount and an opaque
reference are all this needs, and all it keeps. Basket contents, card numbers
and customer identifiers are not imported, because nothing downstream would use
them and holding them would pull this system into a compliance regime it is
otherwise outside of.

The CSV needs a timestamp column and tolerates most spellings of it
(`ts`, `time`, `timestamp`, `datetime`, `date`), plus optional `amount` and
`ref`. A repeat import of the same file is safe: `ref` is unique when present,
so rows already imported are skipped rather than doubled.
"""

from __future__ import annotations

import csv
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .events import CUSTOMER_CROSSINGS_SQL

TS_COLUMNS = ("ts", "time", "timestamp", "datetime", "date", "transaction_time")
AMOUNT_COLUMNS = ("amount", "total", "value", "net", "grand_total")
REF_COLUMNS = ("ref", "reference", "id", "receipt", "invoice", "bill_no", "order_id")

TIME_FORMATS = (
    "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M",
    "%Y-%m-%d", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
    "%m/%d/%Y %H:%M:%S", "%m/%d/%Y",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     TEXT NOT NULL,
    amount REAL,
    ref    TEXT,
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_tx_ts ON transactions(ts);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tx_ref ON transactions(ref) WHERE ref IS NOT NULL;
"""


def _pick(header: list[str], candidates: tuple[str, ...]) -> str | None:
    lowered = {h.strip().lower(): h for h in header}
    for candidate in candidates:
        if candidate in lowered:
            return lowered[candidate]
    return None


def parse_time(raw: str) -> datetime:
    text = raw.strip()
    for fmt in TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"unparseable timestamp: {raw!r}")


class TransactionLog:
    def __init__(self, db_path: str | Path = "data/events.db"):
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(db_path))
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    def import_csv(self, path: str | Path) -> dict:
        """Load a till export. Returns counts of added, skipped and rejected."""
        path = Path(path)
        with path.open(newline="") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None:
                raise ValueError(f"{path} has no header row")
            ts_col = _pick(reader.fieldnames, TS_COLUMNS)
            if ts_col is None:
                raise ValueError(
                    f"{path} has no timestamp column -- looked for any of "
                    f"{', '.join(TS_COLUMNS)}; found {', '.join(reader.fieldnames)}"
                )
            amount_col = _pick(reader.fieldnames, AMOUNT_COLUMNS)
            ref_col = _pick(reader.fieldnames, REF_COLUMNS)

            added = skipped = rejected = 0
            for row in reader:
                try:
                    when = parse_time(row[ts_col] or "")
                except ValueError:
                    rejected += 1
                    continue
                amount = None
                if amount_col and (row.get(amount_col) or "").strip():
                    try:
                        amount = float(str(row[amount_col]).replace(",", "").strip())
                    except ValueError:
                        amount = None
                ref = (row.get(ref_col) or "").strip() if ref_col else None
                try:
                    self.connection.execute(
                        "INSERT INTO transactions (ts, amount, ref, source) VALUES (?, ?, ?, ?)",
                        (when.isoformat(timespec="seconds"), amount, ref or None, path.name),
                    )
                    added += 1
                except sqlite3.IntegrityError:
                    # Same ref already imported -- re-running an import is safe.
                    skipped += 1
            self.connection.commit()
        return {"added": added, "skipped": skipped, "rejected": rejected}

    def count(self, since: datetime, until: datetime) -> tuple[int, float]:
        row = self.connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM transactions "
            "WHERE ts >= ? AND ts <= ?",
            (since.isoformat(timespec="seconds"), until.isoformat(timespec="seconds")),
        ).fetchone()
        return int(row[0]), float(row[1])

    def close(self) -> None:
        self.connection.close()


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def conversion(db_path: str | Path, days: int, now: datetime | None = None) -> dict:
    """Entries, visits and transactions per day, with both conversion rates.

    Workers are never counted: a recognised worker's entries and visits are
    left out of both denominators, since a till sale is a customer's.

    `rate_entries` divides by every entry; `rate_visits` divides by distinct
    visits and is the more meaningful of the two when Stage 2 is running -- see
    the module docstring on why they differ and what the gap tells you.

    A day with no entries reports a null rate rather than zero. Zero would read
    as "nobody bought anything", when the truth is that the question cannot be
    answered for a day the counter was not running.
    """
    now = datetime.now() if now is None else now
    connection = sqlite3.connect(str(db_path))
    cutoff = (now - timedelta(days=days - 1)).strftime("%Y-%m-%dT00:00:00")

    # A database from before names were put on crossings has no identity or
    # visit_id column; there is then nobody to leave out.
    named = _table_exists(connection, "crossings") and {"identity", "visit_id"} <= {
        r[1] for r in connection.execute("PRAGMA table_info(crossings)")
    }

    entries: dict[str, int] = {}
    if _table_exists(connection, "crossings"):
        for day, count in connection.execute(
            "SELECT substr(ts, 1, 10), COUNT(*) FROM crossings "
            "WHERE ts >= ? AND direction = 'in'"
            + (f" AND {CUSTOMER_CROSSINGS_SQL}" if named else "") + " GROUP BY 1",
            (cutoff,)
        ):
            entries[day] = count

    visits: dict[str, int] = {}
    if _table_exists(connection, "visits"):
        for day, count in connection.execute(
            "SELECT substr(first_seen, 1, 10), COUNT(*) FROM visits WHERE first_seen >= ?"
            + (" AND id NOT IN (SELECT visit_id FROM crossings "
               "WHERE identity IS NOT NULL AND visit_id IS NOT NULL)" if named else "")
            + " GROUP BY 1", (cutoff,)
        ):
            visits[day] = count

    sales: dict[str, tuple[int, float]] = {}
    if _table_exists(connection, "transactions"):
        for day, count, total in connection.execute(
            "SELECT substr(ts, 1, 10), COUNT(*), COALESCE(SUM(amount), 0) "
            "FROM transactions WHERE ts >= ? GROUP BY 1", (cutoff,)
        ):
            sales[day] = (count, float(total))
    connection.close()

    out = []
    for offset in range(days - 1, -1, -1):
        day = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        day_entries = entries.get(day, 0)
        day_visits = visits.get(day, 0)
        day_sales, day_value = sales.get(day, (0, 0.0))
        out.append({
            "date": day,
            "entries": day_entries,
            "visits": day_visits or None,
            "transactions": day_sales,
            "revenue": round(day_value, 2),
            "rate_entries": round(day_sales / day_entries, 4) if day_entries else None,
            "rate_visits": round(day_sales / day_visits, 4) if day_visits else None,
        })
    return {"days": days, "conversion": out}


def main() -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="Transactions and conversion rate.")
    parser.add_argument("--db", default="data/events.db")
    sub = parser.add_subparsers(dest="command", required=True)

    imp = sub.add_parser("import", help="load a till export (CSV)")
    imp.add_argument("csv", help="path to the CSV")

    rep = sub.add_parser("conversion", help="entries vs transactions per day")
    rep.add_argument("--days", type=int, default=14)

    args = parser.parse_args()

    if args.command == "import":
        log = TransactionLog(args.db)
        try:
            result = log.import_csv(args.csv)
        except ValueError as error:
            print(error, file=sys.stderr)
            return 1
        finally:
            log.close()
        print(f"added {result['added']}, "
              f"skipped {result['skipped']} already imported, "
              f"rejected {result['rejected']} with unreadable timestamps")
        return 0

    report = conversion(args.db, args.days)
    rows = report["conversion"]
    has_visits = any(r["visits"] for r in rows)

    print(f"{'date':12} {'entries':>8} {'visits':>7} {'sales':>7} {'revenue':>10} "
          f"{'conv/entry':>11} {'conv/visit':>11}")
    for row in rows:
        def pct(value):
            return "        —" if value is None else f"{value:9.1%}"
        print(f"{row['date']:12} {row['entries']:8d} "
              f"{(row['visits'] or 0):7d} {row['transactions']:7d} "
              f"{row['revenue']:10.2f} {pct(row['rate_entries']):>11} "
              f"{pct(row['rate_visits']):>11}")

    if not has_visits:
        print("\nNo visit data -- conversion is divided by raw entries, which counts "
              "a customer who stepped out and came back twice.\nRun the counter with "
              "--reid to de-duplicate those.")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
