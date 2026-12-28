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
              GET  /api/people/day_events   all crossing & sighting events of one day with snapshots
              GET  /api/people/face_events  all events for one face/identity with filter facets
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
import logging
from pathlib import Path
from . import evidence as media_store

log = logging.getLogger("animesha.site_api")

from .config_store import ConfigStore, parse_line, parse_schedule, schedule_allows
from .strangers import is_stranger_label

PROJECT = Path(__file__).resolve().parent.parent
MEDIA_ROOTS = ("known_faces", "data/faces", "data/belt_items", "data/probe", "data/snapshots", "data/uploads")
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
    unique_closed = {r["period_date"]: r["unique_visitors"] for r in _rows(
        connection, lock, "SELECT period_date, unique_visitors FROM daily_visitor_counts "
                          "WHERE period_date >= ?", (first.isoformat(),))}
    unique_live = {r["d"]: int(r["c"]) for r in _rows(
        connection, lock,
        "SELECT substr(ts, 1, 10) AS d, COUNT(DISTINCT name) AS c "
        "FROM events WHERE ts >= ? AND name != 'Unknown' GROUP BY substr(ts, 1, 10)",
        (first.isoformat(),),
    )}
    unique = {**unique_live, **unique_closed}
    return {
        "days": [{"date": d, **v, "unique": unique.get(d)} for d, v in per_day.items()],
        "hourly_today": hourly,
        "staff_crossings": len(workers),
    }


def _event_select_cols(connection: sqlite3.Connection, lock: threading.Lock) -> str:
    cols = {r[1] for r in _rows(connection, lock, "PRAGMA table_info(events)")}
    base = "id, ts, camera_id, name, similarity, image_path, candidate"
    if "expression" in cols:
        base += ", expression"
    if "expression_score" in cols:
        base += ", expression_score"
    return base


def faces(connection, lock, days: float = 1.0, limit: int = 300) -> list[dict]:
    """Every distinct face seen in the window: staff by name, strangers by their id."""
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = _rows(connection, lock,
                 "SELECT name, MIN(ts) AS first_seen, MAX(ts) AS last_seen, COUNT(*) AS sightings, "
                 "       MAX(similarity) AS best, GROUP_CONCAT(DISTINCT camera_id) AS cameras, "
                 "       MAX(id) AS event_id "
                 "FROM events WHERE ts >= ? AND name != 'Unknown' GROUP BY name "
                 "ORDER BY last_seen DESC LIMIT ?", (since, limit))
    # Prefer the best saved crop within the window, falling back to the face's
    # historical crop (stranger crops are saved once when first discovered).
    pictures_all = {r["name"]: r["image_path"] for r in _rows(
        connection, lock,
        "SELECT name, image_path, MAX(similarity) FROM events "
        "WHERE image_path IS NOT NULL GROUP BY name")}
    pictures_win = {r["name"]: r["image_path"] for r in _rows(
        connection, lock,
        "SELECT name, image_path, MAX(similarity) FROM events "
        "WHERE ts >= ? AND image_path IS NOT NULL GROUP BY name", (since,))}
    pictures = {**pictures_all, **pictures_win}

    expr_counts_by_name: dict[str, dict[str, int]] = {}
    latest_expr_by_name: dict[str, str] = {}
    cols = {r[1] for r in _rows(connection, lock, "PRAGMA table_info(events)")}
    if "expression" in cols:
        for er in _rows(
            connection, lock,
            "SELECT name, expression, COUNT(*) AS cnt FROM events "
            "WHERE ts >= ? AND name != 'Unknown' AND expression IS NOT NULL "
            "GROUP BY name, expression ORDER BY cnt DESC", (since,),
        ):
            expr_counts_by_name.setdefault(er["name"], {})[er["expression"]] = int(er["cnt"])
        for lr in _rows(
            connection, lock,
            "SELECT name, expression, MAX(id) FROM events "
            "WHERE ts >= ? AND name != 'Unknown' AND expression IS NOT NULL GROUP BY name", (since,),
        ):
            latest_expr_by_name[lr["name"]] = lr["expression"]

    out = []
    for r in rows:
        name = r["name"]
        ecounts = expr_counts_by_name.get(name, {})
        dom_expr = latest_expr_by_name.get(name) or (next(iter(ecounts), None))
        out.append({"name": name, "kind": "visitor" if is_stranger_label(name) else "staff",
                    "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                    "sightings": r["sightings"], "best": round(r["best"] or 0, 3),
                    "event_id": r["event_id"],
                    "cameras": (r["cameras"] or "").split(","), "image": pictures.get(name),
                    "expression": dom_expr, "expressions": ecounts})
    return out


_SNAP_RE = re.compile(r"^cross_(\d+)_(in|out)_(\d+)\.(?:jpg|jpeg|png)$", re.IGNORECASE)


def _normalize_media_rel(raw: str | None, data_dir: Path | None) -> str | None:
    if not raw:
        return None
    norm = str(raw).strip().replace("\\", "/")
    if norm.startswith("/media?path="):
        import urllib.parse
        norm = urllib.parse.unquote(norm.split("?path=", 1)[1])
    if resolve_media(norm, data_dir) is None:
        return None
    if data_dir is not None:
        try:
            p = Path(norm)
            if p.is_absolute() and p.is_relative_to(data_dir):
                return "data/" + str(p.relative_to(data_dir)).replace("\\", "/")
        except Exception:
            pass
    return norm


def _index_camera_snapshots(data_dir: Path | None, camera_id: str) -> list[tuple[int, str, int, str]]:
    """Index cross_<track>_<dir>_<ms>.jpg files for fast historical crossing matching."""
    out: list[tuple[int, str, int, str]] = []
    search_roots = []
    if data_dir is not None:
        search_roots.append((data_dir / "snapshots" / camera_id, f"data/snapshots/{camera_id}"))
    proj_snap = PROJECT / "data" / "snapshots" / camera_id
    if data_dir is None or proj_snap.resolve() != (data_dir / "snapshots" / camera_id).resolve():
        search_roots.append((proj_snap, f"data/snapshots/{camera_id}"))
    seen_names: set[str] = set()
    for folder, rel_prefix in search_roots:
        for f in media_store.images(folder,"cross_*"):
            if f.name in seen_names:
                continue
            m = _SNAP_RE.match(f.name)
            if not m:
                continue
            seen_names.add(f.name)
            out.append((int(m.group(1)), m.group(2).lower(), int(m.group(3)), f"{rel_prefix}/{f.name}"))
    return out


def _ts_ms(ts_str: str | None) -> int | None:
    if not ts_str:
        return None
    try:
        return int(datetime.fromisoformat(str(ts_str)).timestamp() * 1000)
    except Exception:
        return None


def _match_crossing_snapshot(row: dict, data_dir: Path | None, snap_cache: dict[str, list]) -> str | None:
    stored = _normalize_media_rel(row.get("snapshot_path"), data_dir)
    if stored:
        return stored
    cam = str(row.get("camera_id") or "")
    if not cam:
        return None
    if cam not in snap_cache:
        snap_cache[cam] = _index_camera_snapshots(data_dir, cam)
    entries = snap_cache[cam]
    if not entries:
        return None
    target_ms = _ts_ms(row.get("ts"))
    if target_ms is None:
        return None
    tid = int(row.get("track_id") or -1)
    direction = str(row.get("direction") or "").lower()
    # 1. Exact track + direction match within 60s
    exact = [
        (abs(ms - target_ms), rel)
        for t, d, ms, rel in entries
        if t == tid and d == direction and abs(ms - target_ms) <= 60_000
    ]
    if exact:
        exact.sort(key=lambda x: x[0])
        return exact[0][1]
    # 2. Timestamp-only fallback within 3s (in case worker restarted & reset track IDs)
    near = [
        (abs(ms - target_ms), rel)
        for _t, _d, ms, rel in entries
        if abs(ms - target_ms) <= 3_000
    ]
    if near:
        near.sort(key=lambda x: x[0])
        return near[0][1]
    return None


def day_events(
    connection: sqlite3.Connection,
    lock: threading.Lock,
    data_dir: Path | None,
    day_str: str,
    camera: str | None = None,
    direction: str | None = None,
    kind: str | None = None,
    event_type: str | None = None,
    expression: str | None = None,
    q: str | None = None,
) -> dict:
    """All footfall crossing & face sighting events of a single calendar day with snapshots."""
    from .events import exclude_workers

    day_str = (day_str or date.today().isoformat()).strip()[:10]
    try:
        date.fromisoformat(day_str)
    except ValueError:
        day_str = date.today().isoformat()

    cols = {r[1] for r in _rows(connection, lock, "PRAGMA table_info(crossings)")}
    has_snap_col = "snapshot_path" in cols
    sel_cols = "id, ts, camera_id, track_id, direction, provisional, visit_id, identity, config_version"
    if has_snap_col:
        sel_cols += ", snapshot_path"

    crossing_rows = _rows(
        connection, lock,
        f"SELECT {sel_cols} FROM crossings WHERE ts LIKE ? ORDER BY ts ASC, id ASC",
        (f"{day_str}%",),
    )
    customers, workers = exclude_workers(crossing_rows)
    worker_ids = {int(r["id"]) for r in workers}

    ev_cols = _event_select_cols(connection, lock)
    sighting_rows = _rows(
        connection, lock,
        f"SELECT {ev_cols} FROM events WHERE ts LIKE ? ORDER BY ts ASC, id ASC",
        (f"{day_str}%",),
    )

    # Index named sightings per camera for matching nearest face to unnamed crossings
    sightings_by_cam: dict[str, list[tuple[int, dict]]] = {}
    day_sighting_events: list[dict] = []
    face_best_img: dict[str, str] = {}
    unique_face_names: set[str] = set()
    expr_summary: dict[str, int] = {}
    snap_cache: dict[str, list] = {}

    for sr in sighting_rows:
        sdict = dict(sr)
        sname = sdict.get("name") or "Unknown"
        sexpr = sdict.get("expression")
        sexpr_score = round(float(sdict["expression_score"]), 3) if sdict.get("expression_score") is not None else None
        if sname != "Unknown":
            unique_face_names.add(sname)
        if sexpr:
            expr_summary[sexpr] = expr_summary.get(sexpr, 0) + 1
        norm_img = _normalize_media_rel(sdict.get("image_path"), data_dir)
        if norm_img and sname != "Unknown" and sname not in face_best_img:
            face_best_img[sname] = norm_img
        sms = _ts_ms(sdict.get("ts"))
        if sms is not None and sname != "Unknown":
            sightings_by_cam.setdefault(str(sdict.get("camera_id") or ""), []).append((sms, sdict))
        if sname != "Unknown":
            is_staff_sighting = not is_stranger_label(sname)
            day_sighting_events.append({
                "id": int(sdict["id"]),
                "event_kind": "sighting",
                "ts": sdict["ts"],
                "camera_id": sdict["camera_id"],
                "track_id": None,
                "direction": None,
                "provisional": False,
                "identity": sname if is_staff_sighting else None,
                "matched_face": sname,
                "display_name": sname,
                "kind": "staff" if is_staff_sighting else "visitor",
                "similarity": round(float(sdict.get("similarity") or 0.0), 3),
                "expression": sexpr,
                "expression_score": sexpr_score,
                "snapshot": norm_img or face_best_img.get(sname),
                "face_image": norm_img or face_best_img.get(sname),
            })

    all_crossings: list[dict] = []
    in_cust = out_cust = in_staff = out_staff = with_snap = 0
    cam_breakdown: dict[str, dict] = {}
    all_cameras: set[str] = set()

    for idx, cr in enumerate(crossing_rows, start=1):
        cdict = dict(cr)
        cid = str(cdict.get("camera_id") or "")
        all_cameras.add(cid)
        is_staff = int(cdict["id"]) in worker_ids
        dir_val = str(cdict.get("direction") or "in").lower()
        snap = _match_crossing_snapshot(cdict, data_dir, snap_cache)

        matched_face = cdict.get("identity")
        matched_face_img = face_best_img.get(matched_face) if matched_face else None
        matched_sim = None
        matched_expr = None
        matched_expr_score = None
        cms = _ts_ms(cdict.get("ts"))
        if cms is not None and cid in sightings_by_cam:
            best_dt = 8_001
            for sms, sdict in sightings_by_cam[cid]:
                if matched_face and sdict.get("name") != matched_face:
                    continue
                dt = abs(sms - cms)
                if dt < best_dt:
                    best_dt = dt
                    if not matched_face:
                        matched_face = sdict.get("name")
                        matched_sim = round(float(sdict.get("similarity") or 0.0), 3)
                        matched_face_img = _normalize_media_rel(sdict.get("image_path"), data_dir) or face_best_img.get(matched_face)
                    if sdict.get("expression"):
                        matched_expr = sdict.get("expression")
                        matched_expr_score = round(float(sdict["expression_score"]), 3) if sdict.get("expression_score") is not None else None

        if not snap and matched_face_img:
            snap = matched_face_img

        if snap:
            with_snap += 1
        if is_staff:
            if dir_val == "in":
                in_staff += 1
            elif dir_val == "out":
                out_staff += 1
        else:
            if dir_val == "in":
                in_cust += 1
            elif dir_val == "out":
                out_cust += 1

        cb = cam_breakdown.setdefault(cid, {"camera_id": cid, "in": 0, "out": 0, "staff": 0, "total": 0})
        cb["total"] += 1
        if is_staff:
            cb["staff"] += 1
        elif dir_val == "in":
            cb["in"] += 1
        elif dir_val == "out":
            cb["out"] += 1

        display_name = cdict.get("identity") or matched_face or f"Visitor #{cdict.get('track_id')}"
        all_crossings.append({
            "event_no": idx,
            "id": int(cdict["id"]),
            "event_kind": "crossing",
            "ts": cdict["ts"],
            "camera_id": cid,
            "track_id": int(cdict.get("track_id") or 0),
            "direction": dir_val,
            "provisional": bool(cdict.get("provisional")),
            "visit_id": cdict.get("visit_id"),
            "identity": cdict.get("identity"),
            "matched_face": matched_face,
            "matched_similarity": matched_sim,
            "expression": matched_expr,
            "expression_score": matched_expr_score,
            "display_name": display_name,
            "kind": "staff" if is_staff else "visitor",
            "snapshot": snap,
            "face_image": matched_face_img,
        })

    for s_idx, se in enumerate(day_sighting_events, start=1):
        se["event_no"] = s_idx
        if se.get("camera_id"):
            all_cameras.add(se["camera_id"])

    # Apply filters (on crossings or sightings depending on event_type)
    req_type = (event_type or "crossings").strip().lower()
    if req_type == "sightings":
        base_events = list(reversed(day_sighting_events))
    elif req_type == "all":
        base_events = sorted(all_crossings + day_sighting_events, key=lambda e: e["ts"], reverse=True)
    else:
        base_events = list(reversed(all_crossings))

    cam_f = (camera or "").strip()
    dir_f = (direction or "").strip().lower()
    kind_f = (kind or "").strip().lower()
    expr_f = (expression or "").strip().lower()
    q_f = (q or "").strip().lower()

    filtered = []
    for ev in base_events:
        if cam_f and cam_f != "all" and ev.get("camera_id") != cam_f:
            continue
        if dir_f and dir_f != "all" and (ev.get("direction") or "") != dir_f:
            continue
        if kind_f and kind_f != "all" and ev.get("kind") != kind_f:
            continue
        if expr_f and expr_f != "all" and (ev.get("expression") or "").lower() != expr_f:
            continue
        if q_f:
            hay = f"{ev.get('display_name', '')} {ev.get('matched_face', '')} {ev.get('expression', '')} {ev.get('camera_id', '')} #{ev.get('track_id', '')} {ev.get('ts', '')}".lower()
            if q_f not in hay:
                continue
        filtered.append(ev)

    return {
        "day": day_str,
        "summary": {
            "total": len(all_crossings),
            "customer_total": len(customers),
            "in": in_cust,
            "out": out_cust,
            "net": in_cust - out_cust,
            "staff_in": in_staff,
            "staff_out": out_staff,
            "staff_crossings": len(workers),
            "with_snapshot": with_snap,
            "unique_faces": len(unique_face_names),
            "sightings_total": len(day_sighting_events),
        },
        "cameras": sorted(c for c in all_cameras if c),
        "available_expressions": sorted(expr_summary.keys(), key=lambda k: (-expr_summary[k], k)),
        "expressions_summary": expr_summary,
        "breakdown": sorted(cam_breakdown.values(), key=lambda b: b["total"], reverse=True),
        "events": filtered,
        "all_crossings_count": len(all_crossings),
        "all_sightings_count": len(day_sighting_events),
    }


