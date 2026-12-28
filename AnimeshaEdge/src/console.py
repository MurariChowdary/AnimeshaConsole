"""The customer-facing app: watch the cameras, act on sightings, configure S2T.

    ./start.sh console

This is process 2 of the three-process edge design -- the capture service
writes the database, this reads it and owns everything a customer changes, and
the sync service forwards it. It talks to the local database and the cameras on
the LAN, and to nothing else; it never reaches S2T itself.

**It loads no models, on purpose.** The capture service already holds ~180 MB of
weights and the cameras' RTSP sessions; a second process doing the same on the
same box would halve the frame rate that the counting chain depends on. So
naming somebody here is a file copy into `known_faces/`, not an embedding --
the gallery picks it up when the capture service next reloads, which is what
the `r` key and a service restart already do.

**Live view reads frames from the capture service, not from the camera.** A
camera has a small number of RTSP sessions to give -- some cheap units, one --
and the capture service is already using one. So the console asks *it* for the
frame it already has, over loopback, and what you see is the annotated picture
the system is actually acting on. Only when no service is running for a camera
does the console open its own sub-stream connection, so a camera can still be
previewed while being set up. See `stream.py` and `PreviewHub`.

Standard library plus OpenCV, same as the rest of the repo -- no web framework,
nothing new in requirements.txt.
"""

from __future__ import annotations

import argparse
import json
import secrets
import shutil
import sqlite3
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from . import evidence as media_store
import urllib.error
import urllib.request
from urllib.parse import parse_qs, unquote, urlparse

import cv2

from .camera import CameraError, ResilientCapture, mask_credentials
from .camera_config import configured_cameras
from .config_store import MASK, PREVIEW_SUBTYPE, Camera, ConfigStore, resolve_host
from .dashboard import avatar_path, resolve_image
from .gallery import IMAGE_SUFFIXES, count_images, next_index, person_dir
from .pipeline import UNKNOWN
from .platform_compat import (
    IS_WINDOWS,
    PORT_IN_USE_ERRNOS,
    LocalHTTPServer,
    also_listen_on_ipv6_loopback,
    port_in_use_hint,
)
from .belt_sessions import BeltSessionAgent
from . import operations
import os
from .relay import RelayAgent
from .runner import Runner
from . import site_api
from .strangers import is_stranger_label

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
PAGE = HERE / "console.html"
# The site app (src/web/): one HTML shell plus its stylesheet and script.
WEB = (HERE / "web").resolve()
STATIC_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
                ".html": "text/html; charset=utf-8"}

BOUNDARY = "frame"
SERVER_BOOT_ID = secrets.token_hex(6)

# A preview stream with nobody watching is a wasted RTSP session on a camera
# that has few to give, so it is torn down this long after the last reader
# disconnects rather than held open for the life of the process.
PREVIEW_IDLE_SECONDS = 20.0
PREVIEW_QUALITY = 75

# Someone logged within this many seconds counts as "here now" on the overview.
PRESENT_WINDOW_SECONDS = 90

REVIEW_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_actions (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    action   TEXT    NOT NULL,
    detail   TEXT,
    ts       TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_review_event ON review_actions(event_id);
"""


# --------------------------------------------------------------------------
# Live preview
# --------------------------------------------------------------------------


class _Preview:
    """One camera's substream, decoded once and fanned out to every viewer."""

    def __init__(self, source: str, recovery_hooks: dict | None = None) -> None:
        self._source = source
        self._hooks = recovery_hooks
        self._condition = threading.Condition()
        self._jpeg: bytes | None = None
        self._error: str | None = None
        self._last_read = time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            capture = ResilientCapture(
                self._source,
                max_attempts=4,
                source_resolver=self._hooks["source_resolver"] if self._hooks else None,
                on_reconnect=self._hooks["on_reconnect"] if self._hooks else None,
                on_failure=self._hooks["on_failure"] if self._hooks else None,
                allow_initial_offline=bool(self._hooks),
            )
        except CameraError as error:
            with self._condition:
                self._error = str(error)
                self._condition.notify_all()
            return
        try:
            while not self._stop.is_set():
                # Nobody has asked for a frame in a while: stop decoding and
                # hand the camera its session back.
                if time.monotonic() - self._last_read > PREVIEW_IDLE_SECONDS:
                    break
                ok, frame = capture.read()
                if not ok or frame is None:
                    continue
                encoded, buffer = cv2.imencode(
                    ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, PREVIEW_QUALITY]
                )
                if not encoded:
                    continue
                with self._condition:
                    self._jpeg = buffer.tobytes()
                    self._condition.notify_all()
        finally:
            capture.release()
            self._stop.set()

    @property
    def finished(self) -> bool:
        return self._stop.is_set()

    @property
    def error(self) -> str | None:
        return self._error

    def frame(self, timeout: float = 5.0) -> bytes | None:
        """The latest frame, waiting briefly for one if none has arrived yet."""
        self._last_read = time.monotonic()
        with self._condition:
            if self._jpeg is None:
                self._condition.wait(timeout=timeout)
            return self._jpeg

    def next_frame(self, timeout: float = 5.0) -> bytes | None:
        self._last_read = time.monotonic()
        with self._condition:
            self._condition.wait(timeout=timeout)
            return self._jpeg

    def close(self) -> None:
        self._stop.set()


