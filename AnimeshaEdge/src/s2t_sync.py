"""Pushes crossings to Stock2Track and resumes correctly after an outage.

    ./start.sh s2t-sync

This is process 3 of the three-process edge design: capture writes the
database, the console reads it and configures the site, and this reads it and
forwards it. It is the one process here that talks to the outside internet,
and everything about its shape is dictated by Footfall_API.md -- Stock2Track's
own integration guide, not a design of ours. Where this module and that guide
disagree, the guide is right and this has a bug.

**One process for the whole site, not one per camera.** A device key
authorises a PC, not a single camera ("one PC driving two cameras is
registered twice... and shares a single key"), and the heartbeat rule --
"do not couple it to uploads" -- only means anything if the heartbeat sender
can keep running when an individual camera's capture service is down. Folding
this into each capture process would make CameraDown indistinguishable from
"the process that would have reported it also crashed".

**What never leaves this machine.** Only `crossings` rows are read -- camera,
direction, timestamp, and (if the person is enrolled) their name, downgraded
here to "Employee" before it goes anywhere. Nothing from `events` (the face
log), no image, no embedding, ever reaches `_build_payload`. That is not a
setting to get right; the wire format this module builds has no field to put
a face in even by accident.

**Animesha's other streams** -- goods counted into a delivery, unique visitors
per day, and (only with both switches on) staff attendance -- ride the same
loop and the same device key, but are built and sent by s2t_snapshots.py; see
its docstring for why they are snapshots rather than events. None of them
carries an image, an embedding, or anything about a shopper beyond a number.

**The outbox is `crossings` itself**, not a second table. A row becomes
eligible the moment `CrossingLog.record()` gives it an `event_uuid`
(src/events.py), and leaves the outbox when `sync_status` is set to
'accepted', 'duplicate' or 'rejected' -- never on a transport failure, which
is rule 3 of the guide's outbox contract. A row with no `event_uuid` predates
this feature and is never picked up; see events.py's migration note on why
backfilling one would misrepresent when the crossing actually happened.
"""

from __future__ import annotations

import argparse
import json
import socket
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config_store import ConfigStore
from .events import ensure_crossings_schema, ensure_events_schema
from .pipeline import UNKNOWN
from .s2t_snapshots import SnapshotSync, animesha_url
from .strangers import is_stranger_label

# Reported in every heartbeat, so Stock2Track support can tell which build a
# site is running without anyone reading it off the PC.
AGENT_VERSION = "animesha-1.1.0"

DEFAULT_BATCH_SIZE = 200  # the API's own ceiling is 500; see Footfall_API.md 3.1
HEARTBEAT_INTERVAL_SECONDS = 300.0  # "every 5 minutes, always" -- section 3.2

# UPLOAD_POLL_SECONDS is now a fallback, not the normal trigger -- see
# notify_new_data() below. It still matters for two cases the notify
# cannot cover: this agent starting up with crossings already queued from
# before it was running, and a notify packet getting lost (UDP makes no
# delivery promise, and does not need to -- a missed nudge just means this
# timeout catches it a few seconds later instead of instantly).
UPLOAD_POLL_SECONDS = 5.0

# Loopback only -- this is a same-machine nudge between two of this system's
# own processes, never meant to be reachable from the network. Distinct from
# the 8790+ range runner.py hands out for camera preview streams.
NOTIFY_PORT = 8792


