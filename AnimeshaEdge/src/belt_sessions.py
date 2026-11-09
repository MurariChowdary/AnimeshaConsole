"""Conveyor sessions started and stopped from Stock2Track, carried out on this edge PC.

The operator types a TAG in Stock2Track (a lorry number, an LR number) and presses
Start. This agent asks Stock2Track every POLL_SECONDS which sessions it should act
on (GET /api/animesha/belt-sessions, sql\\113 on the server), and:

    Requested  start the belt camera counting into the tag, up and down the belt,
               then report Running
    Running    keep it counting -- also how a session survives this PC restarting:
               the camera comes back counting into the same tag, which continues
               the same delivery rather than starting a second one
    Stopping   stop the camera, send the final counts, report Stopped

The counts are not part of this conversation. A tag IS the goods delivery
reference, so they travel on the ordinary goods stream (s2t_snapshots.py):
"up" arrives as received, "down" as returned. While a session runs they are
pushed every LIVE_PUSH_SECONDS, so Stock2Track's screen moves while the belt
does, and once more at Stop.

A session names its camera by Stock2Track camera id; it is matched to the belt
camera here whose Stock2Track id -- or console id -- is the same.

It runs as a thread inside the console, so the Windows service keeps it running.
Off until Settings > Stock2Track > "Start and stop the conveyor from Stock2Track"
(belt.remote_sessions) is ticked, and it needs the Stock2Track device id and key.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime

from .s2t_snapshots import SnapshotSync, animesha_url, changed
from .s2t_sync import _post, load_credentials

POLL_SECONDS = 3.0
LIVE_PUSH_SECONDS = 5.0
BACKOFF = (3, 10, 30, 60)


class BeltSessionAgent:
    def __init__(self, config, runner, activity=None, post=_post) -> None:
        self.config, self.runner, self.activity, self.post = config, runner, activity, post
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._started: dict[int, str] = {}      # session id -> camera slot we started it on
        self._last_push = 0.0
        self._sync: SnapshotSync | None = None
        self._status = {"state": "off", "message": "Conveyor sessions from Stock2Track are switched off.",
                        "sessions": [], "last_contact": None}

    # -- status --------------------------------------------------------------

    def _set(self, **fields) -> None:
        with self._lock:
            self._status.update(fields)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._status)

    def _note(self, text: str) -> None:
        print(f"[conveyor] {text}", flush=True)
        if self.activity is not None:
            self.activity.add(text, "conveyor")

    # -- the loop ------------------------------------------------------------

    def start(self) -> None:
        threading.Thread(target=self.run, name="belt-sessions", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        failures = 0
        while not self._stop.is_set():
            pause = self.tick()
            if pause is None:
                failures = 0
                pause = POLL_SECONDS
            else:
                failures += 1
                pause = max(pause, BACKOFF[min(failures - 1, len(BACKOFF) - 1)])
            self._stop.wait(pause)

    def tick(self) -> float | None:
        """One poll. None when all went well, else how long to wait before trying again."""
        if self.config.setting("belt.remote_sessions") != "1":
            self._set(state="off", message="Conveyor sessions from Stock2Track are switched off.", sessions=[])
            return 3.0
        creds = load_credentials(self.config)
        if not creds.ready:
            self._set(state="incomplete", message="Enter the Stock2Track server URL, device id and key.")
            return 3.0
        base = animesha_url(creds.url, self.config.setting("s2t.animesha_url"))
        status, payload = self.post(f"{base}/belt-sessions", creds)
        if status != 200 or not payload or not payload.get("success"):
            self._set(state="error", message=_why(status, payload))
            return 3.0
        sessions = payload.get("data") or []
        self._set(state="connected", last_contact=datetime.now().isoformat(timespec="seconds"),
                  message=f"Connected. {len(sessions)} conveyor session(s) live.",
                  sessions=[{k: s.get(k) for k in ("sessionId", "cameraId", "tag", "status")} for s in sessions])
        for session in sessions:
            try:
                self._act(base, creds, session)
            except Exception as error:  # one bad session must not stop the others
                self._note(f"session {session.get('sessionId')}: {error}")
        live = [s for s in sessions if s.get("status") in ("Requested", "Running")]
        if live and time.monotonic() - self._last_push >= LIVE_PUSH_SECONDS:
            self._push_goods(base, creds)
        return None

    # -- one session ---------------------------------------------------------

    def _camera_for(self, camera_id: str):
        for camera in self.config.cameras():
            if camera.role == "belt" and camera.enabled and camera_id in (camera.s2t_camera_id, camera.slot):
                return camera
        return None

    def _report(self, base, creds, session_id: int, status: str, message: str = "") -> dict | None:
        code, payload = self.post(f"{base}/belt-sessions/{session_id}/status", creds,
                                  {"status": status, "message": message})
        return payload.get("data") if code == 200 and payload else None

    def _counting(self, camera, tag: str) -> bool:
        return (bool(self.runner.status(camera.slot).get("running"))
                and (self.config.setting(f"belt.{camera.slot}.delivery") or "") == tag)

    def _start_counting(self, camera, tag: str, session_id: int) -> str | None:
        """Belt camera counting into `tag`, both ways. None on success, else why not."""
        slot = camera.slot
        self.config.save_settings({f"belt.{slot}.delivery": tag, f"belt.{slot}.expected": "",
                                   f"belt.{slot}.both_ways": "1", f"belt.{slot}.session": str(session_id)})
        if self.runner.status(slot).get("running"):
            self.runner.stop(slot)
        result = self.runner.start(slot, camera.role, camera.body_reid)
        if result.get("started") or result.get("already"):
            self._started[session_id] = slot
            return None
        tail = (result.get("tail") or "").strip().splitlines()[-1:] or [""]
        return (result.get("error") or "the belt camera did not start") + (f": {tail[0]}" if tail[0] else "")

    def _act(self, base, creds, session: dict) -> None:
        session_id, tag, status = int(session["sessionId"]), session["tag"], session["status"]
        camera = self._camera_for(session.get("cameraId") or "")
        if camera is None:
            if status == "Stopping":
                self._report(base, creds, session_id, "Stopped", "no belt camera here was counting it")
            else:
                why = f"no belt camera on this PC has the Stock2Track camera id '{session.get('cameraId')}'"
                self._report(base, creds, session_id, "Failed", why)
                self._note(f"'{tag}' not started: {why}")
            return

        if status == "Requested":
            if self._started.get(session_id) == camera.slot and self._counting(camera, tag):
                self._report(base, creds, session_id, "Running")   # an earlier report did not get through
                return
            why = self._start_counting(camera, tag, session_id)
            if why:
                self._report(base, creds, session_id, "Failed", why)
                self._note(f"'{tag}' could not start on {camera.label}: {why}")
            else:
                self._report(base, creds, session_id, "Running")
                self._note(f"counting '{tag}' on {camera.label}")
        elif status == "Running":
            if not self._counting(camera, tag):
                why = self._start_counting(camera, tag, session_id)
                if why:
                    self._report(base, creds, session_id, "Failed", why)
                    self._note(f"'{tag}' stopped and could not restart on {camera.label}: {why}")
                else:
                    self._note(f"'{tag}' counting again on {camera.label}")
        elif status == "Stopping":
            if self._counting(camera, tag):
                self.runner.stop(camera.slot)
            import sqlite3
            try:
                with sqlite3.connect(self.runner.belt_db) as conn:
                    conn.execute("UPDATE deliveries SET ended = ? WHERE ref = ? AND ended IS NULL",
                                 (datetime.now().isoformat(timespec="seconds"), tag))
                    conn.commit()
            except Exception:
                pass
            self.config.save_settings({f"belt.{camera.slot}.session": ""})
            self._started.pop(session_id, None)
            sent = self._push_goods(base, creds, force=True)
            self._report(base, creds, session_id, "Stopped",
                         "final counts sent" if sent else "counts follow with the next sync")
            self._note(f"stopped '{tag}' on {camera.label}")

    # -- counts --------------------------------------------------------------

    def _push_goods(self, base, creds, force: bool = False) -> bool:
        """The goods stream, now. True when Stock2Track confirmed (or nothing had changed)."""
        self._last_push = time.monotonic()
        if self._sync is None:
            self._sync = SnapshotSync(self.runner.events_db, self.runner.belt_db, self.post)
        sync = self._sync
        if sync.refresh_capabilities(base, creds, time.monotonic(), force=force) is None:
            return False
        if "goods" not in set((sync.capabilities or {}).get("streams") or []):
            return False
        slot_to_s2t = {c.slot: c.s2t_camera_id for c in self.config.cameras() if c.s2t_camera_id}
        pending = changed("goods", sync.build("goods", slot_to_s2t), sync.ledger)
        if not pending:
            return True
        return sync._send("goods", base, creds, pending[: creds.batch_size]) > 0


def _why(status: int, payload: dict | None) -> str:
    message = (payload or {}).get("message") or ""
    if status == 401:
        return "Stock2Track does not recognise this device id and key."
    if status in (404, 405):
        return "This Stock2Track server has no conveyor sessions yet (update the API)."
    if status == 503:
        return message or "Conveyor sessions are not set up on Stock2Track's database (run 113)."
    if status == 0:
        return "Cannot reach Stock2Track -- check this PC's internet and the server URL."
    return f"Stock2Track answered HTTP {status}. {message}".strip()