class PreviewHub:
    """Where a live frame for a camera comes from, in order of preference.

    **The running capture service first.** It already holds a connection to
    that camera and already has the frame decoded and annotated; asking it
    costs the camera nothing. Opening a second connection here would compete
    with the thing doing the actual work, and on a camera that allows only one
    RTSP session at a time -- which several cheap models do -- it fails
    outright, so the Live tab shows "no signal" for a camera that is working
    perfectly. That was a real failure on this repo's own front-door camera.

    **A direct connection only when nothing is running.** Someone configuring
    a camera needs to see a picture before they start anything, so with no
    service up the hub falls back to its own sub-stream connection, which is
    safe precisely because nothing else is holding one.
    """

    def __init__(self, config: ConfigStore, runner=None) -> None:
        self._config = config
        self._runner = runner
        self._previews: dict[str, _Preview] = {}
        self._lock = threading.Lock()

    def service_stream(self, slot: str) -> str | None:
        """The running capture service's frame endpoint, if there is one."""
        port = None
        if self._runner is not None:
            status = self._runner.status(slot)
            if status.get("running"):
                port = status.get("stream_port")
        if not port:
            # Fallback to test_state.json if Test Mode is running
            try:
                state_file = Path("data/test_state.json")
                if state_file.is_file():
                    data = json.loads(state_file.read_text(encoding="utf-8"))
                    if time.time() - float(data.get("updated", 0)) < 8.0:
                        cam = data.get("camera", "")
                        if not slot or not cam or cam == slot:
                            port = data.get("stream_port")
            except Exception:
                pass
        return f"http://127.0.0.1:{port}/shot.jpg" if port else None

    def is_configured(self, slot: str) -> bool:
        return self._config.camera(slot) is not None

    def close_slot(self, slot: str) -> bool:
        """Close any direct RTSP preview session held for `slot` so a worker can claim the camera."""
        if not slot:
            return False
        closed = False
        with self._lock:
            preview = self._previews.pop(slot, None)
            if preview is not None:
                preview.close()
                closed = True
        if closed:
            time.sleep(0.15)
        return closed

    def get(self, slot: str) -> _Preview | None:
        camera = self._config.camera(slot)
        if camera is None:
            return None
        # Never open a direct RTSP connection if a capture service or test mode is active
        if self.service_stream(slot):
            return None
        if self._runner and self._runner.status(slot).get("running"):
            return None
        from .config_store import build_camera_recovery_hooks
        resolved = resolve_host(camera, scan=False, config_db=self._config.path)
        source = camera.source(PREVIEW_SUBTYPE, host=resolved)
        if source is None:
            return None
        hooks = build_camera_recovery_hooks(slot, config_db=self._config.path, subtype=PREVIEW_SUBTYPE)
        with self._lock:
            preview = self._previews.get(slot)
            if preview is None or preview.finished:
                preview = _Preview(source, recovery_hooks=hooks)
                self._previews[slot] = preview
            return preview

    def close(self) -> None:
        with self._lock:
            for preview in self._previews.values():
                preview.close()
            self._previews.clear()


# --------------------------------------------------------------------------
# Reading the event log
# --------------------------------------------------------------------------


def open_events(path: Path) -> sqlite3.Connection:
    """The event database, in WAL mode so the capture service keeps writing.

    Without this the console's reads take a shared lock that the capture
    service's next INSERT waits on, and a customer leaving the sightings page
    open is enough to stall detection. WAL is a property of the file, so
    setting it here fixes it for every process that opens it afterwards.
    """
    connection = sqlite3.connect(str(path), check_same_thread=False, timeout=10.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(REVIEW_SCHEMA)
    connection.commit()
    return connection


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _image_url(raw: str | None) -> str | None:
    return "/face?path=" + raw if raw else None


def _representative_crops(
    connection: sqlite3.Connection, names: set[str]
) -> dict[str, str]:
    """The newest saved crop for each of `names`, for rows that have none.

    A crop is written only the *first* time a stranger is seen -- strangers.py:
    "a crop is saved only the first time a person appears". Every later sighting
    of `Unknown-NNN` therefore has `image_path` NULL, which is why a review grid
    of a familiar visitor was almost entirely "no crop" tiles. The label is the
    identity, so that earlier crop is a picture of whoever this row is about.

    The newest is preferred over the minting one because it reflects how the
    person looks now -- same lighting, same clothes as the sighting being shown.

    Never call this for plain `Unknown`: nothing links one such row to the next
    (see README, "Counting distinct people"), so borrowing a crop between them
    would put one stranger's face on a different stranger's card.
    """
    if not names:
        return {}
    placeholders = ",".join("?" * len(names))
    rows = connection.execute(
        f"""SELECT name, image_path FROM events
            WHERE name IN ({placeholders})
              AND image_path IS NOT NULL AND image_path <> ''
            ORDER BY ts""",
        tuple(names),
    ).fetchall()
    # Ascending ts, so the last write per name wins: the newest crop.
    return {row["name"]: row["image_path"] for row in rows}


def sightings(
    connection: sqlite3.Connection,
    lock: threading.Lock,
    camera: str = "",
    query: str = "",
    kind: str = "all",
    days: float = 7.0,
    limit: int = 200,
) -> list[dict]:
    """Recent sightings, newest first, filtered the way the UI filters them.

    `kind` narrows to the three groups a customer actually thinks in: people
    the system named, anonymous repeat visitors it gave a number to, and
    sightings it could not place at all. Those map onto the event log's `name`
    column rather than onto a column of their own, which is why the split
    happens here instead of in SQL.
    """
    with lock:
        available = _columns(connection, "events")
        has_candidate = "candidate" in available
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        sql = (
            "SELECT id, ts, camera_id, name, similarity, image_path"
            + (", candidate" if has_candidate else "")
            + " FROM events WHERE ts >= ?"
        )
        params: list = [cutoff]
        if camera:
            sql += " AND camera_id = ?"
            params.append(camera)
        if query:
            sql += " AND name LIKE ?"
            params.append(f"%{query}%")
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))
        rows = connection.execute(sql, params).fetchall()
        acted = {
            row["event_id"]: row["action"]
            for row in connection.execute(
                "SELECT event_id, action FROM review_actions ORDER BY id"
            )
        }

    results = []
    for row in rows:
        name = row["name"]
        stranger = is_stranger_label(name)
        unknown = name == UNKNOWN
        if kind == "named" and (stranger or unknown):
            continue
        if kind == "strangers" and not stranger:
            continue
        if kind == "unknown" and not unknown:
            continue
        results.append({
            "id": row["id"],
            "ts": row["ts"],
            "camera": row["camera_id"],
            "name": name,
            "similarity": round(row["similarity"], 3) if row["similarity"] is not None else None,
            "candidate": row["candidate"] if has_candidate else None,
            "image": _image_url(row["image_path"]),
            "borrowed": False,
            "group": "named" if not (stranger or unknown) else ("stranger" if stranger else "unknown"),
            "reviewed": acted.get(row["id"]),
        })

    # Most cards are a repeat sighting of a stranger already seen, which has no
    # crop of its own. Fill those from the same label's most recent crop rather
    # than showing an empty tile -- a review queue of blank squares is one
    # nobody can act on, which is the whole purpose of this grid.
    wanted = {
        entry["name"] for entry in results
        if not entry["image"] and entry["group"] == "stranger"
    }
    if wanted:
        with lock:
            crops = _representative_crops(connection, wanted)
        for entry in results:
            if not entry["image"]:
                borrowed = crops.get(entry["name"])
                if borrowed:
                    entry["image"] = _image_url(borrowed)
                    entry["borrowed"] = True
    return results