def notify_new_data() -> None:
    """Tell a running sync agent a crossing was just written, if one is listening.

    Called from count.py right after CrossingLog.record() commits. This is
    fire-and-forget UDP, not a request-response call, and that is deliberate:
    the counting loop's frame rate is the thing this whole repo protects most
    carefully (see README's "Detection rate is the whole game"), and nothing
    about whether some other process is running, configured, or even alive
    may be allowed to slow it down. A UDP send to a closed or unlistened port
    returns immediately with no handshake; wrapping it in `except Exception`
    rather than a narrower one means a change in Python's socket errors on
    some future platform still cannot reach into the capture loop.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.05)
            sock.sendto(b"crossing", ("127.0.0.1", NOTIFY_PORT))
    except Exception:
        pass

# The backoff ladder Footfall_API.md section 5 specifies verbatim for
# 5xx/timeout/no-network: "30s, 1m, 5m, 15m, capped at 15 minutes."
BACKOFF_STEPS = (30.0, 60.0, 300.0, 900.0)

REQUEST_TIMEOUT_SECONDS = 20.0

_DIRECTION_MAP = {"in": "In", "out": "Out"}


def _to_s2t_direction(raw: str) -> str:
    return _DIRECTION_MAP.get((raw or "").lower(), "Unknown")


def _to_person_type(identity: str | None) -> str:
    """Employee if the crossing carries an enrolled name, Unknown otherwise.

    Never "Guest" from here: this repo has no way to positively confirm
    someone is a customer rather than an unenrolled staff member walking past
    without their badge camera catching them, and the guide's own field
    reference says to send Unknown rather than guess. `identity` is only ever
    non-null for a track Stage 3 (identify.py) matched to an *enrolled*
    person -- see README's consent-gate section -- so this mapping needs no
    separate list of "who counts as staff": enrolment already is that list.
    """
    return "Employee" if identity else "Unknown"


def _sighting_classification(name: str) -> tuple[str, str | None]:
    """(personType, guestRef) for one row of `events` -- a face sighting, not a crossing.

    Three shapes `name` actually takes, and each maps to a different claim:

      an enrolled person's name  -> Employee, guestRef null. Never tracked by
                                    Stock2Track under any identifier -- this
                                    repo's own consent-gate stance is that an
                                    enrolled person is staff, not a guest to
                                    re-identify, and Level 2 is about repeat
                                    *visitors* (Footfall_API.md section 2).

      the literal "Unknown"       -> Unknown, guestRef null. A single frame
                                    that never cleared the bar to become a
                                    tracked identity at all (see pipeline.py's
                                    UNKNOWN) has no stable id to send -- there
                                    is nothing here that would still mean the
                                    same person five minutes from now.

      a stranger label            -> Guest, guestRef = that label. This is the
      ("Unknown-042")             one case with an actual persistent,
                                    anonymous identifier behind it (see
                                    strangers.py) -- exactly what Level 2
                                    exists for, and exactly why it stays
                                    refused until the device is authorised.
    """
    if name == UNKNOWN:
        return "Unknown", None
    if is_stranger_label(name):
        return "Guest", name
    return "Employee", None


@dataclass
class Credentials:
    url: str
    device_id: str
    device_key: str
    batch_size: int
    interval_seconds: float

    @property
    def ready(self) -> bool:
        return bool(self.url and self.device_id and self.device_key)


def load_credentials(config: ConfigStore) -> Credentials:
    return Credentials(
        url=(config.setting("s2t.url") or "").rstrip("/"),
        device_id=config.setting("s2t.device_id") or "",
        device_key=_reveal(config, "s2t.api_key"),
        batch_size=int(config.setting("s2t.batch_size") or DEFAULT_BATCH_SIZE),
        interval_seconds=float(config.setting("s2t.interval_seconds") or 60),
    )


def _reveal(config: ConfigStore, key: str) -> str:
    """The real secret behind a setting, bypassing the mask `settings()` applies.

    `config.setting(key)` is the masked, browser-safe view every console
    endpoint uses; a process about to put the key in a request header needs
    the value underneath it.
    """
    with config._lock:  # noqa: SLF001 -- same trust boundary as ConfigStore itself
        row = config.connection.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
    return row["value"] if row else ""


def camera_id_map(config: ConfigStore) -> dict[str, str]:
    """Our internal camera slot -> Stock2Track's registered cameraId.

    A camera with nothing entered here has no valid destination for its
    crossings and is held back, not guessed at -- see the module docstring.
    """
    return {
        camera.slot: camera.s2t_camera_id
        for camera in config.cameras()
        if camera.s2t_camera_id
    }


class Outbox:
    """The unsynced tail of `crossings`, and how a batch's answer gets applied."""

    def __init__(self, events_db_path: str | Path) -> None:
        self.path = Path(events_db_path)
        self.connection = sqlite3.connect(str(self.path), timeout=10.0)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        # This agent can start before any capture service has ever run --
        # nothing else guarantees the table (or its sync-specific columns)
        # exist yet. Idempotent either way: on a database CrossingLog already
        # migrated, every statement here is a no-op.
        ensure_crossings_schema(self.connection)
        # Same reasoning as crossings -- see ensure_events_schema()'s own
        # docstring for why a sighting only syncs once Level 2 is authorised.
        ensure_events_schema(self.connection)

    def pending(self, camera_ids: set[str], limit: int, table: str = "crossings") -> list[sqlite3.Row]:
        if not camera_ids:
            return []
        placeholders = ",".join("?" * len(camera_ids))
        return self.connection.execute(
            f"SELECT * FROM {table} WHERE event_uuid IS NOT NULL AND sync_status IS NULL "
            f"AND camera_id IN ({placeholders}) ORDER BY id ASC LIMIT ?",
            (*camera_ids, limit),
        ).fetchall()

    def queued_count(self, camera_id: str, table: str = "crossings") -> int:
        return self.connection.execute(
            f"SELECT COUNT(*) FROM {table} WHERE event_uuid IS NOT NULL "
            f"AND sync_status IS NULL AND camera_id = ?",
            (camera_id,),
        ).fetchone()[0]

    def last_event_at(self, slot: str) -> str | None:
        """Newest crossing or sighting this camera wrote, for the heartbeat.

        Read from the database rather than asked of the capture process: it is
        the one place both kinds of row land, and it answers even when the
        capture process has died -- which is when lastEventAt matters most.
        """
        row = self.connection.execute(
            "SELECT MAX(ts) FROM (SELECT MAX(ts) AS ts FROM crossings WHERE camera_id = ? "
            "                     UNION ALL SELECT MAX(ts) FROM events WHERE camera_id = ?)",
            (slot, slot),
        ).fetchone()
        return row[0] if row else None

    def max_sighting_id(self, table: str = "events") -> int:
        return self.connection.execute(
            f"SELECT COALESCE(MAX(id), 0) FROM {table}"
        ).fetchone()[0]

    def sightings_after(self, last_id: int, limit: int = 20,
                        table: str = "events") -> list[sqlite3.Row]:
        """New rows in `events` since `last_id`, oldest first.

        `limit` is a burst guard rather than a page size: the caller makes one
        network call per row it gets back, so a backlog that built up while
        this agent was blocked should not become a hundred requests in a row.
        Whatever is left over is picked up on the next pass, seconds later.
        """
        return self.connection.execute(
            f"SELECT id, camera_id, name, ts FROM {table} WHERE id > ? "
            f"ORDER BY id ASC LIMIT ?",
            (last_id, limit),
        ).fetchall()

    def mark(self, event_uuid: str, status: str, detail: str | None, table: str = "crossings") -> None:
        self.connection.execute(
            f"UPDATE {table} SET sync_status = ?, sync_detail = ?, synced_at = ? "
            f"WHERE event_uuid = ?",
            (status, detail, datetime.now().astimezone().isoformat(timespec="seconds"),
             event_uuid),
        )

    def commit(self) -> None:
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()


