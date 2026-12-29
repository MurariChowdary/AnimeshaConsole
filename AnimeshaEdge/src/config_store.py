"""Configuration the customer edits, kept where three processes can read it.

Camera addresses, credentials and the S2T connection currently live in `.env`,
which works exactly as long as the person running the system has a shell on the
box. The moment a customer configures their own cameras, config has to be
something a UI can write and the capture and sync services can re-read, so it
moves into SQLite like everything else here.

**Why its own file rather than a table in events.db.** The event database is
written continuously by the capture service at detection rate. Config is
written by hand, a few times a year. Putting them in one file means the
customer pressing "Save" contends with the writer that must not stall, and the
failure mode -- `database is locked` mid-detection -- is both rare and awful to
diagnose. A second file costs one more connection and removes the interaction
entirely. WAL is still set on both, because `console.py` and the sync service
read this file while the app writes it.

**Secrets never leave this module in the clear.** `as_dict()` masks them and
`apply()` treats the mask as "unchanged", so a UI can round-trip a camera
without ever having held its password. That is the same discipline
`camera.mask_credentials()` already applies to source URLs in logs.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .camera_config import arp_table, normalise_mac, sweep_subnet

DEFAULT_PATH = Path("data/config.db")

# Six colon-separated hex pairs, the one shape `normalise_mac` can pad.
_MAC_SHAPE = re.compile(r"^[0-9a-fA-F]{1,2}(:[0-9a-fA-F]{1,2}){5}$")

# What a masked secret reads as on the way out, and means on the way back in.
# A literal rather than an empty string because empty is a legitimate value a
# customer may want to set (a camera with no password), and the two must not
# be confusable.
MASK = "••••••••"

# Preview uses the camera's second stream where the path template offers one.
# The main stream is what the capture service is already holding open, and
# consumer cameras typically allow only a handful of concurrent RTSP sessions;
# spending one of them on a full-resolution copy of a frame nobody is
# analysing is the wrong trade. subtype=1 is the low-res substream on the
# CP Plus / Dahua-style paths this repo already targets.
MAIN_SUBTYPE = 0
PREVIEW_SUBTYPE = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS cameras (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    slot     TEXT    NOT NULL UNIQUE,
    label    TEXT    NOT NULL,
    role     TEXT    NOT NULL DEFAULT 'face',
    scheme   TEXT    NOT NULL DEFAULT 'rtsps',
    mac      TEXT,
    host     TEXT,
    port     INTEGER NOT NULL DEFAULT 554,
    username TEXT,
    secret   TEXT,
    path     TEXT    NOT NULL DEFAULT '/video/live?channel=1&subtype={subtype}',
    body_reid INTEGER NOT NULL DEFAULT 0,
    s2t_camera_id TEXT,
    onvif_manufacturer TEXT,
    onvif_model TEXT,
    onvif_serial TEXT,
    onvif_fetched_at TEXT,
    enabled  INTEGER NOT NULL DEFAULT 1,
    created  TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_presets (
    preset_id   TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    purpose     TEXT NOT NULL,
    description TEXT,
    is_builtin  INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""

# Keys the UI knows how to render, with their defaults. Anything not in here is
# still readable and writable -- this is the set the settings page draws, not a
# whitelist -- but a key with no default here has no sensible blank state.
SETTING_DEFAULTS = {
    "site.name": "",
    # The Stock2Track footfall integration -- see Footfall_API.md, which is
    # this repo's actual contract with it, not a generic webhook target.
    # The base URL is a stated constant in that spec, not a per-site secret,
    # so it defaults to the real one; device_id/device_key are per-deployment
    # and stay blank until Stock2Track issues them.
    "s2t.url": "https://s2tv11.catchus.in/api/footfall",
    "s2t.device_id": "",
    "s2t.api_key": "",
    "s2t.enabled": "0",
    "s2t.batch_size": "200",
    "s2t.interval_seconds": "60",
    # Off until Stock2Track has explicitly authorised THIS device for Level 2
    # (Footfall_API.md section 2). Gates whether individual face sightings --
    # not just crossings -- are ever sent, as an anonymous guestRef never a
    # name, and only for unenrolled strangers. Turning this on before real
    # authorisation lands does not quietly fail: the spec says the server
    # rejects every such event outright the moment guestRef is non-null, so
    # this exists to be turned on deliberately once, not discovered by trial.
    "s2t.level2_authorized": "0",
    # Animesha's other streams (s2t_snapshots.py). Goods and unique-visitor
    # counts identify nobody, so they default on. Staff attendance carries
    # enrolled workers' names, so it defaults off and ALSO needs Stock2Track to
    # have granted this device AllowAttendance -- two keys, see that module.
    "s2t.sync_goods": "1",
    "s2t.sync_visitors": "1",
    "s2t.sync_attendance": "0",
    # Blank: derived from s2t.url (same host, /api/animesha). Set only for a
    # deployment that hosts the two APIs apart.
    "s2t.animesha_url": "",
    "s2t.belt_db": "data/belt_items.db",
    # Unique-visitor counting (see daycloser.py): a face camera can recognise
    # enrolled staff as normal while also de-duplicating unenrolled shoppers
    # into a daily count. The count is kept forever; the face data behind it
    # is deliberately not -- it exists only long enough to compute the day's
    # number, then is purged at close. "Recognising a customer who hasn't
    # opted in is consent-gated biometric processing" (see README's Stage 3)
    # applies for as long as that data exists, however briefly -- turning
    # this on is a policy decision about the site, not just a setting.
    "site.unique_visitor_tracking": "0",
    "site.open_time": "09:00",
    "site.close_time": "21:00",
    # Remote access through the hosted console (relay.py). Off until the
    # operator pastes the site ID and key the hosted console issued.
    "relay.enabled": "0",
    "relay.url": "",
    "relay.site": "",
    "relay.key": "",
    # Conveyor sessions started and stopped from Stock2Track (belt_sessions.py).
    # Off: a belt camera here is only ever started from this console.
    "belt.remote_sessions": "0",
    # Operating mode: "production" (conveyor belt) or "test" (independent desk/office testing)
    "mode.operating": "production",
    "test.camera": "",
    "test.line": "0.5,0.0,0.5,1.0",
    "test.flip": "0",
    "test.conf": "0.25",
}

# Settings whose value is a credential. Masked on the way out, same as camera
# passwords.
SECRET_SETTINGS = {"s2t.api_key", "console.password", "relay.key"}

# face  -- recognise people (names, strangers, attendance)
# count -- people crossing a line, in and out
# belt  -- goods crossing a line on a conveyor, grouped by look (item_groups.py)
ROLES = ("face", "count", "belt", "test")

# Where a counting camera's line sits, and which side is "in". A preset rather
# than coordinates so a site can set it from the console; `src.line` (click
# two points) still gives exact coordinates for an odd angle, passed as --line.
COUNTING_LINES = ("vertical", "vertical_flip", "horizontal", "horizontal_flip")

# When a camera runs. "manual" is the console's Start/Stop buttons and nothing
# else -- the behaviour every camera had before schedules existed, so it stays
# the default. "always" is 24 hours, restarted if it dies; "hours" runs between
# two times on the chosen weekdays (0 = Monday) and is stopped outside them.
SCHEDULE_MODES = ("manual", "always", "hours")
DEFAULT_SCHEDULE = {"mode": "manual"}


def parse_line(value) -> dict | None:
    """A drawn counting line, validated: {"p1": [x, y], "p2": [x, y], "flip": bool}.

    Points are fractions of the frame (0..1), so the line survives a change of
    stream resolution. None clears it, which falls back to the preset.
    """
    if value in (None, "", {}):
        return None
    if isinstance(value, str):
        value = json.loads(value)
    try:
        p1 = [float(v) for v in value["p1"]]
        p2 = [float(v) for v in value["p2"]]
    except (KeyError, TypeError, ValueError):
        raise ValueError("a line needs p1 and p2, each [x, y]") from None
    if len(p1) != 2 or len(p2) != 2 or not all(0.0 <= v <= 1.0 for v in p1 + p2):
        raise ValueError("line points are fractions of the frame, each between 0 and 1")
    if p1 == p2:
        raise ValueError("a line needs two different points")
    out = {"p1": p1, "p2": p2, "flip": bool(value.get("flip", False))}
    mode = value.get("mode")
    if mode in ("roi", "line"):
        out["mode"] = mode
    return out


def _hhmm(text: str) -> str:
    hour, _, minute = str(text).strip().partition(":")
    hour, minute = int(hour), int(minute or 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"{text!r} is not a time of day")
    return f"{hour:02d}:{minute:02d}"


def parse_schedule(value) -> dict:
    """A camera's operating schedule, validated; see SCHEDULE_MODES."""
    if value in (None, "", {}):
        return dict(DEFAULT_SCHEDULE)
    if isinstance(value, str):
        value = json.loads(value)
    mode = value.get("mode", "manual")
    if mode not in SCHEDULE_MODES:
        raise ValueError(f"schedule mode must be one of {', '.join(SCHEDULE_MODES)}")
    if mode != "hours":
        return {"mode": mode}
    days = sorted({int(d) for d in value.get("days", range(7))})
    if not days or not all(0 <= d <= 6 for d in days):
        raise ValueError("schedule days are 0 (Monday) to 6 (Sunday), at least one")
    start, end = _hhmm(value.get("start", "09:00")), _hhmm(value.get("end", "21:00"))
    if start == end:
        raise ValueError("start and end are the same time -- use 24 hours instead")
    return {"mode": "hours", "start": start, "end": end, "days": days}