def _staff_profile_image(known_faces_dir: Path, name: str) -> str | None:
    folder = known_faces_dir / name
    if not folder.is_dir():
        return None
    for f in sorted(folder.iterdir()):
        if f.is_file() and f.suffix.lower() in (".jpg", ".jpeg", ".png"):
            try:
                return str(f.resolve().relative_to(PROJECT)).replace("\\", "/")
            except ValueError:
                return None
    return None


def face_events(
    connection: sqlite3.Connection,
    lock: threading.Lock,
    data_dir: Path | None,
    known_faces_dir: Path,
    name: str,
    day: str | None = None,
    direction: str | None = None,
    camera: str | None = None,
    event_kind: str | None = None,
    expression: str | None = None,
    has_snapshot: bool = False,
    q: str | None = None,
) -> dict:
    """All sighting and linked crossing events for one distinct face (staff or visitor) with filter facets."""
    target_name = " ".join(str(name or "").split())
    if not target_name:
        return {"error": "face name is required"}

    is_visitor = is_stranger_label(target_name)
    ev_cols = _event_select_cols(connection, lock)
    sighting_rows = _rows(
        connection, lock,
        f"SELECT {ev_cols} FROM events WHERE LOWER(name) = LOWER(?) ORDER BY ts DESC, id DESC LIMIT 2000",
        (target_name,),
    )
    img_rows = _rows(
        connection, lock,
        f"SELECT {ev_cols} FROM events WHERE LOWER(name) = LOWER(?) AND image_path IS NOT NULL "
        "ORDER BY similarity DESC, id DESC LIMIT 25",
        (target_name,),
    )
    seen_sids = {int(r["id"]) for r in sighting_rows}
    for ir in img_rows:
        if int(ir["id"]) not in seen_sids:
            sighting_rows.append(ir)
            seen_sids.add(int(ir["id"]))

    stats_rows = _rows(
        connection, lock,
        "SELECT MIN(ts) AS min_ts, MAX(ts) AS max_ts, COUNT(*) AS cnt, MAX(similarity) AS max_sim "
        "FROM events WHERE LOWER(name) = LOWER(?)",
        (target_name,),
    )
    all_day_rows = _rows(
        connection, lock,
        "SELECT DISTINCT substr(ts, 1, 10) AS d FROM events WHERE LOWER(name) = LOWER(?)",
        (target_name,),
    )

    cols = {r[1] for r in _rows(connection, lock, "PRAGMA table_info(crossings)")}
    has_snap_col = "snapshot_path" in cols
    sel_cols = "id, ts, camera_id, track_id, direction, provisional, visit_id, identity"
    if has_snap_col:
        sel_cols += ", snapshot_path"

    direct_crossings = _rows(
        connection, lock,
        f"SELECT {sel_cols} FROM crossings WHERE LOWER(identity) = LOWER(?) ORDER BY ts DESC, id DESC LIMIT 500",
        (target_name,),
    )

    snap_cache: dict[str, list] = {}
    events_out: list[dict] = []
    seen_crossing_ids: set[int] = set()
    best_crop: str | None = None
    best_crop_sim: float = -1.0
    cameras_set: set[str] = set()
    days_set: set[str] = set()
    sightings_count = 0
    crossings_count = 0
    in_count = 0
    out_count = 0
    best_sim = 0.0
    first_seen: str | None = None
    last_seen: str | None = None

    for cr in direct_crossings:
        cdict = dict(cr)
        cid_int = int(cdict["id"])
        seen_crossing_ids.add(cid_int)
        snap = _match_crossing_snapshot(cdict, data_dir, snap_cache)
        dval = str(cdict.get("direction") or "in").lower()
        cam = str(cdict.get("camera_id") or "")
        ts_val = cdict["ts"]
        cameras_set.add(cam)
        days_set.add(ts_val[:10])
        crossings_count += 1
        if dval == "in":
            in_count += 1
        elif dval == "out":
            out_count += 1
        if first_seen is None or ts_val < first_seen:
            first_seen = ts_val
        if last_seen is None or ts_val > last_seen:
            last_seen = ts_val
        events_out.append({
            "id": cid_int,
            "event_kind": "crossing",
            "ts": ts_val,
            "date": ts_val[:10],
            "camera_id": cam,
            "track_id": int(cdict.get("track_id") or 0),
            "direction": dval,
            "provisional": bool(cdict.get("provisional")),
            "name": target_name,
            "similarity": None,
            "snapshot": snap,
            "link_type": "direct",
        })

    # For visitors (whose crossing row leaves `identity` NULL so they are counted as customers),
    # find close-in-time unnamed crossings on the same camera (+-4s) so directional IN/OUT crossings appear too.
    sighting_dicts = [dict(r) for r in sighting_rows]
    candidate_crossings_by_day: dict[str, list[dict]] = {}
    if sighting_dicts and is_visitor:
        sighting_days = sorted({r["ts"][:10] for r in sighting_dicts if r.get("ts")})
        for d in sighting_days[:30]:
            c_rows = _rows(
                connection, lock,
                f"SELECT {sel_cols} FROM crossings WHERE ts LIKE ? AND identity IS NULL ORDER BY ts ASC",
                (f"{d}%",),
            )
            candidate_crossings_by_day[d] = [dict(r) for r in c_rows]

    for sdict in sighting_dicts:
        ts_val = sdict["ts"]
        cam = str(sdict.get("camera_id") or "")
        sim = round(float(sdict.get("similarity") or 0.0), 3)
        sexpr = sdict.get("expression")
        sexpr_score = round(float(sdict["expression_score"]), 3) if sdict.get("expression_score") is not None else None
        img = _normalize_media_rel(sdict.get("image_path"), data_dir)
        cameras_set.add(cam)
        days_set.add(ts_val[:10])
        sightings_count += 1
        if sim > best_sim:
            best_sim = sim
        if img and sim >= best_crop_sim:
            best_crop = img
            best_crop_sim = sim
        if first_seen is None or ts_val < first_seen:
            first_seen = ts_val
        if last_seen is None or ts_val > last_seen:
            last_seen = ts_val

        # Match nearest unnamed crossing within +-4s on same camera
        linked_snap = None
        sms = _ts_ms(ts_val)
        if sms is not None and is_visitor:
            day_cands = candidate_crossings_by_day.get(ts_val[:10], [])
            closest = None
            best_dt = 4_001
            for cd in day_cands:
                if str(cd.get("camera_id") or "") != cam:
                    continue
                cms = _ts_ms(cd.get("ts"))
                if cms is None:
                    continue
                dt = abs(cms - sms)
                if dt < best_dt:
                    best_dt = dt
                    closest = cd
            if closest is not None:
                c_id = int(closest["id"])
                c_snap = _match_crossing_snapshot(closest, data_dir, snap_cache)
                if not img and c_snap:
                    linked_snap = c_snap
                if c_id not in seen_crossing_ids:
                    seen_crossing_ids.add(c_id)
                    c_dir = str(closest.get("direction") or "in").lower()
                    crossings_count += 1
                    if c_dir == "in":
                        in_count += 1
                    elif c_dir == "out":
                        out_count += 1
                    events_out.append({
                        "id": c_id,
                        "event_kind": "crossing",
                        "ts": closest["ts"],
                        "date": closest["ts"][:10],
                        "camera_id": cam,
                        "track_id": int(closest.get("track_id") or 0),
                        "direction": c_dir,
                        "provisional": bool(closest.get("provisional")),
                        "name": target_name,
                        "similarity": sim,
                        "expression": sexpr,
                        "expression_score": sexpr_score,
                        "snapshot": c_snap or img,
                        "link_type": "matched_time",
                    })

        events_out.append({
            "id": int(sdict["id"]),
            "event_kind": "sighting",
            "ts": ts_val,
            "date": ts_val[:10],
            "camera_id": cam,
            "track_id": None,
            "direction": None,
            "provisional": False,
            "name": target_name,
            "similarity": sim,
            "expression": sexpr,
            "expression_score": sexpr_score,
            "candidate": sdict.get("candidate"),
            "snapshot": img or linked_snap,
            "link_type": "direct",
        })

    if not best_crop and not is_visitor:
        best_crop = _staff_profile_image(known_faces_dir, target_name)

    if stats_rows:
        st = dict(stats_rows[0])
        if st.get("min_ts") and (first_seen is None or st["min_ts"] < first_seen):
            first_seen = st["min_ts"]
        if st.get("max_ts") and (last_seen is None or st["max_ts"] > last_seen):
            last_seen = st["max_ts"]
        if st.get("cnt"):
            sightings_count = max(sightings_count, int(st["cnt"]))
        if st.get("max_sim") is not None:
            best_sim = max(best_sim, round(float(st["max_sim"]), 3))
    for dr in all_day_rows:
        if dr["d"]:
            days_set.add(dr["d"])

    events_out.sort(key=lambda e: (e["ts"], 1 if e["event_kind"] == "crossing" else 0), reverse=True)

    expr_counts: dict[str, int] = {}
    for ev in events_out:
        if ev.get("expression"):
            expr_counts[ev["expression"]] = expr_counts.get(ev["expression"], 0) + 1
    dom_expr = max(expr_counts.items(), key=lambda kv: kv[1])[0] if expr_counts else None

    day_f = (day or "").strip()
    dir_f = (direction or "").strip().lower()
    cam_f = (camera or "").strip()
    kind_f = (event_kind or "").strip().lower()
    expr_f = (expression or "").strip().lower()
    q_f = (q or "").strip().lower()

    filtered = []
    for ev in events_out:
        if day_f and day_f != "all" and ev["date"] != day_f:
            continue
        if cam_f and cam_f != "all" and ev["camera_id"] != cam_f:
            continue
        if kind_f and kind_f != "all" and ev["event_kind"] != kind_f:
            continue
        if dir_f and dir_f != "all" and (ev.get("direction") or "") != dir_f:
            continue
        if expr_f and expr_f != "all" and (ev.get("expression") or "").lower() != expr_f:
            continue
        if has_snapshot and not ev.get("snapshot"):
            continue
        if q_f:
            hay = f"{ev.get('name', '')} {ev.get('expression', '')} {ev.get('camera_id', '')} {ev.get('ts', '')} {ev.get('direction', '')} {ev.get('candidate', '')} #{ev.get('track_id', '')}".lower()
            if q_f not in hay:
                continue
        filtered.append(ev)

    return {
        "profile": {
            "name": target_name,
            "kind": "visitor" if is_visitor else "staff",
            "image": best_crop,
            "first_seen": first_seen,
            "last_seen": last_seen,
            "total_events": len(events_out),
            "sightings_count": sightings_count,
            "crossings_count": crossings_count,
            "in_count": in_count,
            "out_count": out_count,
            "best_similarity": round(best_sim, 3),
            "dominant_expression": dom_expr,
            "expressions": expr_counts,
        },
        "available_days": sorted(days_set, reverse=True),
        "available_cameras": sorted(c for c in cameras_set if c),
        "available_expressions": sorted(expr_counts.keys(), key=lambda k: (-expr_counts[k], k)),
        "events": filtered,
        "total_unfiltered": len(events_out),
    }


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


