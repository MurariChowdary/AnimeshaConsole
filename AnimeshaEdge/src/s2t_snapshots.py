"""Everything else Animesha sees, beyond crossings, forwarded to Stock2Track.

Crossings go to /api/footfall/events (s2t_sync.py, Footfall_API.md). This module
carries the three streams that until now never left the edge PC:

  goods       a delivery counted on the belt or at the dock, per item, against
              what it was expected to contain        -> /api/animesha/goods-deliveries
  visitors    distinct shoppers per operating day     -> /api/animesha/daily-visitors
              (daycloser.py's number -- never the faces behind it)
  attendance  when each enrolled worker first arrived -> /api/animesha/attendance
              and last left, per day

**Snapshots, not events.** A crossing never changes once it happens, so it is
sent once with a UUID and retired. These three are running answers the edge
keeps revising: a delivery's count grows while the truck is unloaded and a belt
group can be renamed or merged afterwards; an attendance row's last-out moves
every time the worker leaves again. So this sends the *current answer* and the
server upserts it on a natural key (Animesha_API.md). A resend is harmless; a
newer snapshot replaces the older one.

**What is sent is decided by content, not by a cursor.** Each pass rebuilds
every snapshot in a bounded window (recent deliveries, recent days), hashes
it, and sends only the ones whose hash differs from the last one Stock2Track
acknowledged -- recorded in `s2t_snapshots` in events.db. That makes the
outbox contract's rules hold without an outbox table: nothing is lost (an
unacknowledged snapshot is still different from the ledger, so it goes again
next pass), nothing is double-counted (the server upserts), and a crash between
counting and sending costs nothing because the count is still in its own table.

**Staff names are the one thing that needs two keys.** Attendance only leaves
this machine when the site has ticked "Sync staff attendance" here *and*
Stock2Track's capabilities say the device holds AllowAttendance. The second
check happens before anything is built, so a server that would refuse names is
never sent one to refuse.

The belt database is opened read-only. This process forwards counts; it has
no business being able to change one.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

# How far back a pass looks. A delivery or day older than this has had every
# chance to sync already; rescanning it forever would only make each pass
# slower as the database grows. A site offline for longer than this still
# loses nothing that matters -- the ledger records only what was acknowledged,
# and this window can be widened by hand for a one-off catch-up.
GOODS_WINDOW_DAYS = 14
ATTENDANCE_WINDOW_DAYS = 7
VISITORS_WINDOW_DAYS = 60

# Capabilities are re-read on this cadence so that switching AllowAttendance on
# or off in Stock2Track takes effect here without anyone touching the PC.
CAPABILITIES_REFRESH_SECONDS = 1800.0

# A server that answers 404/503 for /api/animesha has not been upgraded (or
# its database not migrated). Asking again every minute would only fill both
# logs; this is how long to leave it before checking whether that changed.
UNSUPPORTED_RETRY_SECONDS = 1800.0

LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS s2t_snapshots (
    stream     TEXT NOT NULL,
    key        TEXT NOT NULL,
    digest     TEXT NOT NULL,
    status     TEXT NOT NULL,
    detail     TEXT,
    synced_at  TEXT NOT NULL,
    PRIMARY KEY (stream, key)
);
"""

STREAM_ENDPOINTS = {
    "goods": ("goods-deliveries", "deliveries"),
    "visitors": ("daily-visitors", "periods"),
    "attendance": ("attendance", "days"),
}


def animesha_url(footfall_url: str, override: str | None = None) -> str:
    """Where the Animesha endpoints live, given the configured footfall base URL.

    The two APIs sit side by side on the same Stock2Track host, so the default
    is derived rather than configured twice -- one URL to change when a site
    moves server. `s2t.animesha_url` overrides it for the odd deployment that
    puts them apart.
    """
    if override:
        return override.rstrip("/")
    base = (footfall_url or "").rstrip("/")
    if base.lower().endswith("/api/footfall"):
        return base[: -len("/api/footfall")] + "/api/animesha"
    parts = urlsplit(base)
    return f"{parts.scheme}://{parts.netloc}/api/animesha" if parts.netloc else ""


