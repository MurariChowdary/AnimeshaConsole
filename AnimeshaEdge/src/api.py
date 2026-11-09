"""Footfall API for an outside caller.

    ./start.sh api --api-key <key>
    FOOTFALL_API_KEY=<key> ./start.sh api          # equivalent, or set it in .env

The dashboard answers "what is happening at my door" for a person looking at
a browser. This answers "how many distinct people came through between these
two times" for another system asking on a schedule, and hands back a photo
link for each one so a human on their side can see who it was.

    GET /v1/counts?from=2026-09-15&to=2026-09-15        entries / exits / occupancy
    GET /v1/conversion?days=14                         entries vs till transactions
    GET /v1/validation                                 measured error vs a hand count
    GET /v1/footfall?from=2026-09-15T00:00:00&to=2026-09-15T23:59:59
    GET /v1/footfall?from=...&to=...&type=stranger&page=2&page_size=10
    GET /v1/daily?days=14
    GET /v1/attendance?from=2026-10-01&to=2026-10-09     workers' arrival / departure per day
    GET /v1/image?path=data/faces/2026-09-15/183418_phani.jpg
    GET /v1/cameras                                    every configured camera
    GET /v1/cameras/2                                  one of them, live
    GET /v1/health

**A key is required on every route except /v1/health.** Pass it as
`X-API-Key:` or `?key=`. This is not ceremony: the response body is a list of
the people who were in someone's home, with links to their faces. An
unauthenticated port serving that to whoever finds it is not something to
leave as a default, so there is no way to start this without a key.

**Two routes answer two different questions, and the difference matters.**

`/v1/counts` is the one to integrate against for footfall. It serves the
counting chain (`src/count.py`): entries, exits and occupancy derived from
bodies crossing a line, with no identity involved anywhere. Those are
transitions, so they have a direction and they do not depend on anyone looking
at a camera.

`/v1/footfall` answers "who came through", from the face pipeline. Its
`unique_visitors` is a count of *identities resolved*, which is a useful number
and is **not** a footfall figure -- it misses everyone whose face was never
usable, and it inflates when one visitor fragments across several ids. Measured
on this repo's own data it reported 24 unique visitors in a house of four. It
is kept because the per-visitor detail and photographs are genuinely what some
callers want; when crossing data exists for the same window, the response
carries a `counting` block with the measured numbers alongside, so a caller
comparing the two can see the gap rather than trust the wrong one.

Identity counting within `/v1/footfall` follows the dashboard's rules, and for
the same reasons (see README, *Counting distinct people*): each distinct
Unknown-NNN counts once, however many cameras saw it. Enrolled people are
workers and are never counted -- `unique_visitors` is strangers only, and the
workers seen are reported apart as `workers`. Every other figure here
(`/v1/counts`, `/v1/daily`) leaves recognised workers out the same way. Plain
"Unknown" rows are reported separately as
`unattributed_sightings` rather than folded in -- nothing distinguishes one
from another, so counting them as people would be inventing visitors.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import sqlite3
import sys
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from .attendance import report as attendance_report
from .camera_config import configured_cameras, find_camera, locate
from .camera_info import collect
from .dashboard import avatar_path, capture_path, resolve_image
from .events import exclude_workers
from .pipeline import UNKNOWN
from .platform_compat import LocalHTTPServer
from .pos import conversion
from .strangers import is_stranger_label
from .validate import GroundTruth

DEFAULT_PORT = 8780
DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 100


def _parse_time(raw: str, fallback: datetime) -> datetime:
    """Accept an ISO timestamp or a bare date; a bare date means midnight."""
    if not raw:
        return fallback
    text = raw.strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"unparseable time: {raw!r} (use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS)")


def _has_table(connection: sqlite3.Connection, name: str) -> bool:
    """Whether a table exists, so a half-populated database degrades politely.

    Both halves of this are real deployments, not edge cases. A database
    written before the counting chain existed has no `crossings` table; a
    counting-only install -- which is the *recommended* Stage 1, with no face
    pipeline running at all -- has no `events` table. Either one should return
    zeroes for the half it does not have rather than a 500.
    """
    row = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def counts(
    db_path: Path, start: datetime, end: datetime, camera: str | None = None
) -> dict:
    """Entries, exits and occupancy between two times, plus an hourly split.

    `occupancy` here is the net change across the window, not a live figure --
    errors cancel within `entries` but accumulate in the difference, which is
    what makes it the most fragile number the system produces and the one with
    a free check: across a whole trading day it should come back to zero.

    `provisional` counts crossings inferred for tracks first seen inside the
    hysteresis band, where the approach was never observed. They are included
    in the totals but reported separately, because a rate above a few percent
    means the camera sees too little floor either side of the line -- a
    mounting fault rather than something to tune. See src/crossing.py.
    """
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    if not _has_table(connection, "crossings"):
        connection.close()
        return {
            "from": start.isoformat(timespec="seconds"),
            "to": end.isoformat(timespec="seconds"),
            "entries": 0, "exits": 0, "occupancy": 0,
            "provisional": 0, "provisional_rate": 0.0,
            "cameras": [], "hourly": [],
            "detail": "no crossing data -- is src.count running?",
        }

    clauses = ["ts >= ?", "ts <= ?"]
    params: list = [start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")]
    if camera:
        clauses.append("camera_id = ?")
        params.append(camera)
    where = " AND ".join(clauses)

    columns = {r[1] for r in connection.execute("PRAGMA table_info(crossings)")}
    extra = "".join(
        f", {name}" for name in ("visit_id", "identity") if name in columns
    )
    rows = connection.execute(
        f"SELECT ts, camera_id, direction, provisional{extra} FROM crossings "
        f"WHERE {where} ORDER BY ts", params,
    ).fetchall()
    connection.close()

    # Workers are never counted. Every figure below is built from the
    # customer crossings; what was left out is reported under
    # `workers_excluded` so the raw total can still be audited.
    customer_rows, worker_rows = exclude_workers(rows)
    entries = sum(1 for r in customer_rows if r["direction"] == "in")
    exits = sum(1 for r in customer_rows if r["direction"] == "out")
    provisional = sum(1 for r in rows if r["provisional"])

    # Both null unless the optional stage that fills them was running. Reported
    # as null rather than zero so a caller can tell "the stage is off" from
    # "the stage ran and found nobody".
    keys = rows[0].keys() if rows else []
    visits = (
        len({r["visit_id"] for r in customer_rows if r["visit_id"] is not None})
        if "visit_id" in keys else 0
    )

    hourly: dict[str, dict] = {}
    for row in customer_rows:
        bucket = hourly.setdefault(row["ts"][:13], {"entries": 0, "exits": 0})
        bucket["entries" if row["direction"] == "in" else "exits"] += 1

    total = len(rows)
    return {
        "from": start.isoformat(timespec="seconds"),
        "to": end.isoformat(timespec="seconds"),
        "entries": entries,
        "exits": exits,
        "occupancy": entries - exits,
        "provisional": provisional,
        "provisional_rate": round(provisional / total, 4) if total else 0.0,
        # Entries minus visits is how many entries were the same person
        # returning inside the de-duplication window.
        "visits": visits or None,
        # Recognised workers, left out of everything above. Null when nobody
        # was recognised, so "naming was off" reads differently from "none".
        "workers_excluded": (
            {"entries": sum(1 for r in worker_rows if r["direction"] == "in"),
             "exits": sum(1 for r in worker_rows if r["direction"] == "out"),
             "people": len({r["identity"] for r in worker_rows if r["identity"]})}
            if worker_rows else None
        ),
        "cameras": sorted({r["camera_id"] for r in rows}),
        "hourly": [
            {"hour": f"{h}:00", "entries": v["entries"], "exits": v["exits"]}
            for h, v in sorted(hourly.items())
        ],
    }


def footfall(
    db_path: Path,
    start: datetime,
    end: datetime,
    known_faces_dir: Path,
    faces_dir: Path,
    kind: str = "all",
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict:
    """Distinct people seen between `start` and `end`, with a photo for each.

    `visitors` is paginated (`page_size` per page, 1-indexed `page`) since a
    wide time range can turn up hundreds of people -- the counts
    (`unique_visitors`/`named`/`strangers`) are still totals across the whole
    window, not just the returned page.
    """
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    rows = []
    if _has_table(connection, "events"):
        rows = connection.execute(
            "SELECT ts, camera_id, name, similarity, image_path FROM events "
            "WHERE ts >= ? AND ts <= ? ORDER BY ts",
            (start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")),
        ).fetchall()
    connection.close()

    by_identity: dict[str, list[sqlite3.Row]] = defaultdict(list)
    unattributed = 0
    for row in rows:
        if row["name"] == UNKNOWN:
            unattributed += 1
            continue
        by_identity[row["name"]].append(row)

    visitors = []
    for name, seen in by_identity.items():
        stranger = is_stranger_label(name)
        # Enrolled people are workers and never visitors, so the default
        # listing leaves them out; `type=named` asks for them explicitly.
        if kind in ("all", "stranger") and not stranger:
            continue
        if kind == "named" and stranger:
            continue
        path = avatar_path(name, known_faces_dir) or capture_path(name, seen, faces_dir)
        visitors.append({
            "id": name,
            "type": "stranger" if stranger else "named",
            "sightings": len(seen),
            "first_seen": seen[0]["ts"],
            "last_seen": seen[-1]["ts"],
            "best_score": round(max(r["similarity"] for r in seen), 4),
            "cameras": list(dict.fromkeys(r["camera_id"] for r in seen)),
            "image_path": path,
        })

    # The measured numbers for the same window, when the counting chain has
    # been running. Present so a caller can see identity-resolution and
    # body-counting side by side rather than mistaking the first for the
    # second -- see the module docstring.
    measured = counts(db_path, start, end)
    counting = None if measured.get("detail") else {
        "entries": measured["entries"],
        "exits": measured["exits"],
        "occupancy": measured["occupancy"],
        "provisional": measured["provisional"],
    }

    visitors.sort(key=lambda v: v["first_seen"])
    total = len(visitors)
    total_pages = max(1, -(-total // page_size))  # ceil div, at least 1 so page 1 always exists
    page = max(1, min(page, total_pages))
    start_index = (page - 1) * page_size
    page_visitors = visitors[start_index:start_index + page_size]

    return {
        "from": start.isoformat(timespec="seconds"),
        "to": end.isoformat(timespec="seconds"),
        # Totals across the whole window, not just this page, and whatever
        # `type` was asked for. Workers (enrolled people) are never visitors:
        # `unique_visitors` is the distinct unrecognised faces only, and the
        # workers seen are reported apart under `workers`.
        # This counts identities resolved, not people through the door. See
        # the module docstring, and `counting` below for the measured figure.
        "unique_visitors": sum(1 for n in by_identity if is_stranger_label(n)),
        "strangers": sum(1 for n in by_identity if is_stranger_label(n)),
        "workers": sum(1 for n in by_identity if not is_stranger_label(n)),
        # Deliberately not counted as people -- see module docstring.
        "unattributed_sightings": unattributed,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "pages_remaining": total_pages - page,
        # Null when the counting chain has never run against this database.
        "counting": counting,
        "visitors": page_visitors,
    }


def daily(db_path: Path, days: int, now: datetime) -> dict:
    """Per calendar day, oldest first, zero-filled.

    Carries both numbers per day: `entries`/`exits` are measured crossings,
    `unique_visitors` is identities resolved from faces. They answer different
    questions and will not agree -- see the module docstring on which to trust
    for footfall.
    """
    cutoff = (now - timedelta(days=days - 1)).strftime("%Y-%m-%dT00:00:00")
    connection = sqlite3.connect(str(db_path))
    rows = []
    if _has_table(connection, "events"):
        rows = connection.execute(
            "SELECT ts, name FROM events WHERE ts >= ? ORDER BY ts", (cutoff,)
        ).fetchall()

    crossing_rows = []
    if _has_table(connection, "crossings"):
        connection.row_factory = sqlite3.Row
        columns = {r[1] for r in connection.execute("PRAGMA table_info(crossings)")}
        extra = "".join(f", {c}" for c in ("visit_id", "identity") if c in columns)
        crossing_rows = connection.execute(
            f"SELECT ts, direction{extra} FROM crossings WHERE ts >= ? ORDER BY ts", (cutoff,)
        ).fetchall()
    connection.close()

    # Workers are never counted -- see events.exclude_workers().
    customer_crossings, _ = exclude_workers(crossing_rows)
    crossings_by_day: dict[str, dict] = {}
    for row in customer_crossings:
        bucket = crossings_by_day.setdefault(row["ts"][:10], {"entries": 0, "exits": 0})
        bucket["entries" if row["direction"] == "in" else "exits"] += 1

    buckets: dict[str, dict] = {}
    for ts, name in rows:
        bucket = buckets.setdefault(ts[:10], {"named": set(), "strangers": set(), "sightings": 0})
        bucket["sightings"] += 1
        if name == UNKNOWN:
            continue
        key = "strangers" if is_stranger_label(name) else "named"
        bucket[key].add(name)

    out = []
    for offset in range(days - 1, -1, -1):
        day = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        bucket = buckets.get(day, {"named": set(), "strangers": set(), "sightings": 0})
        crossed = crossings_by_day.get(day, {"entries": 0, "exits": 0})
        out.append({
            "date": day,
            "entries": crossed["entries"],
            "exits": crossed["exits"],
            "occupancy_change": crossed["entries"] - crossed["exits"],
            # Distinct unrecognised faces; enrolled workers are reported
            # apart and never added in.
            "unique_visitors": len(bucket["strangers"]),
            "strangers": len(bucket["strangers"]),
            "workers": len(bucket["named"]),
            "sightings": bucket["sightings"],
        })
    return {"days": days, "daily": out}


# Probing a camera costs ~430ms for ONVIF and ~2s once the video stream is
# opened too (measured on this LAN). None of it changes minute to minute --
# a model number never does, and a serial number cannot -- so a caller
# polling this should get a cached answer rather than making the camera
# answer the same question repeatedly. ?refresh=1 forces a live probe.
CAMERA_CACHE_SECONDS = 60.0

_camera_cache: dict[tuple, tuple[float, dict]] = {}
_camera_lock = threading.Lock()


def camera_details(
    name: str, include_video: bool = True, scan: bool = False, refresh: bool = False
) -> dict:
    """The same payload `./camera_info.sh --json` prints, for one camera.

    Deliberately the same shape, from the same collect(): a caller should not
    have to care which way the answer was fetched. What is added here is the
    slot name, the configured id override, and the resolved IP -- all things
    the shell caller already knew because it did the resolving itself.

    Never raises for an unreachable camera. A camera that is off is a normal
    state of the world, not a server error, and the fields say so.
    """
    key = (name, include_video)
    now = time.monotonic()
    if not refresh:
        with _camera_lock:
            cached = _camera_cache.get(key)
            if cached and now - cached[0] < CAMERA_CACHE_SECONDS:
                return {**cached[1], "cached": True}

    camera = find_camera(name)
    if camera is None:
        raise KeyError(name)

    payload: dict = {
        "camera": camera.name,
        "mac": camera.mac,
        "configured_id": camera.camera_id,
        "ip": None,
        "reachable": False,
        "cached": False,
    }
    ip = locate(camera, scan=scan)
    if ip is None:
        payload["error"] = (
            f"no device with MAC {camera.mac} in the ARP cache"
            + ("" if scan else " -- pass scan=1 to sweep the subnet for it")
        )
    else:
        payload["ip"] = ip
        payload.update(collect(camera.source_url(ip), include_video=include_video))
        payload["reachable"] = payload["onvif"]["available"] or payload["stream"]["available"]
        # The id this camera's sightings are actually filed under: an explicit
        # CAMERA*_ID in .env overrides whatever ONVIF reports, exactly as it
        # does for a live run, so this matches events.db either way.
        payload["camera_id"] = camera.camera_id or payload.get("camera_id")

    with _camera_lock:
        _camera_cache[key] = (now, payload)
    return payload


def cameras(include_video: bool = True, scan: bool = False, refresh: bool = False) -> dict:
    """Every configured camera, in slot order."""
    found = configured_cameras()
    return {
        "count": len(found),
        "cameras": [
            camera_details(c.name, include_video=include_video, scan=scan, refresh=refresh)
            for c in found
        ],
    }


class Handler(BaseHTTPRequestHandler):
    db_path: Path
    known_faces_dir: Path
    faces_dir: Path
    api_key: str

    server_version = "FootfallAPI/1"

    def log_message(self, *args) -> None:  # keep the console clean for the camera output
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, indent=2).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self, query: dict) -> bool:
        supplied = self.headers.get("X-API-Key") or (query.get("key") or [""])[0]
        # compare_digest so a wrong key can't be narrowed down by timing.
        return bool(supplied) and hmac.compare_digest(supplied, self.api_key)

    def _image_url(self, path: str | None) -> str | None:
        if not path:
            return None
        # Includes the key so this can be dropped straight into <img src> --
        # an <img> tag can't send an X-API-Key header, so without this every
        # photo would 401 for a caller doing exactly what the field is for.
        host = self.headers.get("Host") or f"127.0.0.1:{self.server.server_address[1]}"
        return f"http://{host}/v1/image?path={quote(path)}&key={quote(self.api_key)}"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        route = parsed.path.rstrip("/") or "/"

        if route == "/v1/health":
            self._send_json({"status": "ok"})
            return

        if not self._authorised(query):
            self._send_json({"error": "unauthorised", "detail": "pass X-API-Key or ?key="}, 401)
            return

        try:
            if route == "/v1/footfall":
                now = datetime.now()
                start = _parse_time((query.get("from") or [""])[0], now - timedelta(days=1))
                end = _parse_time((query.get("to") or [""])[0], now)
                # A bare "to=2026-09-15" means the whole of that day, not its
                # first instant -- otherwise the obvious from=X&to=X returns
                # nothing and looks broken.
                raw_to = (query.get("to") or [""])[0].strip()
                if len(raw_to) == 10:
                    end = end.replace(hour=23, minute=59, second=59)
                if end < start:
                    raise ValueError("'to' is before 'from'")

                kind = (query.get("type") or ["all"])[0]
                if kind not in ("all", "named", "stranger"):
                    raise ValueError("type must be one of: all, named, stranger")
                page = max(1, int((query.get("page") or [1])[0]))
                page_size = max(1, min(int((query.get("page_size") or [DEFAULT_PAGE_SIZE])[0]), MAX_PAGE_SIZE))

                payload = footfall(
                    self.db_path, start, end, self.known_faces_dir, self.faces_dir, kind, page, page_size
                )
                for visitor in payload["visitors"]:
                    visitor["image_url"] = self._image_url(visitor.pop("image_path"))
                self._send_json(payload)
                return

            if route == "/v1/counts":
                now = datetime.now()
                start = _parse_time((query.get("from") or [""])[0], now - timedelta(days=1))
                end = _parse_time((query.get("to") or [""])[0], now)
                raw_to = (query.get("to") or [""])[0].strip()
                if len(raw_to) == 10:
                    end = end.replace(hour=23, minute=59, second=59)
                if end < start:
                    raise ValueError("'to' is before 'from'")
                camera = (query.get("camera") or [""])[0].strip() or None
                self._send_json(counts(self.db_path, start, end, camera))
                return

            if route == "/v1/attendance":
                # Dates, not times: a row is one person's whole day. Both ends
                # default to today, and `to` is inclusive.
                today = datetime.now().date()
                first = _parse_time((query.get("from") or [""])[0],
                                    datetime.combine(today, datetime.min.time())).date()
                last = _parse_time((query.get("to") or [""])[0],
                                   datetime.combine(first, datetime.min.time())).date()
                if last < first:
                    raise ValueError("'to' is before 'from'")
                self._send_json({
                    "from": first.isoformat(),
                    "to": last.isoformat(),
                    "people": attendance_report(self.db_path, first, last),
                })
                return

            if route == "/v1/conversion":
                days = max(1, min(int((query.get("days") or [14])[0]), 365))
                self._send_json(conversion(self.db_path, days, datetime.now()))
                return

            if route == "/v1/validation":
                truth = GroundTruth(self.db_path)
                try:
                    self._send_json(truth.report())
                finally:
                    truth.close()
                return

            if route == "/v1/daily":
                days = max(1, min(int((query.get("days") or [14])[0]), 365))
                self._send_json(daily(self.db_path, days, datetime.now()))
                return

            if route == "/v1/cameras" or route.startswith("/v1/cameras/"):
                # Opening the video stream is most of the wait (~2s against
                # ~0.4s for ONVIF alone), so a caller that only wants identity
                # can say stream=0 and get the answer in a fraction of the time.
                include_video = (query.get("stream") or ["1"])[0] not in ("0", "false", "no")
                scan = (query.get("scan") or ["0"])[0] in ("1", "true", "yes")
                refresh = (query.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                if route == "/v1/cameras":
                    self._send_json(cameras(include_video, scan, refresh))
                    return
                name = route[len("/v1/cameras/"):]
                try:
                    self._send_json(camera_details(name, include_video, scan, refresh))
                except KeyError:
                    self._send_json({
                        "error": "not_found",
                        "detail": f"no camera {name!r} configured",
                        "configured": [c.name for c in configured_cameras()],
                    }, 404)
                return

            if route == "/v1/image":
                resolved = resolve_image((query.get("path") or [""])[0])
                if resolved is None:
                    self._send_json({"error": "forbidden"}, 403)
                    return
                path, content_type = resolved
                body = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        except ValueError as error:
            self._send_json({"error": "bad_request", "detail": str(error)}, 400)
            return

        self._send_json({"error": "not_found", "routes": [
            "/v1/cameras?stream=1&scan=0&refresh=0",
            "/v1/cameras/{n}",
            "/v1/counts?from=&to=&camera=",
            "/v1/conversion?days=",
            "/v1/validation",
            "/v1/footfall?from=&to=&type=&page=&page_size=",
            "/v1/daily?days=", "/v1/image?path=", "/v1/health",
        ]}, 404)


def main() -> int:
    parser = argparse.ArgumentParser(description="Footfall API for an outside caller.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address (default 127.0.0.1, this machine only). "
                             "0.0.0.0 exposes it to the network -- only do that "
                             "deliberately, and read the note this prints on startup.")
    parser.add_argument("--api-key", default=None,
                        help="the key callers must present. Falls back to the "
                             "FOOTFALL_API_KEY environment variable, then to a "
                             "generated one if neither is set.")
    parser.add_argument("--db", default="data/events.db")
    parser.add_argument("--known-faces", default="known_faces")
    parser.add_argument("--faces-dir", default="data/faces")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No event log at {db_path} yet. Run ./start.sh first so it has something to serve.")
        return 1

    # --api-key wins if given explicitly; otherwise FOOTFALL_API_KEY (typically
    # from .env, see start.sh) so the same key survives a restart without
    # retyping it or leaving it in shell history; otherwise generate one, which
    # is fine for a quick look but changes every run.
    key_source = "explicit --api-key"
    api_key = args.api_key
    if not api_key:
        api_key = os.environ.get("FOOTFALL_API_KEY")
        key_source = "FOOTFALL_API_KEY"
    if not api_key:
        api_key = secrets.token_urlsafe(24)
        key_source = "generated"

    Handler.db_path = db_path
    Handler.known_faces_dir = Path(args.known_faces)
    Handler.faces_dir = Path(args.faces_dir)
    Handler.api_key = api_key

    server = LocalHTTPServer((args.host, args.port), Handler)
    print(f"\nCounts API:   http://{args.host}:{args.port}/v1/counts")
    print(f"Conversion:   http://{args.host}:{args.port}/v1/conversion")
    print(f"Footfall API: http://{args.host}:{args.port}/v1/footfall")
    found = configured_cameras()
    if found:
        print(f"Cameras:      http://{args.host}:{args.port}/v1/cameras"
              f"   ({len(found)} configured: {', '.join(c.name for c in found)})")
    else:
        print("Cameras:      none configured -- set CAMERA_MAC etc. in .env "
              "for /v1/cameras to have anything to report")
    if key_source == "generated":
        print(f"\n  Generated API key: {api_key}")
        print("  This changes every restart. Set FOOTFALL_API_KEY in a .env file\n"
              "  (see .env.example) or pass --api-key to keep the same one.")
    else:
        print(f"\n  API key: from {key_source}")
    print(f"\n  curl -H 'X-API-Key: {api_key}' \\\n"
          f"    'http://127.0.0.1:{args.port}/v1/footfall?from=2026-09-15&to=2026-09-15'")
    if args.host != "127.0.0.1":
        print("\n  Reachable beyond this machine. The responses name the people in\n"
              "  your home and link to their photos -- the key is the only thing\n"
              "  in front of that, and this speaks plain HTTP, so anyone able to\n"
              "  watch the traffic can read both. Put it behind TLS (a reverse\n"
              "  proxy) before it crosses anything you don't control.")
    print("\nCtrl-C to stop.\n")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nAPI stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