def schedule_allows(schedule: dict, now: datetime | None = None) -> bool | None:
    """Should a camera with this schedule be running now? None: not the scheduler's call.

    An end before the start crosses midnight (18:00-02:00): the early-morning
    part belongs to the *previous* day's window, so its weekday is checked
    against yesterday -- a Saturday-night shift still runs at 01:00 on Sunday.
    """
    mode = (schedule or {}).get("mode", "manual")
    if mode == "manual":
        return None
    if mode == "always":
        return True
    now = now or datetime.now()
    clock = now.strftime("%H:%M")
    start, end, days = schedule["start"], schedule["end"], schedule["days"]
    weekday = now.weekday()
    if start < end:
        return weekday in days and start <= clock < end
    if clock >= start:
        return weekday in days
    if clock < end:
        return (weekday - 1) % 7 in days
    return False


@dataclass
class Camera:
    """One configured camera. `secret` is the real password, never masked."""

    slot: str
    label: str
    role: str = "face"
    scheme: str = "rtsps"
    mac: str | None = None
    host: str | None = None
    port: int = 554
    username: str | None = None
    secret: str | None = None
    path: str = "/video/live?channel=1&subtype={subtype}"
    # Only meaningful for role=='face'. Off by default: it costs a real
    # frame-loop stall (~345ms, synchronous -- see runner.py) every time a
    # new stranger is minted, worth paying only where strangers actually
    # fragment into several ids. See the fragmentation ratio in the
    # console's camera list before turning this on for a site.
    body_reid: bool = False
    # The camera id Stock2Track registered for this physical camera (e.g.
    # "CAM01") -- assigned by them during commissioning, not by us, and
    # unrelated to our own `slot`. A crossing from a camera with this blank
    # has nowhere valid to go and the sync agent holds it rather than
    # guessing -- see Footfall_API.md section 1: "cameraId must be registered
    # against your device id."
    s2t_camera_id: str | None = None
    # Discovered, not configured: written by the capture service's own ONVIF
    # lookup at startup (see app.py/count.py), never by save_camera(). Purely
    # informational -- correlate onvif_serial against whatever Stock2Track's
    # own registration used before setting s2t_camera_id above.
    onvif_manufacturer: str | None = None
    onvif_model: str | None = None
    onvif_serial: str | None = None
    onvif_fetched_at: str | None = None
    enabled: bool = True
    # Only meaningful for role=='count'/'belt'; see COUNTING_LINES.
    counting_line: str = "vertical"
    # A line drawn on the picture in the console; overrides counting_line when
    # set. See parse_line.
    line: dict | None = None
    # When the console keeps this camera running; see SCHEDULE_MODES.
    schedule: dict = field(default_factory=lambda: dict(DEFAULT_SCHEDULE))
    # Per-camera unified AI configuration & runtime tracking
    purpose: str | None = None
    preset_id: str | None = None
    ai_config: dict | None = None
    last_working_ai_config: dict | None = None
    ai_runtime_state: dict | None = None
    connection_state: dict | None = None

    def source(self, subtype: int = MAIN_SUBTYPE, host: str | None = None) -> str | None:
        """The RTSP URL the capture service would open, or None if incomplete.

        `host` overrides the stored address, which is how a MAC-configured
        camera gets its current IP in: the caller resolves it (see
        `resolve_host`) and passes it here rather than this module reaching
        for the network.

        The password is percent-encoded here rather than at entry, because what
        the customer typed is their actual password and that is what belongs in
        the database. `@` in a password otherwise terminates the userinfo
        section early and the camera rejects the credentials with an error that
        blames the username -- the exact trap `.env.example` warns about.
        """
        host = host or self.host
        if not host:
            return None
        credentials = ""
        if self.username:
            credentials = quote(self.username, safe="")
            if self.secret:
                credentials += ":" + quote(self.secret, safe="")
            credentials += "@"
        path = self.path.format(subtype=subtype) if "{subtype}" in self.path else self.path
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.scheme}://{credentials}{host}:{self.port}{path}"

    def as_dict(self) -> dict:
        """Safe to hand to a browser: the password is replaced with the mask."""
        return {
            "slot": self.slot,
            "label": self.label,
            "role": self.role,
            "scheme": self.scheme,
            "mac": self.mac or "",
            "host": self.host or "",
            "port": self.port,
            "username": self.username or "",
            "secret": MASK if self.secret else "",
            "path": self.path,
            "body_reid": self.body_reid,
            "s2t_camera_id": self.s2t_camera_id or "",
            "onvif_manufacturer": self.onvif_manufacturer or "",
            "onvif_model": self.onvif_model or "",
            "onvif_serial": self.onvif_serial or "",
            "onvif_fetched_at": self.onvif_fetched_at or "",
            "enabled": self.enabled,
            "counting_line": self.counting_line or "vertical",
            "line": self.line,
            "schedule": self.schedule or dict(DEFAULT_SCHEDULE),
            "purpose": self.purpose or "",
            "preset_id": self.preset_id or "",
            "ai_config": self.ai_config,
            "last_working_ai_config": self.last_working_ai_config,
            "ai_runtime_state": self.ai_runtime_state,
            "connection_state": self.connection_state,
            "connection_mode": "fixed" if (self.host and self.host.strip()) else "mac_auto",
        }