def _digest(item: dict) -> str:
    """Stable hash of a snapshot's content, minus when it was taken."""
    content = {k: v for k, v in item.items() if k != "snapshotAt"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _has_table(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def _parse_expected(raw: str | None) -> dict[str, int] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return {str(k).lower(): int(v) for k, v in data.items()} if isinstance(data, dict) else None


# -- building snapshots ----------------------------------------------------------

def _delivery_lines(rows, expected: dict[str, int] | None) -> list[dict]:
    """(label, direction, count, provisional) rows -> one line per label.

    Matched to `expected` case-insensitively, the same way both edge counters
    reconcile (goods_log.reconcile, item_groups.reconcile): an expected item
    nothing was counted for still appears, with zero received, because "the
    invoice said 10 and none came" is the most important line on the page.
    """
    lines: dict[str, dict] = {}
    for label, direction, count, provisional in rows:
        key = str(label).lower()
        line = lines.setdefault(key, {"item": str(label), "expected": None,
                                      "received": 0, "returned": 0, "provisional": 0})
        if direction == "in":
            line["received"] += count
        else:
            line["returned"] += count
        line["provisional"] += provisional or 0
    for key, count in (expected or {}).items():
        lines.setdefault(key, {"item": key, "expected": None,
                               "received": 0, "returned": 0, "provisional": 0})
        lines[key]["expected"] = count
    return sorted(lines.values(), key=lambda line: line["item"].lower())


def goods_snapshots(events: sqlite3.Connection, belt_db: str | Path | None,
                    slot_to_s2t: dict[str, str], now: datetime | None = None) -> list[dict]:
    """Current state of every recent delivery, from both edge goods counters.

    `goods` -- the trained-detector counter, in events.db (goods_log.py).
    `belt`  -- the auto-grouping belt counter, in its own file (item_groups.py),
               labelled by group name or "Type N" exactly as its report shows.

    The camera is sent as its Stock2Track id where the console maps one, and as
    the edge's own name otherwise: a belt camera counts sacks, not people, and
    is usually not registered for footfall at all.
    """
    now = now or datetime.now().astimezone()
    since = (now - timedelta(days=GOODS_WINDOW_DAYS)).isoformat(timespec="seconds")
    snapshot_at = now.isoformat(timespec="seconds")
    out: list[dict] = []

    def collect(connection: sqlite3.Connection, source: str, counts_sql: str) -> None:
        for delivery_id, ref, camera, started, ended, expected in connection.execute(
                "SELECT id, ref, camera_id, started, ended, expected FROM deliveries "
                "WHERE started >= ? OR ended IS NULL ORDER BY id", (since,)):
            lines = _delivery_lines(connection.execute(counts_sql, (delivery_id,)),
                                    _parse_expected(expected))
            out.append({
                "cameraId": slot_to_s2t.get(camera, camera),
                "deliveryRef": ref,
                "source": source,
                "startedAt": started,
                "endedAt": ended,
                "snapshotAt": snapshot_at,
                "lines": lines,
            })

    if _has_table(events, "deliveries") and _has_table(events, "goods_counts"):
        collect(events, "goods",
                "SELECT kind, direction, COUNT(*), SUM(provisional) FROM goods_counts "
                "WHERE delivery_id = ? GROUP BY kind, direction")

    if belt_db and Path(belt_db).is_file():
        # mode=ro: see the module docstring. uri=True is what makes the mode
        # parameter mean anything; without it this would be a filename.
        belt = sqlite3.connect(f"file:{Path(belt_db).as_posix()}?mode=ro", uri=True, timeout=10.0)
        try:
            if _has_table(belt, "deliveries") and _has_table(belt, "items"):
                collect(belt, "belt",
                        "SELECT COALESCE(g.name, 'Type ' || g.id), i.direction, COUNT(*), "
                        "       SUM(i.provisional) "
                        "FROM items i JOIN item_groups g ON g.id = i.group_id "
                        "WHERE i.delivery_id = ? GROUP BY 1, i.direction")
        finally:
            belt.close()
    return out


def visitor_snapshots(events: sqlite3.Connection, now: datetime | None = None) -> list[dict]:
    """daycloser.py's closing figures. The number only -- the faces are purged there."""
    if not _has_table(events, "daily_visitor_counts"):
        return []
    now = now or datetime.now().astimezone()
    since = (now.date() - timedelta(days=VISITORS_WINDOW_DAYS)).isoformat()
    # One row per period_end; if a day was closed twice (open/close times
    # changed mid-day), the latest close is the answer for that date.
    rows = events.execute(
        "SELECT period_date, period_start, period_end, unique_visitors FROM daily_visitor_counts "
        "WHERE period_date >= ? ORDER BY id", (since,))
    latest: dict[str, dict] = {}
    for period_date, start, end, visitors in rows:
        latest[period_date] = {"periodDate": period_date, "periodStart": start,
                               "periodEnd": end, "uniqueVisitors": visitors}
    return list(latest.values())


def attendance_snapshots(events: sqlite3.Connection, slot_to_s2t: dict[str, str],
                         now: datetime | None = None) -> list[dict]:
    """One row per (day, enrolled person), as attendance.py keeps it.

    Only enrolled people are ever in this table (attendance.py's consent gate),
    so there is no stranger here to leak -- but it does carry names, which is
    why the caller only gets this far when both switches are on.
    """
    if not _has_table(events, "attendance"):
        return []
    now = now or datetime.now().astimezone()
    since = (now.date() - timedelta(days=ATTENDANCE_WINDOW_DAYS)).isoformat()
    out = []
    for day, person, first_seen, last_seen, first_in, last_out, cameras in events.execute(
            "SELECT day, person, first_seen, last_seen, first_in, last_out, cameras "
            "FROM attendance WHERE day >= ? ORDER BY day, person", (since,)):
        names = [slot_to_s2t.get(c, c) for c in (cameras or "").split(",") if c]
        out.append({"workDate": day, "person": person,
                    "firstSeen": first_seen, "lastSeen": last_seen,
                    "firstIn": first_in, "lastOut": last_out,
                    "cameras": ",".join(names) or None})
    return out


def snapshot_key(stream: str, item: dict) -> str:
    """The natural key the server echoes back, built the same way it builds it."""
    if stream == "goods":
        return f"{item['cameraId']}|{item['deliveryRef']}|{item['source']}"
    if stream == "visitors":
        return item["periodDate"]
    return f"{item['workDate']}|{item['person']}"


# -- the ledger --------------------------------------------------------------------

class Ledger:
    """What Stock2Track last acknowledged for each snapshot key."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        connection.executescript(LEDGER_SCHEMA)
        connection.commit()

    def digests(self, stream: str) -> dict[str, str]:
        return dict(self.connection.execute(
            "SELECT key, digest FROM s2t_snapshots WHERE stream = ?", (stream,)))

    def record(self, stream: str, key: str, digest: str, status: str, detail: str | None) -> None:
        self.connection.execute(
            "INSERT INTO s2t_snapshots (stream, key, digest, status, detail, synced_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(stream, key) DO UPDATE SET "
            "digest = excluded.digest, status = excluded.status, detail = excluded.detail, "
            "synced_at = excluded.synced_at",
            (stream, key, digest, status, detail, _now_iso()))


def changed(stream: str, items: list[dict], ledger: Ledger) -> list[tuple[str, str, dict]]:
    """(key, digest, item) for every snapshot that differs from what was acknowledged."""
    held = ledger.digests(stream)
    out = []
    for item in items:
        key, digest = snapshot_key(stream, item), _digest(item)
        if held.get(key) != digest:
            out.append((key, digest, item))
    return out


def _is_attendance_refusal(reason: str | None) -> bool:
    text = (reason or "").lower()
    return "attendance" in text and ("not authorised" in text or "not authorized" in text
                                     or "allowattendance" in text)


# -- the agent-facing part -----------------------------------------------------------

@dataclass
class SnapshotSync:
    """Lives inside the s2t_sync loop. One instance per agent process.

    `post` is s2t_sync._post, passed in rather than imported so this module has
    no import cycle with it and can be driven by a fake in tests.
    """

    events_db: str | Path
    belt_db: str | Path | None
    post: object
    interval_seconds: float = 60.0
    capabilities: dict | None = None
    _caps_at: float = -1e9
    _unsupported_until: float = 0.0
    _last_pass: float = -1e9
    _warned: set = field(default_factory=set)

    def __post_init__(self) -> None:
        self.connection = sqlite3.connect(str(self.events_db), timeout=10.0)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.ledger = Ledger(self.connection)

    def close(self) -> None:
        self.connection.close()

    def refresh_capabilities(self, base: str, creds, now: float, force: bool = False) -> dict | None:
        if not force and now - self._caps_at < CAPABILITIES_REFRESH_SECONDS and self.capabilities:
            return self.capabilities
        status, payload = self.post(f"{base}/capabilities", creds)
        self._caps_at = now
        if status in (404, 405, 503):
            self.capabilities = None
            self._unsupported_until = now + UNSUPPORTED_RETRY_SECONDS
            print(f"  Stock2Track has no Animesha endpoints yet (http {status}) -- goods, "
                  f"attendance and visitor counts stay here and are sent once it does. "
                  f"Checking again in {UNSUPPORTED_RETRY_SECONDS / 60:.0f} min.")
            return None
        if status == 200 and payload and payload.get("success"):
            caps = payload["data"]
            if caps != self.capabilities:
                streams = ", ".join(caps.get("streams") or [])
                print(f"  Stock2Track accepts from {caps.get('deviceId')} "
                      f"({caps.get('locationName') or caps.get('locationId')}): {streams}")
            self.capabilities = caps
        return self.capabilities

    def enabled_streams(self, settings: dict[str, str]) -> list[str]:
        """Which streams this pass may send: local switch AND server permission."""
        caps = self.capabilities or {}
        allowed = set(caps.get("streams") or [])
        out = []
        if settings.get("s2t.sync_goods", "1") == "1" and "goods" in allowed:
            out.append("goods")
        if settings.get("s2t.sync_visitors", "1") == "1" and "visitors" in allowed:
            out.append("visitors")
        if settings.get("s2t.sync_attendance", "0") == "1":
            if caps.get("allowAttendance"):
                out.append("attendance")
            elif "attendance" not in self._warned:
                self._warned.add("attendance")
                print("  'Sync staff attendance' is on here, but Stock2Track has not granted "
                      "this device AllowAttendance -- no names are being sent. Tick 'Staff "
                      "attendance' on this PC in Stock2Track (Admin > Cameras & Device Keys).")
        return out

    def build(self, stream: str, slot_to_s2t: dict[str, str]) -> list[dict]:
        if stream == "goods":
            return goods_snapshots(self.connection, self.belt_db, slot_to_s2t)
        if stream == "visitors":
            return visitor_snapshots(self.connection)
        return attendance_snapshots(self.connection, slot_to_s2t)

    def run_once(self, base: str, creds, settings: dict[str, str],
                 slot_to_s2t: dict[str, str], now: float | None = None,
                 force: bool = False) -> dict[str, int]:
        """One pass over every enabled stream. Returns {stream: snapshots sent}.

        Throttled to `interval_seconds` (the console's "Poll every"): counts
        change on the scale of seconds, but nobody reads a delivery report at
        that resolution, and each pass rescans the window.
        """
        now = time.monotonic() if now is None else now
        sent: dict[str, int] = {}
        if not base or (not force and now - self._last_pass < self.interval_seconds):
            return sent
        if not force and now < self._unsupported_until:
            return sent
        self._last_pass = now
        if self.refresh_capabilities(base, creds, now) is None:
            return sent

        for stream in self.enabled_streams(settings):
            pending = changed(stream, self.build(stream, slot_to_s2t), self.ledger)
            if not pending:
                continue
            sent[stream] = self._send(stream, base, creds, pending[: creds.batch_size])
        return sent

    def _send(self, stream: str, base: str, creds,
              pending: list[tuple[str, str, dict]]) -> int:
        endpoint, field_name = STREAM_ENDPOINTS[stream]
        status, payload = self.post(f"{base}/{endpoint}", creds,
                                    {field_name: [item for _, _, item in pending]})
        if status != 200 or not payload or not payload.get("success"):
            # Nothing is recorded, so every one of these is still "different
            # from the ledger" next pass -- that is the whole retry mechanism.
            print(f"  {stream}: no confirmed response (http {status or 'none'}) -- "
                  f"{len(pending)} snapshot(s) will be offered again next pass")
            return 0

        results = {r["key"]: r for r in payload["data"]["results"]}
        refused = False
        for key, digest, _ in pending:
            result = results.get(key)
            if result is None:
                continue
            outcome = (result.get("status") or "").lower()
            reason = result.get("reason")
            if outcome == "rejected" and stream == "attendance" and _is_attendance_refusal(reason):
                # Same reasoning as s2t_sync's guestRef refusal: the row is fine,
                # the registration is what is wrong, and the identical row becomes
                # acceptable the day Stock2Track grants it. Keep it unacknowledged
                # and drop the cached permission so names stop going out now.
                refused = True
                continue
            self.ledger.record(stream, key, digest, outcome or "unknown", reason)
            if outcome == "rejected":
                print(f"  {stream} rejected, not resent until it changes: {key} -- {reason}")
        self.connection.commit()
        if refused and self.capabilities:
            self.capabilities["allowAttendance"] = False
            self._warned.discard("attendance")
        print(f"  synced {len(pending)} {stream} snapshot(s): {payload.get('message', '')}")
        return len(pending)
