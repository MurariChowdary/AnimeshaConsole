"""Event Storage -- the last stage of the pipeline in the architecture doc.

"Log timestamp, identity, confidence, camera ID" into a local DB. This is the
data that would sync to the cloud in the real product; raw video never leaves
the machine.

The one piece of real logic here is the cooldown. At ~28 fps a person standing
in front of the camera for ten seconds is 280 sightings of the same event, so a
name is only written once per cooldown window per camera.

Optionally each event also keeps one face crop as evidence (--save-faces).
Where that crop belongs is FaceArchive's decision, not this module's, so the
caller passes a `save` callback instead of an image. It is invoked only for
sightings that actually got recorded -- one event, one row, at most one image --
and receives the event's own timestamp so the row and the filename agree.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT    NOT NULL,
    camera_id  TEXT    NOT NULL,
    name       TEXT    NOT NULL,
    similarity REAL    NOT NULL,
    image_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
"""


def _add_column(connection: sqlite3.Connection, table: str, definition: str) -> None:
    """ALTER TABLE ... ADD COLUMN, tolerating another process having just done it.

    Every camera process migrates this database when it opens it. Two cameras
    started together on a fresh database -- an entrance and an exit camera
    brought up by the same command, say -- both see a column missing and both
    try to add it, and the second one's "duplicate column" is exactly the
    outcome it wanted, not a reason to crash at startup.
    """
    try:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
    except sqlite3.OperationalError as error:
        if "duplicate column" not in str(error):
            raise


def ensure_events_schema(connection: sqlite3.Connection) -> None:
    """Add the sync-outbox columns to a bare `events` table.

    Mirrors ensure_crossings_schema() for the same reason: EventLog and
    s2t_sync.Outbox each open their own connection to events.db, and either
    one might be the first to ever touch this table. A sighting is only ever
    eligible to sync once Stock2Track has explicitly authorised this device
    for Level 2 (see Footfall_API.md section 2 -- an unauthorised guestRef is
    "rejected with a clear reason", not silently accepted) -- s2t.level2_authorized
    gates that in config_store, not this schema; every sighting still gets an
    event_uuid regardless, so nothing has to be retrofitted onto old rows the
    day authorisation actually lands.
    """
    connection.executescript(SCHEMA)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(events)")}
    if "candidate" not in columns:
        _add_column(connection, "events", "candidate TEXT")
    if "image_path" not in columns:
        _add_column(connection, "events", "image_path TEXT")
    if "event_uuid" not in columns:
        _add_column(connection, "events", "event_uuid TEXT")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_events_uuid "
            "ON events(event_uuid) WHERE event_uuid IS NOT NULL"
        )
    if "sequence_no" not in columns:
        _add_column(connection, "events", "sequence_no INTEGER")
    if "expression" not in columns:
        _add_column(connection, "events", "expression TEXT")
    if "expression_score" not in columns:
        _add_column(connection, "events", "expression_score REAL")
    if "sync_status" not in columns:
        _add_column(connection, "events", "sync_status TEXT")
        _add_column(connection, "events", "sync_detail TEXT")
        _add_column(connection, "events", "synced_at TEXT")
    connection.commit()


@dataclass
class Event:
    """A sighting that was actually written (not suppressed by the cooldown)."""

    ts: datetime
    camera_id: str
    name: str
    similarity: float
    image_path: str | None = None
    event_uuid: str | None = None
    expression: str | None = None
    expression_score: float | None = None