class ConfigStore:
    """Cameras and settings, readable by every process and writable by the app."""

    def __init__(self, path: str | Path = DEFAULT_PATH) -> None:
        path = Path(path)
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False because ThreadingHTTPServer answers requests
        # on whichever thread is free; the lock below is what actually makes
        # that safe, not the flag.
        self.connection = sqlite3.connect(str(path), check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        # WAL so the sync service and capture service can read this file while
        # the console writes it, instead of blocking on each other.
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.executescript(SCHEMA)
        self._migrate()
        self.connection.commit()
        self._lock = threading.Lock()

    def _migrate(self) -> None:
        """Add columns to a config.db written before they existed."""
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(cameras)")}
        if "mac" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN mac TEXT")
        if "body_reid" not in columns:
            self.connection.execute(
                "ALTER TABLE cameras ADD COLUMN body_reid INTEGER NOT NULL DEFAULT 0"
            )
        if "s2t_camera_id" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN s2t_camera_id TEXT")
        if "onvif_serial" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN onvif_manufacturer TEXT")
            self.connection.execute("ALTER TABLE cameras ADD COLUMN onvif_model TEXT")
            self.connection.execute("ALTER TABLE cameras ADD COLUMN onvif_serial TEXT")
            self.connection.execute("ALTER TABLE cameras ADD COLUMN onvif_fetched_at TEXT")
        if "counting_line" not in columns:
            self.connection.execute(
                "ALTER TABLE cameras ADD COLUMN counting_line TEXT NOT NULL DEFAULT 'vertical'"
            )
        if "line" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN line TEXT")
        if "schedule" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN schedule TEXT")
        if "purpose" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN purpose TEXT")
        if "preset_id" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN preset_id TEXT")
        if "ai_config_json" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN ai_config_json TEXT")
        if "last_working_ai_config_json" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN last_working_ai_config_json TEXT")
        if "ai_runtime_state_json" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN ai_runtime_state_json TEXT")
        if "connection_state_json" not in columns:
            self.connection.execute("ALTER TABLE cameras ADD COLUMN connection_state_json TEXT")
        try:
            from .discovery_manager import DISCOVERY_SCHEMA
            self.connection.executescript(DISCOVERY_SCHEMA)
        except Exception:
            pass
        self._seed_and_backfill_ai_configs()

    def _seed_and_backfill_ai_configs(self) -> None:
        """Seed built-in presets and migrate legacy camera rows without altering connections or lines."""
        try:
            from .camera_ai_config import BUILTIN_PRESETS, default_config_for_legacy_role
        except Exception:
            return

        now = datetime.now().isoformat(timespec="seconds")
        for pid, p in BUILTIN_PRESETS.items():
            self.connection.execute(
                "INSERT INTO ai_presets (preset_id, name, purpose, description, is_builtin, config_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?, ?) "
                "ON CONFLICT(preset_id) DO UPDATE SET "
                "  name=excluded.name, purpose=excluded.purpose, description=excluded.description, "
                "  is_builtin=1, config_json=excluded.config_json, updated_at=excluded.updated_at",
                (pid, p["name"], p["purpose"], p["description"], json.dumps(p["config"]), now, now),
            )

        rows = self.connection.execute(
            "SELECT slot, role, line, purpose, preset_id, ai_config_json FROM cameras"
        ).fetchall()
        for row in rows:
            if row["ai_config_json"]:
                continue
            line_obj = _json_or_none(row["line"])
            purpose, preset_id, cfg = default_config_for_legacy_role(row["role"], line=line_obj)
            self.connection.execute(
                "UPDATE cameras SET purpose = COALESCE(purpose, ?), "
                "  preset_id = COALESCE(preset_id, ?), "
                "  ai_config_json = ? WHERE slot = ?",
                (purpose, preset_id, json.dumps(cfg), row["slot"]),
            )

    # -- cameras ----------------------------------------------------------

    def cameras(self, enabled_only: bool = False) -> list[Camera]:
        sql = "SELECT * FROM cameras"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY slot"
        with self._lock:
            rows = self.connection.execute(sql).fetchall()
        return [_camera_from_row(row) for row in rows]

    def camera(self, slot: str) -> Camera | None:
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM cameras WHERE slot = ?", (slot,)
            ).fetchone()
        return _camera_from_row(row) if row else None

    def save_camera(self, payload: dict, slot: str | None = None) -> Camera:
        """Create or update one camera from a UI payload.

        `slot` names the row being edited; without it this is a create. A
        `secret` that comes back as the mask means "leave it alone", which is
        what lets the browser edit a camera it was never shown the password
        for.
        """
        target = (slot or payload.get("slot") or "").strip()
        if not target:
            raise ValueError("a camera needs a slot name")
        existing = self.camera(target)

        # A field the caller did not include is left as it was, not reset to a
        # default -- otherwise any partial update (the console changing one
        # setting, a future integration patching just one field) silently
        # wipes everything else the camera had. `key in payload` is the test,
        # deliberately not truthiness: a field sent as "" is a real request to
        # clear it (unlinking a MAC to go back to a fixed address, say), which
        # is different from the key being absent altogether.
        def field(key: str, default):
            if key in payload:
                return payload[key]
            return getattr(existing, key) if existing else default

        secret = payload.get("secret")
        if secret == MASK or secret is None:
            secret = existing.secret if existing else None

        role = (field("role", "face") or "face").strip()
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        counting_line = (field("counting_line", "vertical") or "vertical").strip()
        if counting_line not in COUNTING_LINES:
            raise ValueError(f"counting_line must be one of {', '.join(COUNTING_LINES)}")

        camera = Camera(
            slot=(payload.get("slot") or target).strip(),
            label=(field("label", target) or target).strip(),
            role=role,
            scheme=(field("scheme", "rtsps") or "rtsps").strip(),
            mac=_clean_mac(field("mac", None)),
            host=(field("host", None) or "").strip() or None,
            port=int(field("port", 554) or 554),
            username=(field("username", None) or "").strip() or None,
            secret=secret,
            path=(field("path", Camera.path) or Camera.path).strip(),
            body_reid=bool(field("body_reid", False)),
            s2t_camera_id=(field("s2t_camera_id", None) or "").strip() or None,
            enabled=bool(field("enabled", True)),
            counting_line=counting_line,
            line=parse_line(field("line", None)),
            schedule=parse_schedule(field("schedule", None)),
            purpose=field("purpose", None),
            preset_id=field("preset_id", None),
            ai_config=field("ai_config", None),
            last_working_ai_config=field("last_working_ai_config", None),
            ai_runtime_state=field("ai_runtime_state", None),
            connection_state=field("connection_state", None),
        )
        if not camera.ai_config:
            try:
                from .camera_ai_config import default_config_for_legacy_role
                p_def, pid_def, cfg_def = default_config_for_legacy_role(camera.role, line=camera.line)
                camera.purpose = camera.purpose or p_def
                camera.preset_id = camera.preset_id or pid_def
                camera.ai_config = cfg_def
            except Exception:
                pass
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self.connection.execute(
                "INSERT INTO cameras (slot, label, role, scheme, mac, host, port, username, "
                "                     secret, path, body_reid, s2t_camera_id, enabled, "
                "                     counting_line, line, schedule, purpose, preset_id, "
                "                     ai_config_json, last_working_ai_config_json, ai_runtime_state_json, connection_state_json, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(slot) DO UPDATE SET "
                "  label=excluded.label, role=excluded.role, scheme=excluded.scheme, "
                "  mac=excluded.mac, host=excluded.host, port=excluded.port, "
                "  username=excluded.username, secret=excluded.secret, "
                "  path=excluded.path, body_reid=excluded.body_reid, "
                "  s2t_camera_id=excluded.s2t_camera_id, enabled=excluded.enabled, "
                "  counting_line=excluded.counting_line, line=excluded.line, "
                "  schedule=excluded.schedule, purpose=excluded.purpose, preset_id=excluded.preset_id, "
                "  ai_config_json=excluded.ai_config_json, "
                "  last_working_ai_config_json=excluded.last_working_ai_config_json, "
                "  ai_runtime_state_json=excluded.ai_runtime_state_json, "
                "  connection_state_json=excluded.connection_state_json",
                (camera.slot, camera.label, camera.role, camera.scheme, camera.mac,
                 camera.host, camera.port, camera.username, camera.secret, camera.path,
                 int(camera.body_reid), camera.s2t_camera_id, int(camera.enabled),
                 camera.counting_line, json.dumps(camera.line) if camera.line else None,
                 json.dumps(camera.schedule), camera.purpose, camera.preset_id,
                 json.dumps(camera.ai_config) if camera.ai_config else None,
                 json.dumps(camera.last_working_ai_config) if camera.last_working_ai_config else None,
                 json.dumps(camera.ai_runtime_state) if camera.ai_runtime_state else None,
                 json.dumps(camera.connection_state) if camera.connection_state else None,
                 now),
            )
            # A rename is an insert under the new slot, so the old row has to go
            # or the customer ends up with two cameras where they edited one.
            if existing and camera.slot != target:
                self.connection.execute("DELETE FROM cameras WHERE slot = ?", (target,))
            self.connection.commit()
        return camera

    # -- per-camera AI config & presets -----------------------------------

    def save_camera_ai_config(
        self,
        slot: str,
        ai_config: dict,
        preset_id: str | None = None,
        purpose: str | None = None,
        sync_legacy_role: bool = True,
        line: dict | None = None,
    ) -> Camera:
        existing = self.camera(slot)
        if existing is None:
            raise ValueError(f"Camera {slot!r} does not exist")
        eff_purpose = purpose or ai_config.get("purpose") or existing.purpose or "general_detection"
        eff_preset = preset_id if preset_id is not None else (ai_config.get("preset_id") or existing.preset_id or "custom")
        payload: dict = {
            "purpose": eff_purpose,
            "preset_id": eff_preset,
            "ai_config": ai_config,
        }
        if existing.last_working_ai_config is None and existing.ai_config and existing.ai_config != ai_config:
            payload["last_working_ai_config"] = existing.ai_config
        if sync_legacy_role:
            from .camera_ai_config import purpose_to_legacy_role
            payload["role"] = purpose_to_legacy_role(eff_purpose, ai_config)
        if line is not None:
            payload["line"] = line
        return self.save_camera(payload, slot=slot)

    def record_ai_runtime_state(
        self, slot: str, runtime_state: dict, mark_as_working: bool = False
    ) -> None:
        cam = self.camera(slot)
        if cam is None:
            return
        with self._lock:
            if mark_as_working and cam.ai_config:
                self.connection.execute(
                    "UPDATE cameras SET ai_runtime_state_json = ?, last_working_ai_config_json = ? WHERE slot = ?",
                    (json.dumps(runtime_state), json.dumps(cam.ai_config), slot),
                )
            else:
                self.connection.execute(
                    "UPDATE cameras SET ai_runtime_state_json = ? WHERE slot = ?",
                    (json.dumps(runtime_state), slot),
                )
            self.connection.commit()

    def record_connection_state(self, slot: str, patch: dict) -> dict | None:
        """Merge runtime connection/recovery status into cameras.connection_state_json without touching Fixed IP or credentials."""
        cam = self.camera(slot)
        if cam is None:
            return None
        state = dict(cam.connection_state or {})
        state.update(patch or {})
        state["updated_at"] = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self.connection.execute(
                "UPDATE cameras SET connection_state_json = ? WHERE slot = ?",
                (json.dumps(state), slot),
            )
            self.connection.commit()
        return state

    def restore_last_working_ai_config(self, slot: str) -> Camera:
        cam = self.camera(slot)
        if cam is None:
            raise ValueError(f"Camera {slot!r} does not exist")
        if not cam.last_working_ai_config:
            raise ValueError(f"Camera {slot!r} has no saved last-working AI configuration to restore.")
        return self.save_camera_ai_config(slot, cam.last_working_ai_config)

    def copy_camera_ai_config(
        self, from_slot: str, to_slot: str, include_geometry: bool = False
    ) -> Camera:
        src = self.camera(from_slot)
        dst = self.camera(to_slot)
        if src is None:
            raise ValueError(f"Source camera {from_slot!r} not found")
        if dst is None:
            raise ValueError(f"Destination camera {to_slot!r} not found")
        if not src.ai_config:
            raise ValueError(f"Source camera {from_slot!r} has no AI configuration to copy")
        copied = json.loads(json.dumps(src.ai_config))
        if not include_geometry and dst.ai_config and "roi" in dst.ai_config:
            copied["roi"] = dst.ai_config["roi"]
        return self.save_camera_ai_config(
            to_slot,
            copied,
            preset_id=src.preset_id,
            purpose=src.purpose,
            line=src.line if include_geometry else None,
        )

    def list_ai_presets(self) -> list[dict]:
        with self._lock:
            rows = self.connection.execute(
                "SELECT preset_id, name, purpose, description, is_builtin, config_json, created_at, updated_at "
                "FROM ai_presets ORDER BY is_builtin DESC, name ASC"
            ).fetchall()
        out = []
        for r in rows:
            out.append({
                "preset_id": r["preset_id"],
                "name": r["name"],
                "purpose": r["purpose"],
                "description": r["description"] or "",
                "is_builtin": bool(r["is_builtin"]),
                "config": _json_or_none(r["config_json"]) or {},
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            })
        return out

    def save_ai_preset(
        self, preset_id: str, name: str, purpose: str, config_dict: dict, description: str = ""
    ) -> dict:
        pid = (preset_id or "").strip().lower().replace(" ", "_")
        if not pid:
            raise ValueError("Preset ID is required")
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            existing = self.connection.execute(
                "SELECT is_builtin FROM ai_presets WHERE preset_id = ?", (pid,)
            ).fetchone()
            if existing and existing["is_builtin"]:
                raise ValueError(f"Built-in preset {pid!r} cannot be overwritten. Save with a new custom name.")
            self.connection.execute(
                "INSERT INTO ai_presets (preset_id, name, purpose, description, is_builtin, config_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 0, ?, ?, ?) "
                "ON CONFLICT(preset_id) DO UPDATE SET "
                "  name=excluded.name, purpose=excluded.purpose, description=excluded.description, "
                "  config_json=excluded.config_json, updated_at=excluded.updated_at",
                (pid, name.strip(), purpose, description, json.dumps(config_dict), now, now),
            )
            self.connection.commit()
        return {"preset_id": pid, "name": name.strip(), "purpose": purpose, "description": description, "is_builtin": False, "config": config_dict}

    def delete_ai_preset(self, preset_id: str) -> bool:
        with self._lock:
            row = self.connection.execute(
                "SELECT is_builtin FROM ai_presets WHERE preset_id = ?", (preset_id,)
            ).fetchone()
            if row and row["is_builtin"]:
                raise ValueError("Built-in presets cannot be deleted.")
            cur = self.connection.execute("DELETE FROM ai_presets WHERE preset_id = ? AND is_builtin = 0", (preset_id,))
            self.connection.commit()
        return cur.rowcount > 0

    def delete_camera(self, slot: str) -> bool:
        with self._lock:
            cursor = self.connection.execute("DELETE FROM cameras WHERE slot = ?", (slot,))
            self.connection.commit()
        return cursor.rowcount > 0

    def record_onvif_info(
        self, slot: str, manufacturer: str | None, model: str | None, serial: str | None,
    ) -> None:
        """Cache what a capture service's own ONVIF lookup found at startup.

        Deliberately not part of save_camera(): that method treats an omitted
        field as "leave it as it was" (see its own comment on why), which is
        right for a human editing a form but wrong here -- a fresh lookup that
        found nothing should overwrite a stale serial from a camera that has
        since been swapped, not silently preserve it.
        """
        with self._lock:
            self.connection.execute(
                "UPDATE cameras SET onvif_manufacturer = ?, onvif_model = ?, "
                "  onvif_serial = ?, onvif_fetched_at = ? WHERE slot = ?",
                (manufacturer, model, serial,
                 datetime.now().isoformat(timespec="seconds"), slot),
            )
            self.connection.commit()

    # -- settings ---------------------------------------------------------

    def settings(self, reveal: bool = False) -> dict[str, str]:
        """Every setting, defaults filled in, secrets masked unless `reveal`."""
        with self._lock:
            rows = self.connection.execute("SELECT key, value FROM settings").fetchall()
        values = dict(SETTING_DEFAULTS)
        values.update({row["key"]: row["value"] for row in rows})
        if not reveal:
            for key in SECRET_SETTINGS:
                if values.get(key):
                    values[key] = MASK
        return values

    def setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self.connection.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        if row is not None:
            return row["value"]
        return SETTING_DEFAULTS.get(key, default)

    def save_settings(self, payload: dict) -> None:
        """Write the settings in `payload`, leaving masked secrets untouched."""
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            for key, value in payload.items():
                if key in SECRET_SETTINGS and value == MASK:
                    continue
                self.connection.execute(
                    "INSERT INTO settings (key, value, updated) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
                    (key, str(value), now),
                )
            self.connection.commit()

    def close(self) -> None:
        self.connection.close()