def recent_items(
    belt_db: Path,
    limit: int = 60,
    day: str | None = None,
    camera: str | None = None,
) -> list[dict]:
    connection = _belt(belt_db)
    if connection is None:
        return []
    try:
        where: list[str] = []
        params: list[object] = []
        day_clean = (day or "").strip()[:10]
        if day_clean and day_clean.lower() != "all":
            where.append("substr(i.ts, 1, 10) = ?")
            params.append(day_clean)
        cam_clean = (camera or "").strip()
        if cam_clean and cam_clean.lower() != "all":
            where.append("i.camera_id = ?")
            params.append(cam_clean)
        where_sql = ("WHERE " + " AND ".join(where) + " ") if where else ""
        rows = connection.execute(
            "SELECT i.id, i.ts, i.track_id, i.direction, i.camera_id, i.camera_id AS camera, "
            "       i.image, i.provisional, i.counted_by, "
            "       g.id AS group_id, COALESCE(g.name, 'Type ' || g.id) AS label, d.ref "
            "FROM items i JOIN item_groups g ON g.id = i.group_id "
            "JOIN deliveries d ON d.id = i.delivery_id "
            f"{where_sql}"
            "ORDER BY i.ts DESC, i.id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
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


def _delivery_source_type(camera_id: str | None, ref: str | None = None, has_video_time: bool = False) -> tuple[str, str]:
    """Classify a belt delivery as Uploaded Video Sample vs Live Feed from Camera."""
    cam = (camera_id or "").strip().lower()
    r = (ref or "").strip().upper()
    if cam.startswith("video") or cam in ("upload", "file") or has_video_time or r.startswith(("DELIV_", "CONVEYOR_VIDEO_")):
        return "video", "Uploaded Video Sample"
    return "live", "Live Feed from Camera"


def deliveries(belt_db: Path, days: int = 30) -> list[dict]:
    connection = _belt(belt_db)
    if connection is None:
        return []
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    try:
        cols = {c[1] for c in connection.execute("PRAGMA table_info(items)").fetchall()}
        vtime_agg = "COALESCE(SUM(CASE WHEN i.video_time IS NOT NULL THEN 1 ELSE 0 END), 0)" if "video_time" in cols else "0"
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

            # Quick item count & tag statistics
            item_stats = connection.execute(
                "SELECT COUNT(i.id) AS total_items, "
                "  COALESCE(SUM(CASE WHEN g.name IS NOT NULL AND trim(g.name) != '' THEN 1 ELSE 0 END), 0) AS tagged_items, "
                f"  {vtime_agg} AS video_time_items "
                "FROM items i JOIN item_groups g ON g.id = i.group_id "
                "WHERE i.delivery_id = ?", (d["id"],)).fetchone()
            tot_items = int(item_stats["total_items"] or 0) if item_stats else 0
            tag_items = int(item_stats["tagged_items"] or 0) if item_stats else 0
            has_vtime = bool(item_stats and int(item_stats["video_time_items"] or 0) > 0)
            src_type, src_label = _delivery_source_type(d["camera_id"], d["ref"], has_vtime)

            out.append({"id": d["id"], "ref": d["ref"], "camera": d["camera_id"],
                        "source_type": src_type, "source_label": src_label,
                        "started": d["started"], "ended": d["ended"], "lines": lines,
                        "total": sum(line["counted"] for line in lines),
                        "total_items": tot_items,
                        "tagged_items": tag_items,
                        "untagged_items": max(0, tot_items - tag_items)})
        return out
    finally:
        connection.close()


def delivery_details(belt_db: Path, delivery_id: int | None = None, ref: str | None = None) -> dict:
    """Full classification report, categories breakdown, and item-by-item log for a delivery."""
    connection = _belt(belt_db)
    if connection is None:
        return {"error": "belt database not available"}
    try:
        if delivery_id:
            d = connection.execute("SELECT * FROM deliveries WHERE id = ?", (delivery_id,)).fetchone()
        elif ref:
            d = connection.execute("SELECT * FROM deliveries WHERE ref = ? ORDER BY id DESC LIMIT 1", (ref,)).fetchone()
        else:
            d = connection.execute("SELECT * FROM deliveries ORDER BY id DESC LIMIT 1").fetchone()

        if not d:
            return {"error": "delivery not found"}

        did = d["id"]
        expected_raw = json.loads(d["expected"]) if d["expected"] else {}
        expected = {str(k).lower(): v for k, v in expected_raw.items()}

        # Categories breakdown
        cat_rows = connection.execute(
            "SELECT g.id AS group_id, g.name AS custom_name, "
            "  COALESCE(g.name, 'Type ' || g.id) AS tag, "
            "  g.sample AS sample_image, "
            "  SUM(CASE WHEN i.direction='in' THEN 1 ELSE 0 END) AS in_count, "
            "  SUM(CASE WHEN i.direction!='in' THEN 1 ELSE 0 END) AS out_count, "
            "  SUM(CASE WHEN i.direction='in' THEN 1 ELSE 0 END) - "
            "  SUM(CASE WHEN i.direction!='in' THEN 1 ELSE 0 END) AS net, "
            "  COUNT(i.id) AS total_items "
            "FROM items i JOIN item_groups g ON g.id = i.group_id "
            "WHERE i.delivery_id = ? "
            "GROUP BY g.id ORDER BY total_items DESC", (did,)).fetchall()

        categories = []
        tagged_items_total = 0
        untagged_items_total = 0
        for r in cat_rows:
            is_tagged = bool(r["custom_name"] and r["custom_name"].strip())
            if is_tagged:
                tagged_items_total += r["total_items"]
            else:
                untagged_items_total += r["total_items"]
            categories.append({
                "group_id": r["group_id"],
                "name": r["tag"],
                "custom_name": r["custom_name"],
                "is_tagged": is_tagged,
                "in": r["in_count"],
                "out": r["out_count"],
                "net": r["net"],
                "sample": r["sample_image"],
                "total": r["total_items"]
            })

        # Items list (Item-by-Item Classification Log)
        cols = [c[1] for c in connection.execute("PRAGMA table_info(items)").fetchall()]
        vtime_select = "i.video_time, " if "video_time" in cols else "NULL AS video_time, "
        item_rows = connection.execute(
            "SELECT i.id, i.group_id, g.name AS custom_name, "
            "  COALESCE(g.name, 'Type ' || g.id) AS tag, "
            f"  i.ts, i.camera_id, i.track_id, i.direction, i.provisional, "
            f"  i.look_score, i.colour_score, i.size_ratio, i.area, i.image, {vtime_select}"
            "  COALESCE(i.counted_by, 'line') AS counted_by "
            "FROM items i JOIN item_groups g ON g.id = i.group_id "
            "WHERE i.delivery_id = ? "
            "ORDER BY i.id ASC", (did,)).fetchall()

        has_video_time = any(
            ("video_time" in it.keys() and it["video_time"] is not None)
            for it in item_rows
        )
        source_type, source_label = _delivery_source_type(d["camera_id"], d["ref"], has_video_time)

        import re
        base_snap_ts = None
        if source_type == "video":
            for it in item_rows:
                img = it["image"] or ""
                m = re.search(r'_(\d{10,14})\.jpg', img)
                if m:
                    base_snap_ts = float(m.group(1)) / 1000.0
                    break

        started_dt = None
        try:
            started_dt = datetime.fromisoformat(d["started"]) if d["started"] else None
        except Exception:
            started_dt = None

        items = []
        for idx, it in enumerate(item_rows):
            is_tagged = bool(it["custom_name"] and it["custom_name"].strip())
            v_sec = None
            if source_type == "video":
                v_sec = it["video_time"] if "video_time" in it.keys() and it["video_time"] is not None else None
                if v_sec is None and it["image"] and base_snap_ts is not None:
                    m = re.search(r'_(\d{10,14})\.jpg', it["image"])
                    if m:
                        v_sec = max(0.0, round((float(m.group(1)) / 1000.0) - base_snap_ts + 1.0, 2))
            captured_offset = None
            if started_dt and it["ts"]:
                try:
                    ts_dt = datetime.fromisoformat(it["ts"])
                    if ts_dt.tzinfo is None and started_dt.tzinfo is not None:
                        ts_dt = ts_dt.replace(tzinfo=started_dt.tzinfo)
                    elif ts_dt.tzinfo is not None and started_dt.tzinfo is None:
                        started_dt_cmp = started_dt.replace(tzinfo=ts_dt.tzinfo)
                        captured_offset = max(0.0, round((ts_dt - started_dt_cmp).total_seconds(), 1))
                    if captured_offset is None:
                        captured_offset = max(0.0, round((ts_dt - started_dt).total_seconds(), 1))
                except Exception:
                    captured_offset = None
            items.append({
                "id": it["id"],
                "item_no": idx + 1,
                "group_id": it["group_id"],
                "tag": it["tag"],
                "custom_name": it["custom_name"],
                "is_tagged": is_tagged,
                "ts": it["ts"],
                "captured_offset_sec": captured_offset,
                "source_type": source_type,
                "camera_id": it["camera_id"],
                "track_id": it["track_id"],
                "direction": it["direction"],
                "provisional": bool(it["provisional"]),
                "look_score": round(it["look_score"], 4) if it["look_score"] is not None else None,
                "colour_score": round(it["colour_score"], 4) if it["colour_score"] is not None else None,
                "video_time": round(v_sec, 2) if v_sec is not None else None,
                "size_ratio": round(it["size_ratio"], 2) if it["size_ratio"] is not None else 1.0,
                "area": it["area"],
                "image": it["image"]
            })

        # Check for contact sheet / report grid
        sheet_path = None
        d_ref = d["ref"]
        for cand in [
            f"data/belt_items/{d_ref}/delivery_report_grid.jpg",
            f"test_screenshots/conveyor_delivery/{d_ref}/delivery_report_grid.jpg",
            "test_screenshots/conveyor_delivery/TEST_CONVEYOR_1/delivery_report_grid.jpg"
        ]:
            if media_store.exists(belt_db.parent.parent / cand) or media_store.exists(cand):
                sheet_path = cand
                break

        return {
            "delivery": {
                "id": d["id"],
                "ref": d["ref"],
                "camera": d["camera_id"],
                "source_type": source_type,
                "source_label": source_label,
                "started": d["started"],
                "ended": d["ended"],
                "expected": expected_raw,
                "status": "Closed" if d["ended"] else "Counting"
            },
            "summary": {
                "total_counted": len(items),
                "categories_count": len(categories),
                "tagged_count": tagged_items_total,
                "untagged_count": untagged_items_total,
                "expected_total": sum(expected_raw.values()) if expected_raw else None
            },
            "categories": categories,
            "items": items,
            "sheet_image": sheet_path
        }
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
    normalized = media_store.key(raw) if media_store.ACTIVE else None
    candidate = Path(normalized or raw)
    candidate = (candidate if candidate.is_absolute() else PROJECT / candidate).resolve()
    roots = [(PROJECT / root).resolve() for root in MEDIA_ROOTS]
    if data_dir is not None:
        roots += [(data_dir / sub).resolve() for sub in ("belt_items", "faces", "probe", "snapshots")]
    if not any(candidate.is_relative_to(root) for root in roots) or not media_store.exists(candidate):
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
        if camera.role in ("face", "count") and runner.status(camera.slot).get("running"):
            _restart_if_running(runner, camera, state["activity"], why)
            restarted.append(camera.label or camera.slot)
    return restarted


def merge_visitors(state: dict, payload: dict) -> dict:
    """Merge split Unknown-NNN visitor clusters or run staff-reclaim + deduplication."""
    from .strangers import StrangerRegistry, is_stranger_label
    from .merge_strangers import apply_merges, reclaim_named

    runner = state["runner"]
    data_dir = runner.events_db.parent
    strangers_path = data_dir / "strangers.db"
    registry = StrangerRegistry(strangers_path)
    events_conn, lock = state["events"], state["lock"]

    auto = bool(payload.get("auto", False))
    sources = [str(s).strip() for s in (payload.get("sources") or []) if str(s).strip()]
    target = " ".join(str(payload.get("target") or "").split())

    reclaimed: dict[str, str] = {}
    auto_merged: dict[str, str] = {}
    updated_events = 0

    try:
        if auto:
            known_faces = Path(state["known_faces"])
            if known_faces.is_dir():
                try:
                    from .gallery import Gallery
                    from .pipeline import FacePipeline, DEFAULT_MATCH_THRESHOLD
                    from .ai.model_registry import resolve_default_models_dir
                    models_dir = Path(resolve_default_models_dir())
                    pipe = FacePipeline(models_dir=models_dir)
                    gal = Gallery.load_or_build(known_faces, models_dir / "known_faces.npz", pipe, force_rebuild=True)
                    with lock:
                        reclaimed = reclaim_named(registry, gal, runner.events_db, DEFAULT_MATCH_THRESHOLD, quiet=True)
                except Exception:
                    reclaimed = {}
            thr = payload.get("threshold")
            if thr is not None:
                registry.threshold = max(0.25, min(0.85, float(thr)))
            with lock:
                auto_merged = apply_merges(registry, runner.events_db, backup=True, quiet=True)
        else:
            if not sources or not target:
                raise ValueError("Specify both source face label(s) and a target label.")
            filtered_sources = [s for s in sources if s != target]
            if not filtered_sources:
                return {"ok": True, "updated_events": 0, "target": target, "sources": [], "restarted": []}
            with lock:
                for src in filtered_sources:
                    cur = events_conn.execute("UPDATE events SET name = ? WHERE name = ?", (target, src))
                    updated_events += int(cur.rowcount or 0)
                    if not is_stranger_label(target):
                        events_conn.execute("UPDATE crossings SET identity = ? WHERE LOWER(identity) = LOWER(?)", (target, src))
                events_conn.commit()
            if is_stranger_label(target):
                registry.relabel({s: target for s in filtered_sources})
            else:
                for s in filtered_sources:
                    registry.forget(s)
    finally:
        registry.close()

    summary_msg = (
        f"Auto-cleaned visitors ({len(reclaimed)} reclaimed, {len(auto_merged)} merged)"
        if auto
        else f"Merged {', '.join(sources)} -> {target} ({updated_events} sightings)"
    )
    state["activity"].add(summary_msg, "people")
    restarted = _restart_face_cameras(state, summary_msg)
    return {
        "ok": True,
        "reclaimed": reclaimed,
        "merged": auto_merged,
        "updated_events": updated_events,
        "target": target or None,
        "sources": sources,
        "restarted": restarted,
    }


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
    camera: str = "",
    order: str = "desc"
) -> dict:
    page = max(1, page)
    limit = max(1, min(100, limit))
    offset = (page - 1) * limit

    where_clauses = []
    params = []

    if camera.strip():
        where_clauses.append("camera_slot = ?")
        params.append(camera.strip())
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
    if route.startswith("/api/benchmark/"):
        import urllib.parse
        from .benchmark_api import handle_benchmark_api
        parsed = urllib.parse.urlparse(handler.path)
        qparams = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        res = handle_benchmark_api(parsed.path, "GET", qparams, None)
        if res:
            code, data = res
            handler._json(data, status=code)
            return True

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
    elif route == "/api/people/day_events":
        handler._json(day_events(
            events, lock, runner.events_db.parent,
            day_str=one("day") or date.today().isoformat(),
            camera=one("camera"),
            direction=one("direction"),
            kind=one("kind"),
            event_type=one("type") or one("event_type"),
            expression=one("expression"),
            q=one("q"),
        ))
    elif route == "/api/people/face_events":
        res = face_events(
            events, lock, runner.events_db.parent, Path(state["known_faces"]),
            name=one("name") or one("face_id") or "",
            day=one("day"),
            direction=one("direction"),
            camera=one("camera"),
            event_kind=one("event_kind") or one("type"),
            expression=one("expression"),
            has_snapshot=(one("has_snapshot") in ("1", "true", "yes")),
            q=one("q"),
        )
        if res.get("error"):
            handler._fail(res["error"], 400)
        else:
            handler._json(res)
    elif route == "/api/items/groups":
        handler._json({"groups": item_groups(runner.belt_db, days=int(one("days", "30") or 30))})
    elif route == "/api/items/recent":
        day_param = one("day")
        cam_param = one("camera")
        rows = recent_items(
            runner.belt_db,
            limit=int(one("limit", "60") or 60),
            day=day_param,
            camera=cam_param,
        )
        in_cnt = sum(1 for r in rows if (r.get("direction") or "").lower() == "in")
        out_cnt = sum(1 for r in rows if (r.get("direction") or "").lower() == "out")
        handler._json({
            "items": rows,
            "day": (day_param or "all").strip(),
            "summary": {"total": len(rows), "in": in_cnt, "out": out_cnt},
        })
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
    elif route == "/api/items/delivery/details":
        deliv_id = int(one("id")) if one("id") else None
        deliv_ref = one("ref")
        handler._json(delivery_details(runner.belt_db, delivery_id=deliv_id, ref=deliv_ref))
    elif route == "/api/deliveries/video_job_status":
        from .video_delivery_processor import VideoDeliveryProcessor
        job_id = one("job_id")
        job_data = VideoDeliveryProcessor.instance().get_job(job_id) if job_id else None
        if job_data:
            handler._json({"ok": True, "job": job_data})
        else:
            handler._fail("job not found", 404)
    elif route == "/api/deliveries/active_job":
        from .video_delivery_processor import VideoDeliveryProcessor
        active_job = VideoDeliveryProcessor.instance().get_active_or_latest_job()
        handler._json({"ok": True, "job": active_job})
    elif route == "/api/deliveries/uploaded_videos":
        from .video_delivery_processor import VideoDeliveryProcessor
        proc = VideoDeliveryProcessor.instance()
        handler._json({
            "ok": True,
            "videos": proc.list_uploaded_videos(),
            "jobs": proc.list_recent_jobs(100),
        })
    elif route == "/api/deliveries/check_video":
        from .video_delivery_processor import VideoDeliveryProcessor
        proc = VideoDeliveryProcessor.instance()
        vname = (one("filename") or one("name") or "").strip()
        matched_jobs = []
        with proc._lock:
            for j in proc.jobs.values():
                if vname and (j.video_name.lower() == vname.lower() or os.path.basename(j.video_path).lower() == vname.lower()):
                    matched_jobs.append(j.to_dict())
        handler._json({
            "ok": True,
            "filename": vname,
            "already_processed": len(matched_jobs) > 0,
            "jobs": matched_jobs,
        })
    elif route == "/api/deliveries/video_frame":
        import cv2
        video_name = one("video") or ""
        video_path = one("path") or ""
        from .video_delivery_processor import UPLOADS_DIR
        if not video_path and video_name:
            video_path = str(UPLOADS_DIR / video_name)
        elif video_path and not os.path.isabs(video_path):
            video_path = str(PROJECT / video_path)

        if not video_path or not os.path.exists(video_path):
            handler._fail("video not found", 404)
        else:
            try:
                cap = cv2.VideoCapture(video_path)
                if not cap.isOpened():
                    handler._fail("could not open video", 500)
                else:
                    req_frame = int(one("frame", "0") or 0)
                    if req_frame > 0:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, req_frame)
                    ok, frame = cap.read()
                    cap.release()
                    if not ok or frame is None:
                        handler._fail("could not read frame", 500)
                    else:
                        ok_enc, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                        if ok_enc:
                            handler._send(buf.tobytes(), "image/jpeg")
                        else:
                            handler._fail("encode error", 500)
            except Exception as e:
                handler._fail(str(e), 500)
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
    elif route == "/api/activity/recordings":
        import urllib.parse
        rec_cfg = (config.setting("activity.recordings_dir") or "").strip()
        shot_cfg = (config.setting("activity.screenshots_dir") or "").strip()
        rec_dir = Path(rec_cfg) if rec_cfg else None
        shot_dir = Path(shot_cfg) if shot_cfg else None

        def _nat_key(p):
            m = re.search(r"(\d+)", p.stem)
            return (0 if not m else 1, int(m.group(1)) if m else 0, p.name.lower())

        def _scan_dir(folder: Path | None, exts: set[str], kind: str, media_type: str):
            out = []
            if not folder or not folder.is_dir():
                return out
            # Ignore subdirectories/folders; only include top-level media files
            for p in sorted(folder.iterdir(), key=_nat_key):
                if not p.is_file() or p.suffix.lower() not in exts:
                    continue
                try:
                    st = p.stat()
                    q_name = urllib.parse.quote(p.name)
                    out.append({
                        "name": p.name,
                        "stem": p.stem,
                        "kind": kind,
                        "media_type": media_type,
                        "size_bytes": st.st_size,
                        "size_mb": round(st.st_size / (1024 * 1024), 2),
                        "modified_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                        "url": f"/api/activity/recording?kind={kind}&name={q_name}",
                        "thumb_url": f"/api/activity/recording_thumb?kind={kind}&name={q_name}&v={int(st.st_mtime)}",
                    })
                except OSError:
                    continue
            return out

        recs = _scan_dir(rec_dir, {".mp4", ".webm", ".mov"}, "recordings", "video")
        shots = _scan_dir(shot_dir, {".jpg", ".jpeg", ".png", ".webp"}, "screenshots", "image")
        handler._json({
            "recordings": recs,
            "screenshots": shots,
            "folders": [
                {
                    "kind": "recordings",
                    "label": "Recordings",
                    "path": rec_cfg,
                    "configured": bool(rec_cfg),
                    "exists": bool(rec_dir and rec_dir.is_dir()),
                    "count": len(recs),
                },
                {
                    "kind": "screenshots",
                    "label": "Screenshots",
                    "path": shot_cfg,
                    "configured": bool(shot_cfg),
                    "exists": bool(shot_dir and shot_dir.is_dir()),
                    "count": len(shots),
                },
            ],
        })
    elif route == "/api/activity/recording_thumb":
        import hashlib
        kind = (one("kind") or "recordings").strip().lower()
        base_cfg = (config.setting("activity.screenshots_dir" if kind == "screenshots" else "activity.recordings_dir") or "").strip()
        base_dir = Path(base_cfg) if base_cfg else None
        rec_name = Path(one("name") or "").name
        allowed_exts = {".jpg", ".jpeg", ".png", ".webp"} if kind == "screenshots" else {".mp4", ".webm", ".mov"}
        if not base_dir or not base_dir.is_dir():
            handler._fail("folder not configured", 404)
            return True
        resolved_dir = base_dir.resolve()
        target = (resolved_dir / rec_name).resolve() if rec_name else None
        if not target or target.parent != resolved_dir or target.suffix.lower() not in allowed_exts or not target.is_file():
            handler._fail("media not found", 404)
            return True

        thumb_cache_dir = runner.events_db.parent / "thumb_cache"
        thumb_cache_dir.mkdir(parents=True, exist_ok=True)
        cache_key = hashlib.md5(f"{target}:{target.stat().st_mtime_ns}".encode("utf-8")).hexdigest()[:16]
        cache_file = thumb_cache_dir / f"{cache_key}.jpg"
        if cache_file.is_file():
            handler._send(cache_file.read_bytes(), "image/jpeg")
            return True

        import cv2
        img = None
        if kind == "screenshots":
            img = media_store.imread(str(target))
        else:
            cap = cv2.VideoCapture(str(target))
            if cap.isOpened():
                tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                if tot > 15:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, min(15, tot // 6))
                ok_f, fr = cap.read()
                if not ok_f or fr is None:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok_f, fr = cap.read()
                cap.release()
                if ok_f and fr is not None:
                    img = fr
        if img is None:
            handler._fail("thumbnail unavailable", 404)
            return True
        h, w = img.shape[:2]
        if w > 360:
            img = cv2.resize(img, (360, max(1, int(round(h * 360.0 / w)))), interpolation=cv2.INTER_AREA)
        ok_enc, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not ok_enc:
            handler._fail("encode error", 500)
            return True
        raw_jpg = buf.tobytes()
        try:
            cache_file.write_bytes(raw_jpg)
        except OSError:
            pass
        handler._send(raw_jpg, "image/jpeg")
    elif route == "/api/activity/recording":
        kind = (one("kind") or "recordings").strip().lower()
        base_cfg = (config.setting("activity.screenshots_dir" if kind == "screenshots" else "activity.recordings_dir") or "").strip()
        base_dir = Path(base_cfg) if base_cfg else None
        rec_name = Path(one("name") or "").name
        allowed_exts = {".jpg", ".jpeg", ".png", ".webp"} if kind == "screenshots" else {".mp4", ".webm", ".mov"}
        if not base_dir or not base_dir.is_dir():
            handler._fail("folder not configured", 404)
            return True
        rec_dir = base_dir.resolve()
        target = (rec_dir / rec_name).resolve() if rec_name else None
        if not target or target.parent != rec_dir or target.suffix.lower() not in allowed_exts or not target.is_file():
            handler._fail("recording not found", 404)
        else:
            ctype_map = {
                ".mp4": "video/mp4",
                ".webm": "video/webm",
                ".mov": "video/quicktime",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".webp": "image/webp",
            }
            ctype = ctype_map.get(target.suffix.lower(), "application/octet-stream")
            file_size = target.stat().st_size
            range_hdr = handler.headers.get("Range") if hasattr(handler, "headers") else None
            start, end = 0, file_size - 1
            status_code = 200
            if range_hdr and range_hdr.startswith("bytes="):
                try:
                    spec = range_hdr[6:].split(",")[0].strip()
                    p0, p1 = spec.split("-", 1)
                    if p0:
                        start = max(0, int(p0))
                    if p1:
                        end = min(file_size - 1, int(p1))
                    if not p0 and p1:
                        start = max(0, file_size - int(p1))
                        end = file_size - 1
                    if start <= end < file_size:
                        status_code = 206
                    else:
                        start, end = 0, file_size - 1
                except ValueError:
                    start, end = 0, file_size - 1
            length = max(0, end - start + 1)
            handler.send_response(status_code)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Length", str(length))
            if status_code == 206:
                handler.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            handler.send_header("Cache-Control", "public, max-age=3600")
            handler.end_headers()
            with open(target, "rb") as vf:
                vf.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = vf.read(min(262144, remaining))
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
                    remaining -= len(chunk)
    elif route == "/api/test/status":
        slot = (one("camera") or config.setting("test.camera") or "").strip()
        src_type = config.setting("test.source_type") or "camera"
        vid_path = config.setting("test.video_path") or ""
        check_slot = "__test_video__" if src_type == "video" else slot
        proc_status = runner.status(check_slot) if check_slot else {"running": False}
        # Fallback check on live slot if source_type switched recently
        if not proc_status.get("running") and slot and check_slot != slot:
            alt = runner.status(slot)
            if alt.get("running") and alt.get("role") == "test":
                proc_status = alt
                check_slot = slot
        handler._json({
            "mode": config.setting("mode.operating") or "production",
            "camera": slot,
            "source_type": src_type,
            "video_path": vid_path,
            "stream_slot": check_slot,
            "line": config.setting("test.line") or "0.5,0.0,0.5,1.0",
            "flip": config.setting("test.flip") == "1",
            "conf": float(config.setting("test.conf") or 0.25),
            "running": bool(proc_status.get("running") and proc_status.get("role") == "test"),
            "stream_port": proc_status.get("stream_port"),
            "pid": proc_status.get("pid"),
        })
    elif route == "/api/test/config":
        from .test_config import TestConfigManager
        from .video_delivery_processor import VideoDeliveryProcessor
        mgr = TestConfigManager()
        state_obj = mgr.get_full_state()
        state_obj["uploaded_videos"] = VideoDeliveryProcessor.instance().list_uploaded_videos()
        handler._json(state_obj)
    elif route == "/api/test/profiles":
        from .test_config import TestConfigManager
        mgr = TestConfigManager()
        handler._json({"profiles": mgr.load_profiles()})
    elif route == "/api/test/counts":
        slot = (one("camera") or config.setting("test.camera") or "").strip()
        src_type = config.setting("test.source_type") or "camera"
        check_slot = "__test_video__" if src_type == "video" else slot
        proc_status = runner.status(check_slot) if check_slot else {}
        if not (proc_status.get("running") and proc_status.get("role") == "test") and slot:
            proc_status = runner.status(slot)
        is_test_running = bool(proc_status.get("running") and proc_status.get("role") == "test")
        port = proc_status.get("stream_port") if is_test_running else None
        counts = None
        if port:
            try:
                import urllib.request
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/counts", timeout=1.0) as r:
                    if r.status == 200:
                        counts = json.loads(r.read().decode("utf-8"))
            except Exception:
                pass

        if counts is None:
            counts = {"in": 0, "out": 0, "total": 0, "unique": 0, "active_tracks": 0, "fps": 0.0, "det_fps": 0.0, "recent": []}
            if is_test_running:
                state_file = runner.events_db.parent / "test_state.json"
                if state_file.is_file():
                    try:
                        import json
                        counts = json.loads(state_file.read_text(encoding="utf-8"))
                    except Exception:
                        pass
        handler._json(counts)
    elif route == "/api/test/reset":
        flag_file = runner.events_db.parent / "test_reset.flag"
        try:
            flag_file.write_text("reset", encoding="utf-8")
        except Exception:
            pass
        handler._json({"ok": True})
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
        camera = one("camera") or ""
        order = one("order", "desc") or "desc"
        handler._json(test_events_query(runner.events_db, page=page, limit=limit, label=label, direction=direction, product=product, status=status, search=search, camera=camera, order=order))
    elif route == "/api/test/items":
        handler._json(test_items_summary(runner.events_db))
    elif route == "/api/test/testnow/status":
        handler._json(_testnow_status(runner.events_db.parent))
    elif route == "/api/ai/catalog":
        from .ai.model_registry import ModelRegistry, resolve_default_models_dir
        from .tracking.tracker_registry import TrackerRegistry
        from .camera_ai_config import PURPOSES
        mreg = ModelRegistry()
        mreg.set_models_dir(resolve_default_models_dir())
        mreg.ensure_standard_registered()
        mreg.discover_models_dir()
        models = mreg.list_models(verified_only=True)
        # Add upgraded non-neural Conveyor Motion Assisted detector descriptor
        models_with_motion = list(models) + [{
            "model_id": "conveyor_motion_assisted",
            "display_name": "Conveyor Motion Detector (MOG2 + Lab + Optical Flow)",
            "model_type": "Non-Neural Motion & Flow",
            "capability": "motion_analysis",
            "file_name": "conveyor_motion_detector",
            "input_resolution": [420, 420],
            "classes": ["sack / bag", "moving_item"],
            "class_count": 2,
            "default_confidence": 0.25,
            "default_nms": 0.50,
            "file_size_bytes": 0,
            "file_size_mb": 0.0,
            "sha256": None,
            "is_verified": True,
            "status": "ready",
            "error_message": None,
            "compatible_engine": "opencv_motion",
            "capabilities_meta": {
                "has_person": False,
                "has_sack_class": True,
                "has_box_class": False,
                "has_bag_approx": True,
                "has_face": False,
                "is_open_vocab_compiled": False,
                "class_count": 2,
            },
        }]
        treg = TrackerRegistry()
        treg.ensure_standard_registered()
        handler._json({
            "purposes": list(PURPOSES.values()),
            "models": models_with_motion,
            "trackers": treg.list_trackers(),
            "presets": config.list_ai_presets(),
        })
    elif route == "/api/cameras/ai-config":
        slot = (one("slot") or "").strip()
        cam = config.camera(slot)
        if cam is None:
            handler._fail(f"Camera {slot!r} not found", 404)
            return True
        from .ai.model_registry import ModelRegistry, resolve_default_models_dir
        from .tracking.tracker_registry import TrackerRegistry
        from .camera_ai_config import validate_ai_config
        mreg = ModelRegistry()
        mreg.set_models_dir(resolve_default_models_dir())
        treg = TrackerRegistry()
        val = validate_ai_config(cam.ai_config or {}, mreg, treg, {p["preset_id"]: p for p in config.list_ai_presets()})
        svc_status = runner.status(slot)
        live_telem = _fetch_worker_counts(svc_status.get("stream_port"), timeout=0.6) if svc_status.get("running") else None
        handler._json({
            "camera": cam.as_dict(),
            "ai_config": val["config"],
            "last_working_ai_config": cam.last_working_ai_config,
            "ai_runtime_state": cam.ai_runtime_state,
            "service_status": svc_status,
            "running_telemetry": live_telem,
            "validation": {"ok": val["ok"], "errors": val["errors"], "warnings": val["warnings"]},
            "resource_warning": runner.check_resource_budget(candidate_slot=slot),
        })
    elif route == "/api/cameras/live-counts":
        from .console import camera_payload_with_status
        slot = (one("slot") or "").strip()
        cam = config.camera(slot) if slot else (config.cameras()[0] if config.cameras() else None)
        if cam is None:
            handler._fail(f"Camera {slot!r} not found", 404)
            return True
        svc_status = runner.status(cam.slot)
        counts = _fetch_worker_counts(svc_status.get("stream_port"), timeout=0.8) if svc_status.get("running") else None
        handler._json({
            "camera": camera_payload_with_status(cam, runner),
            "service": svc_status,
            "running": bool(svc_status.get("running")),
            "counts": counts or {
                "slot": cam.slot,
                "fps": 0.0,
                "det_fps": 0.0,
                "det_latency_ms": 0.0,
                "raw_detections": 0,
                "active_detections": 0,
                "rejected_detections": 0,
                "rejected_reasons": {},
                "active_tracks": 0,
                "tracks": [],
                "in": 0,
                "out": 0,
                "total": 0,
                "unique": 0,
                "recent": [],
                "init_error": None,
            },
        })
    elif route == "/api/cameras/ai-config/export":
        slot = (one("slot") or "").strip()
        cam = config.camera(slot)
        if cam is None:
            handler._fail(f"Camera {slot!r} not found", 404)
            return True
        from .camera_ai_config import export_safe_ai_config
        exported = export_safe_ai_config(cam.label, cam.ai_config or {})
        handler._json(exported)
    elif route == "/api/deliveries/presets":
        from .ai.model_registry import ModelRegistry, resolve_default_models_dir
        from .camera_ai_config import PURPOSES
        mreg = ModelRegistry()
        mreg.set_models_dir(resolve_default_models_dir())
        mreg.ensure_standard_registered()
        mreg.discover_models_dir()
        obj_models = [m for m in mreg.list_models(verified_only=True) if m.get("capability") == "object_detection"]
        cams = [
            {
                "slot": c.slot,
                "label": c.label,
                "purpose": c.purpose,
                "preset_id": c.preset_id,
                "ai_config": c.ai_config,
                "line": c.line,
            }
            for c in config.cameras()
        ]
        handler._json({
            "presets": [p for p in config.list_ai_presets() if p["purpose"] in ("conveyor_counting", "general_detection", "custom", "people_counting")],
            "cameras": cams,
            "models": obj_models,
            "purposes": list(PURPOSES.values()),
        })
    elif route == "/api/cameras/connection-status":
        from .console import camera_payload_with_status
        slot = (one("slot") or "").strip()
        if slot:
            cam = config.camera(slot)
            if cam is None:
                handler._fail(f"Camera {slot!r} not found", 404)
                return True
            handler._json({"camera": camera_payload_with_status(cam, runner)})
        else:
            handler._json({"cameras": [camera_payload_with_status(c, runner) for c in config.cameras()]})
    elif route == "/media":
        resolved = resolve_media(one("path"), runner.events_db.parent)
        if resolved is None:
            handler._fail("no such picture", 404)
        else:
            media_bytes = None
            for _attempt in range(5):
                try:
                    media_bytes = media_store.read(resolved[0])
                    break
                except (PermissionError, OSError):
                    time.sleep(0.015)
            if media_bytes is None:
                handler._fail("media temporarily busy", 503)
            else:
                handler._send(media_bytes, resolved[1])
    else:
        return False
    return True


def handle_post(handler, route: str, payload: dict, state: dict) -> bool:
    if route.startswith("/api/benchmark/"):
        import urllib.parse
        from .benchmark_api import handle_benchmark_api
        parsed = urllib.parse.urlparse(handler.path)
        qparams = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        res = handle_benchmark_api(parsed.path, "POST", qparams, payload)
        if res:
            code, data = res
            handler._json(data, status=code)
            return True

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
    elif route == "/api/people/merge":
        try:
            handler._json(merge_visitors(state, payload))
        except ValueError as error:
            handler._fail(str(error), 400)
    elif route == "/api/discover":
        handler._json(state["discovery"].start(config))
    elif route == "/api/cameras/connect":
        handler._json(connect_within(payload, CONNECT_BUDGET))
    elif route == "/api/cameras/rediscover":
        from .config_store import resolve_camera_connection
        from .console import camera_payload_with_status
        slot = (payload.get("slot") or "").strip()
        cam = config.camera(slot)
        if cam is None:
            handler._fail(f"Camera {slot!r} not found", 404)
            return True
        prev_ip = (cam.connection_state or {}).get("resolved_ip") or ""
        activity.add(f"{slot}: network discovery initiated", "camera")
        url, refreshed, info = resolve_camera_connection(
            slot, path=config.path, scan=True, force_refresh=True, manual_rediscover=True, previous_ip=prev_ip
        )
        if info.get("changed") and info.get("ip"):
            activity.add(f"{slot}: IP changed from {info.get('previous_ip') or 'unknown'} to {info.get('ip')}", "camera")
        elif info.get("ip"):
            activity.add(f"{slot}: MAC resolved to {info.get('ip')} ({info.get('source')})", "camera")
        else:
            activity.add(f"{slot}: discovery finished — {info.get('status')} ({info.get('error') or 'unreachable'})", "camera")
        handler._json({
            "ok": bool(info.get("ip")),
            "discovery": info,
            "camera": camera_payload_with_status(config.camera(slot), runner),
        })
    elif route == "/api/cameras/line":
        slot = payload.get("slot", "")
        line_obj = parse_line(payload.get("line")) if "line" in payload else None
        patch = {"line": line_obj} if "line" in payload else {}
        if isinstance(payload.get("roi"), dict):
            existing_cam = config.camera(slot)
            if existing_cam is not None:
                from copy import deepcopy
                from .camera_ai_config import BASE_AI_CONFIG
                ai_cfg = deepcopy(existing_cam.ai_config or BASE_AI_CONFIG)
                roi_in = payload["roi"]
                roi_cur = dict(ai_cfg.get("roi") or {})
                roi_cur["enabled"] = bool(roi_in.get("enabled", False))
                roi_cur["mode"] = roi_in.get("mode") or roi_cur.get("mode") or "rectangle"
                if isinstance(roi_in.get("bounds"), (list, tuple)) and len(roi_in["bounds"]) == 4:
                    roi_cur["bounds"] = [round(float(v), 4) for v in roi_in["bounds"]]
                ai_cfg["roi"] = roi_cur
                patch["ai_config"] = ai_cfg
        camera = config.save_camera(patch, slot=slot)
        if _uses_unified_worker(camera) and runner.status(camera.slot).get("running"):
            activity.add(f"{camera.slot}: counting line updated (live reload)", "camera")
        else:
            _restart_if_running(runner, camera, activity, "counting line changed", hub=state.get("hub"))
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
                if not media_store.exists(fpath) and runner.events_db:
                    fpath = runner.events_db.parent / raw_p
                if media_store.exists(fpath):
                    crop = media_store.imread(str(fpath))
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
            media_store.imwrite(str(img_path), crop)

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
        from .operations import delivery_lock
        with delivery_lock:
            active = config.setting(f"belt.{slot}.delivery")
            if ref and active and ref != active:
                handler._fail("Finish this camera's running delivery before starting another.", 409)
                return True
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
        from .operations import delivery_lock
        with delivery_lock:
            active = config.setting(f"belt.{slot}.delivery") if slot else ""
            if active and ref and ref != active:
                handler._fail("Delivery changed. Refresh before finishing.", 409)
                return True
            import sqlite3
            try:
                with sqlite3.connect(runner.belt_db) as conn:
                    if ref:
                        conn.execute("UPDATE deliveries SET ended = ? WHERE ref = ? AND camera_id = ? AND ended IS NULL",
                                     (datetime.now().isoformat(timespec="seconds"), ref, slot))
                    else:
                        conn.execute("UPDATE deliveries SET ended = ? WHERE (camera_id = ? OR camera_id = ?) AND ended IS NULL",
                                     (datetime.now().isoformat(timespec="seconds"), slot, (config.camera(slot).s2t_camera_id if config.camera(slot) else slot)))
                    conn.commit()
            except Exception:
                pass
            if slot:
                config.save_settings({f"belt.{slot}.delivery": "", f"belt.{slot}.expected": "", f"belt.{slot}.session": ""})
        camera = config.camera(slot) if slot else None
        if camera:
            _restart_if_running(runner, camera, activity, "delivery stopped, returning to default counting")
        handler._json({"ok": True})
    elif route == "/api/items/delivery/delete":
        refs = [str(r).strip() for r in (payload.get("refs") or []) if str(r).strip()]
        ids = [int(i) for i in (payload.get("ids") or []) if str(i).isdigit()]
        # Support single deletion as well:
        single_ref = (payload.get("ref") or "").strip()
        single_id = payload.get("id")
        if single_ref and single_ref not in refs:
            refs.append(single_ref)
        if single_id is not None and int(single_id) not in ids:
            ids.append(int(single_id))

        if not refs and not ids:
            handler._fail("ref, id, refs, or ids is required to delete delivery", 400)
            return True
        import sqlite3
        import shutil
        deleted_refs = []
        deleted_ids = []
        try:
            with sqlite3.connect(runner.belt_db) as conn:
                conn.row_factory = sqlite3.Row
                target_rows = []
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    target_rows.extend(conn.execute(f"SELECT id, ref FROM deliveries WHERE id IN ({placeholders})", ids).fetchall())
                if refs:
                    placeholders = ",".join("?" for _ in refs)
                    target_rows.extend(conn.execute(f"SELECT id, ref FROM deliveries WHERE ref IN ({placeholders})", refs).fetchall())

                # Deduplicate by id
                seen_ids = set()
                unique_targets = []
                for row in target_rows:
                    if row["id"] not in seen_ids:
                        seen_ids.add(row["id"])
                        unique_targets.append(row)

                if not unique_targets:
                    handler._fail("no matching deliveries found", 404)
                    return True

                all_slots = [camera.slot for camera in config.cameras()]

                for row in unique_targets:
                    did = row["id"]
                    dref = row["ref"]

                    # Delete items linked to this delivery
                    conn.execute("DELETE FROM items WHERE delivery_id = ?", (did,))
                    # Delete delivery record
                    conn.execute("DELETE FROM deliveries WHERE id = ?", (did,))

                    # Clean up pictures directory if present
                    pic_dir = runner.belt_db.parent / "belt_items" / dref
                    if pic_dir.exists() and pic_dir.is_dir():
                        try:
                            shutil.rmtree(pic_dir, ignore_errors=True)
                        except Exception as err:
                            log.warning(f"Could not remove picture dir {pic_dir}: {err}")

                    # If this delivery was active in config settings, clear it
                    for slot in all_slots:
                        if config.setting(f"belt.{slot}.delivery") == dref:
                            config.save_settings({f"belt.{slot}.delivery": "", f"belt.{slot}.expected": ""})

                    deleted_refs.append(dref)
                    deleted_ids.append(did)

                conn.commit()

                activity.add(f"deleted {len(deleted_refs)} deliveries ({', '.join(deleted_refs[:4])}{'...' if len(deleted_refs) > 4 else ''})", "items")
                handler._json({
                    "ok": True,
                    "count": len(deleted_refs),
                    "deleted_refs": deleted_refs,
                    "deleted_ids": deleted_ids,
                    "deleted_ref": deleted_refs[0] if deleted_refs else None,
                    "deleted_id": deleted_ids[0] if deleted_ids else None
                })
        except Exception as err:
            log.exception(f"Error deleting delivery: {err}")
            handler._fail(str(err), 500)
    elif route == "/api/deliveries/process_video":
        from .video_delivery_processor import VideoDeliveryProcessor
        video_path = payload.get("video_path")
        ref = payload.get("ref")
        build = payload.get("build", "live")
        line = payload.get("line", "0.5,0.0,0.5,1.0")
        roi = payload.get("roi") or None
        roi_enabled = payload.get("roi_enabled")
        if roi_enabled is not None:
            roi_enabled = bool(roi_enabled)
        detection_method = payload.get("detection_method") or None
        confidence_threshold = float(payload["confidence_threshold"]) if payload.get("confidence_threshold") is not None else None
        class_masking_enabled = bool(payload["class_masking_enabled"]) if payload.get("class_masking_enabled") is not None else None
        model_id = payload.get("model_id") or None
        counting_direction = payload.get("counting_direction") or None
        counting_mode = payload.get("counting_mode") or None
        frame_stride = int(payload["frame_stride"]) if payload.get("frame_stride") is not None else None
        flip = bool(payload.get("flip", False))
        both_ways = bool(payload.get("both_ways", True))
        show_directions = bool(payload.get("show_directions", False))
        pacing = str(payload.get("pacing", "realtime")).lower()
        preset_id = payload.get("preset_id") or None
        ai_config = payload.get("ai_config") or None
        cam_slot = payload.get("camera_slot") or None
        if ai_config is None and cam_slot:
            c_obj = config.camera(cam_slot)
            if c_obj and c_obj.ai_config:
                ai_config = c_obj.ai_config
                preset_id = preset_id or c_obj.preset_id
        try:
            job = VideoDeliveryProcessor.instance().create_and_start_job(
                video_path=video_path,
                ref=ref,
                build=build,
                line=line,
                flip=flip,
                both_ways=both_ways,
                pacing=pacing,
                show_directions=show_directions,
                preset_id=preset_id,
                ai_config=ai_config,
                roi=roi,
                roi_enabled=roi_enabled,
                detection_method=detection_method,
                confidence_threshold=confidence_threshold,
                class_masking_enabled=class_masking_enabled,
                model_id=model_id,
                counting_direction=counting_direction,
                counting_mode=counting_mode,
                frame_stride=frame_stride,
            )
            activity.add(f"Started video counting job ({preset_id or build}) for {job.ref}", "belt")
            handler._json({"ok": True, "job": job.to_dict()})
        except Exception as e:
            handler._fail(str(e), 400)
    elif route == "/api/service/restart":
        def _die():
            import time, os
            time.sleep(0.5)
            os._exit(0)
        import threading
        threading.Thread(target=_die, daemon=True).start()
        handler._json({"ok": True, "message": "restarting"})
    elif route == "/api/test/camera":
        slot = (payload.get("camera") or "").strip()
        if slot:
            config.save_settings({"test.camera": slot})
        handler._json({"ok": True, "camera": slot})
    elif route == "/api/test/start":
        src_type = (payload.get("source_type") or config.setting("test.source_type") or "camera").strip()
        vid_path = (payload.get("video_path") or config.setting("test.video_path") or "").strip()
        slot = (payload.get("camera") or config.setting("test.camera") or "").strip()

        runner.stop("__test_video__")
        for cam in config.cameras():
            st = runner.status(cam.slot)
            if st.get("running") and st.get("role") == "test":
                runner.stop(cam.slot)
        _kill_stale_test_processes()

        if src_type == "video":
            if not vid_path:
                handler._fail("Select an uploaded video file to test.", 400)
                return True
            from .test_config import TestConfigManager
            tcfg = TestConfigManager().load_config()
            runtime_json = _write_test_runtime_json(config, runner.events_db.parent, tcfg)
            config.save_settings({"test.source_type": "video", "test.video_path": vid_path})
            res = runner.start_test_video("__test_video__", vid_path, str(runtime_json))
            activity.add(f"Test Mode started on video {os.path.basename(vid_path)}", "camera")
            handler._json({"ok": bool(res.get("started", True)), "status": res, "stream_slot": "__test_video__"})
            return True

        if not slot:
            handler._fail("no camera selected for test mode", 400)
            return True
        config.save_settings({"test.camera": slot, "test.source_type": "camera"})
        res = runner.start(slot, role="test")
        activity.add(f"Test mode started on {slot}", "camera")
        handler._json({"ok": True, "status": res, "stream_slot": slot})
    elif route == "/api/test/stop":
        slot = (payload.get("camera") or config.setting("test.camera") or "").strip()
        runner.stop("__test_video__")
        if slot:
            runner.stop(slot)
            activity.add(f"Test mode stopped on {slot}", "camera")
        _kill_stale_test_processes()
        handler._json({"ok": True})
    elif route == "/api/test/cleanup-orphans":
        slot = (payload.get("camera") or config.setting("test.camera") or "").strip()
        proc_status = runner.status(slot) if slot else {}
        active_pid = proc_status.get("pid") if proc_status.get("running") else None
        killed = _kill_stale_test_processes(exclude_pid=active_pid)
        handler._json({"ok": True, "killed": killed})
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
        try:
            _write_test_runtime_json(config, runner.events_db.parent, mgr.load_config())
        except Exception:
            pass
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
        handler._json({"ok": ok, "active_config": profiles[name]})
    elif route == "/api/cameras/ai-config/validate":
        from .ai.model_registry import ModelRegistry, resolve_default_models_dir
        from .tracking.tracker_registry import TrackerRegistry
        from .camera_ai_config import validate_ai_config
        mreg = ModelRegistry()
        mreg.set_models_dir(resolve_default_models_dir())
        treg = TrackerRegistry()
        presets_map = {p["preset_id"]: p for p in config.list_ai_presets()}
        res = validate_ai_config(payload.get("ai_config") or payload, mreg, treg, presets_map)
        slot = (payload.get("slot") or "").strip()
        res["resource_warning"] = runner.check_resource_budget(candidate_slot=slot) if slot else None
        handler._json(res)
    elif route == "/api/cameras/ai-config/save":
        slot = (payload.get("slot") or "").strip()
        cam = config.camera(slot)
        if cam is None:
            handler._fail(f"Camera {slot!r} not found", 404)
            return True
        from .ai.model_registry import ModelRegistry, resolve_default_models_dir
        from .tracking.tracker_registry import TrackerRegistry
        from .camera_ai_config import validate_ai_config
        mreg = ModelRegistry()
        mreg.set_models_dir(resolve_default_models_dir())
        treg = TrackerRegistry()
        presets_map = {p["preset_id"]: p for p in config.list_ai_presets()}
        raw_cfg = payload.get("ai_config") or {}
        val = validate_ai_config(raw_cfg, mreg, treg, presets_map)
        if not val["ok"]:
            handler._json({
                "ok": False,
                "error": "; ".join(val["errors"]),
                "errors": val["errors"],
                "warnings": val["warnings"],
            }, status=400)
            return True

        norm_cfg = val["config"]
        line_val = payload.get("line", None)
        parsed_line = parse_line(line_val) if ("line" in payload and line_val is not None) else None
        apply_now = bool(payload.get("apply_now", payload.get("apply", False)))
        start_if_stopped = bool(payload.get("start_if_stopped", False))

        updated_cam = config.save_camera_ai_config(
            slot=slot,
            ai_config=norm_cfg,
            preset_id=norm_cfg.get("preset_id"),
            purpose=norm_cfg.get("purpose"),
            sync_legacy_role=True,
            line=parsed_line,
        )
        activity.add(f"{slot}: saved AI configuration ({norm_cfg.get('preset_id') or norm_cfg.get('purpose')})", "camera")

        runtime_result = None
        rollback_triggered = False
        was_running = runner.status(slot).get("running", False)
        hub = state.get("hub")
        if apply_now and (was_running or start_if_stopped):
            if hub is not None:
                hub.close_slot(slot)
            runtime_result = runner.restart(slot, updated_cam.role, updated_cam.body_reid)
            if not runtime_result.get("started"):
                err_txt = runtime_result.get("error") or "Engine failed to initialize with new configuration."
                if updated_cam.last_working_ai_config:
                    try:
                        restored = config.restore_last_working_ai_config(slot)
                        runner.restart(slot, restored.role, restored.body_reid)
                        rollback_triggered = True
                    except Exception:
                        pass
                handler._json({
                    "ok": False,
                    "error": err_txt,
                    "rolled_back": rollback_triggered,
                    "runtime": runtime_result,
                    "camera": config.camera(slot).as_dict(),
                }, status=400)
                return True

        refreshed = config.camera(slot)
        handler._json({
            "ok": True,
            "applied": apply_now and (was_running or start_if_stopped),
            "warnings": val["warnings"],
            "resource_warning": runner.check_resource_budget(candidate_slot=slot),
            "runtime": runtime_result,
            "camera": refreshed.as_dict() if refreshed else updated_cam.as_dict(),
        })
    elif route == "/api/cameras/ai-config/restore":
        slot = (payload.get("slot") or "").strip()
        restored = config.restore_last_working_ai_config(slot)
        was_running = runner.status(slot).get("running", False)
        apply_now = bool(payload.get("apply_now", payload.get("apply", True)))
        hub = state.get("hub")
        if was_running and apply_now and hub is not None:
            hub.close_slot(slot)
        runtime_res = runner.restart(slot, restored.role, restored.body_reid) if (was_running and apply_now) else None
        activity.add(f"{slot}: restored last working AI configuration", "camera")
        handler._json({"ok": True, "camera": restored.as_dict(), "runtime": runtime_res})
    elif route == "/api/cameras/ai-config/copy":
        from_slot = (payload.get("from_slot") or payload.get("source_slot") or "").strip()
        to_slot = (payload.get("to_slot") or payload.get("target_slot") or "").strip()
        include_geom = bool(payload.get("include_geometry", False))
        copied = config.copy_camera_ai_config(from_slot, to_slot, include_geometry=include_geom)
        activity.add(f"Copied AI config from {from_slot} to {to_slot}", "camera")
        handler._json({"ok": True, "camera": copied.as_dict()})
    elif route == "/api/cameras/ai-config/import":
        slot = (payload.get("slot") or "").strip()
        from .camera_ai_config import parse_imported_ai_config, validate_ai_config
        from .ai.model_registry import ModelRegistry, resolve_default_models_dir
        from .tracking.tracker_registry import TrackerRegistry
        raw_imp = parse_imported_ai_config(payload.get("config") or payload.get("payload") or payload)
        mreg = ModelRegistry()
        mreg.set_models_dir(resolve_default_models_dir())
        treg = TrackerRegistry()
        val = validate_ai_config(raw_imp, mreg, treg, {p["preset_id"]: p for p in config.list_ai_presets()})
        if not val["ok"]:
            handler._json({"ok": False, "error": "; ".join(val["errors"]), "errors": val["errors"], "warnings": val["warnings"]}, status=400)
            return True
        if slot and bool(payload.get("save_immediately", payload.get("apply", False))):
            cam = config.save_camera_ai_config(slot, val["config"])
            handler._json({"ok": True, "ai_config": val["config"], "warnings": val["warnings"], "camera": cam.as_dict()})
        else:
            handler._json({"ok": True, "ai_config": val["config"], "warnings": val["warnings"]})
    elif route == "/api/ai/presets/save":
        name = (payload.get("name") or "").strip()
        purpose = (payload.get("purpose") or "custom").strip()
        desc = (payload.get("description") or "").strip()
        cfg_obj = payload.get("config") or {}
        if not name:
            handler._fail("Preset name is required", 400)
            return True
        pid = payload.get("preset_id") or ("custom_" + "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_"))
        from .ai.model_registry import ModelRegistry, resolve_default_models_dir
        from .tracking.tracker_registry import TrackerRegistry
        from .camera_ai_config import validate_ai_config
        mreg = ModelRegistry()
        mreg.set_models_dir(resolve_default_models_dir())
        treg = TrackerRegistry()
        val = validate_ai_config(cfg_obj, mreg, treg)
        if not val["ok"]:
            handler._json({"ok": False, "error": "; ".join(val["errors"]), "errors": val["errors"]}, status=400)
            return True
        val["config"]["preset_id"] = pid
        val["config"]["is_customized"] = False
        saved = config.save_ai_preset(pid, name, purpose, val["config"], desc)
        handler._json({"ok": True, "preset": saved, "presets": config.list_ai_presets()})
    elif route == "/api/ai/presets/delete":
        pid = (payload.get("preset_id") or "").strip()
        ok = config.delete_ai_preset(pid)
        handler._json({"ok": ok, "presets": config.list_ai_presets()})
    elif route == "/api/test/load-camera-config":
        slot = (payload.get("slot") or config.setting("test.camera") or "").strip()
        cam = config.camera(slot)
        if cam is None:
            handler._fail(f"Camera {slot!r} not found", 404)
            return True
        from .test_config import TestConfigManager
        mgr = TestConfigManager()
        ai_cfg = cam.ai_config or {}
        mod = ai_cfg.get("model", {})
        det = ai_cfg.get("detection", {})
        trk = ai_cfg.get("tracking", {})
        roi = ai_cfg.get("roi", {})
        new_test_cfg = {
            "source_camera": slot,
            "model": {
                "selected_file": mod.get("file_name", "yolov8s-worldv2_boxes.onnx"),
                "model_id": mod.get("model_id", "yolov8s_world_logistics"),
                "architecture": "yolo_world" if "world" in str(mod.get("file_name", "")).lower() else "yolox",
                "device": "cpu",
            },
            "detection": {
                "target_mode": "objects_only" if det.get("exclude_people_from_counts") else "all_entities",
                "input_size": int(mod.get("input_size", 640)),
                "confidence_floor": float(det.get("confidence_threshold", 0.25)),
                "nms_threshold": float(det.get("nms_iou_threshold", 0.45)),
                "frame_stride": int(mod.get("frame_stride", 1)),
                "allowed_classes": list(det.get("target_classes") or []),
                "min_object_area_pct": float(det.get("min_object_area_pct", 0.25)),
                "containment_filter_enabled": bool(det.get("containment_filter_enabled", False)),
            },
            "roi": {
                "enabled": bool(roi.get("enabled", False)),
                "bounds": list(roi.get("bounds") or [0.15, 0.12, 0.85, 0.88]),
                "polygon": [],
            },
            "tracking": {
                "tracker_id": trk.get("tracker_id", "hungarian_velocity"),
                "class_aware": bool(trk.get("class_aware", True)),
                "high_threshold": float(trk.get("high_threshold", 0.25)),
                "low_threshold": float(trk.get("low_threshold", 0.10)),
                "min_hits": int(trk.get("min_hits", 2)),
                "max_age_seconds": float(trk.get("max_age_seconds", 1.5)),
            },
            "motion": {"enabled": ai_cfg.get("motion", {}).get("mode", "off") != "off"},
            "crossing": {
                "min_hits": int(ai_cfg.get("counting", {}).get("min_hits_before_crossing", 3)),
                "min_side_dwell": int(ai_cfg.get("counting", {}).get("min_side_dwell", 1)),
                "min_displacement": 35.0,
            },
            "ai_config_snapshot": ai_cfg,
        }
        mgr.save_config(new_test_cfg)
        handler._json({"ok": True, "active_config": mgr.load_config(), "camera": cam.as_dict()})
    elif route == "/api/test/apply-to-camera":
        slot = (payload.get("slot") or "").strip()
        cam = config.camera(slot)
        if cam is None:
            handler._fail(f"Camera {slot!r} not found", 404)
            return True
        from .test_config import TestConfigManager
        from .camera_ai_config import BASE_AI_CONFIG, deep_merge_ai_config, validate_ai_config
        from .ai.model_registry import ModelRegistry, resolve_default_models_dir
        from .tracking.tracker_registry import TrackerRegistry
        tcfg = TestConfigManager().load_config()
        mreg = ModelRegistry()
        mreg.set_models_dir(resolve_default_models_dir())
        mreg.discover_models_dir()
        treg = TrackerRegistry()
        mod_file = tcfg.get("model", {}).get("selected_file")
        meta = mreg.get_by_filename(mod_file) if mod_file else None
        base_cam_cfg = cam.ai_config or deep_merge_ai_config(BASE_AI_CONFIG, {})
        candidate = deep_merge_ai_config(base_cam_cfg, {
            "preset_id": base_cam_cfg.get("preset_id", "custom"),
            "model": {
                "model_id": meta.model_id if meta else base_cam_cfg.get("model", {}).get("model_id", "yolov8s_world_logistics"),
                "file_name": mod_file or base_cam_cfg.get("model", {}).get("file_name", "yolov8s-worldv2_boxes.onnx"),
                "input_size": int(tcfg.get("detection", {}).get("input_size", 640)),
                "frame_stride": int(tcfg.get("detection", {}).get("frame_stride", 1)),
            },
            "detection": {
                "confidence_threshold": float(tcfg.get("detection", {}).get("confidence_floor", 0.25)),
                "nms_iou_threshold": float(tcfg.get("detection", {}).get("nms_threshold", 0.45)),
                "target_classes": list(tcfg.get("detection", {}).get("allowed_classes") or []),
                "exclude_people_from_counts": tcfg.get("detection", {}).get("target_mode") == "objects_only",
                "min_object_area_pct": float(tcfg.get("detection", {}).get("min_object_area_pct", 0.25)),
                "containment_filter_enabled": bool(tcfg.get("detection", {}).get("containment_filter_enabled", False)),
            },
            "tracking": {
                "tracker_id": tcfg.get("tracking", {}).get("tracker_id", "hungarian_velocity"),
                "class_aware": bool(tcfg.get("tracking", {}).get("class_aware", True)),
                "high_threshold": float(tcfg.get("tracking", {}).get("high_threshold", 0.25)),
                "low_threshold": float(tcfg.get("tracking", {}).get("low_threshold", 0.10)),
                "min_hits": int(tcfg.get("tracking", {}).get("min_hits", 2)),
                "max_age_seconds": float(tcfg.get("tracking", {}).get("max_age_seconds", 1.5)),
            },
        })
        if payload.get("include_geometry"):
            candidate["roi"] = tcfg.get("roi", candidate.get("roi", {}))
        val = validate_ai_config(candidate, mreg, treg, {p["preset_id"]: p for p in config.list_ai_presets()})
        if not val["ok"]:
            handler._json({"ok": False, "error": "; ".join(val["errors"]), "errors": val["errors"]}, status=400)
            return True
        saved_cam = config.save_camera_ai_config(slot, val["config"])
        activity.add(f"{slot}: applied tested AI configuration from Test Mode", "camera")
        if payload.get("apply_now") and runner.status(slot).get("running"):
            runner.restart(slot, saved_cam.role, saved_cam.body_reid)
        handler._json({"ok": True, "camera": saved_cam.as_dict(), "warnings": val["warnings"]})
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
    elif route == "/api/test/testnow/start":
        slot = (payload.get("camera") or config.setting("test.camera") or "").strip()
        duration = max(5, min(60, int(payload.get("duration") or 20)))
        if not slot:
            handler._fail("camera slot required", 400)
            return True
        st = runner.status(slot)
        if not st.get("running") or not st.get("stream_port"):
            handler._fail("Start Test Mode on this camera before clicking TestNow", 400)
            return True
        res = _testnow_start(runner.events_db.parent, slot, int(st["stream_port"]), duration=duration)
        handler._json(res)
    elif route == "/api/test/testnow/stop":
        res = _testnow_stop(runner.events_db.parent)
        handler._json(res)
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


