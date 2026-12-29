"""Live MJPEG preview of the annotated video feed, served from the capture process.

The live frame only ever exists inside the capture process -- this is the only
thing in the system that touches it directly, which is why the streaming server
has to live here rather than in the console (a separate process, which
otherwise only sees what has been written to disk).

**This is also how the console shows live video, and the reason it must be.**
A camera has a limited number of concurrent RTSP sessions -- some cheap units
allow exactly one -- and the capture service is already holding one. A console
that opened its *own* session to show you a picture would be competing with
the thing doing the actual work, and on a single-session camera it simply
fails. Serving the frame the capture process already has costs the camera
nothing, and has the side benefit that what you watch is the annotated frame:
the boxes and names the system is acting on, not raw video you have to take on
trust.

**Encoding is gated on someone actually watching.** JPEG-encoding every frame
of a 1080p stream costs real CPU on an edge box, and for most of the day
nobody has the Live tab open. Each request marks interest; `update()` skips
the encode entirely once that interest goes stale, so an unwatched camera pays
nothing.

Endpoints:

    /           a bare HTML page with the stream in it
    /mjpeg      multipart MJPEG, for a browser or VLC
    /shot.jpg   one frame, for a caller that would rather poll

Still LAN-only and still local. Bind to 127.0.0.1 (as the console's runner
does) to keep it entirely on the machine.
"""

from __future__ import annotations

import socket
import threading
import time

import cv2
import numpy as np
from http.server import BaseHTTPRequestHandler

from .platform_compat import LocalHTTPServer

BOUNDARY = "frame"

# How long a request keeps the encoder awake. Longer than the console's 1s
# poll and than a browser's MJPEG reconnect, short enough that a closed tab
# stops costing CPU almost immediately.
WATCH_TIMEOUT_SECONDS = 5.0

PAGE = """<!doctype html>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Live preview</title>
<body style="margin:0;background:#000;">
<img src="/mjpeg" style="width:100%;height:auto;display:block;">
</body>
"""


class FrameStreamer:
    """Holds the latest annotated frame and serves it as MJPEG over HTTP."""

    def __init__(self, host: str = "0.0.0.0", port: int = 8778, quality: int = 80) -> None:
        self._cond = threading.Condition()
        self._jpeg: bytes | None = None
        self._raw_jpeg: bytes | None = None
        self._raw_until = 0.0
        self._quality = quality
        self._last_frame_time = 0.0
        # Far enough in the past that nothing encodes until someone asks.
        self._last_request = 0.0
        streamer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # keep the console clean
                pass

            def do_GET(self) -> None:
                streamer.note_interest()
                if self.path == "/mjpeg":
                    streamer._serve_mjpeg(self)
                    return
                if self.path.startswith("/raw.jpg") or "raw=1" in self.path or "raw=true" in self.path:
                    streamer._serve_shot(self, raw=True)
                    return
                if self.path.startswith("/shot.jpg"):
                    streamer._serve_shot(self, raw=False)
                    return
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = LocalHTTPServer((host, port), Handler)
        self._server.daemon_threads = True
        self.host, self.port = host, port
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def clear(self) -> None:
        """Clear cached frames when camera feed is lost or disconnected."""
        with self._cond:
            self._jpeg = None
            self._raw_jpeg = None
            self._last_frame_time = 0.0
            self._cond.notify_all()

    def _serve_mjpeg(self, handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        try:
            while True:
                with self._cond:
                    notified = self._cond.wait(timeout=2.0)
                    # Reject frames older than 4.0s (camera disconnected or offline)
                    if not notified or (time.monotonic() - self._last_frame_time > 4.0):
                        continue
                    jpeg = self._jpeg
                if jpeg is None:
                    continue
                handler.wfile.write(f"--{BOUNDARY}\r\n".encode())
                handler.wfile.write(b"Content-Type: image/jpeg\r\n")
                handler.wfile.write(f"Content-Length: {len(jpeg)}\r\n\r\n".encode())
                handler.wfile.write(jpeg)
                handler.wfile.write(b"\r\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _serve_shot(self, handler: BaseHTTPRequestHandler, raw: bool = False) -> None:
        """One JPEG, for a caller polling rather than holding a stream open.

        Waits briefly for the next frame when the encoder was asleep -- the
        first poll after an idle period arrives before `update()` has produced
        anything, and answering 503 there would make a camera look broken when
        it is merely a moment from ready.
        """
        with self._cond:
            if raw:
                self._raw_until = time.monotonic() + 3.0
            target = self._raw_jpeg if raw else self._jpeg
            if target is None or (time.monotonic() - self._last_frame_time > 4.0):
                self._cond.wait(timeout=2.0)
            if time.monotonic() - self._last_frame_time > 4.0:
                target = None
            else:
                target = self._raw_jpeg if (raw and self._raw_jpeg is not None) else self._jpeg
        if target is None:
            handler.send_error(503, "no frame yet (camera disconnected or offline)")
            return
        handler.send_response(200)
        handler.send_header("Content-Type", "image/jpeg")
        handler.send_header("Content-Length", str(len(target)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(target)

    def note_interest(self) -> None:
        """Someone asked for a frame -- keep encoding for a little while."""
        self._last_request = time.monotonic()

    @property
    def watched(self) -> bool:
        return time.monotonic() - self._last_request < WATCH_TIMEOUT_SECONDS

    def update(self, frame: np.ndarray, raw: np.ndarray | None = None) -> None:
        """Publish the latest frame. Call this once per loop iteration.

        Cheap to call unconditionally: with nobody watching it returns before
        touching the frame at all, which is the normal state of an edge box.
        """
        if not self.watched:
            return
        ok, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self._quality])
        if not ok:
            return
        raw_bytes = None
        if raw is not None and time.monotonic() < self._raw_until:
            raw_ok, raw_buffer = cv2.imencode(".jpg", raw, [cv2.IMWRITE_JPEG_QUALITY, self._quality])
            if raw_ok:
                raw_bytes = raw_buffer.tobytes()
        with self._cond:
            self._jpeg = buffer.tobytes()
            self._raw_jpeg = raw_bytes
            self._last_frame_time = time.monotonic()
            self._cond.notify_all()

    def close(self) -> None:
        self._server.shutdown()


def lan_ip() -> str | None:
    """This machine's IP on the local network, for printing a phone-reachable URL."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            return probe.getsockname()[0]
    except OSError:
        return None