def _clean_mac(raw: str | None) -> str | None:
    """A MAC normalised the way the ARP table is, or None if it isn't one."""
    value = (raw or "").strip()
    if not value:
        return None
    return normalise_mac(value) if _MAC_SHAPE.match(value) else None


_arp_cache: tuple[float, dict[str, str]] | None = None
_arp_lock = threading.Lock()

# `arp -a` is a subprocess, and the console resolves every camera on every page
# load and every poll. Uncached that is one fork per camera per request, which
# was enough to push /api/bootstrap past five seconds with two cameras. The
# table only changes when a device joins or moves, so a few seconds of staleness
# costs nothing that "Find on network" cannot fix on demand.
ARP_CACHE_SECONDS = 5.0


def _cached_arp(force: bool = False) -> dict[str, str]:
    global _arp_cache
    with _arp_lock:
        now = time.monotonic()
        if not force and _arp_cache is not None and now - _arp_cache[0] < ARP_CACHE_SECONDS:
            return _arp_cache[1]
        table = arp_table()
        _arp_cache = (now, table)
        return table


def resolve_host(
    camera: Camera,
    scan: bool = False,
    force_refresh: bool = False,
    manual_rediscover: bool = False,
    config_db: str | Path | None = DEFAULT_PATH,
) -> str | None:
    """Resolve current verified IP for this camera: Fixed IP first, else centralised DiscoveryManager MAC lookup."""
    from .discovery_manager import get_discovery_manager

    mgr = get_discovery_manager()
    prev_ip = (camera.connection_state or {}).get("resolved_ip") if camera.connection_state else None
    res = mgr.resolve_camera(
        slot=camera.slot,
        mac=camera.mac,
        fixed_host=camera.host,
        previous_ip=prev_ip,
        scan=scan,
        force_refresh=force_refresh,
        manual_rediscover=manual_rediscover,
        db_path=config_db,
        expected_serial=camera.onvif_serial,
    )
    return res.ip