def present(
    connection: sqlite3.Connection,
    lock: threading.Lock,
    known_faces: Path,
    minutes: float = 15.0,
) -> dict:
    """Who has been seen in the last few minutes, one entry per person.

    The raw event stream is the wrong shape for "who is here": the cooldown
    still lets one person standing in a doorway produce an entry every thirty
    seconds, so a busy few minutes is dozens of cards of the same handful of
    faces, and the answer the customer wanted is buried in it. This collapses
    to one row per identity, most recently seen first, which is the question
    the Sightings tab is actually being asked.
    """
    cutoff = (datetime.now() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    with lock:
        has_candidate = "candidate" in _columns(connection, "events")
        rows = connection.execute(
            "SELECT ts, camera_id, name, similarity, image_path"
            + (", candidate" if has_candidate else "")
            + " FROM events WHERE ts >= ? ORDER BY ts",
            (cutoff,),
        ).fetchall()

    people: dict[str, dict] = {}
    for row in rows:
        name = row["name"]
        entry = people.setdefault(name, {
            "name": name, "count": 0, "first": row["ts"], "last": row["ts"],
            "cameras": [], "image": None, "best": -1.0,
            "candidate": row["candidate"] if has_candidate else None,
        })
        entry["count"] += 1
        entry["last"] = row["ts"]
        if row["camera_id"] not in entry["cameras"]:
            entry["cameras"].append(row["camera_id"])
        # Show their best-scoring crop from this window rather than the latest:
        # the last frame before someone walks out of shot is usually the worst
        # one of the visit.
        if row["image_path"] and (row["similarity"] or 0) >= entry["best"]:
            entry["best"] = row["similarity"] or 0
            entry["image"] = _image_url(row["image_path"])

    results = []
    unrecognised = None
    for entry in people.values():
        name = entry["name"]
        entry.pop("best", None)
        if name == UNKNOWN:
            # Not a person. Every face the gallery could not place shares this
            # one label, so collapsing them into a card called "Unknown, 21
            # times" would claim one visitor stood there for fifteen minutes
            # when it was twenty-one different people. It goes out separately,
            # as a count to review rather than somebody who was here.
            unrecognised = {"count": entry["count"], "last": entry["last"],
                            "image": entry["image"], "cameras": entry["cameras"]}
            continue
        stranger = is_stranger_label(name)
        if entry["image"] is None and not stranger:
            entry["image"] = _image_url(avatar_path(name, known_faces))
        entry["group"] = "stranger" if stranger else "named"
        results.append(entry)

    # A stranger whose only crop was saved before this window still needs a
    # face on their card -- see _representative_crops.
    wanted = {
        entry["name"] for entry in results
        if entry["image"] is None and entry["group"] == "stranger"
    }
    if wanted:
        with lock:
            crops = _representative_crops(connection, wanted)
        for entry in results:
            if entry["image"] is None:
                entry["image"] = _image_url(crops.get(entry["name"]))

    results.sort(key=lambda e: e["last"], reverse=True)
    return {"people": results, "unrecognised": unrecognised}


def fragmentation(connection: sqlite3.Connection, lock: threading.Lock, days: float = 7.0) -> list[dict]:
    """Per camera: how often a stranger id is only ever seen once.

    This is the signal that says whether `--body-reid` is worth its cost on a
    given camera, rather than a guess made once at setup. A healthy camera
    sees the same `Unknown-NNN` several times before it stops appearing --
    people linger, walk back and forth, get re-detected a few times. A camera
    where most stranger ids show up exactly once, back to back with a *new*
    id a few seconds later, is minting a fresh identity for the same person
    every time the embedding wobbles: the fragmentation `resolve_or_rejoin`
    (strangers.py) and body re-id exist to fix.

    `ids_per_1x` is the fraction of that camera's distinct stranger ids seen
    on only one sighting. Not proof on its own -- a quiet camera with few
    strangers will look "fragmented" on tiny numbers -- so it's shown next to
    the raw counts and left for a person to read, not used to flip anything
    automatically.
    """
    cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    with lock:
        if "events" not in {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }:
            return []
        rows = connection.execute(
            "SELECT camera_id, name FROM events WHERE ts >= ? AND name LIKE 'Unknown-%'",
            (cutoff,),
        ).fetchall()

    by_camera: dict[str, dict[str, int]] = {}
    for row in rows:
        counts = by_camera.setdefault(row["camera_id"], {})
        counts[row["name"]] = counts.get(row["name"], 0) + 1

    results = []
    for camera_id, counts in sorted(by_camera.items()):
        ids = list(counts.values())
        singles = sum(1 for n in ids if n == 1)
        results.append({
            "camera": camera_id,
            "distinct_ids": len(ids),
            "sightings": sum(ids),
            "sightings_per_id": round(sum(ids) / len(ids), 1) if ids else 0,
            "single_sighting_ids": singles,
            "single_sighting_fraction": round(singles / len(ids), 2) if ids else 0,
        })
    return results


def visitor_tracking_status(config: ConfigStore, events_db_path: Path) -> dict:
    """What the Settings page and the header chip show about unique-visitor counting.

    `today` is a *live, non-destructive* estimate -- distinct strangers first
    seen since today's open time, computed the same way the eventual close
    does but without touching anything. It only becomes the permanent number
    in `daily_visitor_counts` once the configured close time actually passes
    (see daycloser.maybe_close_day, run periodically by the capture service).
    """
    from .daycloser import period_bounds, recent_counts, visitors_so_far

    enabled = config.setting("site.unique_visitor_tracking") == "1"
    open_time = config.setting("site.open_time") or "09:00"
    close_time = config.setting("site.close_time") or "21:00"
    result = {
        "enabled": enabled, "open_time": open_time, "close_time": close_time,
        "today": None, "recent": [],
    }
    if not enabled:
        return result
    now = datetime.now()
    period_start, period_end = period_bounds(open_time, close_time, now)
    events_db = sqlite3.connect(str(events_db_path), timeout=10.0)
    try:
        result["today"] = visitors_so_far(events_db, period_start, min(now, period_end))
    finally:
        events_db.close()
    result["recent"] = recent_counts(events_db_path, limit=14)
    return result


def summary(connection: sqlite3.Connection, lock: threading.Lock) -> dict:
    """The handful of numbers the overview strip shows."""
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    present_since = (datetime.now() - timedelta(seconds=PRESENT_WINDOW_SECONDS)).isoformat(
        timespec="seconds"
    )
    with lock:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        sightings_today = present = 0
        if "events" in tables:
            sightings_today = connection.execute(
                "SELECT COUNT(*) FROM events WHERE ts >= ?",
                (today.isoformat(timespec="seconds"),),
            ).fetchone()[0]
            present = connection.execute(
                "SELECT COUNT(DISTINCT name) FROM events WHERE ts >= ?", (present_since,)
            ).fetchone()[0]
        entries = exits = 0
        if "crossings" in tables:
            row = connection.execute(
                "SELECT "
                "  SUM(CASE WHEN direction = 'in'  THEN 1 ELSE 0 END), "
                "  SUM(CASE WHEN direction = 'out' THEN 1 ELSE 0 END) "
                "FROM crossings WHERE ts >= ?",
                (today.isoformat(timespec="seconds"),),
            ).fetchone()
            entries, exits = row[0] or 0, row[1] or 0
        pending = 0
        if "events" in tables:
            pending = connection.execute(
                "SELECT COUNT(*) FROM events e WHERE e.name = ? AND NOT EXISTS "
                "(SELECT 1 FROM review_actions r WHERE r.event_id = e.id)",
                (UNKNOWN,),
            ).fetchone()[0]
    return {
        "sightings_today": sightings_today,
        "present": present,
        "entries_today": entries,
        "exits_today": exits,
        "to_review": pending,
    }


# --------------------------------------------------------------------------
# The enrolled gallery, as the app sees it
# --------------------------------------------------------------------------


def people(known_faces: Path) -> list[dict]:
    """Everyone enrolled, with a sample count and one face to show."""
    if not known_faces.is_dir():
        return []
    entries = []
    for folder in sorted(p for p in known_faces.iterdir() if p.is_dir()):
        images = sorted(p for p in folder.glob("*") if p.suffix.lower() in IMAGE_SUFFIXES)
        if not images:
            continue
        try:
            relative = str(images[0].resolve().relative_to(PROJECT))
        except ValueError:
            relative = None
        entries.append({
            "name": folder.name,
            "samples": count_images(folder),
            "image": _image_url(relative),
        })
    return entries


def enrol_from_event(image_path: str, name: str, known_faces: Path) -> str:
    """Copy a saved sighting crop into somebody's folder.

    The crop the event log kept is already padded by `crop_face`, which is the
    shape enrolment wants, so this copies rather than re-detecting -- which is
    what keeps this process free of models entirely.
    """
    resolved = resolve_image(image_path)
    if resolved is None:
        raise ValueError("that sighting has no usable image")
    source, _ = resolved
    folder = person_dir(known_faces, name)
    destination = folder / f"{next_index(folder):03d}.jpg"
    destination.write_bytes(media_store.read(source))
    # `known_faces` may be a relative path from the command line, so resolve
    # before relativising -- otherwise the copy succeeds and only the reply
    # blows up, which reads to the customer as a failure that already happened.
    try:
        return str(destination.resolve().relative_to(PROJECT))
    except ValueError:
        return str(destination)


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------


def probe_camera(camera: Camera, scan: bool = False) -> dict:
    """Try to open a camera and report what came back, never raising."""
    from .camera import _probe_rtsp_auth_failed
    from .discovery_manager import get_discovery_manager

    mgr = get_discovery_manager()
    res = mgr.resolve_camera(
        slot=camera.slot,
        mac=camera.mac,
        fixed_host=camera.host,
        previous_ip=(camera.connection_state or {}).get("resolved_ip"),
        scan=scan,
        force_refresh=scan,
        manual_rediscover=scan,
        expected_serial=camera.onvif_serial,
    )
    host = res.ip
    source = camera.source(host=host) if host else None
    if source is None:
        return {
            "ok": False,
            "status": res.status,
            "error": res.error or f"MAC {camera.mac} not found on network — click Rediscover Camera to scan.",
        }
    started = time.perf_counter()
    try:
        capture = ResilientCapture(source, max_attempts=1)
    except CameraError as error:
        auth_bad = _probe_rtsp_auth_failed(source)
        return {
            "ok": False,
            "status": "Authentication Failed" if auth_bad else "Stream Unavailable",
            "host": host,
            "error": "Authentication failed: check username and password" if auth_bad else mask_credentials(str(error)),
            "source": mask_credentials(source),
        }
    try:
        ok, frame = capture.read()
        if not ok or frame is None:
            return {
                "ok": False,
                "status": "Stream Unavailable",
                "host": host,
                "error": "opened, but no frame arrived",
                "source": mask_credentials(source),
            }
        height, width = frame.shape[:2]
        return {
            "ok": True,
            "status": "Connected",
            "width": width,
            "height": height,
            "took_ms": round((time.perf_counter() - started) * 1000),
            "host": host,
            "source": mask_credentials(source),
        }
    finally:
        capture.release()


def camera_payload(camera: Camera) -> dict:
    """as_dict() plus current resolved IP & safe non-secret connection telemetry."""
    resolved = resolve_host(camera) or ""
    conn = dict(camera.connection_state or {})
    if not resolved and conn.get("resolved_ip") and conn.get("status") in ("Offline", "Discovering", "Reconnecting", "Identity Mismatch", "Authentication Failed", "Stream Unavailable"):
        pass
    elif resolved:
        conn.setdefault("resolved_ip", resolved)
    return {
        **camera.as_dict(),
        "resolved_ip": resolved,
        "connection_mode": "fixed" if (camera.host and camera.host.strip()) else "mac_auto",
        "connection_status": conn.get("status") or ("Connected" if resolved else "Offline"),
        "connection_state": conn,
    }


def camera_payload_with_status(camera: Camera, runner: Runner) -> dict:
    return {**camera_payload(camera), "service": runner.status(camera.slot)}


def import_from_env() -> list[dict]:
    """The CAMERA*_ blocks in .env, shaped like the console's own payloads.

    Existing installs configured the cameras once already, in the file the
    shell entry points read. Retyping a MAC and a password into a web form to
    get back to where they were is not onboarding, it is an invitation to typo
    a credential, so the app offers to read them across.
    """
    payloads = []
    for camera in configured_cameras():
        slot = camera.camera_id or f"camera{camera.slot or '1'}"
        # .env stores the password already percent-encoded, because
        # `camera_config.source_url()` drops it into the URL verbatim -- that is
        # what `.env.example`'s "URL-encode it (@ -> %40)" note is about. This
        # store keeps the real password and encodes when it builds a URL, so
        # importing without decoding first turns every % into %25 and the
        # camera answers 401.
        password = unquote(camera.password or "")
        payloads.append({
            "slot": slot,
            "label": slot.replace("-", " ").title(),
            "role": "face",
            "scheme": camera.scheme,
            "mac": camera.mac,
            "host": "",
            "port": 554,
            "username": camera.username,
            "secret": password,
            "path": camera.rtsp_path,
            "enabled": True,
        })
    return payloads


def build_handler(state: dict):
    config: ConfigStore = state["config"]
    events: sqlite3.Connection = state["events"]
    lock: threading.Lock = state["lock"]
    hub: PreviewHub = state["hub"]
    known_faces: Path = state["known_faces"]
    events_path: Path = state["events_path"]
    runner: Runner = state["runner"]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:  # the camera output owns the console
            pass

        # -- plumbing ----------------------------------------------------

        def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload, status: int = 200) -> None:
            self._send(json.dumps(payload).encode(), "application/json; charset=utf-8", status)

        def _fail(self, message: str, status: int = 400) -> None:
            self._json({"error": message}, status)

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                return json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return {}

        # -- GET ---------------------------------------------------------

        def _gate(self, route: str) -> bool:
            """False (and a 401 sent) when a console password is set and this is not signed in."""
            if site_api.is_allowed(self, route, state):
                return True
            self._fail("sign in to the console first", 401)
            return False

        def _serve_static(self, route: str) -> None:
            name = route[len("/static/"):]
            path = (WEB / name).resolve()
            if not path.is_relative_to(WEB) or not path.is_file():
                self._fail("not found", 404)
                return
            kind = STATIC_TYPES.get(path.suffix.lower(), "application/octet-stream")
            self._send(path.read_bytes(), kind)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            route = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)
            one = lambda key, default="": (query.get(key) or [default])[0]

            try:
                if route != "/operations" and not self._gate(route):
                    return
                if route == "/":
                    self._send((WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
                elif route == "/operations":
                    self._send(operations.PAGE.read_bytes(), "text/html; charset=utf-8")
                elif route in ("/operations/summary","/operations/export","/operations/photo"):
                    self._send(*operations.content(state,route[11:],one,"admin"))
                elif route.startswith("/static/"):
                    self._serve_static(route)
                elif route == "/classic":
                    # The previous single-page console, kept while the site app
                    # settles in: every review action it offers still works.
                    self._send(PAGE.read_bytes(), "text/html; charset=utf-8")
                elif site_api.handle_get(self, route, one, state):
                    pass
                elif route == "/api/bootstrap":
                    self._json({
                        "summary": summary(events, lock),
                        "cameras": [camera_payload_with_status(c, runner) for c in config.cameras()],
                        "people": people(known_faces),
                        "settings": config.settings(),
                        "site": config.setting("site.name"),
                        "visitor_tracking": visitor_tracking_status(config, events_path),
                    })
                elif route == "/api/visitor-tracking":
                    self._json(visitor_tracking_status(config, events_path))
                elif route == "/api/events":
                    self._json({"events": sightings(
                        events, lock,
                        camera=one("camera"),
                        query=one("q"),
                        kind=one("kind", "all"),
                        days=float(one("days", "7") or 7),
                        limit=int(one("limit", "200") or 200),
                    )})
                elif route == "/api/present":
                    self._json(present(
                        events, lock, known_faces,
                        minutes=float(one("minutes", "15") or 15),
                    ))
                elif route == "/api/services":
                    self._json({"services": {
                        c.slot: runner.status(c.slot) for c in config.cameras()
                    }})
                elif route == "/api/s2t/status":
                    status = runner.sync_status()
                    if not status.get("running"):
                        status["tail"] = runner.sync_tail(15)
                    self._json(status)
                elif route == "/api/fragmentation":
                    self._json({"cameras": fragmentation(
                        events, lock, days=float(one("days", "7") or 7)
                    )})
                elif route == "/api/log":
                    self._json({"tail": runner.tail(one("slot"), int(one("lines", "40")))})
                elif route == "/api/summary":
                    self._json(summary(events, lock))
                elif route == "/api/people":
                    self._json({"people": people(known_faces)})
                elif route == "/api/cameras":
                    self._json({
                        "cameras": [camera_payload_with_status(c, runner) for c in config.cameras()],
                        "console_id": SERVER_BOOT_ID,
                    })
                elif route == "/api/settings":
                    self._json({"settings": config.settings()})
                elif route == "/face":
                    self._serve_image(one("path"))
                elif route == "/snapshot":
                    raw_req = one("raw") in ("1", "true", "yes")
                    self._serve_snapshot(one("slot"), raw=raw_req)
                elif route == "/live":
                    self._serve_mjpeg(one("slot"))
                else:
                    self._fail("not found", 404)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception as error:  # a broken page beats a dead server
                try:
                    self._fail(str(error), 500)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        def _serve_image(self, raw: str) -> None:
            resolved = resolve_image(raw)
            if resolved is None:
                self._fail("no such image", 404)
                return
            path, content_type = resolved
            self._send(media_store.read(path), content_type)

        def _service_frame(self, slot: str, raw: bool = False) -> bytes | None:
            """The running capture service's current frame, or None."""
            url = hub.service_stream(slot)
            if not url:
                return None
            if raw:
                url = url + ("&raw=1" if "?" in url else "?raw=1")
            try:
                with urllib.request.urlopen(url, timeout=6.0) as reply:
                    return reply.read()
            except (urllib.error.URLError, OSError, TimeoutError):
                # The service may be mid-restart, or between frames after an
                # idle spell. Falling through to a direct connection is wrong
                # here -- that is the very session the camera may not have --
                # so the caller reports no frame and the next poll retries.
                return None

        def _serve_snapshot(self, slot: str, raw: bool = False) -> None:
            # A running service is the only source we will use for that
            # camera. During config save / restart, the worker needs several
            # seconds to load models and connect RTSP before its first frame
            # arrives, so poll up to 18s before returning 503.
            def _service_active() -> bool:
                if hub.service_stream(slot):
                    return True
                return bool(runner and runner.status(slot).get("running"))

            if _service_active():
                frame = None
                deadline = time.monotonic() + 18.0
                while time.monotonic() < deadline:
                    frame = self._service_frame(slot, raw=raw)
                    if frame is not None:
                        break
                    if not _service_active():
                        break
                    time.sleep(0.4)
                if frame is None:
                    self._fail("the capture service has no frame yet", 503)
                    return
                self._send(frame, "image/jpeg")
                return
            preview = hub.get(slot)
            if preview is None:
                if hub.is_configured(slot):
                    self._fail("camera is offline -- no frame available right now", 503)
                else:
                    self._fail("unknown or unconfigured camera", 404)
                return
            frame = preview.frame()
            if frame is None:
                self._fail(preview.error or "no frame from that camera", 503)
                return
            self._send(frame, "image/jpeg")

        def _serve_mjpeg(self, slot: str) -> None:
            # If the capture service is active or warming up, wait briefly for it
            for _ in range(10):
                if hub.service_stream(slot):
                    self._serve_mjpeg_from_service(slot)
                    return
                st = runner.status(slot) if runner else {}
                if not st.get("running"):
                    if hub.service_stream(slot):
                        self._serve_mjpeg_from_service(slot)
                        return
                    break
                time.sleep(0.4)

            if hub.service_stream(slot):
                self._serve_mjpeg_from_service(slot)
                return

            preview = hub.get(slot)
            if preview is None:
                if hub.is_configured(slot):
                    self._fail("camera is offline -- no frame available right now", 503)
                else:
                    self._fail("unknown or unconfigured camera", 404)
                return
            first = preview.frame()
            if first is None:
                self._fail(preview.error or "no frame from that camera", 503)
                return
            try:
                self.send_response(200)
                self.send_header(
                    "Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}"
                )
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                frame = first
                while not preview.finished:
                    self.wfile.write(f"--{BOUNDARY}\r\n".encode())
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(f"Content-Length: {len(frame)}\r\n\r\n".encode())
                    self.wfile.write(frame)
                    self.wfile.write(b"\r\n")
                    nxt = preview.next_frame()
                    if nxt is None:
                        break
                    frame = nxt
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            self.close_connection = True

        def _serve_mjpeg_from_service(self, slot: str) -> None:
            """Re-frame the capture service's stills as multipart for a browser.

            Polling its single-shot endpoint rather than proxying its own
            MJPEG keeps one code path for "where does a frame come from", and
            the console is on the same machine so the extra hop is loopback.
            """
            first = None
            # Allow up to 20 seconds for capture service to warm up and produce its first frame
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                first = self._service_frame(slot)
                if first is not None:
                    break
                status = runner.status(slot) if runner else {}
                if not status.get("running") and not hub.service_stream(slot):
                    break
                time.sleep(0.4)

            if first is None:
                self._fail("the capture service has no frame yet", 503)
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                frame = first
                misses = 0
                while misses < 80:
                    if frame is not None:
                        self.wfile.write(f"--{BOUNDARY}\r\n".encode())
                        self.wfile.write(b"Content-Type: image/jpeg\r\n")
                        self.wfile.write(f"Content-Length: {len(frame)}\r\n\r\n".encode())
                        self.wfile.write(frame)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                        misses = 0
                    else:
                        misses += 1
                    time.sleep(0.15)
                    frame = self._service_frame(slot)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            self.close_connection = True

        # -- POST --------------------------------------------------------

        def do_POST(self) -> None:
            route = urlparse(self.path).path.rstrip("/") or "/"
            if not self._gate(route):
                return
            if route in ("/api/deliveries/upload_video", "/api/benchmark/videos/upload"):
                site_api.handle_video_upload(self, route, state)
                return
            payload = self._body()
            try:
                if route in ("/operations/begin","/operations/finish","/operations/rename","/operations/stop-video"):
                    import ipaddress as _ipaddr
                    authority = self.headers.get("Host","")
                    host_part = authority.split(":")[0].strip("[]").lower()
                    origin = self.headers.get("Origin","")
                    host_ok = host_part in ("127.0.0.1", "localhost")
                    if not host_ok and host_part:
                        try:
                            ip_obj = _ipaddr.ip_address(host_part)
                            host_ok = ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
                        except ValueError:
                            host_ok = "." not in host_part or host_part.endswith(".local")
                    if (self.headers.get("X-Operations") != "1" or
                        not host_ok or
                        origin not in (f"http://{authority}", f"https://{authority}")):
                        self._fail("Local/LAN dashboard required",403)
                        return
                    try:
                        op_act = route.rsplit("/",1)[1]
                        if op_act == "stop-video":
                            self._json(operations.stop_video(payload.get("job_id")))
                        elif op_act == "rename":
                            self._json(operations.rename_delivery(state, payload.get("slot",""),
                                payload.get("id"),payload.get("ref"),payload.get("name")))
                        elif op_act == "begin":
                            self._json(operations.delivery_action(
                                state,
                                payload.get("slot",""),
                                "begin",
                                name=operations.delivery_name(payload.get("slot",""), payload.get("name") or payload.get("ref","")),
                                expected_bags=payload.get("expected_bags", payload.get("expected")),
                            ))
                        else:
                            self._json(operations.delivery_action(
                                state, payload.get("slot",""), "finish", payload.get("ref","")
                            ))
                    except ValueError as exc:
                        self._fail(str(exc),409)
                elif site_api.handle_post(self, route, payload, state):
                    pass
                elif route == "/api/cameras":
                    editing = payload.get("editing") or None
                    camera = config.save_camera(payload, slot=editing)
                    # A running service read its role, line and address when it
                    # started; without a restart an edit would look saved and
                    # change nothing until someone thought to press Stop/Start.
                    # The old slot is the one running if this edit renamed it.
                    previous = editing or camera.slot
                    hub.close_slot(previous)
                    if camera.slot != previous:
                        hub.close_slot(camera.slot)
                    if runner.status(previous).get("running"):
                        runner.stop(previous)
                        runner.start(camera.slot, camera.role, camera.body_reid)
                    self._json({"camera": camera_payload_with_status(camera, runner)})
                elif route == "/api/cameras/delete":
                    hub.close_slot(payload.get("slot", ""))
                    if not config.delete_camera(payload.get("slot", "")):
                        self._fail("no such camera", 404)
                        return
                    self._json({"deleted": payload.get("slot")})
                elif route == "/api/cameras/test":
                    self._test_camera(payload)
                elif route == "/api/cameras/start":
                    slot = payload.get("slot", "")
                    camera = config.camera(slot)
                    if camera is None:
                        self._fail("no such camera", 404)
                        return
                    hub.close_slot(slot)
                    self._json(runner.start(slot, camera.role, camera.body_reid))
                elif route == "/api/cameras/stop":
                    self._json(runner.stop(payload.get("slot", "")))
                elif route == "/api/s2t/start":
                    self._json(runner.start_sync())
                elif route == "/api/s2t/stop":
                    self._json(runner.stop_sync())
                elif route == "/api/cameras/resolve":
                    self._resolve_camera(payload)
                elif route == "/api/cameras/import-env":
                    found = import_from_env()
                    for entry in found:
                        config.save_camera(entry)
                    self._json({"imported": [entry["slot"] for entry in found]})
                elif route == "/api/settings":
                    was_enabled = config.setting("s2t.enabled") == "1"
                    config.save_settings(payload.get("settings") or {})
                    # "Sync crossings to Stock2Track" is a switch, so make it
                    # one: ticking it starts the agent and unticking stops it,
                    # instead of a saved setting nobody acts on. Only on a
                    # change -- saving some other setting must not undo a
                    # Start/Stop pressed by hand on the same card.
                    now_enabled = config.setting("s2t.enabled") == "1"
                    if now_enabled and not was_enabled:
                        runner.start_sync()
                    elif was_enabled and not now_enabled:
                        runner.stop_sync()
                    self._json({"settings": config.settings()})
                elif route == "/api/events/name":
                    self._name_event(payload)
                elif route == "/api/events/reject":
                    self._review(payload, "rejected")
                elif route == "/api/events/dismiss":
                    self._review(payload, "dismissed")
                elif route == "/api/people/delete":
                    self._delete_person(payload)
                else:
                    self._fail("not found", 404)
            except ValueError as error:
                self._fail(str(error))
            except BrokenPipeError:
                pass
            except Exception as error:
                self._fail(str(error), 500)

        def _test_camera(self, payload: dict) -> None:
            slot = payload.get("slot", "")
            stored = config.camera(slot)
            # Test what is on screen, not what was last saved, so the customer
            # can fix a password and check it without committing it first.
            secret = payload.get("secret")
            if secret == MASK or secret is None:
                secret = stored.secret if stored else None
            candidate = Camera(
                slot=slot or "probe",
                label=payload.get("label") or slot or "probe",
                role=payload.get("role") or "face",
                scheme=payload.get("scheme") or "rtsps",
                mac=(payload.get("mac") or "").strip() or None,
                host=(payload.get("host") or "").strip() or None,
                port=int(payload.get("port") or 554),
                username=(payload.get("username") or "").strip() or None,
                secret=secret,
                path=payload.get("path") or Camera.path,
            )
            self._json(probe_camera(candidate, scan=bool(payload.get("scan"))))

        def _resolve_camera(self, payload: dict) -> None:
            """Where is this MAC right now? Sweeps the subnet if asked to."""
            candidate = Camera(
                slot=payload.get("slot") or "probe",
                label=payload.get("label") or "probe",
                mac=(payload.get("mac") or "").strip() or None,
                host=(payload.get("host") or "").strip() or None,
            )
            if not candidate.mac and not candidate.host:
                raise ValueError("enter a MAC address to look up")
            found = resolve_host(
                candidate,
                scan=bool(payload.get("scan")),
                force_refresh=bool(payload.get("scan")),
                manual_rediscover=bool(payload.get("scan")),
                config_db=config.path,
            )
            self._json({"ip": found or "", "mac": candidate.mac or ""})

        def _event_row(self, event_id: int) -> sqlite3.Row | None:
            with lock:
                return events.execute(
                    "SELECT id, name, image_path FROM events WHERE id = ?", (event_id,)
                ).fetchone()

        def _name_event(self, payload: dict) -> None:
            event_id = int(payload.get("id") or 0)
            name = (payload.get("name") or "").strip()
            if not name:
                raise ValueError("a name is required")
            row = self._event_row(event_id)
            if row is None:
                self._fail("no such sighting", 404)
                return
            source = row["image_path"]
            if not source and is_stranger_label(row["name"]):
                # A repeat sighting has no crop of its own, but the grid showed
                # this label's stored crop -- name from that same image, so the
                # button works on every card that displays a face.
                with lock:
                    source = _representative_crops(events, {row["name"]}).get(row["name"])
            if not source:
                raise ValueError(
                    "there is no saved crop for that sighting to enrol from"
                )
            saved = enrol_from_event(source, name, known_faces)
            self._record(event_id, "named", name)
            merged_restarted = []
            if is_stranger_label(row["name"]):
                try:
                    m_res = site_api.merge_visitors(state, {"sources": [row["name"]], "target": name})
                    merged_restarted = m_res.get("restarted") or []
                except Exception:
                    pass
            else:
                try:
                    merged_restarted = site_api._restart_face_cameras(state, f"{name} named")
                except Exception:
                    pass
            self._json({
                "named": name,
                "saved": saved,
                "restarted": merged_restarted,
                "note": "live cameras updated" if merged_restarted else "takes effect when the capture service reloads its gallery",
            })

        def _review(self, payload: dict, action: str) -> None:
            event_id = int(payload.get("id") or 0)
            if self._event_row(event_id) is None:
                self._fail("no such sighting", 404)
                return
            self._record(event_id, action, payload.get("note"))
            self._json({"id": event_id, "action": action})

        def _record(self, event_id: int, action: str, detail: str | None) -> None:
            with lock:
                events.execute(
                    "INSERT INTO review_actions (event_id, action, detail, ts) "
                    "VALUES (?, ?, ?, ?)",
                    (event_id, action, detail,
                     datetime.now().isoformat(timespec="seconds")),
                )
                events.commit()

        def _delete_person(self, payload: dict) -> None:
            name = (payload.get("name") or "").strip()
            root = known_faces.resolve()
            folder = (root / name).resolve()
            # This deletes a directory tree from a name a browser supplied, so
            # the check has to be that the target is a *direct child* of the
            # gallery -- not merely inside it. `is_relative_to` is the obvious
            # test and the wrong one: a path is relative to itself, so a name
            # of "../known_faces" resolves back to the gallery root, passes,
            # and takes every enrolled person with it.
            if not name or folder == root or folder.parent != root or not folder.is_dir():
                self._fail("no such person", 404)
                return
            shutil.rmtree(folder)
            self._json({"deleted": name})

    return Handler


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="The customer app: live view, sighting review, and configuration."
    )
    parser.add_argument("--db", default="data/events.db", help="event database to read")
    parser.add_argument("--config-db", default="data/config.db",
                        help="where cameras and S2T settings are stored")
    parser.add_argument("--known-faces", default="known_faces",
                        help="the enrolled gallery this app edits")
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address -- 0.0.0.0 to reach it from another device on the LAN")
    parser.add_argument("--port", type=int, default=8800)
    parser.add_argument("--no-open", action="store_true", help="do not open a browser")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"No event database at {db_path} yet -- start the capture service first.")
        print("The app will still run; the sightings page will simply be empty.")
        db_path.parent.mkdir(parents=True, exist_ok=True)

    config = ConfigStore(args.config_db)
    runner = Runner(args.config_db, events_db=db_path)
    state = {
        "config": config,
        "events": open_events(db_path),
        "events_path": db_path,
        "lock": threading.Lock(),
        "hub": PreviewHub(config, runner),
        "known_faces": Path(args.known_faces),
        "runner": runner,
        "sessions": site_api.Sessions(),
        "discovery": site_api.Discovery(),
        "activity": site_api.Activity(),
        "relay_token": secrets.token_urlsafe(32),
        "bind_host": args.host,
        "bind_port": args.port,
    }

    try:
        server = LocalHTTPServer((args.host, args.port), build_handler(state))
    except OSError as error:
        # Almost always a console already running, which is a thing somebody
        # does by accident and should not be answered with a stack trace.
        # Note what is NOT affected: the capture services are detached, so an
        # already-running console holding the port means cameras are still
        # recording -- nothing is down, there is just nowhere new to bind.
        if error.errno not in PORT_IN_USE_ERRNOS and getattr(error, "winerror", None) not in PORT_IN_USE_ERRNOS:
            raise
        launcher = r".\start.ps1" if IS_WINDOWS else "./start.sh"
        print(f"Port {args.port} is already in use -- most likely a console is "
              f"already running.")
        print(f"  Open the one that is running:  http://localhost:{args.port}/")
        print(f"  Or find it:                    {port_in_use_hint(args.port)}")
        print(f"  Or use another port:           {launcher} console --port {args.port + 1}")
        print("\nAny cameras already started keep running either way -- they are "
              "separate processes, not children of this one.")
        state["hub"].close()
        state["events"].close()
        config.close()
        return 1
    server.daemon_threads = True
    # localhost resolves to ::1 first; see platform_compat for the 2-second stall this avoids.
    server6 = also_listen_on_ipv6_loopback(args.host, args.port, server.RequestHandlerClass)
    url = f"http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}/"

    # The edge PC reboots (power cut, Windows update) and the console comes back
    # from its logon task (start.ps1 autostart). The cameras that were running
    # come back with it -- see Runner.resume -- and so does sync if the site had
    # it switched on, rather than both waiting for someone to press Start.
    resumed = runner.resume(config.cameras())
    if resumed:
        print(f"Resumed after restart: {', '.join(resumed)}")
        state["activity"].add(f"resumed after restart: {', '.join(resumed)}", "camera")
    # Cameras with an operating schedule are started and stopped by this thread;
    # a first pass now, so a camera due on at boot does not wait half a minute.
    for action in runner.apply_schedules(config.cameras()):
        state["activity"].add(action, "schedule")
    stop_scheduler = threading.Event()
    if os.environ.get("SANGAM_HOME"):
        operations.launch(state,stop_scheduler)
    threading.Thread(target=site_api.scheduler_loop, args=(state, stop_scheduler),
                     daemon=True).start()
    # Remote access through the hosted console: idle until switched on in
    # Settings, and it re-reads the settings, so no restart is needed either way.
    local = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    state["relay"] = RelayAgent(config, f"http://{local}:{args.port}", state["relay_token"])
    state["relay"].start()
    # Conveyor sessions from Stock2Track: idle unless switched on in Settings.
    state["belt_sessions"] = BeltSessionAgent(config, runner, state["activity"])
    state["belt_sessions"].start()
    if config.setting("s2t.enabled") == "1":
        sync = runner.start_sync()
        if sync.get("started") or sync.get("already"):
            print("Stock2Track sync agent is running.")
        else:
            print(f"Stock2Track sync agent did not start: {sync.get('error', 'unknown reason')}")

    print(f"Console on {url}")
    if args.host == "0.0.0.0":
        print("Bound to every interface -- anyone on this network can reach it, "
              "and it has no login. Keep it to 127.0.0.1 unless that is intended.")
    if not config.cameras():
        print("No cameras configured yet -- add one on the Settings tab.")
    if not args.no_open:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping the console. Any capture services it started keep running --")
        print("stop them from the Live tab, or start the console again to see them.")
    finally:
        stop_scheduler.set()
        state["relay"].stop()
        state["belt_sessions"].stop()
        if server6 is not None:
            server6.shutdown()
        state["hub"].close()
        state["events"].close()
        config.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