def _build_payload(rows: list[sqlite3.Row], slot_to_s2t: dict[str, str]) -> list[dict]:
    events = []
    for row in rows:
        events.append({
            "eventId": row["event_uuid"],
            "cameraId": slot_to_s2t[row["camera_id"]],
            "capturedAt": row["ts"],
            "direction": _to_s2t_direction(row["direction"]),
            "personType": _to_person_type(row["identity"]),
            "configVersion": row["config_version"],
            "sequenceNumber": row["sequence_no"],
        })
    return events


def _build_sighting_payload(rows: list[sqlite3.Row], slot_to_s2t: dict[str, str]) -> list[dict]:
    """A batch of face sightings (`events` rows), shaped into the same schema.

    A sighting has no direction -- it did not cross a line, it was just seen
    -- and the schema has no value for that. "Unknown" is the placeholder
    used here (a legal enum value per Footfall_API.md section 4), not a
    confirmed convention: Stock2Track has not said what a non-crossing event
    should carry in that field, and this should be confirmed with them before
    this path is ever pointed at the real endpoint. See s2t.level2_authorized
    in config_store.py for the gate that keeps it off until then.
    """
    events = []
    for row in rows:
        person_type, guest_ref = _sighting_classification(row["name"])
        events.append({
            "eventId": row["event_uuid"],
            "cameraId": slot_to_s2t[row["camera_id"]],
            "capturedAt": row["ts"],
            "direction": "Unknown",  # placeholder -- see docstring above
            "personType": person_type,
            "guestRef": guest_ref,
            "sequenceNumber": row["sequence_no"],
        })
    return events


