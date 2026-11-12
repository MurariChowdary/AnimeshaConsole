"""The console's JSON API for the site app: discovery, insights, items, schedules, login.

console.py serves the camera plumbing (live frames, the capture services,
sightings review); this module serves everything the operator configures and
reads in the site app (src/web/) on top of it. It reads the same databases the
capture services write, and changes only configuration and item tags.

  Discovery   GET  /api/discover            find every camera on this network (background job)
              POST /api/discover            start a new scan
              POST /api/cameras/connect     try a login: verdict, stream URL, a test picture
              POST /api/cameras/line        the counting line drawn on the picture
              POST /api/cameras/schedule    when the camera runs
  Insights    GET  /api/insights/overview   today at a glance: people, faces, items, cameras, sync
              GET  /api/insights/footfall   in/out per day and per hour
              GET  /api/insights/faces      every distinct face seen, with its best picture
  Items       GET  /api/items/groups        item types the belt has learnt, with their tags
              POST /api/items/tag           tag (name) an item type
              POST /api/items/merge         fold one item type into another
              POST /api/items/read-text     read the label printed on an item type (OCR)
              GET  /api/items/recent        the last items counted, with pictures
              GET  /api/items/report        tag-wise in/out/net, by day or by delivery (?format=csv)
              GET  /api/items/deliveries    deliveries against what they were expected to contain
              POST /api/items/delivery      set the delivery a belt camera counts into
  Stock2Track GET  /api/s2t/test            can this PC reach Stock2Track with its key?
  Activity    GET  /api/activity            what the console itself did (schedules, restarts)
  Remote      GET  /api/relay/status        is the hosted console (relay.py) connected?
  Conveyor    GET  /api/belt-sessions/status  Stock2Track conveyor sessions (belt_sessions.py)
  Login       GET  /api/auth/state, POST /api/auth/login, /api/auth/logout, /api/auth/password

**Passwords.** A camera password typed into "connect" is used for that one
test and never stored or logged here -- it is saved only when the operator
saves the camera, through the existing camera form. The console's own password
is stored as a salted PBKDF2 hash, never in the clear.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path

from .config_store import ConfigStore, parse_line, parse_schedule, schedule_allows
from .strangers import is_stranger_label

PROJECT = Path(__file__).resolve().parent.parent
MEDIA_ROOTS = ("known_faces", "data/faces", "data/belt_items", "data/probe", "data/snapshots")
MEDIA_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}

SESSION_COOKIE = "animesha_session"
SESSION_HOURS = 12
PBKDF2_ROUNDS = 200_000

# Routes that work without a login: the app shell itself (it shows the login
# screen) and the login endpoints. Everything that shows data -- including
# every picture, which can be a face -- needs a session once a password is set.
PUBLIC_ROUTES = {"/", "/api/auth/state", "/api/auth/login"}
PUBLIC_PREFIXES = ("/static/",)


# -- console password ------------------------------------------------------------

def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual.hex(), digest)


class Sessions:
    """In-memory login sessions. A console restart signs everyone out, which is fine."""

    def __init__(self) -> None:
        self._tokens: dict[str, float] = {}
        self._lock = threading.Lock()

    def create(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[token] = time.time() + SESSION_HOURS * 3600
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        with self._lock:
            expiry = self._tokens.get(token)
            if expiry is None:
                return False
            if expiry < time.time():
                self._tokens.pop(token, None)
                return False
            return True

    def drop(self, token: str | None) -> None:
        with self._lock:
            self._tokens.pop(token or "", None)

    def clear(self) -> None:
        with self._lock:
            self._tokens.clear()


def session_token(handler) -> str | None:
    for part in (handler.headers.get("Cookie") or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == SESSION_COOKIE:
            return value
    return None


def relayed(handler, state: dict) -> bool:
    """A request the remote-access agent (relay.py) forwarded from the hosted console.

    The hosted console has already signed the person in. The token lives only in
    this process's memory, and the request must come from this machine.
    """
    from .relay import RELAY_HEADER

    token, offered = state.get("relay_token"), handler.headers.get(RELAY_HEADER)
    if not token or not offered or not hmac.compare_digest(token, offered):
        return False
    return handler.client_address[0] in ("127.0.0.1", "::1", handler.server.server_address[0])


def is_allowed(handler, route: str, state: dict) -> bool:
    """Whether this request may proceed: no password set, a public route, a session, or the relay."""
    if relayed(handler, state):
        return not route.startswith("/api/auth/")
    stored = state["config"].setting("console.password")
    if not stored:
        return True
    if route in PUBLIC_ROUTES or route.startswith(PUBLIC_PREFIXES):
        return True
    return state["sessions"].valid(session_token(handler))


# -- activity log ------------------------------------------------------------------

class Activity:
    """The last few hundred things the console itself did, for the Activity panel."""

    def __init__(self, size: int = 300) -> None:
        self._items: deque = deque(maxlen=size)
        self._lock = threading.Lock()

    def add(self, text: str, kind: str = "info") -> None:
        with self._lock:
            self._items.appendleft({"ts": datetime.now().isoformat(timespec="seconds"),
                                    "text": text, "kind": kind})

    def recent(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return list(self._items)[:limit]


def scheduler_loop(state: dict, stop: threading.Event, interval: float = 30.0) -> None:
    """Keep scheduled cameras running in their hours; see Runner.apply_schedules.

    Also follows the Stock2Track switch when something other than this console
    flips it -- Animesha Manager writes settings straight to config.db. Only a
    *change* of the switch acts, so a sync started or stopped by hand stays so.
    """
    sync_switch = state["config"].setting("s2t.enabled")
    while not stop.wait(interval):
        try:
            for action in state["runner"].apply_schedules(state["config"].cameras()):
                state["activity"].add(action, "schedule")
            now = state["config"].setting("s2t.enabled")
            if now != sync_switch:
                if now == "1":
                    state["runner"].start_sync()
                    state["activity"].add("Stock2Track sync switched on in settings", "sync")
                else:
                    state["runner"].stop_sync()
                    state["activity"].add("Stock2Track sync switched off in settings", "sync")
                sync_switch = now
        except Exception as error:  # the scheduler must outlive any one bad pass
            state["activity"].add(f"scheduler error: {error}", "error")


# -- discovery -----------------------------------------------------------------------

class Discovery:
    """One network scan at a time, in the background; the page polls for the result."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.state = {"running": False, "started": None, "finished": None, "cameras": [], "error": None}

    def start(self, config: ConfigStore) -> dict:
        with self._lock:
            if self.state["running"]:
                return self.snapshot()
            self.state = {"running": True, "started": datetime.now().isoformat(timespec="seconds"),
                          "finished": None, "cameras": [], "error": None}
        threading.Thread(target=self._run, args=(config,), daemon=True).start()
        return self.snapshot()

    def _run(self, config: ConfigStore) -> None:
        from . import camera_check

        try:
            reports = camera_check.scan()
            known = {c.mac: c.slot for c in config.cameras() if c.mac}
            cameras = []
            for r in reports:
                cameras.append({
                    "host": r.host, "mac": r.mac, "vendor": r.vendor, "verdict": r.verdict,
                    "ports": r.open_ports, "onvif_port": r.onvif_port,
                    "rtsp": [{"port": f.port, "status": f.status, "detail": f.detail} for f in r.rtsp],
                    "advice": r.advice, "configured_as": known.get(r.mac),
                })
            error = None
        except Exception as exc:
            cameras, error = [], str(exc)
        with self._lock:
            self.state.update(running=False, cameras=cameras, error=error,
                              finished=datetime.now().isoformat(timespec="seconds"))

    def snapshot(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.state))


CONNECT_BUDGET = 45.0   # seconds; inside the hosted relay's 50 s wait


