"""Turning a day's anonymous face sightings into one number, then forgetting them.

A face camera recognising enrolled staff needs nothing from this module --
naming never touches it. This exists for the *other* thing a face camera at a
retail entrance can be asked to do: say how many distinct people who were not
enrolled came through today, without keeping a biometric record of any of them
past the point where that number has been computed.

**Why this has to exist at all.** "Recognising a customer who has not opted in
is consent-gated biometric processing" (see README's Stage 3) does not stop
being true just because nobody attaches a name -- re-identifying the same
anonymous face across a day *is* the recognition GDPR Art. 9, BIPA and India's
DPDP Act 2023 are about. It does not stop applying because the record is
short-lived. What changes the exposure is how long that record survives: an
indefinite stranger register is a standing biometric database; a same-day
working set that is destroyed the moment the number it exists to produce has
been written down is a much smaller, bounded thing. This module is what makes
it bounded rather than a policy nobody enforces.

**What actually gets kept, and what does not.**

    kept forever:  date, period, unique_visitor_count      (daily_visitor_counts)
    purged at close:  every Unknown-NNN embedding, crop and event
                      first seen during that operating period

Named sightings (enrolled staff) are untouched by anything here -- every query
below filters to `name LIKE 'Unknown-%'` explicitly.

**Multiple cameras, one register, one count.** Strangers are already shared
across every camera at a site (see README's "Multiple cameras" -- one visitor
on two cameras is one stranger, not two), so this counts site-wide by
construction: it does not matter how many face cameras a site runs, a shopper
crossing two of them still contributes one unique visitor, not two.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path

from .config_store import ConfigStore

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_visitor_counts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    period_date      TEXT    NOT NULL,
    period_start     TEXT    NOT NULL,
    period_end       TEXT    NOT NULL UNIQUE,
    unique_visitors  INTEGER NOT NULL,
    created          TEXT    NOT NULL
);
"""

STRANGER_LIKE = "Unknown-%"


def _parse_hhmm(value: str) -> dt_time:
    hour, _, minute = value.strip().partition(":")
    return dt_time(hour=int(hour), minute=int(minute or 0))


def period_bounds(open_time: str, close_time: str, today: datetime | None = None) -> tuple[datetime, datetime]:
    """The current operating period's [start, end), in site-local wall time.

    Close crossing midnight (a site open 18:00-02:00) is handled by rolling
    `period_end` to the next calendar day whenever it would otherwise land
    before or at `period_start` -- the ordinary case (09:00-21:00) leaves both
    on the same day.
    """
    now = today or datetime.now()
    open_t, close_t = _parse_hhmm(open_time), _parse_hhmm(close_time)
    start = datetime.combine(now.date(), open_t)
    end = datetime.combine(now.date(), close_t)
    if end <= start:
        end += timedelta(days=1)
    # Still inside *yesterday's* period (e.g. it is 01:00 and yesterday's
    # 18:00-02:00 period hasn't ended yet) -- shift the whole window back a day.
    if now < start:
        start -= timedelta(days=1)
        end -= timedelta(days=1)
    return start, end


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def visitors_so_far(events_db: sqlite3.Connection, period_start: datetime, now: datetime) -> int:
    """A live, non-destructive count: distinct strangers first seen since open.

    Filters on each label's *first ever* sighting (not just any sighting in
    the window) so a stranger who somehow persisted from before this period
    is not recounted as new -- see the module docstring on why that shouldn't
    normally be possible once purging is in effect.
    """
    row = events_db.execute(
        "SELECT COUNT(*) FROM ("
        "  SELECT name FROM events WHERE name LIKE ?"
        "  GROUP BY name HAVING MIN(ts) >= ? AND MIN(ts) < ?"
        ")",
        (STRANGER_LIKE, _iso(period_start), _iso(now)),
    ).fetchone()
    return row[0] if row else 0