def _log_call(method: str, url: str, status: int, elapsed: float) -> None:
    """One line per request that actually left this machine.

    The question this agent gets asked most is "is it talking to Stock2Track
    at all?", and from the outside a working agent with nothing to send looks
    exactly like a broken one. A line per call is the cheapest honest answer.
    Only the path and query are printed -- never the headers, because
    Footfall_API.md section 1 asks specifically that the device key is not
    logged anywhere.
    """
    where = url
    for prefix in ("/api/footfall", "/api/animesha"):
        if prefix in url:
            where = (prefix.rsplit("/", 1)[-1] + url.split(prefix, 1)[-1]) or url
            break
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"  [{stamp}] S2T {method} {where} -> "
          f"http {status or 'no response'} ({elapsed * 1000:.0f} ms)", flush=True)


def _post(url: str, creds: Credentials, body: dict | None = None) -> tuple[int, dict | None]:
    """One HTTP call with the two auth headers every endpoint needs.

    Returns (status, parsed_json) -- json is None on a non-2xx/non-JSON reply,
    which callers treat as "could not confirm anything happened", the same as
    a timeout. A 401 comes back as a normal HTTPError here, not an exception
    special-cased away, because section 5 wants it *handled*, not swallowed.

    Every outcome funnels through one _log_call() on the way out rather than
    being logged at the four call sites: a request that fails before it gets
    a status is exactly the one worth seeing, and per-site logging is how
    that case ends up being the one nobody printed.
    """
    data = json.dumps(body).encode() if body is not None else None
    method = "POST" if data is not None else "GET"
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "X-Device-Id": creds.device_id,
            "X-Device-Key": creds.device_key,
            "Content-Type": "application/json",
        },
    )
    started = time.monotonic()
    status, payload = 0, None  # 0 -- no response at all: DNS, refused, timeout
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as reply:
            raw = reply.read()
            status, payload = reply.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as error:
        status = error.code
        try:
            raw = error.read()
            payload = json.loads(raw) if raw else None
        except (json.JSONDecodeError, OSError):
            payload = None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        pass
    _log_call(method, url, status, time.monotonic() - started)
    return status, payload


def check_sync_state(url: str, creds: Credentials, camera_id: str,
                     note: str = "") -> int:
    """Ask the server what it last saw for one camera. Section 3.3 of the guide.

    Called at start-up, which is the use the guide describes, and again for
    each new sighting (see probe_new_sightings) -- it is the only endpoint
    that proves the link is up without writing anything to Stock2Track's
    side, so it is safe to call far more often than the guide needs it.

    Returns the HTTP status so a caller can tell "the server answered, this
    camera is just new to it" from "nothing answered at all"; 0 is the
    latter. Never raises -- a camera not yet known to the server, or the
    server being briefly unreachable at the exact moment this runs, should
    not stop the agent from trying to upload a minute later.
    """
    status, payload = _post(f"{url}/sync-state?cameraId={camera_id}", creds)
    if status != 200 or not payload or not payload.get("success"):
        print(f"  {camera_id}{note}: sync-state unavailable (http {status or 'no response'}) -- "
              f"will resume from whatever is queued locally")
        return status
    data = payload["data"]
    print(f"  {camera_id}{note}: server last saw sequence {data.get('lastSequenceNumber')} "
          f"at {data.get('lastEventAt')}")
    server_time = data.get("serverTime")
    if server_time:
        try:
            server_dt = datetime.fromisoformat(server_time)
            drift = abs((datetime.now().astimezone() - server_dt).total_seconds())
            if drift > 120:
                print(f"  WARNING: this machine's clock is {drift:.0f}s off the server's. "
                      f"Every timestamp sent will file against the wrong hour or day -- "
                      f"fix the clock before trusting any numbers from this site.")
        except ValueError:
            pass
    return status