def connect_within(payload: dict, budget: float) -> dict:
    """connect_camera, but always answering within `budget` seconds.

    Each step has its own limit, yet they add up -- the no-password check,
    ONVIF, then opening and reading the stream -- and a person is watching a
    spinner. Past the budget the step still finishing is left to time out on
    its own, and the person gets an answer they can act on.
    """
    box: dict = {}
    worker = threading.Thread(target=lambda: box.update(result=connect_camera(payload)), daemon=True)
    worker.start()
    worker.join(budget)
    if "result" in box:
        return box["result"]
    return {"ok": False, "host": payload.get("host"),
            "error": f"the camera did not finish answering within {int(budget)} s. It may be busy with other "
                     "viewers (its phone app, an NVR, VLC) -- close them and try again."}


def connect_camera(payload: dict) -> dict:
    """Try a camera's login and work out everything the camera form needs.

    The no-password verdict first (a LOCKED camera is not sent a password at
    all), then ONVIF for the camera's own stream URL, then one real frame
    through the same capture code the services use. The password is used for
    this test only.
    """
    from . import camera_check, camera_probe
    from .onvif_device import OnvifError, get_device_info

    host = (payload.get("host") or "").strip()
    user = (payload.get("username") or "admin").strip()
    password = payload.get("password") or ""
    if not host:
        return {"ok": False, "error": "no camera address"}
    report = camera_check.check(host)
    result = {"ok": False, "host": host, "mac": report.mac, "verdict": report.verdict,
              "advice": report.advice, "onvif_port": report.onvif_port}
    if report.verdict in ("LOCKED", "NO RTSP"):
        result["error"] = report.advice[0] if report.advice else report.verdict
        return result
    if not password:
        result["error"] = "enter the camera's password"
        return result
    onvif_port = int(payload.get("onvif_port") or report.onvif_port or 80)
    try:
        info = get_device_info(host, port=onvif_port, username=user, password=password)
        result["device"] = {"manufacturer": info.manufacturer, "model": info.model,
                            "firmware": info.firmware_version, "serial": info.serial_number}
    except OnvifError:
        result["device"] = None
    try:
        profiles = camera_probe.stream_uris(host, onvif_port, user, password, timeout=8.0)
    except OnvifError as error:
        result["error"] = str(error)
        return result

    tls = report.verdict == "NEEDS TLS"
    streams = []
    for profile in profiles:
        uri = profile.get("uri")
        if not uri:
            continue
        uri, _ = camera_probe._rehost(uri, host)
        if tls and uri.lower().startswith("rtsp://"):
            uri = "rtsps://" + uri[len("rtsp://"):]
        streams.append({"name": profile["name"], "uri": uri,
                        "width": profile.get("width"), "height": profile.get("height")})
    if not streams:
        result["error"] = "the camera gave no stream address over ONVIF"
        return result

    main = streams[0]
    from urllib.parse import urlsplit
    parts = urlsplit(main["uri"])
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    # The console asks for the sub-stream for its preview and the main stream
    # for counting by swapping {subtype}; keep that working for cameras whose
    # path says which stream it is.
    if "subtype=0" in path:
        path = path.replace("subtype=0", "subtype={subtype}")
    result.update(scheme=parts.scheme, port=parts.port or 554, path=path,
                  username=user, streams=streams)

    picture = PROJECT / "data" / "probe" / f"{host.replace('.', '_')}.jpg"
    outcome = camera_probe.try_stream(camera_probe._with_credentials(main["uri"], user, password),
                                      picture)
    result["stream"] = outcome
    if outcome.startswith("OK") and picture.is_file():
        result["snapshot"] = "data:image/jpeg;base64," + base64.b64encode(picture.read_bytes()).decode()
        result["ok"] = True
    else:
        result["error"] = outcome
    return result


# -- insights ------------------------------------------------------------------------

def _rows(connection: sqlite3.Connection, lock: threading.Lock, sql: str, params=()) -> list:
    with lock:
        try:
            return connection.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []  # a table that no job has created yet is "nothing yet", not an error


def _day_bounds(day: date) -> tuple[str, str]:
    start = datetime.combine(day, datetime.min.time())
    return start.isoformat(), (start + timedelta(days=1)).isoformat()


def footfall(connection, lock, days: int = 14) -> dict:
    """Customer entries/exits per day and per hour of today. Staff never counted."""
    from .events import exclude_workers

    first = date.today() - timedelta(days=days - 1)
    rows = _rows(connection, lock,
                 "SELECT * FROM crossings WHERE ts >= ? ORDER BY ts", (first.isoformat(),))
    customers, workers = exclude_workers(rows)
    per_day = {(first + timedelta(days=i)).isoformat(): {"in": 0, "out": 0} for i in range(days)}
    hourly = [{"in": 0, "out": 0} for _ in range(24)]
    today = date.today().isoformat()
    for row in customers:
        day, direction = row["ts"][:10], row["direction"]
        if day in per_day and direction in ("in", "out"):
            per_day[day][direction] += 1
            if day == today:
                hourly[int(row["ts"][11:13])][direction] += 1
    unique = {r["period_date"]: r["unique_visitors"] for r in _rows(
        connection, lock, "SELECT period_date, unique_visitors FROM daily_visitor_counts "
                          "WHERE period_date >= ?", (first.isoformat(),))}
    return {
        "days": [{"date": d, **v, "unique": unique.get(d)} for d, v in per_day.items()],
        "hourly_today": hourly,
        "staff_crossings": len(workers),
    }


def faces(connection, lock, days: float = 1.0, limit: int = 300) -> list[dict]:
    """Every distinct face seen in the window: staff by name, strangers by their id."""
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = _rows(connection, lock,
                 "SELECT name, MIN(ts) AS first_seen, MAX(ts) AS last_seen, COUNT(*) AS sightings, "
                 "       MAX(similarity) AS best, GROUP_CONCAT(DISTINCT camera_id) AS cameras, "
                 "       MAX(id) AS event_id "
                 "FROM events WHERE ts >= ? AND name != 'Unknown' GROUP BY name "
                 "ORDER BY last_seen DESC LIMIT ?", (since, limit))
    # SQLite returns the bare column from the row that holds the MAX(), so this
    # is each person's best-matching saved crop in the window.
    pictures = {r["name"]: r["image_path"] for r in _rows(
        connection, lock,
        "SELECT name, image_path, MAX(similarity) FROM events "
        "WHERE ts >= ? AND image_path IS NOT NULL GROUP BY name", (since,))}
    out = []
    for r in rows:
        name = r["name"]
        out.append({"name": name, "kind": "visitor" if is_stranger_label(name) else "staff",
                    "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                    "sightings": r["sightings"], "best": round(r["best"] or 0, 3),
                    "event_id": r["event_id"],
                    "cameras": (r["cameras"] or "").split(","), "image": pictures.get(name)})
    return out


# -- items (belt) --------------------------------------------------------------------

def _belt(path: Path, write: bool = False) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    uri = f"file:{path.as_posix()}" + ("" if write else "?mode=ro")
    connection = sqlite3.connect(uri, uri=True, timeout=10.0)
    connection.row_factory = sqlite3.Row
    return connection


TEXT_SCHEMA = """
CREATE TABLE IF NOT EXISTS item_group_text (
    group_id  INTEGER PRIMARY KEY,
    text      TEXT,
    label     TEXT,
    read_at   TEXT NOT NULL
);
"""