class EventLog:
    def __init__(self, db_path: str | Path = "data/events.db", cooldown_seconds: int = 30):
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(db_path), timeout=10.0)
        # WAL because this file now has more than one process on it: the
        # console reads it live while this writes, and the sync service reads
        # it to forward. Under the default rollback journal a reader's shared
        # lock blocks the next INSERT here, so somebody leaving the sightings
        # page open would stall detection. The timeout covers the brief
        # writer-vs-writer overlap WAL does not.
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.executescript(SCHEMA)
        self._migrate()
        self.connection.commit()

        self.cooldown = timedelta(seconds=cooldown_seconds)
        self._last_seen: dict[tuple[str, str], datetime] = {}

    def _migrate(self) -> None:
        """Add image_path to databases created before face saving existed."""
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(events)")}
        if "image_path" not in columns:
            _add_column(self.connection, "events", "image_path TEXT")
        if "candidate" not in columns:
            # Who an Unknown sighting nearly was. Only ever a hint for a human
            # reviewing the crop -- nothing reads it back as an identity, and
            # it is deliberately not the `name`, which stays honestly Unknown.
            _add_column(self.connection, "events", "candidate TEXT")
        ensure_events_schema(self.connection)

    def record(
        self,
        name: str,
        similarity: float,
        camera_id: str = "laptop-webcam",
        save: Callable[[datetime], str | None] | None = None,
        candidate: str | None = None,
        expression: str | None = None,
        expression_score: float | None = None,
    ) -> Event | None:
        """Write a sighting. Returns None if the cooldown suppressed it.

        Near-misses all share the name "Unknown", so without `candidate` in
        the cooldown key the first one through would mute every other person
        for the whole window -- and the review queue would fill with crops of
        whoever happens to walk past most, which is the person who needs them
        least.
        """
        # Timezone-aware for the same reason CrossingLog.record() is: a
        # sighting synced to an outside system with no UTC offset on it is,
        # per Footfall_API.md, "ambiguous and will be misfiled."
        now = datetime.now().astimezone()
        key = (camera_id, name, candidate)
        last = self._last_seen.get(key)
        if last is not None and now - last < self.cooldown:
            return None
        self._last_seen[key] = now

        image_path = save(now) if save is not None else None
        event_uuid = str(uuid.uuid4())
        sequence_no = self.connection.execute(
            "SELECT COALESCE(MAX(sequence_no), 0) + 1 FROM events WHERE camera_id = ?",
            (camera_id,),
        ).fetchone()[0]

        self.connection.execute(
            "INSERT INTO events (ts, camera_id, name, similarity, image_path, candidate, "
            "                    event_uuid, sequence_no, expression, expression_score) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now.isoformat(timespec="seconds"), camera_id, name, round(similarity, 4),
             image_path, candidate, event_uuid, sequence_no, expression,
             round(float(expression_score), 4) if expression_score is not None else None),
        )
        self.connection.commit()
        return Event(now, camera_id, name, similarity, image_path, event_uuid, expression, expression_score)

    def since(self, minutes: float) -> list[tuple]:
        """Every sighting in the last N minutes, oldest first.

        ISO-8601 strings sort the same way the timestamps do, so a plain string
        comparison is a correct time filter here.
        """
        cutoff = (datetime.now() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        return self.connection.execute(
            "SELECT ts, camera_id, name, similarity, image_path FROM events "
            "WHERE ts >= ? ORDER BY ts",
            (cutoff,),
        ).fetchall()

    def recent(self, limit: int = 20) -> list[tuple]:
        return self.connection.execute(
            "SELECT ts, camera_id, name, similarity, image_path FROM events ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()

    def close(self) -> None:
        self.connection.close()


# ---------------------------------------------------------------------------
# Crossings -- the counting chain's storage, alongside the face pipeline's.
# ---------------------------------------------------------------------------

CROSSING_SCHEMA = """
CREATE TABLE IF NOT EXISTS crossings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT    NOT NULL,
    camera_id   TEXT    NOT NULL,
    track_id    INTEGER NOT NULL,
    direction   TEXT    NOT NULL,
    provisional INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_crossings_ts ON crossings(ts);
CREATE INDEX IF NOT EXISTS idx_crossings_dir ON crossings(direction);
"""


def ensure_crossings_schema(connection: sqlite3.Connection) -> None:
    """Add the Stage 2/3/5 columns to a bare Stage 1 `crossings` table.

    Shared by CrossingLog and s2t_sync.Outbox rather than duplicated: both
    open their own connection to the same events.db, and each one has to be
    able to stand alone -- an Outbox that starts before any CrossingLog has
    ever run must still find a table with every column it queries, not one
    that some *other* process was implicitly relied on to create first. All
    of these are nullable and stay null unless the stage that fills them is
    running, which is what lets a counting-only install ignore them entirely
    rather than carry empty structure it does not use.
    """
    connection.executescript(CROSSING_SCHEMA)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(crossings)")}
    if "visit_id" not in columns:
        _add_column(connection, "crossings", "visit_id INTEGER")
    if "identity" not in columns:
        _add_column(connection, "crossings", "identity TEXT")
    # Stage 5 -- syncing to an outside system (see s2t_sync.py). A row
    # written before this existed has no event_uuid, and that is the flag
    # the sync agent uses to leave it alone: backfilling a UUID onto an old
    # row and uploading it would report today's sync run as the moment a
    # months-old crossing happened, which is exactly the kind of silent
    # misfiling Stock2Track's own spec warns integrators about.
    if "event_uuid" not in columns:
        _add_column(connection, "crossings", "event_uuid TEXT")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_crossings_uuid "
            "ON crossings(event_uuid) WHERE event_uuid IS NOT NULL"
        )
    if "config_version" not in columns:
        _add_column(connection, "crossings", "config_version TEXT")
    if "sequence_no" not in columns:
        _add_column(connection, "crossings", "sequence_no INTEGER")
    if "snapshot_path" not in columns:
        _add_column(connection, "crossings", "snapshot_path TEXT")
    if "sync_status" not in columns:
        # NULL                     -- not yet uploaded (or predates this feature)
        # 'accepted' / 'duplicate' -- done, never touched again
        # 'rejected'               -- Stock2Track said no; sync_detail carries why
        _add_column(connection, "crossings", "sync_status TEXT")
        _add_column(connection, "crossings", "sync_detail TEXT")
        _add_column(connection, "crossings", "synced_at TEXT")
    connection.commit()


def exclude_workers(rows) -> tuple[list, list]:
    """Split crossing rows into (customers, workers). Workers are never counted.

    `rows` are crossing rows (mappings with `direction`, plus `identity` and
    `visit_id` when the jobs that fill them were running). A crossing is a
    worker's when a name was put on it: only enrolled people are ever named,
    and enrolment is for staff. A *visit* is a worker's when any crossing in
    it carried a name -- with --visits on, body appearance links a worker's
    unnamed crossings (face turned away, arms full) to a named one inside the
    window, so every crossing of that visit leaves the customer figures, not
    just the one their face was seen on.

    Every footfall, visit and occupancy figure is built from the customer
    list, so a worker cannot inflate one by walking through the door. What
    this cannot catch is a worker crossing whose face was never seen and
    whose body matched none of their named crossings: it stays in. The
    figures are "not recognised as staff", which is the honest version of
    "customers", and enrolling every worker well is what keeps the gap small.
    """
    rows = list(rows)
    keys = rows[0].keys() if rows else []
    if "identity" not in keys:
        return rows, []
    has_visits = "visit_id" in keys
    staff_visits = {
        r["visit_id"] for r in rows
        if r["identity"] and has_visits and r["visit_id"] is not None
    }
    customers, workers = [], []
    for r in rows:
        is_worker = bool(r["identity"]) or (has_visits and r["visit_id"] in staff_visits)
        (workers if is_worker else customers).append(r)
    return customers, workers


# The same rule as exclude_workers(), for SQL that counts straight from the
# `crossings` table. Needs the identity and visit_id columns, which
# ensure_crossings_schema() always adds.
CUSTOMER_CROSSINGS_SQL = (
    "identity IS NULL AND (visit_id IS NULL OR visit_id NOT IN "
    "(SELECT visit_id FROM crossings WHERE identity IS NOT NULL AND visit_id IS NOT NULL))"
)


@dataclass
class CrossingRow:
    ts: datetime
    camera_id: str
    track_id: int
    direction: str
    provisional: bool
    visit_id: int | None = None
    identity: str | None = None
    event_uuid: str | None = None
    snapshot_path: str | None = None


class CrossingLog:
    """Entries and exits -- a *transition* log, not a sighting log.

    This is a separate table rather than more columns on `events`, and the
    distinction is the whole point of the counting chain: an `events` row says
    "this identity was visible at this moment", which is direction-free and
    fires repeatedly for one person standing still. A `crossings` row says
    "this track went in", which happens exactly once per actual transition.

    That difference removes the cooldown entirely. `EventLog` needs one because
    a person lingering in frame at 28 fps generates hundreds of identical
    sightings a minute; a crossing is already de-duplicated by the state
    machine upstream (see crossing.py), so every row here is a real event and
    writing one twice would be a bug rather than noise to suppress.

    `provisional` marks a crossing inferred for a track first seen inside the
    band, where the approach was never observed. Those are stored so they can
    be reported apart from measured ones, and so their rate can be watched --
    see crossing.py on why a few percent means the camera is mounted wrong
    rather than that a threshold needs tuning.
    """

    def __init__(self, db_path: str | Path = "data/events.db"):
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(db_path))
        self.connection.executescript(CROSSING_SCHEMA)
        self._migrate()
        self.connection.commit()

    def _migrate(self) -> None:
        ensure_crossings_schema(self.connection)

    def record(
        self,
        track_id: int,
        direction: str,
        camera_id: str = "door-overhead",
        provisional: bool = False,
        when: datetime | None = None,
        visit_id: int | None = None,
        identity: str | None = None,
        config_version: str | None = None,
        snapshot_path: str | None = None,
    ) -> CrossingRow:
        # Timezone-aware, not just timestamped: Stock2Track's API rejects a
        # capturedAt with no UTC offset outright ("ambiguous, will be
        # misfiled") -- .astimezone() with no argument attaches the system's
        # own local offset to an otherwise-naive `now()`. A `when` passed in
        # by a caller is trusted to already carry one.
        when = datetime.now().astimezone() if when is None else when
        event_uuid = str(uuid.uuid4())
        # Monotonic per camera, not per table -- two cameras each count from
        # one, so a gap in one camera's sequence is visible on its own rather
        # than diluted by the other camera's traffic in between.
        sequence_no = (
            self.connection.execute(
                "SELECT COALESCE(MAX(sequence_no), 0) + 1 FROM crossings WHERE camera_id = ?",
                (camera_id,),
            ).fetchone()[0]
        )
        self.connection.execute(
            "INSERT INTO crossings (ts, camera_id, track_id, direction, provisional, "
            "                       visit_id, identity, event_uuid, config_version, sequence_no, snapshot_path) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (when.isoformat(timespec="seconds"), camera_id, track_id, direction,
             int(provisional), visit_id, identity, event_uuid, config_version, sequence_no, snapshot_path),
        )
        self.connection.commit()
        return CrossingRow(when, camera_id, track_id, direction, provisional, visit_id,
                            identity, event_uuid, snapshot_path)

    def totals(
        self, since: datetime | None = None, until: datetime | None = None
    ) -> dict[str, int]:
        """Entries, exits, occupancy and the provisional count for a window.

        Workers are never counted -- see exclude_workers(). `identified` is how
        many distinct workers were recognised, reported apart for the record.
        """
        clauses, params = [], []
        if since is not None:
            clauses.append("ts >= ?")
            params.append(since.isoformat(timespec="seconds"))
        if until is not None:
            clauses.append("ts <= ?")
            params.append(until.isoformat(timespec="seconds"))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        customers = f"{where}{' AND' if where else 'WHERE'} {CUSTOMER_CROSSINGS_SQL}"

        rows = dict(
            self.connection.execute(
                f"SELECT direction, COUNT(*) FROM crossings {customers} GROUP BY direction",
                params,
            ).fetchall()
        )
        provisional = self.connection.execute(
            f"SELECT COUNT(*) FROM crossings {where}{' AND' if where else 'WHERE'} provisional = 1",
            params,
        ).fetchone()[0]

        # Distinct visits and named people across the same window. Both are
        # null-safe: they stay at zero when the optional stages that populate
        # them were never running.
        visits = self.connection.execute(
            f"SELECT COUNT(DISTINCT visit_id) FROM crossings {customers}"
            " AND visit_id IS NOT NULL",
            params,
        ).fetchone()[0]
        identified = self.connection.execute(
            f"SELECT COUNT(DISTINCT identity) FROM crossings {where}"
            f"{' AND' if where else ' WHERE'} identity IS NOT NULL",
            params,
        ).fetchone()[0]

        entries, exits = rows.get("in", 0), rows.get("out", 0)
        return {
            "entries": entries,
            "exits": exits,
            "occupancy": entries - exits,
            "provisional": provisional,
            "visits": visits,
            "identified": identified,
        }

    def hourly(self, day: datetime | None = None) -> list[tuple[str, int, int]]:
        """(hour, entries, exits) for one day, for the dashboard."""
        day = datetime.now() if day is None else day
        prefix = day.strftime("%Y-%m-%d")
        return self.connection.execute(
            "SELECT strftime('%H', ts) AS hour,"
            "       SUM(direction = 'in')  AS entries,"
            "       SUM(direction = 'out') AS exits "
            f"FROM crossings WHERE ts LIKE ? AND {CUSTOMER_CROSSINGS_SQL} "
            "GROUP BY hour ORDER BY hour",
            (f"{prefix}%",),
        ).fetchall()

    def closure_residual(self, day: datetime | None = None) -> int:
        """Entries minus exits for one whole day.

        At closing this should be zero. A non-zero residual proves the count is
        wrong; a zero one proves very little, because a missed entry and a
        missed exit cancel exactly and the same failure modes produce both.
        Treat it as a liveness check, not as validation.
        """
        day = datetime.now() if day is None else day
        prefix = day.strftime("%Y-%m-%d")
        row = self.connection.execute(
            "SELECT SUM(direction = 'in') - SUM(direction = 'out') "
            f"FROM crossings WHERE ts LIKE ? AND {CUSTOMER_CROSSINGS_SQL}",
            (f"{prefix}%",),
        ).fetchone()
        return int(row[0] or 0)

    def recent(self, limit: int = 20) -> list[tuple]:
        return self.connection.execute(
            "SELECT ts, camera_id, track_id, direction, provisional, visit_id, identity "
            "FROM crossings ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()

    def close(self) -> None:
        self.connection.close()
