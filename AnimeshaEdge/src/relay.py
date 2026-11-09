"""Remote access: the hosted console (cPanel) reaches this edge PC through a relay.

The edge PC sits behind the shop's router on a private address, so nothing on
the internet can connect to it -- and nothing should: no port is opened on the
router. Instead this PC keeps asking the hosted relay "anything for me?" (an
HTTPS long poll, authenticated by this site's key), runs what it is handed
against its own console on loopback, and posts the answer back:

    browser --https--> cPanel: app.php (pages) + relay.php (queue in MySQL)
                                   ^
                                   | this agent: poll, answer (outbound only)
                       edge PC: console on 127.0.0.1 --> cameras on the LAN

It runs as a thread inside the console, so the always-on service that keeps
the console up keeps this up too. Settings › Remote access turns it on.

**What may cross.** Only the console's own API and its pictures (FORWARD).
Never /api/auth/* -- people sign in to the hosted console, never to this PC
from outside -- and never the MJPEG stream, which cannot pass through a
request/response queue (the hosted page shows refreshed stills instead).
The hosted side enforces the same list; this is the second lock on the door.

**How the console trusts a relayed request.** Each forwarded request carries
RELAY_HEADER with a token made fresh in memory when the console starts
(state["relay_token"]); site_api.is_allowed accepts it only from this machine.
Nothing outside this process ever knows it.

**Keys.** The site key is stored like the Stock2Track key (a masked secret
setting) and is sent only in a header to the relay over HTTPS. It is never
logged; errors name the relay host, not the key.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

RELAY_HEADER = "X-Animesha-Relay"
FORWARD = re.compile(r"^/(api/(?!auth/)[A-Za-z0-9_\-/]+|media|face|snapshot)$")
POLL_TIMEOUT = 40.0       # the relay holds a poll for up to ~20 s; allow for slow hosting
CONSOLE_TIMEOUT = 60.0    # "connect to camera" probes can take a while
MAX_BODY = 12 * 1024 * 1024
WORKERS = 4               # a slow request (OCR, a camera probe) must not hold up the rest
BACKOFF = (2, 5, 15, 30, 60)
VERSION = "1"


class RelayError(Exception):
    pass


def relay_base(url: str) -> str:
    """https://host/animesha from whatever the operator pasted (…/, …/relay.php, …/index.php)."""
    base = (url or "").strip().rstrip("/")
    for tail in ("/relay.php", "/index.php", "/app.php"):
        if base.lower().endswith(tail):
            base = base[: -len(tail)]
    return base