def item_groups(belt_db: Path, days: int = 30) -> list[dict]:
    connection = _belt(belt_db, write=True)
    if connection is None:
        return []
    try:
        connection.executescript(TEXT_SCHEMA)
        since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        today = date.today().isoformat()
        rows = connection.execute(
            "SELECT g.id, g.name, g.sample, g.created, "
            "  SUM(CASE WHEN i.direction='in' THEN 1 ELSE 0 END) AS received, "
            "  SUM(CASE WHEN i.direction!='in' THEN 1 ELSE 0 END) AS returned, "
            "  SUM(CASE WHEN i.direction='in' AND i.ts >= ? THEN 1 ELSE 0 END) AS today, "
            "  MAX(i.ts) AS last_seen, "
            "  (SELECT image FROM items WHERE group_id = g.id AND image IS NOT NULL "
            "     ORDER BY id DESC LIMIT 1) AS latest_image, "
            "  t.text, t.label "
            "FROM item_groups g "
            "LEFT JOIN items i ON i.group_id = g.id AND i.ts >= ? "
            "LEFT JOIN item_group_text t ON t.group_id = g.id "
            "GROUP BY g.id ORDER BY last_seen DESC NULLS LAST, g.id",
            (today, since)).fetchall()
        pos_rows = []
        try:
            pos_rows = connection.execute(
                "SELECT id, group_id, position, image FROM item_positions ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            pass
        positions_by_group = {}
        for pr in pos_rows:
            positions_by_group.setdefault(pr["group_id"], []).append({
                "id": pr["id"],
                "position": pr["position"],
                "image": pr["image"]
            })

        items_by_group = {}
        try:
            item_rows = connection.execute(
                "SELECT id, group_id, image, ts, direction FROM items "
                "WHERE image IS NOT NULL AND ts >= ? ORDER BY id DESC",
                (since,)
            ).fetchall()
            for ir in item_rows:
                items_by_group.setdefault(ir["group_id"], []).append({
                    "id": ir["id"],
                    "image": ir["image"],
                    "ts": ir["ts"],
                    "direction": ir["direction"]
                })
        except sqlite3.OperationalError:
            pass

        res = []
        for r in rows:
            gid = r["id"]
            group_pos = positions_by_group.get(gid, [])
            group_its = items_by_group.get(gid, [])

            images = []
            seen = set()

            def _add(src, label, kind=""):
                if src and src not in seen:
                    seen.add(src)
                    images.append({"src": src, "label": label, "kind": kind})

            # 1. Enrolled angles (Front, Back, Side...)
            for p in group_pos:
                _add(p["image"], p["position"], "position")

            # 2. Sample image
            sample_img = r["sample"] or r["latest_image"]
            if sample_img:
                _add(sample_img, "Sample" if not group_pos else "Belt sample", "sample")

            # 3. Recent sightings from belt
            for it in group_its[:10]:
                d = "In" if it["direction"] == "in" else "Out"
                t = it["ts"].replace("T", " ")[5:16] if it["ts"] else ""
                lbl = f"{d} · {t}".strip(" · ")
                _add(it["image"], lbl or "Belt photo", "crossing")

            primary_img = images[0]["src"] if images else sample_img

            res.append({
                "id": gid, "tag": r["name"], "label": r["name"] or f"Type {gid}",
                "received": r["received"] or 0, "returned": r["returned"] or 0,
                "net": (r["received"] or 0) - (r["returned"] or 0), "today": r["today"] or 0,
                "last_seen": r["last_seen"], "image": primary_img,
                "images": images,
                "images_count": len(images),
                "text": r["text"], "suggested": r["label"],
                "positions": group_pos,
                "positions_count": len(group_pos),
            })
        return res
    finally:
        connection.close()


def recent_items(belt_db: Path, limit: int = 60) -> list[dict]:
    connection = _belt(belt_db)
    if connection is None:
        return []
    try:
        rows = connection.execute(
            "SELECT i.id, i.ts, i.direction, i.camera_id, i.image, i.provisional, i.counted_by, "
            "       g.id AS group_id, COALESCE(g.name, 'Type ' || g.id) AS label, d.ref "
            "FROM items i JOIN item_groups g ON g.id = i.group_id "
            "JOIN deliveries d ON d.id = i.delivery_id ORDER BY i.id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        connection.close()


def item_report(belt_db: Path, start: str, end: str, by: str = "day") -> list[dict]:
    """Tag-wise in/out/net between two dates (inclusive), grouped by day or delivery."""
    connection = _belt(belt_db)
    if connection is None:
        return []
    key = "substr(i.ts, 1, 10)" if by == "day" else "d.ref"
    try:
        rows = connection.execute(
            f"SELECT {key} AS bucket, COALESCE(g.name, 'Type ' || g.id) AS tag, "
            "  SUM(CASE WHEN i.direction='in' THEN 1 ELSE 0 END) AS received, "
            "  SUM(CASE WHEN i.direction!='in' THEN 1 ELSE 0 END) AS returned, "
            "  SUM(i.provisional) AS provisional "
            "FROM items i JOIN item_groups g ON g.id = i.group_id "
            "JOIN deliveries d ON d.id = i.delivery_id "
            "WHERE substr(i.ts, 1, 10) BETWEEN ? AND ? "
            "GROUP BY bucket, tag ORDER BY bucket DESC, received DESC", (start, end)).fetchall()
        return [{"bucket": r["bucket"], "tag": r["tag"], "in": r["received"], "out": r["returned"],
                 "net": r["received"] - r["returned"], "provisional": r["provisional"] or 0}
                for r in rows]
    finally:
        connection.close()


def deliveries(belt_db: Path, days: int = 30) -> list[dict]:
    connection = _belt(belt_db)
    if connection is None:
        return []
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    try:
        out = []
        for d in connection.execute(
                "SELECT * FROM deliveries WHERE started >= ? OR ended IS NULL ORDER BY id DESC",
                (since,)).fetchall():
            expected = json.loads(d["expected"]) if d["expected"] else {}
            expected = {str(k).lower(): v for k, v in expected.items()}
            counts = {r["tag"].lower(): r for r in connection.execute(
                "SELECT COALESCE(g.name, 'Type ' || g.id) AS tag, "
                "  SUM(CASE WHEN i.direction='in' THEN 1 ELSE 0 END) - "
                "  SUM(CASE WHEN i.direction!='in' THEN 1 ELSE 0 END) AS net "
                "FROM items i JOIN item_groups g ON g.id = i.group_id "
                "WHERE i.delivery_id = ? GROUP BY tag", (d["id"],))}
            lines = []
            for key in dict.fromkeys([*expected, *counts]):
                row = counts.get(key)
                net = row["net"] if row else 0
                exp = expected.get(key)
                status = ("NOT EXPECTED" if exp is None else
                          "OK" if net == exp else "SHORT" if net < exp else "OVER")
                lines.append({"tag": row["tag"] if row else key, "expected": exp,
                              "counted": net, "status": status})
            out.append({"id": d["id"], "ref": d["ref"], "camera": d["camera_id"],
                        "started": d["started"], "ended": d["ended"], "lines": lines,
                        "total": sum(line["counted"] for line in lines)})
        return out
    finally:
        connection.close()


def read_group_text(belt_db: Path, group_id: int) -> dict:
    """OCR the printed label on an item type's pictures; cache the result."""
    try:
        from .item_text import default_reader, label_from_texts, load_image
    except ImportError:
        return {"error": "label reading is not installed on this PC"}
    # One reader per console process: loading the two models takes longer
    # than reading a picture, and a press of "Read label" should not pay it.
    reader = default_reader()
    if not reader.available:
        return {"error": reader.error or "label-reading models are not downloaded "
                                         "(python -m src.download_models --ocr)"}
    connection = _belt(belt_db, write=True)
    if connection is None:
        return {"error": "nothing counted yet"}
    try:
        connection.executescript(TEXT_SCHEMA)
        paths = [r[0] for r in connection.execute(
            "SELECT image FROM items WHERE group_id = ? AND image IS NOT NULL "
            "ORDER BY id DESC LIMIT 6", (group_id,))]
        sample = connection.execute("SELECT sample FROM item_groups WHERE id = ?", (group_id,)).fetchone()
        if sample and sample[0]:
            paths.insert(0, sample[0])
        # Pooled over several pictures of the one item type, then named once:
        # a single blurred crop rarely reads, several usually agree on a word.
        lines = []
        for raw in paths:
            image = load_image(raw if Path(raw).is_absolute() else PROJECT / raw)
            if image is not None:
                lines.extend(reader.read(image))
        texts = sorted({line.text for line in lines})
        label = label_from_texts(lines)
        connection.execute(
            "INSERT INTO item_group_text (group_id, text, label, read_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(group_id) DO UPDATE SET text=excluded.text, label=excluded.label, "
            "read_at=excluded.read_at",
            (group_id, " | ".join(texts), label, datetime.now().isoformat(timespec="seconds")))
        connection.commit()
        return {"group_id": group_id, "texts": texts, "suggested": label, "pictures": len(paths)}
    finally:
        connection.close()


# -- media ---------------------------------------------------------------------------

def resolve_media(raw: str, data_dir: Path | None = None) -> tuple[Path, str] | None:
    """A picture under one of MEDIA_ROOTS, or None. Nothing else on disk is served.

    `data_dir` is where this console's databases live (--db's folder): a site
    run with its data somewhere other than ./data keeps its belt pictures and
    face crops beside them, and those must be servable too.
    """
    if not raw:
        return None
    candidate = Path(raw)
    candidate = (candidate if candidate.is_absolute() else PROJECT / candidate).resolve()
    roots = [(PROJECT / root).resolve() for root in MEDIA_ROOTS]
    if data_dir is not None:
        roots += [(data_dir / sub).resolve() for sub in ("belt_items", "faces", "probe", "snapshots")]
    if not any(candidate.is_relative_to(root) for root in roots) or not candidate.is_file():
        return None
    content_type = MEDIA_TYPES.get(candidate.suffix.lower())
    return (candidate, content_type) if content_type else None


# -- enrolling staff -----------------------------------------------------------------
#
# From the console, at the site or through the hosted console: photos (uploaded,
# or taken on a phone there and then) or a few shots from one of the site's
# cameras. Either way src.enroll does the work in its own process -- it finds and
# crops the face and rebuilds the gallery -- so the console never loads a face
# model. Running face cameras are then restarted, which is when they read the
# new gallery.

ENROL_MAX_PHOTOS = 8
ENROL_MAX_BYTES = 6 * 1024 * 1024            # one decoded photo
ENROL_NAME = re.compile(r"^[^\\/:*?\"<>|\x00-\x1f]{1,80}$")


def _enrol_name(raw) -> str:
    name = " ".join(str(raw or "").split())
    if not name or name.startswith(".") or not ENROL_NAME.match(name):
        raise ValueError("Give the person's name as in Stock2Track (letters, digits, spaces; no / \\ : * ? \" < > |).")
    return name


def _run_enrol(state: dict, name: str, extra: list[str], timeout: float) -> dict:
    import subprocess
    from .platform_compat import no_window_kwargs, venv_python

    known = Path(state["known_faces"]).resolve()
    try:
        done = subprocess.run(
            [venv_python(), "-m", "src.enroll", "--name", name, "--known-faces", str(known), "--json", *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            cwd=str(PROJECT), env=dict(os.environ, PYTHONUTF8="1"), **no_window_kwargs())
    except subprocess.TimeoutExpired:
        return {"saved": 0, "error": "enrolling took too long -- try fewer or smaller photos", "results": []}
    lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
    try:
        report = json.loads(lines[-1])
    except (IndexError, ValueError):
        tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no report"]
        return {"saved": 0, "error": f"the enrolment tool failed: {tail[0]}", "results": []}
    for row in report.get("results", []):
        if row.get("file"):
            try:
                row["image"] = _image_url_for(Path(row["file"]))
            except ValueError:
                row["image"] = None
        row.pop("file", None)
    return report


def _image_url_for(path: Path) -> str:
    return "/face?path=" + str(path.resolve().relative_to(PROJECT)).replace("\\", "/")


def _restart_face_cameras(state: dict, why: str) -> list[str]:
    runner, config = state["runner"], state["config"]
    restarted = []
    for camera in config.cameras():
        if camera.role == "face" and runner.status(camera.slot).get("running"):
            _restart_if_running(runner, camera, state["activity"], why)
            restarted.append(camera.label or camera.slot)
    return restarted


def enrol_photos(state: dict, payload: dict) -> dict:
    """Photos sent from the browser, as data: URLs, already shrunk there to ~1 MP."""
    import tempfile

    name = _enrol_name(payload.get("name"))
    photos = payload.get("photos") or []
    if not isinstance(photos, list) or not photos:
        raise ValueError("Add at least one photo.")
    if len(photos) > ENROL_MAX_PHOTOS:
        raise ValueError(f"At most {ENROL_MAX_PHOTOS} photos at a time.")
    with tempfile.TemporaryDirectory(prefix="enrol-", ignore_cleanup_errors=True) as tmp:
        paths = []
        for index, photo in enumerate(photos, 1):
            data = str(photo).split(",", 1)[-1]
            try:
                blob = base64.b64decode(data, validate=True)
            except ValueError:
                raise ValueError(f"Photo {index} could not be read.") from None
            if len(blob) > ENROL_MAX_BYTES:
                raise ValueError(f"Photo {index} is too large.")
            if not (blob.startswith(b"\xff\xd8") or blob.startswith(b"\x89PNG")):
                raise ValueError(f"Photo {index} is not a JPEG or PNG picture.")
            suffix = "png" if blob.startswith(b"\x89PNG") else "jpg"
            path = Path(tmp) / f"photo-{index}.{suffix}"
            path.write_bytes(blob)
            paths.append(str(path))
        report = _run_enrol(state, name, ["--images", *paths], timeout=120)
    for row, index in zip(report.get("results", []), range(1, len(paths) + 1)):
        row["source"] = f"photo {index}"
    return _enrol_done(state, name, report)


def enrol_from_camera(state: dict, payload: dict) -> dict:
    """A few clean shots from one of the site's cameras, of whoever stands in front of it.

    A running capture service publishes annotated frames (boxes, labels), which
    would spoil a face sample, and many cameras allow only one or two streams at
    once. So that camera's service is stopped for the few seconds this takes,
    the main stream is read directly, and the service is started again.
    """
    from .config_store import resolve_host

    name = _enrol_name(payload.get("name"))
    config, runner = state["config"], state["runner"]
    camera = config.camera(str(payload.get("slot") or ""))
    if camera is None:
        raise ValueError("Choose one of this site's cameras.")
    source = camera.source(host=resolve_host(camera))
    if not source:
        raise ValueError("That camera's address or sign-in is not set up yet.")
    shots = max(1, min(int(payload.get("shots") or 5), ENROL_MAX_PHOTOS))
    was_running = runner.status(camera.slot).get("running")
    if was_running:
        runner.stop(camera.slot)
    try:
        report = _run_enrol(state, name, ["--source", source, "--auto", "--samples", str(shots),
                                          "--seconds", "15"], timeout=90)
    finally:
        if was_running:
            runner.start(camera.slot, camera.role, camera.body_reid)
    return _enrol_done(state, name, report, skip=camera.slot if was_running else None)


def _enrol_done(state: dict, name: str, report: dict, skip: str | None = None) -> dict:
    saved = int(report.get("saved") or 0)
    restarted = []
    if saved:
        state["activity"].add(f"enrolled {name} ({saved} photo{'s' if saved != 1 else ''})", "people")
        restarted = [label for label in _restart_face_cameras(state, f"{name} enrolled") if label != skip]
    return {"ok": saved > 0, "name": name, "saved": saved, "error": report.get("error"),
            "results": report.get("results", []), "restarted": restarted}


# -- Stock2Track ---------------------------------------------------------------------

def s2t_test(config: ConfigStore) -> dict:
    from .s2t_snapshots import animesha_url
    from .s2t_sync import _post, load_credentials

    creds = load_credentials(config)
    if not creds.ready:
        return {"ok": False, "message": "Enter the server URL, device id and device key first."}
    status, payload = _post(f"{creds.url}/sync-state?cameraId=_probe_", creds)
    if status == 401:
        return {"ok": False, "message": "Stock2Track does not recognise this device id/key."}
    if status == 0:
        return {"ok": False, "message": f"No answer from {creds.url} -- check the URL and this PC's internet."}
    base = animesha_url(creds.url, config.setting("s2t.animesha_url"))
    caps_status, caps = _post(f"{base}/capabilities", creds)
    result = {"ok": True, "message": "Connected to Stock2Track.", "footfall_http": status}
    if caps_status == 200 and caps and caps.get("success"):
        data = caps["data"]
        result.update(location=data.get("locationName"), cameras=data.get("cameras"),
                      streams=data.get("streams"), allow_attendance=data.get("allowAttendance"))
    else:
        result["note"] = (f"Footfall works; goods/visitors/attendance are not available on this "
                          f"server yet (http {caps_status or 'no answer'}).")
    return result


# -- service -------------------------------------------------------------------------

SERVICE_NAME = "AnimeshaEdge"            # the Windows service (services.msc: "Animesha Edge Server")
SERVICE_TASK = "Animesha Edge Server"     # the older Task Scheduler install, replaced by the service


def service_state(data_dir: Path) -> dict:
    """Is this console running under the always-on service, and is that installed?"""
    from .platform_compat import IS_WINDOWS, no_window_kwargs
    from .service import read_status

    state = read_status(data_dir)
    installed, kind = None, None
    if IS_WINDOWS:
        import subprocess
        try:
            if subprocess.run(["sc", "query", SERVICE_NAME], capture_output=True, timeout=10,
                              **no_window_kwargs()).returncode == 0:
                installed, kind = True, "service"
            elif subprocess.run(["schtasks", "/Query", "/TN", SERVICE_TASK], capture_output=True, timeout=10,
                                **no_window_kwargs()).returncode == 0:
                installed, kind = True, "task"
            else:
                installed = False
        except (OSError, subprocess.SubprocessError):
            installed = None
    return {"installed": installed, "kind": kind, "running": state.get("running", False),
            "started": state.get("started"), "restarts": state.get("restarts", 0),
            "last_restart": state.get("last_restart"), "last_reason": state.get("last_reason"),
            "user": state.get("user"), "service": SERVICE_NAME, "folder": str(PROJECT)}


# -- the router ----------------------------------------------------------------------

def _csv(rows: list[dict]) -> bytes:
    if not rows:
        return b""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")  # BOM, so Excel reads it as UTF-8




# -- test mode events & items --------------------------------------------------------

def test_events_query(
    db_path: Path,
    page: int = 1,
    limit: int = 15,
    label: str = "",
    direction: str = "",
    product: str = "",
    status: str = "",
    search: str = "",
    order: str = "desc"
) -> dict:
    page = max(1, page)
    limit = max(1, min(100, limit))
    offset = (page - 1) * limit

    where_clauses = []
    params = []

    if label.strip():
        where_clauses.append("label = ?")
        params.append(label.strip())
    if direction.strip() and direction.strip().lower() in ("in", "out"):
        where_clauses.append("direction = ?")
        params.append(direction.strip().lower())
    if product.strip():
        where_clauses.append("product_name = ?")
        params.append(product.strip())
    if status.strip():
        where_clauses.append("match_status = ?")
        params.append(status.strip().lower())
    if search.strip():
        where_clauses.append("(label LIKE ? OR product_name LIKE ? OR CAST(track_id AS TEXT) LIKE ?)")
        s_term = f"%{search.strip()}%"
        params.extend([s_term, s_term, s_term])

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    with sqlite3.connect(str(db_path), timeout=10.0) as conn:
        conn.row_factory = sqlite3.Row
        # Ensure schema in case not created yet
        conn.execute("""
            CREATE TABLE IF NOT EXISTS test_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                track_id INTEGER NOT NULL,
                label TEXT NOT NULL,
                direction TEXT NOT NULL,
                score REAL DEFAULT 0.0,
                box_json TEXT,
                snapshot_path TEXT,
                camera_slot TEXT,
                product_id INTEGER,
                product_name TEXT,
                match_similarity REAL DEFAULT 0.0,
                match_status TEXT DEFAULT 'untagged',
                matched_angle TEXT,
                crop_path TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(test_events)").fetchall()}
        for col, col_type in [
            ("product_id", "INTEGER"),
            ("product_name", "TEXT"),
            ("match_similarity", "REAL DEFAULT 0.0"),
            ("match_status", "TEXT DEFAULT 'untagged'"),
            ("matched_angle", "TEXT"),
            ("crop_path", "TEXT"),
        ]:
            if col not in cols:
                try:
                    conn.execute(f"ALTER TABLE test_events ADD COLUMN {col} {col_type}")
                except Exception:
                    pass

        count_row = conn.execute(f"SELECT COUNT(*) as cnt FROM test_events {where_sql}", params).fetchone()
        total = count_row["cnt"] if count_row else 0

        order_dir = "ASC" if str(order).strip().lower() == "asc" else "DESC"
        query_sql = f"""
            SELECT id, track_id, label, direction, score, box_json, snapshot_path, camera_slot,
                   product_id, product_name, match_similarity, match_status, matched_angle, crop_path, created_at
            FROM test_events
            {where_sql}
            ORDER BY created_at {order_dir}, id {order_dir}
            LIMIT ? OFFSET ?
        """
        rows = conn.execute(query_sql, params + [limit, offset]).fetchall()

        events = []
        for r in rows:
            snap = r["snapshot_path"]
            if snap:
                snap_url = snap if snap.startswith(("/media?", "http://", "https://")) else f"/media?path={snap}"
            else:
                snap_url = None

            crop = r["crop_path"] if "crop_path" in r.keys() else None
            if crop:
                crop_url = crop if crop.startswith(("/media?", "http://", "https://")) else f"/media?path={crop}"
            else:
                crop_url = None

            created_str = str(r["created_at"] or "")
            time_part = created_str.split(" ")[-1] if " " in created_str else created_str

            box_val = None
            if r["box_json"]:
                try:
                    box_val = json.loads(r["box_json"])
                except Exception:
                    pass

            events.append({
                "id": r["id"],
                "track_id": r["track_id"],
                "label": r["label"],
                "direction": r["direction"],
                "score": round(float(r["score"] or 0.0), 2),
                "box": box_val,
                "snapshot": snap_url,
                "crop": crop_url,
                "product_id": r["product_id"] if "product_id" in r.keys() else None,
                "product_name": r["product_name"] if ("product_name" in r.keys() and r["product_name"]) else "Untagged",
                "match_similarity": round(float(r["match_similarity"] or 0.0), 2) if "match_similarity" in r.keys() else 0.0,
                "match_status": r["match_status"] if ("match_status" in r.keys() and r["match_status"]) else "untagged",
                "matched_angle": r["matched_angle"] if "matched_angle" in r.keys() else None,
                "time": time_part,
                "created_at": created_str,
                "camera": r["camera_slot"],
            })

        import math
        pages = max(1, math.ceil(total / limit)) if total > 0 else 1
        return {
            "events": events,
            "total": total,
            "page": page,
            "limit": limit,
            "pages": pages,
        }


def test_items_summary(db_path: Path) -> dict:
    with sqlite3.connect(str(db_path), timeout=10.0) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE IF NOT EXISTS test_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                track_id INTEGER NOT NULL,
                label TEXT NOT NULL,
                direction TEXT NOT NULL,
                score REAL DEFAULT 0.0,
                box_json TEXT,
                snapshot_path TEXT,
                camera_slot TEXT,
                product_id INTEGER,
                product_name TEXT,
                match_similarity REAL DEFAULT 0.0,
                match_status TEXT DEFAULT 'untagged',
                matched_angle TEXT,
                crop_path TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(test_events)").fetchall()}
        for col, col_type in [
            ("product_id", "INTEGER"),
            ("product_name", "TEXT"),
            ("match_similarity", "REAL DEFAULT 0.0"),
            ("match_status", "TEXT DEFAULT 'untagged'"),
            ("matched_angle", "TEXT"),
            ("crop_path", "TEXT"),
        ]:
            if col not in cols:
                try:
                    conn.execute(f"ALTER TABLE test_events ADD COLUMN {col} {col_type}")
                except Exception:
                    pass

        # 1. Customer Products summary (Enrolled products + Untagged)
        sql_products = """
            SELECT 
                COALESCE(NULLIF(product_name, ''), 'Untagged') as name,
                product_id,
                match_status,
                COUNT(CASE WHEN direction = 'in' THEN 1 END) as in_qty,
                COUNT(CASE WHEN direction = 'out' THEN 1 END) as out_qty,
                COUNT(*) as total,
                MAX(snapshot_path) as latest_snapshot,
                MAX(crop_path) as latest_crop,
                MAX(created_at) as last_seen
            FROM test_events
            GROUP BY COALESCE(NULLIF(product_name, ''), 'Untagged')
            ORDER BY (CASE WHEN COALESCE(NULLIF(product_name, ''), 'Untagged') = 'Untagged' THEN 1 ELSE 0 END) ASC, total DESC
        """
        prod_rows = conn.execute(sql_products).fetchall()
        products = []
        for r in prod_rows:
            snap = r["latest_snapshot"]
            snap_url = (f"/media?path={snap}" if snap and not snap.startswith(("/media?", "http")) else snap) if snap else None
            crop = r["latest_crop"]
            crop_url = (f"/media?path={crop}" if crop and not crop.startswith(("/media?", "http")) else crop) if crop else None
            products.append({
                "name": r["name"],
                "product_id": r["product_id"],
                "status": r["match_status"] or ("untagged" if r["name"] == "Untagged" else "matched"),
                "in": r["in_qty"],
                "out": r["out_qty"],
                "total": r["total"],
                "net": r["in_qty"] - r["out_qty"],
                "latest_snapshot": snap_url,
                "latest_crop": crop_url,
                "last_seen": r["last_seen"],
            })

        # 2. Generic AI class breakdown
        sql_labels = """
            SELECT 
                label,
                COUNT(CASE WHEN direction = 'in' THEN 1 END) as in_qty,
                COUNT(CASE WHEN direction = 'out' THEN 1 END) as out_qty,
                COUNT(*) as total,
                MAX(snapshot_path) as latest_snapshot,
                MAX(created_at) as last_seen
            FROM test_events
            GROUP BY label
            ORDER BY total DESC
        """
        rows = conn.execute(sql_labels).fetchall()
        items = []
        for r in rows:
            snap = r["latest_snapshot"]
            snap_url = (f"/media?path={snap}" if snap and not snap.startswith(("/media?", "http")) else snap) if snap else None
            items.append({
                "label": r["label"],
                "in": r["in_qty"],
                "out": r["out_qty"],
                "total": r["total"],
                "latest_snapshot": snap_url,
                "last_seen": r["last_seen"],
            })

        # 3. Recent untagged items for 1-click enrolment
        sql_untagged = """
            SELECT id, track_id, label, direction, score, crop_path, snapshot_path, created_at
            FROM test_events
            WHERE match_status = 'untagged' AND crop_path IS NOT NULL AND crop_path != ''
            ORDER BY id DESC
            LIMIT 20
        """
        untagged_rows = conn.execute(sql_untagged).fetchall()
        untagged_items = []
        for r in untagged_rows:
            crop = r["crop_path"]
            crop_url = (f"/media?path={crop}" if crop and not crop.startswith(("/media?", "http")) else crop) if crop else None
            snap = r["snapshot_path"]
            snap_url = (f"/media?path={snap}" if snap and not snap.startswith(("/media?", "http")) else snap) if snap else None
            untagged_items.append({
                "id": r["id"],
                "track_id": r["track_id"],
                "label": r["label"],
                "direction": r["direction"],
                "score": round(float(r["score"] or 0.0), 2),
                "crop": crop_url,
                "snapshot": snap_url,
                "created_at": r["created_at"],
            })

        counts_row = conn.execute("""
            SELECT 
                COUNT(*) as total_events,
                COUNT(CASE WHEN match_status = 'matched' THEN 1 END) as matched_count,
                COUNT(CASE WHEN match_status != 'matched' OR match_status IS NULL THEN 1 END) as untagged_count
            FROM test_events
        """).fetchone()

        return {
            "products": products,
            "items": items,
            "untagged": untagged_items,
            "total_events": counts_row["total_events"] if counts_row else 0,
            "matched_count": counts_row["matched_count"] if counts_row else 0,
            "untagged_count": counts_row["untagged_count"] if counts_row else 0,
        }


def handle_get(handler, route: str, one, state: dict) -> bool:
    """Serve `route` if it is one of ours. Returns False to let console.py try."""
    config: ConfigStore = state["config"]
    events, lock, runner = state["events"], state["lock"], state["runner"]

    if route == "/api/auth/state":
        handler._json({"password_set": bool(config.setting("console.password")),
                       "authenticated": state["sessions"].valid(session_token(handler))})
    elif route == "/api/discover":
        handler._json(state["discovery"].snapshot())
    elif route == "/api/insights/overview":
        handler._json(overview(state))
    elif route == "/api/insights/footfall":
        handler._json(footfall(events, lock, days=int(one("days", "14") or 14)))
    elif route == "/api/insights/faces":
        handler._json({"faces": faces(events, lock, days=float(one("days", "1") or 1))})
    elif route == "/api/items/groups":
        handler._json({"groups": item_groups(runner.belt_db, days=int(one("days", "30") or 30))})
    elif route == "/api/items/recent":
        handler._json({"items": recent_items(runner.belt_db, limit=int(one("limit", "60") or 60))})
    elif route == "/api/items/report":
        end = one("to") or date.today().isoformat()
        start = one("from") or (date.fromisoformat(end) - timedelta(days=6)).isoformat()
        rows = item_report(runner.belt_db, start, end, by=one("by", "day"))
        if one("format") == "csv":
            handler.send_response(200)
            body = _csv(rows)
            handler.send_header("Content-Type", "text/csv; charset=utf-8")
            handler.send_header("Content-Disposition",
                                f'attachment; filename="items_{start}_{end}.csv"')
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
        else:
            handler._json({"from": start, "to": end, "rows": rows})
    elif route == "/api/items/deliveries":
        handler._json({"deliveries": deliveries(runner.belt_db, days=int(one("days", "30") or 30))})
    elif route == "/api/s2t/test":
        handler._json(s2t_test(config))
    elif route == "/api/service":
        handler._json(service_state(runner.events_db.parent))
    elif route == "/api/belt-sessions/status":
        agent = state.get("belt_sessions")
        handler._json(agent.snapshot() if agent else {"state": "off", "sessions": [],
                                                      "message": "Conveyor sessions are not available."})
    elif route == "/api/relay/status":
        agent = state.get("relay")
        handler._json(agent.snapshot() if agent else {"state": "off", "enabled": False,
                                                      "message": "Remote access is not available."})
    elif route == "/api/activity":
        handler._json({"activity": state["activity"].recent(int(one("limit", "50") or 50))})
    elif route == "/api/test/status":
        slot = (config.setting("test.camera") or "").strip()
        proc_status = runner.status(slot) if slot else {"running": False}
        handler._json({
            "mode": config.setting("mode.operating") or "production",
            "camera": slot,
            "line": config.setting("test.line") or "0.5,0.0,0.5,1.0",
            "flip": config.setting("test.flip") == "1",
            "conf": float(config.setting("test.conf") or 0.25),
            "running": bool(proc_status.get("running") and proc_status.get("role") == "test"),
            "stream_port": proc_status.get("stream_port"),
            "pid": proc_status.get("pid"),
        })
    elif route == "/api/test/config":
        from .test_config import TestConfigManager
        mgr = TestConfigManager()
        handler._json(mgr.get_full_state())
    elif route == "/api/test/profiles":
        from .test_config import TestConfigManager
        mgr = TestConfigManager()
        handler._json({"profiles": mgr.load_profiles()})
    elif route == "/api/test/counts":
        state_file = runner.events_db.parent / "test_state.json"
        counts = {"in": 0, "out": 0, "total": 0, "unique": 0, "active_tracks": 0, "fps": 0.0, "det_fps": 0.0, "recent": []}
        if state_file.is_file():
            try:
                import json
                counts = json.loads(state_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        handler._json(counts)
    elif route == "/api/test/events":
        try:
            page = int(one("page", "1") or 1)
        except ValueError:
            page = 1
        try:
            limit = int(one("limit", "15") or 15)
        except ValueError:
            limit = 15
        label = one("label") or ""
        direction = one("direction") or ""
        product = one("product") or ""
        status = one("status") or ""
        search = one("search") or ""
        order = one("order", "desc") or "desc"
        handler._json(test_events_query(runner.events_db, page=page, limit=limit, label=label, direction=direction, product=product, status=status, search=search, order=order))
    elif route == "/api/test/items":
        handler._json(test_items_summary(runner.events_db))
    elif route == "/media":
        resolved = resolve_media(one("path"), runner.events_db.parent)
        if resolved is None:
            handler._fail("no such picture", 404)
        else:
            handler._send(resolved[0].read_bytes(), resolved[1])
    else:
        return False
    return True


def handle_post(handler, route: str, payload: dict, state: dict) -> bool:
    config: ConfigStore = state["config"]
    runner, activity = state["runner"], state["activity"]

    if route == "/api/auth/login":
        stored = config.setting("console.password")
        if stored and not check_password(payload.get("password") or "", stored):
            time.sleep(1.0)  # a cheap brake on guessing
            handler._fail("wrong password", 401)
            return True
        token = state["sessions"].create()
        body = json.dumps({"ok": True}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Set-Cookie", f"{SESSION_COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    elif route == "/api/auth/logout":
        state["sessions"].drop(session_token(handler))
        handler._json({"ok": True})
    elif route == "/api/auth/password":
        stored = config.setting("console.password")
        if stored and not check_password(payload.get("current") or "", stored):
            handler._fail("the current password is not right", 403)
            return True
        new = payload.get("new") or ""
        if new and len(new) < 6:
            handler._fail("use at least 6 characters", 400)
            return True
        config.save_settings({"console.password": hash_password(new) if new else ""})
        state["sessions"].clear()
        activity.add("console password " + ("changed" if new else "removed"), "security")
        handler._json({"ok": True, "password_set": bool(new)})
    elif route in ("/api/people/enrol", "/api/people/enrol-camera"):
        try:
            result = (enrol_photos if route == "/api/people/enrol" else enrol_from_camera)(state, payload)
        except ValueError as error:
            handler._fail(str(error), 400)
            return True
        handler._json(result)   # "ok": false still carries what was wrong with each photo
    elif route == "/api/discover":
        handler._json(state["discovery"].start(config))
    elif route == "/api/cameras/connect":
        handler._json(connect_within(payload, CONNECT_BUDGET))
    elif route == "/api/cameras/line":
        slot = payload.get("slot", "")
        camera = config.save_camera({"line": parse_line(payload.get("line"))}, slot=slot)
        _restart_if_running(runner, camera, activity, "counting line changed")
        handler._json({"camera": camera.as_dict()})
    elif route == "/api/cameras/schedule":
        slot = payload.get("slot", "")
        camera = config.save_camera({"schedule": parse_schedule(payload.get("schedule"))}, slot=slot)
        activity.add(f"{slot}: schedule set to {_describe_schedule(camera.schedule)}", "schedule")
        for action in runner.apply_schedules([camera]):
            activity.add(action, "schedule")
        handler._json({"camera": camera.as_dict()})
    elif route == "/api/items/tag":
        _with_groups(runner, lambda store: store.name(int(payload["group_id"]), payload["name"].strip()))
        activity.add(f"item type {payload['group_id']} tagged '{payload['name'].strip()}'", "items")
        handler._json({"ok": True})
    elif route == "/api/items/merge":
        _with_groups(runner, lambda store: store.merge(int(payload["group_id"]), int(payload["into"])))
        activity.add(f"item type {payload['group_id']} merged into {payload['into']}", "items")
        handler._json({"ok": True})
    elif route == "/api/items/read-text":
        handler._json(read_group_text(runner.belt_db, int(payload["group_id"])))
    elif route == "/api/items/enrol":
        tag = (payload.get("tag") or "").strip()
        if not tag:
            raise ValueError("Please provide a product tag name.")
        raw_positions = payload.get("positions") or []
        if not raw_positions:
            raise ValueError("Please add at least one position (front, back, side, etc.).")
        import cv2
        import numpy as np
        import uuid
        from .item_fingerprint import LookModel, fingerprint
        from .item_groups import GroupStore
        models_dir = Path("models")
        model = LookModel(models_dir)

        pos_dir = runner.belt_db.parent / "belt_items" / "positions"
        pos_dir.mkdir(parents=True, exist_ok=True)

        processed_positions = []
        for idx, p in enumerate(raw_positions):
            pos_name = (p.get("position") or f"Angle {idx+1}").strip()
            img_data = p.get("image") or ""
            if not img_data:
                continue
            crop = None
            if img_data.startswith("data:image"):
                header, encoded = img_data.split(",", 1) if "," in img_data else ("", img_data)
                blob = base64.b64decode(encoded)
                arr = np.frombuffer(blob, np.uint8)
                crop = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            else:
                raw_p = img_data
                if raw_p.startswith("/media?path="):
                    raw_p = raw_p[len("/media?path="):]
                fpath = Path(raw_p)
                if not fpath.is_file() and runner.events_db:
                    fpath = runner.events_db.parent / raw_p
                if fpath.is_file():
                    crop = cv2.imread(str(fpath))
            if crop is None or crop.size == 0:
                continue

            box = p.get("box")
            if box and len(box) == 4:
                ih, iw = crop.shape[:2]
                bx, by, bw, bh = box
                x1, y1 = max(0, int(bx * iw)), max(0, int(by * ih))
                w1, h1 = min(iw - x1, int(bw * iw)), min(ih - y1, int(bh * ih))
                if w1 > 10 and h1 > 10 and (w1 < iw or h1 < ih):
                    crop = crop[y1:y1+h1, x1:x1+w1]

            file_name = f"{uuid.uuid4().hex[:12]}.jpg"
            img_path = pos_dir / file_name
            cv2.imwrite(str(img_path), crop)

            area = float(crop.shape[0] * crop.shape[1])
            fp = fingerprint(crop, area, model)
            processed_positions.append((pos_name, fp, str(img_path)))

        if not processed_positions:
            raise ValueError("Could not read any valid item images.")

        store = GroupStore(runner.belt_db)
        try:
            group = store.enrol_tag(tag, processed_positions)
            activity.add(f"enrolled item tag '{tag}' with {len(processed_positions)} position(s)", "items")
            handler._json({"ok": True, "tag": tag, "group_id": group.id, "positions_saved": len(processed_positions)})
        finally:
            store.close()
    elif route == "/api/items/delete-position":
        pos_id = int(payload.get("position_id") or 0)
        if not pos_id:
            raise ValueError("Missing position_id")
        from .item_groups import GroupStore
        store = GroupStore(runner.belt_db)
        try:
            ok = store.delete_position(pos_id)
            activity.add(f"deleted item position #{pos_id}", "items")
            handler._json({"ok": ok})
        finally:
            store.close()
    elif route == "/api/items/delivery":
        slot = payload.get("slot", "")
        ref = (payload.get("ref") or "").strip()
        expected = (payload.get("expected") or "").strip()
        if expected:
            from .item_groups import parse_expected
            parse_expected(expected)  # raises ValueError with the reason if malformed
        import sqlite3
        try:
            with sqlite3.connect(runner.belt_db) as conn:
                if ref:
                    conn.execute("UPDATE deliveries SET ended = ? WHERE (camera_id = ? OR camera_id = ?) AND ended IS NULL AND ref != ?",
                                 (datetime.now().isoformat(timespec="seconds"), slot, (config.camera(slot).s2t_camera_id if config.camera(slot) else slot), ref))
                    conn.commit()
        except Exception:
            pass
        config.save_settings({f"belt.{slot}.delivery": ref, f"belt.{slot}.expected": expected})
        camera = config.camera(slot)
        if camera:
            _restart_if_running(runner, camera, activity, f"now counting into {ref or 'the daily delivery'}")
        handler._json({"ok": True})
    elif route == "/api/items/delivery/stop":
        slot = payload.get("slot", "")
        ref = (payload.get("ref") or "").strip()
        import sqlite3
        try:
            with sqlite3.connect(runner.belt_db) as conn:
                if ref:
                    conn.execute("UPDATE deliveries SET ended = ? WHERE ref = ? AND ended IS NULL",
                                 (datetime.now().isoformat(timespec="seconds"), ref))
                else:
                    conn.execute("UPDATE deliveries SET ended = ? WHERE (camera_id = ? OR camera_id = ?) AND ended IS NULL",
                                 (datetime.now().isoformat(timespec="seconds"), slot, (config.camera(slot).s2t_camera_id if config.camera(slot) else slot)))
                conn.commit()
        except Exception:
            pass
        if slot:
            config.save_settings({f"belt.{slot}.delivery": "", f"belt.{slot}.expected": "", f"belt.{slot}.session": ""})
            camera = config.camera(slot)
            if camera:
                _restart_if_running(runner, camera, activity, "delivery stopped, returning to default counting")
        handler._json({"ok": True})
    elif route == "/api/test/start":
        slot = (payload.get("camera") or config.setting("test.camera") or "").strip()
        if not slot:
            handler._fail("no camera selected for test mode", 400)
            return True
        config.save_settings({"test.camera": slot})
        status = runner.status(slot)
        if status.get("running"):
            runner.stop(slot)
            import time
            time.sleep(0.5)
        res = runner.start(slot, role="test")
        activity.add(f"Test mode started on {slot}", "camera")
        handler._json({"ok": True, "status": res})
    elif route == "/api/test/stop":
        slot = (payload.get("camera") or config.setting("test.camera") or "").strip()
        if slot:
            runner.stop(slot)
            activity.add(f"Test mode stopped on {slot}", "camera")
        handler._json({"ok": True})
    elif route == "/api/test/reset":
        flag_file = runner.events_db.parent / "test_reset.flag"
        try:
            flag_file.write_text("reset", encoding="utf-8")
        except Exception:
            pass
        handler._json({"ok": True})
    elif route == "/api/test/clear-history":
        with sqlite3.connect(str(runner.events_db), timeout=10.0) as conn:
            conn.execute("DELETE FROM test_events")
            conn.execute("DELETE FROM sqlite_sequence WHERE name='test_events'")
        activity.add("Cleared Test Mode event history", "camera")
        handler._json({"ok": True})
    elif route == "/api/test/config":
        from .test_config import TestConfigManager
        mgr = TestConfigManager()
        cfg = payload.get("config") if "config" in payload else payload
        ok = mgr.save_config(cfg)
        handler._json({"ok": ok, "config": mgr.load_config()})
    elif route == "/api/test/profiles/save":
        from .test_config import TestConfigManager
        mgr = TestConfigManager()
        name = (payload.get("name") or "").strip()
        cfg = payload.get("config") or mgr.load_config()
        if not name:
            handler._fail("profile name required", 400)
            return True
        ok = mgr.save_profile(name, cfg)
        handler._json({"ok": ok, "profiles": list(mgr.load_profiles().keys())})
    elif route == "/api/test/profiles/load":
        from .test_config import TestConfigManager
        mgr = TestConfigManager()
        name = (payload.get("name") or "").strip()
        profiles = mgr.load_profiles()
        if name not in profiles:
            handler._fail(f"Profile '{name}' not found", 404)
            return True
        mgr.save_config(profiles[name])
        handler._json({"ok": True, "active_config": profiles[name]})
    elif route == "/api/test/line":
        updates = {}
        if "line" in payload:
            updates["test.line"] = str(payload["line"] or "")
        if "flip" in payload:
            updates["test.flip"] = "1" if payload["flip"] else "0"
        if "conf" in payload:
            updates["test.conf"] = str(payload["conf"])
        config.save_settings(updates)
        slot = config.setting("test.camera")
        if slot:
            status = runner.status(slot)
            if status.get("running") and status.get("role") == "test":
                def _restart_bg():
                    try:
                        runner.stop(slot)
                        time.sleep(0.2)
                        runner.start(slot, role="test")
                    except Exception:
                        pass
                import threading
                threading.Thread(target=_restart_bg, daemon=True).start()
        handler._json({"ok": True})
    else:
        return False
    return True


def _with_groups(runner, action) -> None:
    from .item_groups import GroupStore

    if not runner.belt_db.is_file():
        raise ValueError("nothing has been counted on a belt yet")
    store = GroupStore(runner.belt_db)
    try:
        action(store)
    finally:
        store.close()


def _restart_if_running(runner, camera, activity: Activity, why: str) -> None:
    if runner.status(camera.slot).get("running"):
        runner.stop(camera.slot)
        runner.start(camera.slot, camera.role, camera.body_reid)
        activity.add(f"{camera.slot}: restarted -- {why}", "camera")
    else:
        activity.add(f"{camera.slot}: {why}", "camera")


def _describe_schedule(schedule: dict) -> str:
    mode = schedule.get("mode")
    if mode == "always":
        return "24 hours"
    if mode == "hours":
        names = "Mon Tue Wed Thu Fri Sat Sun".split()
        days = ", ".join(names[d] for d in schedule["days"])
        return f"{schedule['start']}-{schedule['end']} ({days})"
    return "manual"


def overview(state: dict) -> dict:
    """Today at a glance -- the Overview page in one call."""
    config: ConfigStore = state["config"]
    events, lock, runner = state["events"], state["lock"], state["runner"]
    foot = footfall(events, lock, days=7)
    today = foot["days"][-1]
    face_list = faces(events, lock, days=1)
    groups = item_groups(runner.belt_db, days=1)
    cameras = []
    for camera in config.cameras():
        status = runner.status(camera.slot)
        due = schedule_allows(camera.schedule)
        cameras.append({"slot": camera.slot, "label": camera.label, "role": camera.role,
                        "enabled": camera.enabled, "running": bool(status.get("running")),
                        "exited": bool(status.get("exited")), "since": status.get("since"),
                        "schedule": _describe_schedule(camera.schedule), "due": due})
    sync = runner.sync_status()
    queued = _rows(events, lock, "SELECT COUNT(*) FROM crossings WHERE event_uuid IS NOT NULL "
                                 "AND sync_status IS NULL")
    last_sync = _rows(events, lock, "SELECT MAX(synced_at) FROM crossings")
    return {
        "site": config.setting("site.name"),
        "today": {"in": today["in"], "out": today["out"], "inside": max(0, today["in"] - today["out"]),
                  "unique_faces": len(face_list),
                  "visitors": sum(1 for f in face_list if f["kind"] == "visitor"),
                  "staff": sum(1 for f in face_list if f["kind"] == "staff"),
                  "items": sum(g["today"] for g in groups), "item_types": sum(1 for g in groups if g["today"])},
        "week": foot["days"], "hourly": foot["hourly_today"],
        "cameras": cameras,
        "sync": {"running": bool(sync.get("running")), "enabled": config.setting("s2t.enabled") == "1",
                 "queued": queued[0][0] if queued else 0,
                 "last": last_sync[0][0] if last_sync else None},
        "activity": state["activity"].recent(8),
        "password_set": bool(config.setting("console.password")),
    }