def _uses_unified_worker(camera) -> bool:
    """True when `camera` runs under `src.unified_worker`, which hot-reloads config/line every 1s."""
    purpose = (getattr(camera, "purpose", None) or "").strip()
    ai_cfg = getattr(camera, "ai_config", None) or None
    if purpose == "conveyor_counting" and ai_cfg:
        mot_mode = (ai_cfg.get("motion", {}).get("mode") or "off").lower()
        mod_id = (ai_cfg.get("model", {}).get("model_id") or "").lower()
        return mot_mode != "bright_belt" and mod_id != "bright_belt_motion"
    return purpose in ("people_counting", "general_detection", "custom") and bool(ai_cfg)


def _restart_if_running(runner, camera, activity: Activity, why: str, hub=None) -> None:
    if runner.status(camera.slot).get("running"):
        if hub is not None:
            hub.close_slot(camera.slot)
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


def _fetch_worker_counts(port: int | None, timeout: float = 0.8) -> dict | None:
    if not port:
        return None
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/counts", timeout=timeout) as r:
            if r.status == 200:
                return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    return None


def local_lan_ips() -> list[str]:
    """Return active non-loopback local IPv4 addresses for LAN sharing."""
    import socket
    ips: list[str] = []
    for target in ("192.168.1.1", "10.0.0.1", "172.16.0.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((target, 80))
                ip = sock.getsockname()[0]
                if ip and not ip.startswith("127.") and ip not in ips:
                    ips.append(ip)
        except OSError:
            pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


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
    bind_host = str(state.get("bind_host") or "127.0.0.1")
    bind_port = int(state.get("bind_port") or 8817)
    ips = local_lan_ips()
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
        "lan": {
            "bind_host": bind_host,
            "port": bind_port,
            "enabled": bind_host in ("0.0.0.0", "::"),
            "ips": ips,
            "console_urls": [f"http://{ip}:{bind_port}/#/overview" for ip in ips],
            "operations_urls": [f"http://{ip}:{bind_port}/operations" for ip in ips],
        },
    }