def resolve_camera_connection(
    slot: str,
    path: str | Path = DEFAULT_PATH,
    subtype: int = MAIN_SUBTYPE,
    scan: bool = True,
    force_refresh: bool = False,
    manual_rediscover: bool = False,
    previous_ip: str | None = None,
) -> tuple[str | None, Camera | None, dict]:
    """Resolve verified RTSP/RTSPS URL and record safe runtime connection state in `config.db`."""
    from .discovery_manager import get_discovery_manager

    store = ConfigStore(path)
    try:
        camera = store.camera(slot)
        if camera is None:
            return None, None, {"status": "Offline", "error": f"Camera {slot!r} not found"}
        prev_ip = previous_ip or (camera.connection_state or {}).get("resolved_ip")
        mgr = get_discovery_manager()
        res = mgr.resolve_camera(
            slot=camera.slot,
            mac=camera.mac,
            fixed_host=camera.host,
            previous_ip=prev_ip,
            scan=scan,
            force_refresh=force_refresh,
            manual_rediscover=manual_rediscover,
            db_path=path,
            expected_serial=camera.onvif_serial,
        )
        now_iso = datetime.now().isoformat(timespec="seconds")
        patch: dict = {
            "mode": res.mode,
            "source": res.source,
            "verified": res.verified,
            "status": res.status if res.ip else res.status,
            "resolved_ip": res.ip or prev_ip or "",
            "last_discovery_at": now_iso,
        }
        if res.ip and prev_ip and res.ip != prev_ip:
            patch["previous_ip"] = prev_ip
            patch["last_ip_change_at"] = now_iso
        if res.error:
            patch["last_error"] = res.error
        elif res.verified:
            patch["last_error"] = ""
        store.record_connection_state(slot, patch)
        refreshed_cam = store.camera(slot) or camera
        url = refreshed_cam.source(subtype, host=res.ip) if res.ip else None
        return url, refreshed_cam, {
            "ip": res.ip,
            "mac": res.mac,
            "mode": res.mode,
            "source": res.source,
            "verified": res.verified,
            "status": res.status,
            "changed": res.changed,
            "previous_ip": prev_ip,
            "error": res.error,
            "sweep_executed": res.sweep_executed,
        }
    finally:
        store.close()