def probe_new_sightings(config: ConfigStore, outbox: Outbox, creds: Credentials,
                        last_id: int) -> int:
    """One sync-state call to Stock2Track per new row in `events`.

    Deliberately separate from run_once(). A sighting is only ever *uploaded*
    once Stock2Track has authorised this device for Level 2, and most sites
    will never be -- but "is this box reaching Stock2Track right now?" is
    worth answering every time the capture process writes a face, whether or
    not that face is ever allowed to leave the machine. GET /sync-state
    answers it and changes nothing on their side, so it costs them one row of
    log and us one round trip.

    Returns the highest sighting id now accounted for, to carry into the next
    pass. A row is counted as accounted for once it has been probed, so a
    sighting is never probed twice.
    """
    rows = outbox.sightings_after(last_id)
    if not rows:
        return last_id
    slot_to_s2t = camera_id_map(config)
    for row in rows:
        last_id = row["id"]
        camera_id = slot_to_s2t.get(row["camera_id"])
        if camera_id is None:
            print(f"  sighting #{row['id']} on '{row['camera_id']}': no Stock2Track "
                  f"camera id mapped for that camera, so there is nothing to ask about "
                  f"(console Settings -> that camera -> 'Stock2Track camera ID')")
            continue
        status = check_sync_state(creds.url, creds, camera_id,
                                  note=f" (sighting #{row['id']}, {row['name']})")
        if status == 0:
            # Nothing answered, which means this probe already spent the full
            # REQUEST_TIMEOUT_SECONDS. A burst of sightings must not multiply
            # that into minutes of a loop that is blocked and therefore also
            # not uploading; the rest are probed on the next pass.
            print(f"  no response -- probing the remaining new sightings next pass")
            break
    return last_id


def send_heartbeat(url: str, creds: Credentials, camera_id: str, slot: str,
                    outbox: Outbox, runner_status: dict) -> None:
    queued = outbox.queued_count(camera_id)
    if runner_status.get("running"):
        status, detail = "Healthy", None
        # Best-effort only: a real "camera unreachable" signal needs the
        # capture process to report its own reconnect state somewhere this
        # process can read, which does not exist yet (see the module's
        # closing note in the commit that added this). A backlog that is not
        # draining is the one thing observable from here without it.
        if queued > 500:
            status, detail = "Degraded", f"{queued} events queued and not draining"
    else:
        status, detail = "CameraDown", "capture service is not running"

    # Uptime of the capture service, from when the console started it. Runner
    # stamps `started` as naive local time, so it is compared with the same.
    uptime = None
    if runner_status.get("running") and runner_status.get("since"):
        try:
            started = datetime.fromisoformat(runner_status["since"])
            uptime = max(0, int((datetime.now() - started).total_seconds()))
        except ValueError:
            pass

    body = {
        "cameraId": camera_id,
        "status": status,
        "lastEventAt": outbox.last_event_at(slot),
        "uptimeSeconds": uptime,
        # Still not plumbed from the capture process (it would need to publish
        # a counter somewhere this process can read). Null, not 0: the API
        # field is nullable, and 0 reads as "processed nothing", which is a
        # claim this process cannot make.
        "framesProcessed": None,
        "queuedEvents": queued,
        "agentVersion": AGENT_VERSION,
        "detail": detail,
    }
    code, payload = _post(f"{url}/heartbeat", creds, body)
    if code != 200:
        print(f"  heartbeat for {slot} ({camera_id}): http {code or 'no response'}")