def _write_test_runtime_json(config: ConfigStore, data_dir: Path, tcfg: dict) -> Path:
    """Translate TestConfigManager config into a unified worker runtime JSON without mutating any camera."""
    from .ai.model_registry import ModelRegistry, resolve_default_models_dir
    from .camera_ai_config import BASE_AI_CONFIG, deep_merge_ai_config

    mreg = ModelRegistry()
    mreg.set_models_dir(resolve_default_models_dir())
    mreg.discover_models_dir()

    mod = tcfg.get("model", {})
    det = tcfg.get("detection", {})
    trk = tcfg.get("tracking", {})
    roi = tcfg.get("roi", {})
    cnt = tcfg.get("crossing", {})

    mod_file = mod.get("selected_file") or "yolov8s-worldv2_boxes.onnx"
    meta = mreg.get_by_filename(mod_file)
    model_id = mod.get("model_id") or (meta.model_id if meta else "yolov8s_world_logistics")

    line_str = (config.setting("test.line") or "0.5,0.0,0.5,1.0").strip()
    flip = config.setting("test.flip") == "1"
    line_obj = None
    try:
        parts = [float(x.strip()) for x in line_str.split(",")]
        if len(parts) == 4:
            line_obj = {
                "p1": [parts[0], parts[1]],
                "p2": [parts[2], parts[3]],
                "flip": flip,
                "mode": config.setting("test.line_mode") or "line",
            }
    except Exception:
        pass

    det_method = (det.get("detection_method") or ("hybrid" if tcfg.get("motion", {}).get("enabled") else "ai")).strip().lower()
    ai_cfg = deep_merge_ai_config(BASE_AI_CONFIG, {
        "purpose": "general_detection",
        "preset_id": "custom",
        "model": {
            "model_id": model_id,
            "file_name": mod_file,
            "input_size": int(det.get("input_size", 640)),
            "frame_stride": int(det.get("frame_stride", 1)),
        },
        "detection": {
            "detection_method": det_method,
            "confidence_threshold": float(det.get("confidence_floor", 0.25)),
            "nms_iou_threshold": float(det.get("nms_threshold", 0.45)),
            "class_masking_enabled": bool(det.get("class_masking_enabled", True)),
            "conveyor_alias_fallback": bool(det.get("conveyor_alias_fallback", True)),
            "target_classes": list(det.get("allowed_classes") or []),
            "exclude_people_from_counts": det.get("target_mode") == "objects_only",
            "min_object_area_pct": float(det.get("min_object_area_pct", 0.25)),
            "containment_filter_enabled": bool(det.get("containment_filter_enabled", False)),
        },
        "roi": {
            "enabled": bool(roi.get("enabled", False)),
            "mode": "rectangle",
            "bounds": list(roi.get("bounds") or [0.15, 0.12, 0.85, 0.88]),
        },
        "tracking": {
            "tracker_id": trk.get("tracker_id", "hungarian_velocity"),
            "class_aware": bool(trk.get("class_aware", True)),
            "high_threshold": float(trk.get("high_threshold", 0.25)),
            "low_threshold": float(trk.get("low_threshold", 0.10)),
            "min_hits": int(trk.get("min_hits", 2)),
            "max_age_seconds": float(trk.get("max_age_seconds", 1.5)),
        },
        "counting": {
            "enabled": True,
            "direction": "both",
            "min_hits_before_crossing": int(cnt.get("min_hits", 3)),
            "min_side_dwell": int(cnt.get("min_side_dwell", 1)),
        },
    })
    out_path = data_dir / "test_runtime_cfg.json"
    out_path.write_text(json.dumps({"ai_config": ai_cfg, "line": line_obj, "counting_line": "vertical"}, indent=2), encoding="utf-8")
    return out_path