def close_day(
    events_db_path: str | Path,
    strangers_db_path: str | Path,
    period_start: datetime,
    period_end: datetime,
) -> dict | None:
    """Finalise one operating period: count, record, then purge the evidence.

    Returns None if this exact period was already closed (checked via the
    UNIQUE constraint on `period_end`) -- safe to call from more than one
    camera process without double-counting or double-purging, which matters
    because the stranger register is shared across every face camera at a
    site and each of them independently notices closing time.
    """
    events_db = sqlite3.connect(str(events_db_path), timeout=10.0)
    events_db.execute("PRAGMA journal_mode=WAL")
    events_db.executescript(SCHEMA)

    labels = [
        row[0] for row in events_db.execute(
            "SELECT name FROM events WHERE name LIKE ? "
            "GROUP BY name HAVING MIN(ts) >= ? AND MIN(ts) < ?",
            (STRANGER_LIKE, _iso(period_start), _iso(period_end)),
        ).fetchall()
    ]

    try:
        events_db.execute(
            "INSERT INTO daily_visitor_counts "
            "(period_date, period_start, period_end, unique_visitors, created) "
            "VALUES (?, ?, ?, ?, ?)",
            (period_start.date().isoformat(), _iso(period_start), _iso(period_end),
             len(labels), datetime.now().isoformat(timespec="seconds")),
        )
        events_db.commit()
    except sqlite3.IntegrityError:
        # Another camera's process already closed this exact period.
        events_db.close()
        return None

    # Crop files first -- if this crashes partway, the event rows (and the
    # count already committed above) still tell an honest story; a stray
    # image left on disk with no row pointing at it is the safer failure.
    # image_path is stored relative to the project root (e.g.
    # "data/faces/2026-09-26/..."), which is two levels above events.db
    # itself ("data/events.db") -- resolving against that, rather than a
    # separately-passed faces directory, is one less way for the two to
    # silently disagree.
    project_root = Path(events_db_path).resolve().parent.parent
    removed_files = 0
    if labels:
        placeholders = ",".join("?" * len(labels))
        for (path,) in events_db.execute(
            f"SELECT image_path FROM events WHERE name IN ({placeholders}) AND image_path IS NOT NULL",
            labels,
        ):
            candidate = (project_root / path) if path else None
            if candidate and candidate.is_file():
                try:
                    candidate.unlink()
                    removed_files += 1
                except OSError:
                    pass
        events_db.execute(f"DELETE FROM events WHERE name IN ({placeholders})", labels)
        events_db.commit()
    events_db.close()

    if labels:
        try:
            from .strangers import StrangerRegistry
            registry = StrangerRegistry(strangers_db_path)
            for label in labels:
                registry.forget(label)
            registry.connection.close()
        except Exception:
            # The count is already committed and the event rows are already
            # gone; a registry row surviving is stray data to clean up later
            # (clean_gallery.py / merge_strangers.py already do this kind of
            # sweep), not a reason to pretend this close failed.
            pass

    return {
        "period_date": period_start.date().isoformat(),
        "period_start": _iso(period_start),
        "period_end": _iso(period_end),
        "unique_visitors": len(labels),
        "labels_purged": len(labels),
        "crops_removed": removed_files,
    }


def maybe_close_day(
    config: ConfigStore,
    events_db_path: str | Path,
    strangers_db_path: str | Path,
    now: datetime | None = None,
) -> dict | None:
    """Call this occasionally (once a minute is plenty) from a running service.

    No-ops unless `site.unique_visitor_tracking` is on, and no-ops again until
    the configured close time has actually passed for the current period --
    cheap enough to call far more often than it needs to fire.
    """
    if config.setting("site.unique_visitor_tracking") != "1":
        return None
    now = now or datetime.now()
    open_time = config.setting("site.open_time") or "09:00"
    close_time = config.setting("site.close_time") or "21:00"
    period_start, period_end = period_bounds(open_time, close_time, now)
    if now < period_end:
        return None
    return close_day(events_db_path, strangers_db_path, period_start, period_end)


def recent_counts(events_db_path: str | Path, limit: int = 14) -> list[dict]:
    """The last N finalised days, most recent first -- for the console."""
    events_db = sqlite3.connect(str(events_db_path), timeout=10.0)
    events_db.executescript(SCHEMA)
    rows = events_db.execute(
        "SELECT period_date, period_start, period_end, unique_visitors "
        "FROM daily_visitor_counts ORDER BY period_end DESC LIMIT ?",
        (limit,),
    ).fetchall()
    events_db.close()
    return [
        {"date": r[0], "period_start": r[1], "period_end": r[2], "unique_visitors": r[3]}
        for r in rows
    ]