def _camera_from_row(row: sqlite3.Row) -> Camera:
    return Camera(
        slot=row["slot"],
        label=row["label"],
        role=row["role"],
        scheme=row["scheme"],
        mac=row["mac"],
        host=row["host"],
        port=row["port"],
        username=row["username"],
        secret=row["secret"],
        path=row["path"],
        body_reid=bool(row["body_reid"]) if "body_reid" in row.keys() else False,
        s2t_camera_id=row["s2t_camera_id"] if "s2t_camera_id" in row.keys() else None,
        onvif_manufacturer=row["onvif_manufacturer"] if "onvif_manufacturer" in row.keys() else None,
        onvif_model=row["onvif_model"] if "onvif_model" in row.keys() else None,
        onvif_serial=row["onvif_serial"] if "onvif_serial" in row.keys() else None,
        onvif_fetched_at=row["onvif_fetched_at"] if "onvif_fetched_at" in row.keys() else None,
        enabled=bool(row["enabled"]),
        counting_line=(row["counting_line"] if "counting_line" in row.keys() else None) or "vertical",
        line=_json_or_none(row["line"] if "line" in row.keys() else None),
        schedule=_json_or_none(row["schedule"] if "schedule" in row.keys() else None)
        or dict(DEFAULT_SCHEDULE),
        purpose=row["purpose"] if "purpose" in row.keys() else None,
        preset_id=row["preset_id"] if "preset_id" in row.keys() else None,
        ai_config=_json_or_none(row["ai_config_json"] if "ai_config_json" in row.keys() else None),
        last_working_ai_config=_json_or_none(
            row["last_working_ai_config_json"] if "last_working_ai_config_json" in row.keys() else None
        ),
        ai_runtime_state=_json_or_none(
            row["ai_runtime_state_json"] if "ai_runtime_state_json" in row.keys() else None
        ),
        connection_state=_json_or_none(
            row["connection_state_json"] if "connection_state_json" in row.keys() else None
        ),
    )