def _kill_stale_test_processes(exclude_pid: int | None = None) -> list[int]:
    """Find and terminate any orphaned or duplicate test_mode.py or unified test video processes."""
    killed = []
    try:
        import subprocess
        cmd = ["wmic", "process", "where", "name='python.exe'", "get", "ProcessId,CommandLine", "/format:csv"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=5.0)
        for line in res.stdout.splitlines():
            if "test_mode" in line or "__test_video__" in line:
                parts = line.strip().split(",")
                if parts and parts[-1].isdigit():
                    pid = int(parts[-1])
                    if pid != exclude_pid and pid != os.getpid():
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
                        killed.append(pid)
    except Exception:
        pass
    return killed


_TESTNOW_LOCK = threading.Lock()
_TESTNOW_STATE: dict = {
    "active": False,
    "stop_flag": False,
    "session_id": None,
    "camera": "",
    "started_at": 0.0,
    "duration": 20,
    "frames_captured": 0,
    "start_in": 0,
    "start_out": 0,
    "end_in": 0,
    "end_out": 0,
    "timeline_url": None,
    "summary_path": None,
    "error": None,
}


def _testnow_build_timeline(session_dir: Path, tiles: list) -> str | None:
    if not tiles:
        return None
    try:
        import cv2
        import numpy as np

        cols = 4 if len(tiles) >= 4 else max(1, len(tiles))
        rows_n = (len(tiles) + cols - 1) // cols
        padded = list(tiles)
        while len(padded) < rows_n * cols:
            padded.append(np.zeros_like(tiles[0]))
        grid = np.vstack([np.hstack(padded[r * cols : (r + 1) * cols]) for r in range(rows_n)])
        out_path = session_dir / "timeline.jpg"
        media_store.imwrite(str(out_path), grid, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        latest = session_dir.parent / "latest_timeline.jpg"
        try:
            media_store.put(latest, media_store.read(out_path))
        except Exception:
            pass
        return f"/media?path=data/snapshots/testnow/{session_dir.name}/timeline.jpg"
    except Exception:
        return None


def _testnow_worker(data_dir: Path, session_id: str, camera: str, stream_port: int, duration: int) -> None:
    import urllib.request
    import cv2
    import numpy as np

    base_dir = data_dir / "snapshots" / "testnow"
    session_dir = base_dir / session_id
    session_dir.mkdir(parents=True, exist_ok=True)

    tiles = []
    entries = []
    base_in, base_out = None, None
    last_in, last_out = 0, 0

    try:
        for sec in range(duration):
            with _TESTNOW_LOCK:
                if _TESTNOW_STATE.get("stop_flag"):
                    break
            t0 = time.perf_counter()
            ts_str = datetime.now().strftime("%H:%M:%S")

            counts = {}
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{stream_port}/counts", timeout=1.5) as r:
                    raw_c = r.read().decode("utf-8").strip()
                    if raw_c:
                        counts = json.loads(raw_c)
            except Exception:
                pass
            if not counts:
                sf = data_dir / "test_state.json"
                if sf.is_file():
                    try:
                        counts = json.loads(sf.read_text(encoding="utf-8"))
                    except Exception:
                        pass

            cur_in = int(counts.get("in", 0) or 0)
            cur_out = int(counts.get("out", 0) or 0)
            if base_in is None:
                base_in, base_out = cur_in, cur_out
                with _TESTNOW_LOCK:
                    _TESTNOW_STATE["start_in"] = base_in
                    _TESTNOW_STATE["start_out"] = base_out
            last_in, last_out = cur_in, cur_out

            ann_img = None
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{stream_port}/shot.jpg", timeout=2.5) as r:
                    ann_bytes = r.read()
                media_store.put(session_dir / f"sec_{sec:02d}_annotated.jpg", ann_bytes)
                ann_img = cv2.imdecode(np.frombuffer(ann_bytes, np.uint8), cv2.IMREAD_COLOR)
            except Exception:
                pass

            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{stream_port}/raw.jpg", timeout=2.5) as r:
                    raw_bytes = r.read()
                media_store.put(session_dir / f"sec_{sec:02d}_raw.jpg", raw_bytes)
            except Exception:
                pass

            tracks = counts.get("active_track_list", []) or []
            entry = {
                "sec": sec,
                "time": ts_str,
                "in": cur_in,
                "out": cur_out,
                "delta_in": cur_in - (base_in or 0),
                "delta_out": cur_out - (base_out or 0),
                "fps": counts.get("fps", 0.0),
                "det_ms": counts.get("det_latency_ms", 0.0),
                "tracks": [
                    {
                        "id": t.get("track_id"),
                        "label": t.get("label"),
                        "score": t.get("score"),
                        "side": t.get("side"),
                        "hits": t.get("hits"),
                        "box": t.get("box"),
                        "product": t.get("product_name"),
                    }
                    for t in tracks
                ],
            }
            entries.append(entry)

            if ann_img is not None:
                tile = cv2.resize(ann_img, (480, 270))
                cv2.rectangle(tile, (0, 240), (480, 270), (15, 20, 30), -1)
                cv2.putText(
                    tile,
                    f"t={sec:02d}s ({ts_str}) IN:+{entry['delta_in']} OUT:+{entry['delta_out']} trks:{len(tracks)}",
                    (8, 261),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.50,
                    (0, 230, 255),
                    1,
                    cv2.LINE_AA,
                )
                tiles.append(tile)

            with _TESTNOW_LOCK:
                _TESTNOW_STATE["frames_captured"] = len(entries)
                _TESTNOW_STATE["end_in"] = last_in
                _TESTNOW_STATE["end_out"] = last_out

            elapsed = time.perf_counter() - t0
            if elapsed < 1.0:
                time.sleep(1.0 - elapsed)

        timeline_url = _testnow_build_timeline(session_dir, tiles)
        summary_data = {
            "session_id": session_id,
            "camera": camera,
            "frames_captured": len(entries),
            "delta_in": last_in - (base_in or 0),
            "delta_out": last_out - (base_out or 0),
            "timeline_url": timeline_url,
            "entries": entries,
        }
        summary_file = session_dir / "telemetry.json"
        summary_file.write_text(json.dumps(summary_data, indent=2), encoding="utf-8")
        try:
            (base_dir / "latest_telemetry.json").write_text(json.dumps(summary_data, indent=2), encoding="utf-8")
        except Exception:
            pass

        with _TESTNOW_LOCK:
            _TESTNOW_STATE["timeline_url"] = timeline_url
            _TESTNOW_STATE["summary_path"] = str(summary_file)
            _TESTNOW_STATE["active"] = False
            _TESTNOW_STATE["stop_flag"] = False
    except Exception as exc:
        with _TESTNOW_LOCK:
            _TESTNOW_STATE["error"] = str(exc)
            _TESTNOW_STATE["active"] = False
            _TESTNOW_STATE["stop_flag"] = False


def _testnow_start(data_dir: Path, camera: str, stream_port: int, duration: int = 20) -> dict:
    with _TESTNOW_LOCK:
        if _TESTNOW_STATE.get("active"):
            return _testnow_status_unlocked(data_dir)
        session_id = "session_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        _TESTNOW_STATE.update({
            "active": True,
            "stop_flag": False,
            "session_id": session_id,
            "camera": camera,
            "started_at": time.time(),
            "duration": duration,
            "frames_captured": 0,
            "start_in": 0,
            "start_out": 0,
            "end_in": 0,
            "end_out": 0,
            "timeline_url": None,
            "summary_path": None,
            "error": None,
        })
    threading.Thread(
        target=_testnow_worker,
        args=(data_dir, session_id, camera, stream_port, duration),
        daemon=True,
    ).start()
    return _testnow_status(data_dir)