class RelayAgent:
    def __init__(self, config, console_url: str, token: str) -> None:
        self.config = config
        self.console_url = console_url.rstrip("/")
        self.token = token
        self._stop = threading.Event()
        self._pool = ThreadPoolExecutor(WORKERS, thread_name_prefix="relay")
        self._lock = threading.Lock()
        self._status = {"state": "off", "message": "Remote access is switched off.",
                        "last_contact": None, "served": 0, "failed": 0}

    # -- settings and status -------------------------------------------------

    def credentials(self) -> tuple[str, str, str] | None:
        """(relay base URL, site id, key) when remote access is on and complete."""
        if self.config.setting("relay.enabled") != "1":
            return None
        base = relay_base(self.config.setting("relay.url"))
        site = self.config.setting("relay.site").strip().lower()
        key = self.config.setting("relay.key").strip()
        return (base, site, key) if base and site and key else None

    def _set(self, **fields) -> None:
        with self._lock:
            self._status.update(fields)

    def _count(self, field: str) -> None:
        with self._lock:
            self._status[field] += 1

    def snapshot(self) -> dict:
        with self._lock:
            status = dict(self._status)
        status["enabled"] = self.config.setting("relay.enabled") == "1"
        return status

    # -- the loop ------------------------------------------------------------

    def start(self) -> None:
        threading.Thread(target=self.run, name="relay-poll", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._pool.shutdown(wait=False, cancel_futures=True)

    def run(self) -> None:
        failures = 0
        while not self._stop.is_set():
            creds = self.credentials()
            if creds is None:
                on = self.config.setting("relay.enabled") == "1"
                self._set(state="incomplete" if on else "off",
                          message=("Enter the hosted console address, site ID and key."
                                   if on else "Remote access is switched off."))
                failures = 0
                self._stop.wait(3.0)
                continue
            if self.snapshot()["state"] in ("off", "incomplete"):
                # The first poll may be held open for a while before it returns.
                self._set(state="connecting",
                          message=f"Connecting to {urllib.parse.urlsplit(creds[0]).netloc}…")
            try:
                requests = self._poll(creds)
            except RelayError as error:
                failures += 1
                pause = BACKOFF[min(failures - 1, len(BACKOFF) - 1)]
                self._set(state="error", message=f"{error} Retrying in {pause}s.")
                self._stop.wait(pause)
                continue
            failures = 0
            self._set(state="connected", message=f"Connected to {urllib.parse.urlsplit(creds[0]).netloc}.",
                      last_contact=datetime.now().isoformat(timespec="seconds"))
            for request in requests:
                self._pool.submit(self._serve, creds, request)

    # -- talking to the relay ------------------------------------------------

    def _relay(self, creds, query: str, data: bytes, headers: dict, timeout: float):
        base, site, key = creds
        request = urllib.request.Request(
            f"{base}/relay.php?{query}", data=data, method="POST",
            headers={"X-Animesha-Site": site, "X-Animesha-Key": key,
                     "User-Agent": f"Animesha-Edge/{VERSION}", **headers})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                return reply.read()
        except urllib.error.HTTPError as error:
            host = urllib.parse.urlsplit(base).netloc
            if error.code == 401:
                raise RelayError(f"{host} does not recognise this site ID and key.") from None
            if error.code == 404:
                raise RelayError(f"No Animesha relay at {base}/relay.php -- check the address.") from None
            raise RelayError(f"{host} answered HTTP {error.code}.") from None
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            reason = getattr(error, "reason", error)
            raise RelayError(f"Cannot reach {urllib.parse.urlsplit(base).netloc}: {reason}.") from None

    def _poll(self, creds) -> list[dict]:
        raw = self._relay(creds, "edge=poll", json.dumps({"version": VERSION}).encode(),
                          {"Content-Type": "application/json"}, POLL_TIMEOUT)
        try:
            return list(json.loads(raw or b"{}").get("requests") or [])
        except (ValueError, AttributeError):
            raise RelayError("The relay sent something that is not JSON -- is the address right?") from None

    def _serve(self, creds, request: dict) -> None:
        try:
            status, content_type, disposition, body = self._call_console(request)
        except Exception as error:  # one bad request must not kill a worker
            status, content_type, disposition = 502, "application/json", ""
            body = json.dumps({"error": f"the edge PC could not answer: {error}"}).encode()
        headers = {"Content-Type": "application/octet-stream", "X-Relay-Status": str(status),
                   "X-Relay-Type": content_type or "application/octet-stream"}
        if disposition:
            headers["X-Relay-Disposition"] = disposition
        try:
            self._relay(creds, f"edge=reply&id={int(request['id'])}", body, headers, CONSOLE_TIMEOUT)
            self._count("served")
        except (RelayError, KeyError, ValueError):
            self._count("failed")

    # -- talking to this PC's console ------------------------------------------

    def _call_console(self, request: dict) -> tuple[int, str, str, bytes]:
        method = (request.get("method") or "GET").upper()
        path = request.get("path") or ""
        if method not in ("GET", "POST") or not FORWARD.match(path):
            return 403, "application/json", "", json.dumps(
                {"error": "that is not available through remote access"}).encode()
        query = request.get("query") or ""
        body = base64.b64decode(request["body"]) if request.get("body") else None
        target = f"{self.console_url}{path}" + (f"?{query}" if query else "")
        headers = {RELAY_HEADER: self.token}
        if body is not None:
            headers["Content-Type"] = request.get("content_type") or "application/json"
        call = urllib.request.Request(target, data=body if method == "POST" else None,
                                      method=method, headers=headers)
        try:
            with urllib.request.urlopen(call, timeout=CONSOLE_TIMEOUT) as reply:
                return (reply.status, reply.headers.get("Content-Type", ""),
                        reply.headers.get("Content-Disposition", ""), reply.read(MAX_BODY))
        except urllib.error.HTTPError as error:
            return (error.code, error.headers.get("Content-Type", ""), "", error.read(MAX_BODY))
