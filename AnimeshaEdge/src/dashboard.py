"""A local web dashboard over the event log.

    ./start.sh dashboard

Serves on localhost only, reading data/events.db live while the camera runs, so
the page reflects sightings as they happen. Standard library only -- no web
framework, nothing added to requirements.txt.

The page is also publishable as a static snapshot: the same HTML renders from an
injected window.SNAPSHOT when no local API is reachable.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
import webbrowser
from collections import defaultdict
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from . import evidence as media_store
from urllib.parse import parse_qs, urlparse

from .attendance import report as attendance_report
from .events import exclude_workers
from .gallery import IMAGE_SUFFIXES
from .pipeline import DEFAULT_MATCH_THRESHOLD, UNKNOWN
from .platform_compat import LocalHTTPServer
from .strangers import is_stranger_label

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
PAGE = HERE / "dashboard.html"

# Someone is "visible now" if they were logged within this many seconds.
PRESENT_WINDOW_SECONDS = 90

# How many trailing days the footfall chart covers.
FOOTFALL_DAYS = 14


def resolve_image(raw_path: str) -> tuple[Path, str] | None:
    """Turn a caller-supplied path into a file safe to serve, or None.

    The only reason a path arrives from outside at all is that image URLs
    carry one, so this is the boundary that has to hold: it resolves the
    path first (so ../.. escapes collapse), then requires the result to sit
    inside one of the two folders that legitimately hold face images and to
    actually be an image. Shared by the dashboard and the partner API so the
    two can't drift apart on the check that matters.
    """
    if not raw_path:
        return None
    candidate = (PROJECT / ((media_store.key(raw_path) if media_store.ACTIVE else None) or raw_path)).resolve()
    allowed = [(PROJECT / "known_faces").resolve(), (PROJECT / "data" / "faces").resolve()]
    if not any(candidate.is_relative_to(root) for root in allowed) or not media_store.exists(candidate):
        return None
    suffix = candidate.suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        return None
    return candidate, ("image/png" if suffix == ".png" else "image/jpeg")


def avatar_path(name: str, known_faces_dir: Path) -> str | None:
    """First enrolled image of a person, relative to the project root.

    Returns a path rather than a URL because two different servers hand it
    out under two different routes -- the dashboard's /face and the partner
    API's /v1/image (see api.py). A folder outside the project can't be
    served by either, so anything that won't relativise is dropped here.
    """
    folder = known_faces_dir / name
    candidates = sorted(p for p in folder.glob("*") if p.suffix.lower() in IMAGE_SUFFIXES) if folder.is_dir() else []
    if not candidates:
        candidates = [p for p in known_faces_dir.glob(f"{name}.*") if p.suffix.lower() in IMAGE_SUFFIXES]
    if not candidates:
        return None
    try:
        return str(candidates[0].resolve().relative_to(PROJECT))
    except ValueError:
        return None


def capture_path(label: str, seen: list[sqlite3.Row], faces_dir: Path) -> str | None:
    """A saved capture of this identity, relative to the project root.

    Covers Unknown-NNN strangers, who have no known_faces/ folder for
    avatar_path to find -- their only photo is the crop saved at first
    sighting (data/faces/<date>/<time>_Unknown-NNN.jpg). That event is
    usually in `seen` already; a returning stranger whose first sighting
    fell outside the caller's time window needs a search across every day's
    folder instead.
    """
    for row in seen:
        if row["image_path"]:
            return row["image_path"]
    matches = sorted(faces_dir.glob(f"*/*_{label}.jpg"))
    if not matches:
        return None
    try:
        return str(matches[0].resolve().relative_to(PROJECT))
    except ValueError:
        return None


def _avatar_for(name: str, known_faces_dir: Path) -> str | None:
    """avatar_path as a URL this dashboard can serve."""
    path = avatar_path(name, known_faces_dir)
    return "/face?path=" + path if path else None


def _capture_avatar(label: str, seen: list[sqlite3.Row], faces_dir: Path) -> str | None:
    """capture_path as a URL this dashboard can serve."""
    path = capture_path(label, seen, faces_dir)
    return "/face?path=" + path if path else None


def _row_value(row: sqlite3.Row, column: str):
    """A column that older databases may predate, or None.

    events.db gains columns over time (image_path, then candidate) and is
    migrated in place on write -- but the dashboard is often pointed at a
    copy, a backup, or a database last written by an older build, and a
    missing column should read as "no value", not crash the page.
    """
    try:
        return row[column]
    except (IndexError, KeyError):
        return None


def _build_footfall(rows: list[sqlite3.Row], now: datetime, days: int) -> list[dict]:
    """One entry per calendar day, oldest first, zero-filled for quiet days.

    Footfall counts a *distinct identity* seen that day, not every sighting --
    someone standing around all afternoon is one footfall, not fifty. Each
    distinct Unknown-NNN counts once. Named people are enrolled workers and are
    never counted: they are reported apart as `workers`. Plain "Unknown" rows
    (logged before stranger ids existed, or with --no-stranger-ids) cannot be
    told apart from each other, so they are reported separately as "sightings"
    rather than folded into the footfall number.

    Everyone counts once per day across *all* cameras, named or not: the
    stranger register is shared (see strangers.py), so one customer walking
    entrance -> billing is one visitor who appeared on two cameras, not two
    visitors. Counting per camera would double-count exactly the journey the
    second camera was added to observe.
    """
    buckets: dict[str, dict] = {}
    for row in rows:
        day = row["ts"][:10]
        bucket = buckets.setdefault(day, {"named": set(), "strangers": set(), "sightings": 0})
        bucket["sightings"] += 1
        name = row["name"]
        if name == UNKNOWN:
            pass
        elif is_stranger_label(name):
            bucket["strangers"].add(name)
        else:
            bucket["named"].add(name)

    result = []
    for offset in range(days - 1, -1, -1):
        day = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        bucket = buckets.get(day, {"named": set(), "strangers": set(), "sightings": 0})
        result.append({
            "date": day,
            "footfall": len(bucket["strangers"]),
            "workers": len(bucket["named"]),
            "strangers": len(bucket["strangers"]),
            "sightings": bucket["sightings"],
        })
    return result


def _has_table(connection: sqlite3.Connection, name: str) -> bool:
    """Whether a table exists -- both halves of this dashboard are optional.

    A counting-only install (the recommended Stage 1, with no face pipeline at
    all) has no `events` table; a face-only one has no `crossings`. Either
    should render the half it has rather than fail.
    """
    return connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _build_counting(connection: sqlite3.Connection, now: datetime, days: int) -> dict | None:
    """Entries, exits and occupancy per day -- the measured footfall.

    Returns None when the counting chain has never run against this database,
    so the dashboard can hide the section entirely rather than show a row of
    confident zeroes that look like a quiet day.

    This is a different number from `_build_footfall` below and a better one.
    That counts identities the face pipeline resolved, which misses everyone
    whose face was never usable and inflates when one visitor fragments across
    several ids. This counts bodies crossing a line, which is what footfall
    actually means. Both are shown because the gap between them is worth
    seeing -- see README, *Counting people in and out*.
    """
    if not _has_table(connection, "crossings"):
        return None

    cutoff = (now - timedelta(days=days - 1)).strftime("%Y-%m-%dT00:00:00")
    columns = {r[1] for r in connection.execute("PRAGMA table_info(crossings)")}
    extra = "".join(f", {c}" for c in ("visit_id", "identity") if c in columns)
    rows = connection.execute(
        f"SELECT ts, camera_id, direction, provisional{extra} FROM crossings "
        f"WHERE ts >= ? ORDER BY ts",
        (cutoff,),
    ).fetchall()
    if not rows:
        return None
    keys = rows[0].keys()

    # Workers are never counted: every figure below comes from the customer
    # crossings, and what was left out is reported as `workers` so the raw
    # total can still be audited. See events.exclude_workers().
    customer_rows, worker_rows = exclude_workers(rows)
    fresh = lambda: {"entries": 0, "exits": 0, "provisional": 0, "visits": set(),
                     "workers": 0, "worker_names": set()}
    buckets: dict[str, dict] = {}
    for row in rows:
        buckets.setdefault(row["ts"][:10], fresh())["provisional"] += int(row["provisional"])
    for row in customer_rows:
        bucket = buckets.setdefault(row["ts"][:10], fresh())
        bucket["entries" if row["direction"] == "in" else "exits"] += 1
        if "visit_id" in keys and row["visit_id"] is not None:
            bucket["visits"].add(row["visit_id"])
    for row in worker_rows:
        bucket = buckets.setdefault(row["ts"][:10], fresh())
        if row["direction"] == "in":
            bucket["workers"] += 1
        if row["identity"]:
            bucket["worker_names"].add(row["identity"])

    series = []
    for offset in range(days - 1, -1, -1):
        day = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        bucket = buckets.get(day) or fresh()
        series.append({
            "date": day,
            "entries": bucket["entries"],
            "exits": bucket["exits"],
            # Null rather than zero when Stage 2 was not running, so the
            # page can hide a tile instead of claiming nobody was deduplicated.
            "visits": len(bucket["visits"]) or None,
            # Recognised workers who came in, left out of everything above.
            "workers": bucket["workers"] or None,
            # Across a whole trading day this should come back to zero. It is
            # the cheapest health check the system has -- and only a check: a
            # missed entry and a missed exit cancel exactly, so a clean
            # residual proves much less than a dirty one disproves.
            "residual": bucket["entries"] - bucket["exits"],
            "provisional": bucket["provisional"],
        })

    today = series[-1]
    total = today["entries"] + today["exits"]

    # Stage 4, when a till export has been imported. Divided by visits when
    # Stage 2 is running and by entries otherwise -- `basis` says which, so the
    # page never shows a rate without saying what it is a rate of.
    sales = 0
    if _has_table(connection, "transactions"):
        sales = connection.execute(
            "SELECT COUNT(*) FROM transactions WHERE ts LIKE ?", (today["date"] + "%",)
        ).fetchone()[0]
    denominator = today["visits"] or today["entries"]
    conversion = {
        "transactions": sales,
        "basis": "visits" if today["visits"] else "entries",
        "rate": round(sales / denominator, 4) if denominator else None,
    } if sales else None

    return {
        "days": series,
        "today": today,
        "occupancy": today["residual"],
        "provisional_rate": round(today["provisional"] / total, 4) if total else 0.0,
        "conversion": conversion,
        "cameras": sorted({r["camera_id"] for r in rows}),
    }


def _build_attendance(db_path: Path, now: datetime, days: int) -> dict | None:
    """Enrolled people's arrival and departure per day, newest day first.

    The same report `./start.sh attendance` and /v1/attendance serve, so the
    three never disagree. None when no camera has ever been run with
    --track-attendance, so the page hides the section instead of showing an
    empty table that looks like nobody turned up.
    """
    first = (now - timedelta(days=days - 1)).date()
    rows = attendance_report(db_path, first, now.date())
    if not rows:
        return None
    rows.sort(key=lambda r: (r["day"], r["person"]), reverse=True)
    return {"days": days, "rows": rows}


def build_state(db_path: Path, known_faces_dir: Path, minutes: float, faces_dir: Path) -> dict:
    now = datetime.now()
    cutoff = (now - timedelta(minutes=minutes)).isoformat(timespec="seconds")

    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    counting = _build_counting(connection, now, FOOTFALL_DAYS)
    attendance = _build_attendance(db_path, now, FOOTFALL_DAYS)
    if not _has_table(connection, "events"):
        # Counting-only deployment -- render the counting half and nothing else.
        connection.close()
        return {
            "generated": now.isoformat(timespec="seconds"),
            "window_minutes": minutes,
            "window_start": cutoff,
            "threshold": DEFAULT_MATCH_THRESHOLD,
            "present_window_seconds": PRESENT_WINDOW_SECONDS,
            "cameras": (counting or {}).get("cameras") or ["door-overhead"],
            "enrolled": [], "people": [], "unknown": None,
            "counting": counting, "attendance": attendance,
            "footfall": [], "events": [], "total_events": 0,
        }
    rows = connection.execute(
        "SELECT ts, camera_id, name, similarity, image_path, candidate "
        "FROM events WHERE ts >= ? ORDER BY ts",
        (cutoff,),
    ).fetchall()
    # Unlike `rows` (bounded by the selected window, for the timeline and the
    # recent-activity feed), every *identity* the camera has ever put a label
    # to -- named or Unknown-NNN -- stays in the People list regardless of
    # window. A stranger seen exactly once, three days ago, is still a real
    # visitor with a real photo; there's no reason picking "5m" should make
    # them vanish entirely instead of just dropping out of "here now".
    all_rows = connection.execute(
        "SELECT ts, camera_id, name, similarity, image_path FROM events ORDER BY ts",
    ).fetchall()
    total = connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    cameras = [r[0] for r in connection.execute("SELECT DISTINCT camera_id FROM events")]
    footfall_cutoff = (now - timedelta(days=FOOTFALL_DAYS - 1)).strftime("%Y-%m-%dT00:00:00")
    footfall_rows = connection.execute(
        "SELECT ts, name, camera_id FROM events WHERE ts >= ? ORDER BY ts",
        (footfall_cutoff,),
    ).fetchall()
    connection.close()

    # Identity is camera-independent in both directions: a named person is
    # obviously the same person on any camera, and every camera now shares
    # one stranger register (see strangers.py), so Unknown-005 is one visitor
    # whether the entrance or the billing camera saw them. Grouping by name
    # alone is what makes a customer who walks from one camera to the next
    # show up as a single row rather than two.
    def identity_key(row: sqlite3.Row) -> str:
        return row["name"]

    # Windowed, for the timeline's tick marks -- those are only meaningful
    # plotted against the axis the timeline actually draws (window_start..now).
    marks_by_identity: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        marks_by_identity[identity_key(row)].append(row)

    # All-time, for identity, stats, and photo -- everyone the camera has
    # ever put a name (or an Unknown-NNN) to.
    by_identity: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in all_rows:
        by_identity[identity_key(row)].append(row)

    present_after = (now - timedelta(seconds=PRESENT_WINDOW_SECONDS)).isoformat(timespec="seconds")

    people = []
    for name, seen in by_identity.items():
        if name == UNKNOWN:
            continue
        marks = marks_by_identity.get(name, [])
        # Which cameras this identity turned up on, in the order first seen.
        # With a shared register this is the interesting part rather than a
        # disambiguator: it is how you see a visitor move entrance -> billing.
        cameras_seen = list(dict.fromkeys(r["camera_id"] for r in seen))
        people.append({
            "name": name,
            "camera": ", ".join(cameras_seen) if len(cameras_seen) > 1 else None,
            "sightings": len(seen),
            "first": seen[0]["ts"],
            "last": seen[-1]["ts"],
            "best": max(r["similarity"] for r in seen),
            "avatar": _avatar_for(name, known_faces_dir) or _capture_avatar(name, seen, faces_dir),
            "present": seen[-1]["ts"] >= present_after,
            "marks": [{"ts": r["ts"], "score": r["similarity"]} for r in marks],
        })
    people.sort(key=lambda p: (not p["present"], p["last"]), reverse=False)
    people.sort(key=lambda p: p["present"], reverse=True)

    strangers = by_identity.get(UNKNOWN, [])
    unknown = None
    if strangers:
        stranger_marks = marks_by_identity.get(UNKNOWN, [])
        unknown = {
            "sightings": len(strangers),
            "first": strangers[0]["ts"],
            "last": strangers[-1]["ts"],
            "best": max(r["similarity"] for r in strangers),
            "present": strangers[-1]["ts"] >= present_after,
            "marks": [{"ts": r["ts"], "score": r["similarity"]} for r in stranger_marks],
            # A near-threshold stranger is usually a known person the matcher
            # just missed -- worth surfacing rather than burying.
            "near_misses": sum(1 for r in strangers if DEFAULT_MATCH_THRESHOLD - 0.12 <= r["similarity"] < DEFAULT_MATCH_THRESHOLD),
        }

    enrolled = sorted(
        {p.parent.name if p.parent != known_faces_dir else p.stem
         for p in known_faces_dir.rglob("*") if p.suffix.lower() in IMAGE_SUFFIXES}
    )

    return {
        "generated": now.isoformat(timespec="seconds"),
        "window_minutes": minutes,
        "window_start": cutoff,
        "threshold": DEFAULT_MATCH_THRESHOLD,
        "present_window_seconds": PRESENT_WINDOW_SECONDS,
        "cameras": cameras or ["laptop-webcam"],
        "enrolled": enrolled,
        "people": people,
        "unknown": unknown,
        "counting": counting,
        "attendance": attendance,
        "footfall": _build_footfall(footfall_rows, now, FOOTFALL_DAYS),
        "events": [
            {
                "ts": r["ts"],
                "camera": r["camera_id"],
                "name": r["name"],
                "similarity": r["similarity"],
                "image": ("/face?path=" + r["image_path"]) if r["image_path"] else None,
                # Only set on an Unknown the gallery nearly placed. It is a
                # hint for whoever reviews the crop, never an identity: the
                # name above stays Unknown precisely because we were not sure.
                "candidate": _row_value(r, "candidate"),
            }
            for r in reversed(rows)
        ],
        "total_events": total,
    }


class Handler(BaseHTTPRequestHandler):
    db_path: Path
    known_faces_dir: Path
    faces_dir: Path

    def log_message(self, *args) -> None:  # keep the console clean for the camera output
        pass

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)

        if parsed.path in ("/", "/index.html"):
            minutes = float(query.get("minutes", [5])[0])
            state = build_state(self.db_path, self.known_faces_dir, minutes, self.faces_dir)
            # Inject the first render so the page is never briefly empty.
            html = PAGE.read_text(encoding="utf-8").replace(
                "/*SNAPSHOT*/",
                f"window.SNAPSHOT = {json.dumps(state)};",
            )
            self._send(html.encode(), "text/html; charset=utf-8")
            return

        if parsed.path == "/api/state":
            minutes = float(query.get("minutes", [5])[0])
            state = build_state(self.db_path, self.known_faces_dir, minutes, self.faces_dir)
            self._send(json.dumps(state).encode(), "application/json")
            return

        if parsed.path == "/face":
            self._serve_face(query.get("path", [""])[0])
            return

        self._send(b"not found", "text/plain", 404)

    def _serve_face(self, raw_path: str) -> None:
        """Serve an image, but only from the two folders that hold them."""
        resolved = resolve_image(raw_path)
        if resolved is None:
            self._send(b"forbidden", "text/plain", 403)
            return
        path, content_type = resolved
        self._send(media_store.read(path), content_type)


def _lan_ip() -> str | None:
    """This machine's IP on the local network, for printing a phone-reachable URL.

    Opens no real connection -- UDP has no handshake -- this just asks the OS
    which local interface it would route through to reach the public internet,
    which is reliably the LAN-facing one even offline.
    """
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            return probe.getsockname()[0]
    except OSError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Local dashboard over the event log.")
    parser.add_argument("--port", type=int, default=8777)
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address (default 127.0.0.1, this machine only). "
                             "Use 0.0.0.0 to also reach it from your phone over Wi-Fi -- "
                             "there is no login on this server, so anyone on the same "
                             "network could open it and see the saved face crops.")
    parser.add_argument("--db", default="data/events.db")
    parser.add_argument("--known-faces", default="known_faces")
    parser.add_argument("--faces-dir", default="data/faces",
                         help="where stranger crops were saved (default data/faces) -- "
                              "used to find a photo for each Unknown-NNN")
    parser.add_argument("--no-open", action="store_true", help="don't open a browser")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No event log at {db_path} yet. Run ./start.sh first so it has something to show.")
        return 1

    Handler.db_path = db_path
    Handler.known_faces_dir = Path(args.known_faces)
    Handler.faces_dir = Path(args.faces_dir)

    server = LocalHTTPServer((args.host, args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"\nDashboard: {url}")
    if args.host != "127.0.0.1":
        lan_ip = _lan_ip()
        if lan_ip:
            print(f"On your phone (same Wi-Fi): http://{lan_ip}:{args.port}/")
        print("Reachable from your whole network -- there is no login on this "
              "server, and it will serve any face crop it has saved to anyone "
              "who can reach that address.")
    print("Reading data/events.db live — leave this running alongside the camera.")
    print("Ctrl-C to stop.\n")

    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