class Backoff:
    """The ladder in Footfall_API.md section 5, one instance per failure streak."""

    def __init__(self) -> None:
        self._step = 0
        self._next_at = 0.0

    def ready(self, now: float) -> bool:
        return now >= self._next_at

    def fail(self, now: float) -> float:
        delay = BACKOFF_STEPS[min(self._step, len(BACKOFF_STEPS) - 1)]
        self._step += 1
        self._next_at = now + delay
        return delay

    def reset(self) -> None:
        self._step = 0
        self._next_at = 0.0


def _is_guestref_refusal(reason: str | None) -> bool:
    """Is this rejection "your device may not send guestRef" rather than a bad event?

    Matched on substance, not on the exact sentence: the wording is
    Stock2Track's to reword, and `guestRef` plus the name of the registration
    flag are the parts that carry the meaning. A false negative here costs a
    row; a false positive would only leave a genuinely bad row queued instead
    of retired, which is the safer way to be wrong.
    """
    text = (reason or "").lower()
    return "guestref" in text and (
        "not authorised" in text or "not authorized" in text or "allowguestref" in text
    )


def _stand_down_from_level2(config: ConfigStore, device_id: str) -> None:
    """Believe the server over our own Level 2 setting, and stop resending.

    s2t.level2_authorized is only this machine's *claim* that the device is
    authorised; AllowGuestRef on the device registration at Stock2Track is
    the fact. When the two disagree the server is right by definition, and
    leaving the claim switched on means every sighting from here on is built,
    posted and refused -- a request per face, forever, for data that was
    never going to be accepted.

    Turning it off here rather than waiting for someone to notice in the
    console is what makes the disagreement self-correcting: the flag goes
    back on by hand, once, the day Stock2Track actually grants it.
    """
    config.save_settings({"s2t.level2_authorized": "0"})
    print("  Stock2Track refused guestRef: this device is not registered for "
          "identity capture (AllowGuestRef). Level 2 has been switched off here "
          "so sightings stop being offered -- they stay queued, not discarded. "
          f"Ask Stock2Track to set AllowGuestRef on {device_id or 'this device'}'s registration, "
          "then re-tick 'Level 2 authorised' in the console's Settings tab.")