def _json_or_none(text: str | None):
    """A stored JSON column, or None if it is empty or unreadable.

    Unreadable falls back rather than raising: one hand-edited row must not
    take the whole camera list -- and the console with it -- down.
    """
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def source_for(
    slot: str,
    path: str | Path = DEFAULT_PATH,
    subtype: int = MAIN_SUBTYPE,
    scan: bool = True,
) -> tuple[str, Camera]:
    """The URL and record for a console-configured camera, resolved now.

    This is what makes the console's camera list authoritative rather than
    decorative: `python -m src.app --camera front-door` goes through here, so a
    customer who edits an address in the app changes what the capture service
    opens on its next start -- no .env edit, no shell.

    `scan` defaults on because a capture service starting up is exactly the
    case where waiting twenty seconds to find a camera beats refusing to start.
    Callers inside an HTTP request want it off.
    """
    store = ConfigStore(path)
    try:
        camera = store.camera(slot)
        if camera is None:
            known = ", ".join(c.slot for c in store.cameras()) or "none configured"
            raise SystemExit(f"No camera {slot!r} in {path}. Configured: {known}")
        host = resolve_host(camera, scan=scan, config_db=path)
        if host is None:
            raise SystemExit(
                f"Camera {slot!r} has MAC {camera.mac} but it is not on this "
                f"network -- check it is powered on, or set a fixed address."
            )
        url = camera.source(subtype, host=host)
        if url is None:
            raise SystemExit(f"Camera {slot!r} has no address or MAC configured.")
        return url, camera
    finally:
        store.close()


