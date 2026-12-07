"""Frame Capture -- stage 2 of the pipeline.

The doc calls this "classical engineering, no learning", and it is: open a
source, pull decoded frames. A real deployment only ever opens an external
source -- an RTSP/RTSPS/RTMP/HTTP camera, or a video file:

    ./start.sh --source rtsp://user:pass@192.168.1.45:554/stream1
    ./start.sh --source clip.mp4

**A bare number** (`--source 0`) opens a local camera device by index instead
-- e.g. a laptop's built-in webcam. This exists for testing only: standing in
as a stand-in "second camera" to exercise the multi-camera code path (see
README, *Multiple cameras*) without owning a second IP camera. It is treated
as a live source (reconnect-on-failure applies, same as a real camera), but
it is not what any real deployment should run on -- a laptop webcam has none
of an IP camera's PoE reliability or fixed mounting, and matching a face
against it proves the *plumbing* works, not that two real cameras would agree.

Three things a video file never exercises but a real IP camera does:

  1. The right backend and a bounded buffer. Without CAP_FFMPEG, OpenCV may
     pick a slower or less compatible backend for a network URL; without
     capping the buffer, a decoder that free-runs ahead of detection queues up
     stale frames instead of the freshest one -- the drop-when-full behaviour
     the doc's section 2 calls for. CAP_PROP_BUFFERSIZE does not deliver that
     on FFMPEG, whatever it looks like; _LatestFrameReader does.
  2. Reconnection. A dropped Wi-Fi packet or a camera reboot is routine over a
     network and should not end the run -- ResilientCapture retries with
     backoff instead of treating one failed read as the end of the stream.
  3. Not leaking the password. An RTSP URL commonly carries user:pass@ in
     plain text; mask_credentials() keeps it out of anything printed to the
     terminal or a log file.

A fourth thing bites specifically on rtsps:// (RTSP over TLS, which CP Plus
cameras ship enabled): FFmpeg verifies the server certificate by default, and a
camera on your LAN has a self-signed one that can never validate. OpenCV has no
argument for this -- the only way through is the OPENCV_FFMPEG_CAPTURE_OPTIONS
environment variable, which VideoCapture reads and hands to the demuxer.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import socket
import ssl
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import unquote, urlsplit, urlunsplit

import cv2

NETWORK_SCHEMES = ("rtsp://", "rtsps://", "rtmp://", "http://", "https://")
# 0 = retry forever. An unattended camera (the laptop sleeping and waking,
# the camera rebooting, a router blip) should never just give up on its own --
# only a person hitting Ctrl-C, or an explicit finite --reconnect-attempts, ends it.
DEFAULT_RECONNECT_ATTEMPTS = 0
DEFAULT_RECONNECT_DELAY = 2.0
# Delay doubles after each consecutive failure, capped here, so a long outage
# (camera powered off, network down for hours) doesn't hammer it every 2s
# forever. Resets to DEFAULT_RECONNECT_DELAY as soon as a read succeeds again.
DEFAULT_RECONNECT_MAX_DELAY = 30.0
DEFAULT_RTSP_TRANSPORT = "tcp"


class CameraError(RuntimeError):
    pass


class AuthenticationError(CameraError):
    """Raised when an RTSP/RTSPS endpoint explicitly rejects credentials (401)."""
    pass


def _probe_rtsp_auth_failed(source: str, timeout: float = 2.5) -> bool:
    """Return True only when the camera answers RTSP DESCRIBE and explicitly rejects credentials with 401."""
    try:
        parts = urlsplit(source)
        scheme = (parts.scheme or "").lower()
        if scheme not in ("rtsp", "rtsps") or not parts.hostname:
            return False
        host = parts.hostname
        port = parts.port or 554
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        clean_url = f"{scheme}://{host}:{port}{path or '/'}"
        user = unquote(parts.username or "")
        passwd = unquote(parts.password or "")

        def _exchange(sock_obj, req: str) -> str:
            sock_obj.sendall(req.encode("ascii", errors="ignore"))
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 8192:
                chunk = sock_obj.recv(2048)
                if not chunk:
                    break
                buf += chunk
            return buf.decode("latin-1", errors="replace")

        raw = socket.create_connection((host, port), timeout=timeout)
        sock_obj = raw
        if scheme == "rtsps":
            ctx = ssl._create_unverified_context()
            sock_obj = ctx.wrap_socket(raw, server_hostname=host)
        try:
            sock_obj.settimeout(timeout)
            r1 = _exchange(sock_obj, f"DESCRIBE {clean_url} RTSP/1.0\r\nCSeq: 1\r\nAccept: application/sdp\r\n\r\n")
            if "401" not in r1.splitlines()[0] if r1 else True:
                return False
            if not user:
                return True
            m_digest = re.search(r'WWW-Authenticate:\s*Digest\s+([^\r\n]+)', r1, re.I)
            if m_digest:
                hdr = m_digest.group(1)
                realm = (re.search(r'realm="([^"]*)"', hdr) or [None, ""])[1]
                nonce = (re.search(r'nonce="([^"]*)"', hdr) or [None, ""])[1]
                ha1 = hashlib.md5(f"{user}:{realm}:{passwd}".encode()).hexdigest()
                ha2 = hashlib.md5(f"DESCRIBE:{clean_url}".encode()).hexdigest()
                resp = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
                auth = f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{clean_url}", response="{resp}"'
            else:
                tok = base64.b64encode(f"{user}:{passwd}".encode()).decode()
                auth = f"Basic {tok}"
            r2 = _exchange(sock_obj, f"DESCRIBE {clean_url} RTSP/1.0\r\nCSeq: 2\r\nAuthorization: {auth}\r\nAccept: application/sdp\r\n\r\n")
            return bool(r2 and "401" in r2.splitlines()[0])
        finally:
            try:
                sock_obj.close()
            except Exception:
                pass
    except Exception:
        return False


def is_network_source(source: str) -> bool:
    return source.lower().startswith(NETWORK_SCHEMES)


def is_device_index(source: str) -> bool:
    """True for a bare local camera index like "0" or "1" -- see module docstring."""
    return source.isdigit()


def is_live_source(source: str) -> bool:
    """A network stream or a local camera device is ongoing; a file has a real end."""
    return is_network_source(source) or is_device_index(source)


def mask_credentials(source: str) -> str:
    """user:pass@host -> ***@host, so a password never lands in a log line."""
    if "@" not in source:
        return source
    parts = urlsplit(source)
    if not parts.username and not parts.password:
        return source
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return urlunsplit((parts.scheme, f"***@{host}", parts.path, parts.query, parts.fragment))


def ffmpeg_capture_options(
    source: str,
    rtsp_transport: str = DEFAULT_RTSP_TRANSPORT,
    tls_verify: bool = False,
) -> str:
    """Build the OPENCV_FFMPEG_CAPTURE_OPTIONS string for a network source.

    Two settings matter for a real IP camera:

      rtsp_transport=tcp  RTP over the same TCP connection. UDP media is
                          routinely dropped or mangled by home routers, and the
                          failure looks like a camera that connects but never
                          delivers a frame.
      tls_verify=0        Only for rtsps://. A camera on your LAN presents a
                          self-signed certificate, so verification cannot
                          succeed and FFmpeg refuses the connection with it on.
                          This trades away MITM protection on your own network
                          for a stream that works at all; pass tls_verify=True
                          if the camera has a certificate that actually chains.
    """
    lowered = str(source).lower()
    options = []
    if lowered.startswith(("rtsp://", "rtsps://")):
        options.append(f"rtsp_transport;{rtsp_transport}")
    if lowered.startswith("rtsps://") and not tls_verify:
        options.append("tls_verify;0")
    return "|".join(options)


def _network_hint(source: str) -> str:
    return (
        f"Could not open stream: {mask_credentials(source)}\n\n"
        "For an IP camera this is almost always one of:\n"
        "  1. Not on the same local network -- an RTSP camera answers only its\n"
        "     private IP (e.g. 192.168.1.45), which this machine must be able\n"
        "     to reach directly (see architecture doc, section 3).\n"
        "  2. Wrong credentials, path, or port -- check the camera's RTSP URL\n"
        "     in its own app/web UI; the path after the host is camera-specific\n"
        "     (commonly /stream1, /live, /h264, /cam/realmonitor, ...).\n"
        "  3. The camera limits how many RTSP clients can connect at once --\n"
        "     close any other viewer (VLC, the camera's own app) and retry.\n"
        "  4. The camera wants RTSP over TLS. If the port accepts a connection\n"
        "     then drops it with no reply, try rtsps:// instead of rtsp:// --\n"
        "     CP Plus ships 'RTSP over TLS' enabled under\n"
        "     Setting > System > Safety > System Service.\n"
        "  5. The camera is locked. If FFmpeg's line below says '403 Forbidden',\n"
        "     the camera refused without even asking for a password -- some app/\n"
        "     cloud cameras (e.g. CP Plus CP-E25A) keep local video locked and no\n"
        "     password opens them. Confirm with:  probe --host <camera IP> --quick\n"
    )


def open_capture(
    source: str,
    width: int = 1280,
    height: int = 720,
    rtsp_transport: str = DEFAULT_RTSP_TRANSPORT,
    tls_verify: bool = False,
    timeout_ms: int | None = None,
) -> cv2.VideoCapture:
    """Open an RTSP/RTSPS/RTMP/HTTP URL, a video file path, or (testing only,
    see module docstring) a bare local device index like "0".

    `timeout_ms` bounds both opening the stream and each read. Leave it unset
    for a capture service (OpenCV's own 30 s each); set it where a person is
    waiting -- the console's "Connect & test" -- so a camera that accepts the
    connection but never sends video gives up quickly instead of hanging.
    """
    is_network = is_network_source(source)
    is_device = is_device_index(source)

    if is_network:
        # VideoCapture reads this when it opens; there is no argument for it.
        options = ffmpeg_capture_options(source, rtsp_transport, tls_verify)
        if options:
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = options
        # FFmpeg is the backend that actually speaks RTSP; leaving backend
        # selection to OpenCV risks a slower or less compatible fallback.
        if timeout_ms:
            capture = cv2.VideoCapture(source, cv2.CAP_FFMPEG, [
                cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(timeout_ms), cv2.CAP_PROP_READ_TIMEOUT_MSEC, int(timeout_ms)])
        else:
            capture = cv2.VideoCapture(source, cv2.CAP_FFMPEG)
    elif is_device:
        # cv2.VideoCapture("0") (a string) fails outright -- OpenCV tries to
        # read it as a filename. The platform's native backend (chosen by
        # passing no explicit backend) is what actually knows how to open a
        # local device by index.
        capture = cv2.VideoCapture(int(source))
    else:
        capture = cv2.VideoCapture(source)

    if is_network or is_device:
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        # Ask for a bounded buffer so a decoder that outruns detection drops
        # stale frames instead of queuing them.
        #
        # **The FFMPEG backend ignores this, and it is the backend every RTSP
        # URL uses.** `set()` returns False here and the property reads back
        # -1. It is left in because a device-index source (`--source 0`) does
        # honour it, but for a network camera it does nothing whatsoever, and
        # the comment that used to sit here called it "harmless where
        # ignored" -- which is how it came to be relied on. It is not
        # harmless: believing the buffer is capped is exactly what lets an
        # unbounded backlog go unnoticed. Draining is done in software
        # instead -- see _LatestFrameReader.
        capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    if not capture.isOpened():
        if is_network:
            raise CameraError(_network_hint(source))
        if is_device:
            if sys.platform == "win32":
                permission = (
                    "On Windows check Settings > Privacy & security > Camera: both\n"
                    "'Camera access' and 'Let desktop apps access your camera' must be on.\n"
                    "Also check no other app (Teams, Zoom, the Camera app, ...) already has\n"
                    "the camera open -- Windows allows one client at a time."
                )
            else:
                permission = (
                    "On macOS this is almost always the terminal app not having camera\n"
                    "permission yet -- System Settings > Privacy & Security > Camera,\n"
                    "and enable it for Terminal (or your IDE, if running from there).\n"
                    "Also check no other app (Zoom, FaceTime, ...) already has the\n"
                    "camera open -- most backends only allow one client at a time."
                )
            raise CameraError(f"Could not open camera device {source}.\n\n{permission}")
        raise CameraError(f"Could not open video source: {source}")

    return capture


def describe(capture: cv2.VideoCapture) -> str:
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = capture.get(cv2.CAP_PROP_FPS)
    return f"{width}x{height} @ {fps:.0f} fps" if fps > 0 else f"{width}x{height}"


class _LatestFrameReader:
    """Keeps only the newest decoded frame, discarding the backlog.

    **Why a thread rather than a flag.** A phone or IP camera pushes frames at
    its own rate -- 30/s is typical -- and this pipeline consumes them at
    whatever the detector manages, which on a CPU is nearer 10/s. The
    difference does not evaporate. It queues inside FFmpeg, and
    CAP_PROP_BUFFERSIZE does not cap it on that backend (see open_capture), so
    the backlog grows for as long as the run lasts. Two things follow, and the
    second is the damaging one:

      * Latency grows without bound. What you are looking at is minutes old.
      * Wall-clock time stops matching picture time. `read()` returns frames
        1/30 s apart in content, and the caller stamps them ~1/10 s apart by
        the clock. That ratio is not even stable -- it holds while the backlog
        drains evenly and breaks whenever the decoder catches up in a burst,
        which is what a phone on Wi-Fi does constantly.

    Tracking is where that lands. The tracker associates a detection with a
    prediction extrapolated over the elapsed *wall-clock* time; when a burst
    advances the picture by 0.3 s while the clock advances 0.1 s, the person
    has moved three times further than predicted, the IoU gate rejects the
    match, and the track shatters mid-transit. A track lost mid-transit is a
    missed count, and nothing downstream recovers it.

    Draining fixes both at once: the newest frame is always the one processed,
    so latency stays at one frame and picture time tracks the clock again.

    The cost is honest and worth stating: frames are *discarded*, so this is
    wrong for a video file, where every frame is wanted and there is no
    real-time constraint to trade against. It is used for live sources only.
    """

    # How long read() waits for a frame newer than the last one it handed
    # out before calling the stream dead, which hands control to
    # ResilientCapture's reconnect. Generous, because it also covers the
    # first frame after opening, and an RTSP handshake plus the wait for a
    # keyframe is slow.
    READ_TIMEOUT = 15.0

    def __init__(self, capture: cv2.VideoCapture) -> None:
        self._capture = capture
        self._lock = threading.Lock()
        self._frame = None
        self._seq = 0              # bumped per decoded frame
        self._taken = 0            # the seq the consumer last received
        self._failed = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            ok, frame = self._capture.read()
            if not ok:
                with self._lock:
                    self._failed = True
                return
            with self._lock:
                self._frame = frame
                self._seq += 1

    def read(self, timeout: float | None = None):
        """The newest frame not yet returned, or (False, None) on failure.

        Blocks until a frame newer than the last one handed out arrives, so a
        fast caller does not spin on the same picture. That wait is what makes
        the loop run at the camera's rate rather than burning CPU.
        """
        deadline = time.monotonic() + (
            self.READ_TIMEOUT if timeout is None else timeout
        )
        while True:
            with self._lock:
                if self._seq > self._taken:
                    self._taken = self._seq
                    return True, self._frame
                if self._failed:
                    return False, None
            if time.monotonic() >= deadline:
                return False, None
            # Short enough not to add meaningful latency at any plausible
            # camera rate, long enough not to spin a core while waiting.
            time.sleep(0.002)

    def release(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._capture.release()


class ResilientCapture:
    """A capture that reconnects instead of dying, for sources meant to run forever.

    A video file failing to read is final -- end of file -- and should stop
    the run. A live network stream failing to read is routine (dropped
    packet, camera reboot, Wi-Fi blip) and reconnecting is what an always-on
    deployment needs; ending the whole process over one missed frame would
    make `./start.sh watch` fall over on the first hiccup.
    """

    def __init__(
        self,
        source: str,
        width: int = 1280,
        height: int = 720,
        max_attempts: int = DEFAULT_RECONNECT_ATTEMPTS,
        delay_seconds: float = DEFAULT_RECONNECT_DELAY,
        max_delay_seconds: float = DEFAULT_RECONNECT_MAX_DELAY,
        rtsp_transport: str = DEFAULT_RTSP_TRANSPORT,
        tls_verify: bool = False,
        drain: bool | None = None,
        source_resolver: Callable[[bool, str | None], tuple[str | None, dict[str, Any]]] | None = None,
        on_reconnect: Callable[[dict[str, Any]], None] | None = None,
        on_failure: Callable[[dict[str, Any]], None] | None = None,
        allow_initial_offline: bool = False,
    ) -> None:
        self.source = source
        self.width = width
        self.height = height
        self.is_live = is_live_source(source)
        self.max_attempts = max_attempts if self.is_live else 0
        self.delay_seconds = delay_seconds
        self.max_delay_seconds = max_delay_seconds
        self.rtsp_transport = rtsp_transport
        self.tls_verify = tls_verify
        self.source_resolver = source_resolver
        self.on_reconnect = on_reconnect
        self.on_failure = on_failure
        self.current_ip: str | None = urlsplit(source).hostname if is_network_source(source) else None
        self.reconnect_attempts = 0
        self.drain = self.is_live if drain is None else drain
        self._reader: _LatestFrameReader | None = None
        self._capture = None
        try:
            self._capture = self._open()
        except CameraError:
            if not allow_initial_offline or not self.is_live:
                raise

    def _open(self):
        capture = open_capture(
            self.source, self.width, self.height, self.rtsp_transport, self.tls_verify
        )
        if self.drain:
            self._reader = _LatestFrameReader(capture)
            return capture
        self._reader = None
        return capture

    def open(self, source: str | None = None) -> None:
        """Backward-compatible re-open helper (optionally updating source URL)."""
        self._release_current()
        if source:
            self.source = source
            self.current_ip = urlsplit(source).hostname if is_network_source(source) else None
        self._capture = self._open()

    @property
    def raw(self) -> cv2.VideoCapture:
        return self._capture

    def _read_once(self) -> tuple[bool, "cv2.typing.MatLike | None"]:
        if self._capture is None and self._reader is None:
            return False, None
        if self._reader is not None:
            return self._reader.read()
        return self._capture.read()

    def _release_current(self) -> None:
        if self._reader is not None:
            self._reader.release()
            self._reader = None
        elif self._capture is not None:
            self._capture.release()
        self._capture = None

    def read(self) -> tuple[bool, "cv2.typing.MatLike | None"]:
        ok, frame = self._read_once()
        if ok or not self.is_live:
            return ok, frame

        unlimited = self.max_attempts <= 0
        delay = self.delay_seconds
        attempt = 0
        outage_started = time.monotonic()
        prev_ip = self.current_ip

        while unlimited or attempt < self.max_attempts:
            attempt += 1
            self.reconnect_attempts += 1
            self._release_current()

            if self.on_failure:
                try:
                    self.on_failure({
                        "status": "Reconnecting",
                        "attempt": attempt,
                        "previous_ip": prev_ip,
                        "error": f"Stream read failed (attempt {attempt})",
                    })
                except Exception:
                    pass

            # Brief sleep on first attempt; use exponential backoff thereafter
            time.sleep(min(delay, self.max_delay_seconds) if attempt > 1 else min(1.0, delay))

            # Verify identity & resolve current IP on every reconnect (fast ARP check on attempt 1, full discovery on attempt >= 2)
            if self.source_resolver is not None:
                if self.on_failure:
                    try:
                        self.on_failure({"status": "Discovering", "attempt": attempt, "previous_ip": prev_ip})
                    except Exception:
                        pass
                try:
                    resolved_url, info = self.source_resolver(attempt >= 2, self.current_ip)
                except Exception as exc:
                    resolved_url, info = None, {"status": "Offline", "error": str(exc)}
                if not resolved_url:
                    if self.on_failure:
                        try:
                            self.on_failure({
                                "status": info.get("status", "Offline"),
                                "attempt": attempt,
                                "previous_ip": prev_ip,
                                "error": info.get("error", "Camera not found on network"),
                            })
                        except Exception:
                            pass
                    delay = min(delay * 2, self.max_delay_seconds)
                    continue
                if resolved_url != self.source:
                    self.source = resolved_url
                    self.current_ip = urlsplit(resolved_url).hostname or info.get("ip")

            try:
                self._capture = self._open()
            except CameraError as error:
                auth_bad = _probe_rtsp_auth_failed(self.source)
                fail_status = "Authentication Failed" if auth_bad else "Stream Unavailable"
                fail_msg = "Authentication failed: invalid camera username or password" if auth_bad else str(error)
                if self.on_failure:
                    try:
                        self.on_failure({
                            "status": fail_status,
                            "attempt": attempt,
                            "ip": self.current_ip,
                            "previous_ip": prev_ip,
                            "auth_failed": auth_bad,
                            "error": mask_credentials(fail_msg),
                        })
                    except Exception:
                        pass
                print(f"    {mask_credentials(fail_msg)}")
            else:
                ok, frame = self._read_once()
                if ok and frame is not None:
                    now_ip = self.current_ip
                    ip_changed = bool(prev_ip and now_ip and prev_ip != now_ip)
                    if self.on_reconnect:
                        try:
                            self.on_reconnect({
                                "ip": now_ip,
                                "previous_ip": prev_ip,
                                "changed": ip_changed,
                                "downtime_s": round(time.monotonic() - outage_started, 2),
                                "attempts": attempt,
                            })
                        except Exception:
                            pass
                    return True, frame

            delay = min(delay * 2, self.max_delay_seconds)

        return False, None

    def release(self) -> None:
        self._release_current()