def _testnow_stop(data_dir: Path) -> dict:
    with _TESTNOW_LOCK:
        if _TESTNOW_STATE.get("active"):
            _TESTNOW_STATE["stop_flag"] = True
    # Wait briefly for timeline image to finalize
    for _ in range(25):
        time.sleep(0.15)
        with _TESTNOW_LOCK:
            if not _TESTNOW_STATE.get("active"):
                break
    return _testnow_status(data_dir)


def _testnow_status_unlocked(data_dir: Path) -> dict:
    active = bool(_TESTNOW_STATE.get("active"))
    elapsed = int(max(0, time.time() - (_TESTNOW_STATE.get("started_at") or 0))) if active else 0
    timeline_url = _TESTNOW_STATE.get("timeline_url")
    if not timeline_url and media_store.exists(data_dir / "snapshots" / "testnow" / "latest_timeline.jpg"):
        timeline_url = "/media?path=data/snapshots/testnow/latest_timeline.jpg"
    return {
        "ok": True,
        "active": active,
        "session_id": _TESTNOW_STATE.get("session_id"),
        "camera": _TESTNOW_STATE.get("camera"),
        "elapsed": elapsed,
        "duration": int(_TESTNOW_STATE.get("duration") or 20),
        "frames_captured": int(_TESTNOW_STATE.get("frames_captured") or 0),
        "delta_in": int((_TESTNOW_STATE.get("end_in") or 0) - (_TESTNOW_STATE.get("start_in") or 0)),
        "delta_out": int((_TESTNOW_STATE.get("end_out") or 0) - (_TESTNOW_STATE.get("start_out") or 0)),
        "timeline_url": timeline_url,
        "error": _TESTNOW_STATE.get("error"),
    }