def build_camera_recovery_hooks(
    slot: str,
    config_db: str | Path = DEFAULT_PATH,
    subtype: int = MAIN_SUBTYPE,
    on_tracker_reset: object = None,
    log_logger: object = None,
) -> dict:
    """Build reusable source_resolver, on_reconnect, and on_failure callbacks for ResilientCapture."""
    import logging
    _log = log_logger or logging.getLogger("animesha.recovery")
    state = {"last_status": None, "last_ip": None}

    def source_resolver(force_refresh: bool, previous_ip: str | None):
        prev = previous_ip or state.get("last_ip")
        if force_refresh:
            _log.info(f"[{slot}] Network discovery initiated (previous IP: {prev or 'none'})")
        url, cam, info = resolve_camera_connection(
            slot,
            path=config_db,
            subtype=subtype,
            scan=True,
            force_refresh=force_refresh,
            previous_ip=prev,
        )
        if cam is None:
            return None, {"status": "Offline", "error": f"Camera {slot!r} removed from config"}
        cur_ip = info.get("ip")
        if info.get("changed") and cur_ip:
            _log.warning(f"[{slot}] Camera IP changed from {info.get('previous_ip')} to {cur_ip} (MAC {info.get('mac')})")
        elif cur_ip and info.get("source") in ("ws_discovery", "sweep"):
            _log.info(f"[{slot}] Camera MAC {info.get('mac')} resolved to {cur_ip} via {info.get('source')}")
        elif not cur_ip and info.get("status") == "Identity Mismatch":
            _log.error(f"[{slot}] Camera identity validation failed: {info.get('error')}")
        if cur_ip:
            state["last_ip"] = cur_ip
        return url, info

    def on_failure(info: dict) -> None:
        status_txt = info.get("status") or "Offline"
        err_txt = info.get("error") or ""
        attempts = int(info.get("attempt") or 0)
        if state["last_status"] != status_txt:
            state["last_status"] = status_txt
            if status_txt == "Authentication Failed":
                _log.error(f"[{slot}] Authentication failed: {err_txt}")
            elif status_txt == "Identity Mismatch":
                _log.error(f"[{slot}] Camera identity validation failed: {err_txt}")
            elif status_txt == "Discovering":
                _log.info(f"[{slot}] Discovering camera on network (attempt {attempts})")
            elif status_txt == "Reconnecting":
                _log.warning(f"[{slot}] Camera disconnected; reconnection attempted (attempt {attempts})")
            else:
                _log.warning(f"[{slot}] Camera unavailable ({status_txt}): {err_txt}")
        store = ConfigStore(config_db)
        try:
            store.record_connection_state(slot, {
                "status": status_txt,
                "last_error": err_txt,
                "reconnect_attempts": attempts,
                "resolved_ip": info.get("ip") or state.get("last_ip") or "",
            })
        finally:
            store.close()

    def on_reconnect(info: dict) -> None:
        new_ip = info.get("ip") or ""
        prev_ip = info.get("previous_ip") or ""
        downtime = info.get("downtime_s", 0.0)
        state["last_status"] = "Connected"
        if new_ip:
            state["last_ip"] = new_ip
        if info.get("changed") and new_ip:
            _log.info(f"[{slot}] Camera IP changed from {prev_ip} to {new_ip}")
        _log.info(f"[{slot}] Reconnection successful at {new_ip or 'source'} (downtime {downtime}s); resetting transient tracker state & resuming AI processing")
        if callable(on_tracker_reset):
            try:
                on_tracker_reset()
            except Exception as exc:
                _log.warning(f"[{slot}] Tracker state reset notice: {exc}")
        now_iso = datetime.now().isoformat(timespec="seconds")
        store = ConfigStore(config_db)
        try:
            patch = {
                "status": "Connected",
                "resolved_ip": new_ip,
                "last_connected_at": now_iso,
                "last_error": "",
                "reconnect_attempts": 0,
            }
            if info.get("changed") and prev_ip and new_ip:
                patch["previous_ip"] = prev_ip
                patch["last_ip_change_at"] = now_iso
            store.record_connection_state(slot, patch)
        finally:
            store.close()

    return {
        "source_resolver": source_resolver,
        "on_failure": on_failure,
        "on_reconnect": on_reconnect,
    }