def run_once(config: ConfigStore, outbox: Outbox, creds: Credentials,
             backoff: Backoff, runner=None) -> None:
    slot_to_s2t = camera_id_map(config)
    if not slot_to_s2t:
        return  # nothing mapped yet -- nothing eligible to send
    camera_ids = set(slot_to_s2t)

    crossing_rows = outbox.pending(camera_ids, creds.batch_size, table="crossings")
    remaining = creds.batch_size - len(crossing_rows)
    # Sightings only ever enter the batch once Stock2Track has confirmed this
    # device for Level 2 -- see s2t.level2_authorized's own comment in
    # config_store.py for why "off" has to be the default rather than
    # something this agent decides for itself.
    level2 = config.setting("s2t.level2_authorized") == "1"
    sighting_rows = (
        outbox.pending(camera_ids, remaining, table="events")
        if level2 and remaining > 0 else []
    )
    if not crossing_rows and not sighting_rows:
        return

    events = (_build_payload(crossing_rows, slot_to_s2t)
              + _build_sighting_payload(sighting_rows, slot_to_s2t))
    # Which table each eventId's row belongs to, so a result that only ever
    # names an eventId (Footfall_API.md's response shape) still gets marked
    # in the right one -- crossings and sightings share one wire format but
    # not one storage table.
    owner = {row["event_uuid"]: "crossings" for row in crossing_rows}
    owner.update({row["event_uuid"]: "events" for row in sighting_rows})

    status, payload = _post(f"{creds.url}/events", creds, {"events": events})

    if status == 200 and payload and payload.get("success"):
        results = {r["eventId"]: r for r in payload["data"]["results"]}
        guestref_refused = False
        for event_uuid, table in owner.items():
            result = results.get(event_uuid)
            if result is None:
                continue  # server accepted the batch but said nothing about this one
            outcome = result["status"].lower()
            if outcome in ("accepted", "duplicate"):
                outbox.mark(event_uuid, outcome, None, table=table)
            elif outcome == "rejected":
                reason = result.get("reason")
                if _is_guestref_refusal(reason):
                    # Deliberately *not* retired, which is a considered
                    # departure from the outbox contract's rule 3. That rule
                    # retires a rejection because "retrying will not help --
                    # fix the cause", and for a malformed event that is true:
                    # nothing about the event will ever be different. This
                    # rejection is the opposite case. The event is fine; the
                    # device registration is what is wrong, it is fixed by
                    # Stock2Track rather than by us, and the identical row
                    # becomes acceptable unchanged the day it is. Retiring it
                    # would destroy exactly the data the fix is meant to
                    # unlock, so the row stays queued and Level 2 is switched
                    # off below instead -- which stops the resends the rule
                    # was really protecting against.
                    guestref_refused = True
                    continue
                outbox.mark(event_uuid, "rejected", reason, table=table)
                print(f"  rejected, will not retry: {event_uuid} -- {reason}")
        outbox.commit()
        if guestref_refused:
            _stand_down_from_level2(config, creds.device_id)
        backoff.reset()
        summary = payload.get("message", "")
        kinds = (f"{len(crossing_rows)} crossing(s)"
                 + (f", {len(sighting_rows)} sighting(s)" if sighting_rows else ""))
        print(f"  synced {kinds}: {summary}")
        return

    total = len(crossing_rows) + len(sighting_rows)
    if status == 400:
        print(f"  http 400 building this batch -- that is a bug in this agent, "
              f"not a network problem. Not retrying unchanged; events stay queued.")
        return
    if status == 401:
        print("  http 401 -- device id/key not recognised, inactive, or wrong. "
              "Events stay queued; fix the credentials in the console's Settings tab. "
              "Retrying will not help until they change.")
        return
    delay = backoff.fail(time.monotonic())
    print(f"  no confirmed response (http {status or 'none'}) -- "
          f"{total} event(s) stay queued, retrying in {delay:.0f}s")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Push crossings to Stock2Track; resumes correctly after an outage."
    )
    parser.add_argument("--db", default="data/events.db")
    parser.add_argument("--config-db", default="data/config.db")
    parser.add_argument("--belt-db", default=None,
                        help="the belt counter's database (default: the s2t.belt_db "
                             "setting, else data/belt_items.db)")
    args = parser.parse_args()

    config = ConfigStore(args.config_db)
    outbox = Outbox(args.db)
    snapshots = SnapshotSync(
        events_db=args.db,
        belt_db=args.belt_db or config.setting("s2t.belt_db") or "data/belt_items.db",
        post=_post,
    )

    creds = load_credentials(config)
    if not creds.ready:
        print("S2T sync is not configured -- set the server URL, device id and device "
              "key on the console's Settings tab first. Waiting; nothing is sent yet.")

    print("S2T sync starting.")
    slot_to_s2t = camera_id_map(config)
    if slot_to_s2t and creds.ready:
        print("Checking resume point and clock skew:")
        for slot, camera_id in slot_to_s2t.items():
            check_sync_state(creds.url, creds, camera_id)
    elif not slot_to_s2t:
        print("No camera has an S2T camera id set yet (console Settings -> that "
              "camera -> 'Stock2Track camera ID') -- nothing is eligible to send.")

    # Sightings already in the database are not new arrivals: probing each of
    # them would make a hundred requests saying nothing the one start-up check
    # above has not already said. The watermark starts at the current end of
    # the table, so only faces seen from now on are probed.
    last_sighting_id = outbox.max_sighting_id()

    backoff = Backoff()
    last_heartbeat = 0.0
    runner = None

    # Listening is best-effort: a port already in use degrades to the old
    # behaviour (plain polling every UPLOAD_POLL_SECONDS) rather than take the
    # whole agent down over it. Bound to loopback -- see NOTIFY_PORT's own
    # comment on why this is never meant to be reachable from the network.
    notify_socket = None
    try:
        notify_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        notify_socket.bind(("127.0.0.1", NOTIFY_PORT))
        notify_socket.settimeout(UPLOAD_POLL_SECONDS)
        print(f"Listening for new crossings on 127.0.0.1:{NOTIFY_PORT} "
              f"(falls back to a {UPLOAD_POLL_SECONDS:g}s check either way).")
    except OSError as error:
        # The socket object already exists by the time bind() fails, and an
        # unbound one left in this variable is worse than no socket at all:
        # the loop below would call recvfrom() on it, which -- with no
        # timeout set, because settimeout() is the line bind() jumped past --
        # blocks forever on a packet that can never arrive. The agent then
        # sits there having printed "falling back to polling", alive and
        # doing nothing, which is the hardest kind of failure to spot.
        # Dropping it here is what makes the fallback actually be a fallback.
        if notify_socket is not None:
            notify_socket.close()
            notify_socket = None
        print(f"Could not bind the notify port ({error}) -- "
              f"falling back to polling every {UPLOAD_POLL_SECONDS:g}s.")

    try:
        while True:
            loop_start = time.monotonic()
            creds = load_credentials(config)  # settings can change while this runs
            if creds.ready and backoff.ready(loop_start):
                try:
                    run_once(config, outbox, creds, backoff)
                except Exception as error:  # never let one bad cycle kill the agent
                    print(f"  unexpected error this cycle (continuing): {error}")

            # Goods, visitors and attendance: deliberately outside the crossing
            # backoff. A footfall endpoint that is failing says nothing about
            # the Animesha one and vice versa, and coupling them would let a
            # server that has not been upgraded yet (404 on /api/animesha)
            # throttle the footfall uploads that do work. SnapshotSync keeps
            # its own cadence and its own "not supported yet" timer.
            if creds.ready:
                try:
                    snapshots.interval_seconds = max(5.0, creds.interval_seconds)
                    snapshots.run_once(
                        animesha_url(creds.url, config.setting("s2t.animesha_url")),
                        creds, config.settings(), camera_id_map(config))
                except Exception as error:
                    print(f"  snapshot sync failed this cycle (continuing): {error}")

            # Outside the backoff gate on purpose. Backoff exists to stop this
            # agent hammering a server that is failing to accept *uploads*;
            # this is a read that writes nothing, and suppressing it during a
            # backoff would hide the link coming back just when that is the
            # thing worth seeing. It is still skipped when the credentials are
            # not set, since there is nowhere to send it.
            if creds.ready:
                try:
                    last_sighting_id = probe_new_sightings(
                        config, outbox, creds, last_sighting_id)
                except Exception as error:
                    print(f"  sighting probe failed this cycle (continuing): {error}")

            if creds.ready and loop_start - last_heartbeat >= HEARTBEAT_INTERVAL_SECONDS:
                if runner is None:
                    from .runner import Runner
                    runner = Runner(args.config_db)
                for slot, camera_id in camera_id_map(config).items():
                    status = runner.status(slot)
                    send_heartbeat(creds.url, creds, camera_id, slot, outbox, status)
                last_heartbeat = loop_start

            # Waking on whichever comes first -- a notify packet or the
            # timeout -- is what makes a new crossing get picked up in
            # milliseconds instead of waiting out a fixed poll interval, with
            # no second thread and no risk of missing one: recvfrom simply
            # returns (packet or TimeoutError) and the loop goes straight back
            # to the top, where backoff.ready() decides whether "there might
            # be something new" is actually allowed to turn into a request.
            if notify_socket is not None:
                try:
                    notify_socket.recvfrom(64)
                except (socket.timeout, TimeoutError):
                    pass
            else:
                time.sleep(UPLOAD_POLL_SECONDS)
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        if notify_socket is not None:
            notify_socket.close()
        snapshots.close()
        outbox.close()
        config.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