def _testnow_status(data_dir: Path) -> dict:
    with _TESTNOW_LOCK:
        return _testnow_status_unlocked(data_dir)


def handle_video_upload(handler, route: str, state: dict) -> None:
    """Stream incoming video file from HTTP request body and optionally start processing."""
    from urllib.parse import parse_qs, urlparse
    from .video_delivery_processor import UPLOADS_DIR, VideoDeliveryProcessor

    parsed = urlparse(handler.path)
    qs = parse_qs(parsed.query)

    def q_get(k: str, default: str = "") -> str:
        vals = qs.get(k, [])
        return vals[0] if vals else default

    filename = (
        q_get("filename")
        or handler.headers.get("X-File-Name")
        or f"conveyor_video_{int(time.time())}.mp4"
    )
    # Sanitize filename
    clean_name = os.path.basename(filename).replace(" ", "_")
    if not clean_name.lower().endswith((".mp4", ".avi", ".mkv", ".mov", ".webm", ".m4v")):
        clean_name += ".mp4"

    content_length = int(handler.headers.get("Content-Length") or 0)
    if content_length <= 0:
        handler._fail("No video content received (Content-Length is 0)", 400)
        return

    # Stream write in 64 KB chunks directly to disk
    remaining = content_length
    chunk_size = 64 * 1024
    try:
        from tempfile import NamedTemporaryFile
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        target_path = UPLOADS_DIR / clean_name
        with NamedTemporaryFile(dir=UPLOADS_DIR, suffix=".part", delete=False) as f:
            partial = Path(f.name)
            while remaining > 0:
                n = min(chunk_size, remaining)
                chunk = handler.rfile.read(n)
                if not chunk:
                    raise ValueError("Video upload interrupted. Select the file and try again.")
                f.write(chunk)
                remaining -= len(chunk)

        # Keep the previous clip intact when a camera reuses a filename.
        import uuid
        if target_path.exists():
            target_path = target_path.with_name(f"{target_path.stem}_{uuid.uuid4().hex[:8]}{target_path.suffix}")
        partial.rename(target_path)
        log.info(f"Uploaded video saved: {target_path} ({content_length} bytes)")

        # Direct Benchmark Lab Video Upload & Catalog Registration
        if route == "/api/benchmark/videos/upload" or q_get("benchmark") in ("1", "true"):
            from .benchmarking.db import BenchmarkDatabase
            from .benchmarking.dataset import VideoDatasetManager
            b_db = BenchmarkDatabase()
            b_mgr = VideoDatasetManager(b_db)
            tags = q_get("tags") or "custom_upload"
            meta = b_mgr.index_single_video(str(target_path), tags=tags)
            exp_bags_str = q_get("expected_bags") or q_get("expected_total")
            exp_count = 7
            if exp_bags_str:
                try:
                    exp_count = int(exp_bags_str)
                    b_db.set_ground_truth(
                        annotation_id=f"gt_{meta['video_id']}",
                        video_id=meta["video_id"],
                        expected_total=exp_count,
                        expected_in=exp_count,
                        expected_out=0,
                        notes="Uploaded via Benchmark Lab"
                    )
                except (ValueError, TypeError):
                    pass
            meta["expected_total"] = exp_count
            meta["expected_total_count"] = exp_count
            state["activity"].add(f"Registered benchmark video {clean_name} ({meta['video_id']})", "benchmark")
            handler._json({
                "ok": True,
                "video_id": meta["video_id"],
                "video_name": target_path.name,
                "video_path": str(target_path),
                "metadata": meta,
                "message": f"Video successfully uploaded and indexed for benchmarking: {meta['video_id']}"
            })
            return

        # Auto-start if requested
        auto_start = q_get("auto_start", "1") in ("1", "true", "yes")
        ref = q_get("ref") or f"VIDEO-{target_path.stem}"
        build = q_get("build", "live").lower()
        preset_id = q_get("preset_id") or None
        cam_slot = q_get("camera_slot") or None
        line = q_get("line", "0.5,0.0,0.5,1.0")
        roi = q_get("roi") or None
        roi_enabled_q = q_get("roi_enabled")
        roi_enabled = (roi_enabled_q in ("1", "true")) if roi_enabled_q else None
        detection_method = q_get("detection_method") or None
        conf_q = q_get("confidence_threshold")
        confidence_threshold = float(conf_q) if conf_q else None
        mask_q = q_get("class_masking_enabled")
        class_masking_enabled = (mask_q in ("1", "true")) if mask_q else None
        model_id = q_get("model_id") or None
        counting_direction = q_get("counting_direction") or None
        counting_mode = q_get("counting_mode") or None
        stride_q = q_get("frame_stride")
        frame_stride = int(stride_q) if stride_q else None
        flip = q_get("flip", "0") in ("1", "true")
        both_ways = q_get("both_ways", "1") not in ("0", "false")
        show_directions = q_get("show_directions", "0") in ("1", "true")
        pacing = q_get("pacing", "realtime").lower()

        ai_config = None
        if cam_slot:
            c_obj = state["config"].camera(cam_slot)
            if c_obj and c_obj.ai_config:
                ai_config = c_obj.ai_config
                preset_id = preset_id or c_obj.preset_id

        if auto_start:
            proc = VideoDeliveryProcessor.instance()
            job = proc.create_and_start_job(
                video_path=target_path,
                ref=ref,
                build=build,
                line=line,
                flip=flip,
                both_ways=both_ways,
                pacing=pacing,
                show_directions=show_directions,
                preset_id=preset_id,
                ai_config=ai_config,
                roi=roi,
                roi_enabled=roi_enabled,
                detection_method=detection_method,
                confidence_threshold=confidence_threshold,
                class_masking_enabled=class_masking_enabled,
                model_id=model_id,
                counting_direction=counting_direction,
                counting_mode=counting_mode,
                frame_stride=frame_stride,
            )
            state["activity"].add(f"Started video counting job ({preset_id or build}) for {job.ref}", "belt")
            handler._json({"ok": True, "job": job.to_dict(), "video_path": str(target_path)})
        else:
            handler._json({
                "ok": True,
                "video_path": str(target_path),
                "video_name": target_path.name,
                "size_mb": round(content_length / (1024 * 1024), 2),
            })
    except Exception as e:
        log.exception(f"Video upload failed: {e}")
        handler._fail(f"Video upload failed: {e}", 500)
    finally:
        if 'partial' in locals():
            partial.unlink(missing_ok=True)



