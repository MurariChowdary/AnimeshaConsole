"""The few places where Windows and macOS/Linux genuinely differ, in one file.

Animesha started life on a MacBook and is deployed on Windows edge PCs. Almost
everything is portable already -- OpenCV, SQLite, the HTTP servers, the sync
agent -- and the differences that are left are all about the operating system
around Python, not the pipeline:

  * processes   POSIX has sessions, process groups and signals; Windows has
                creation flags, handles and taskkill. The console's runner
                needs "start detached", "is it alive" and "stop the whole tree".
  * ports       SO_REUSEADDR on Windows does not mean "reuse a port in
                TIME_WAIT", it means "let a second process bind a port that is
                in use" -- so a second console would silently share the port
                with the first instead of failing. Exclusive binding fixes it.
  * network     `ipconfig getifaddr en0` and `ping -c1 -W150` are macOS
                spellings; the camera-finding code needs this machine's LAN
                address and a one-shot ping on either.
  * text        Windows' default file encoding is cp1252, so reading the
                console's own HTML (it contains → and —) without saying UTF-8
                fails there and nowhere else.

Everything here is a small function with the POSIX behaviour unchanged, so a
Mac or Linux box behaves exactly as it did before this file existed.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"

# EADDRINUSE as each platform numbers it: macOS 48, Linux 98, Windows 10048.
# Windows reports WSAEACCES (10013) instead when the port is held with
# exclusive access -- which is exactly how LocalHTTPServer below holds it.
PORT_IN_USE_ERRNOS = frozenset({48, 98, 10048, 10013})

REPO_ROOT = Path(__file__).resolve().parent.parent


def venv_python() -> str:
    """The project's own interpreter, wherever the console was launched from.

    `sys.executable` is right when the console itself was started from the
    venv, but a console started by double-clicking, from a scheduled task or
    from another Python would otherwise spawn cameras on an interpreter that
    has no OpenCV. The venv layout differs by platform: Scripts\\python.exe on
    Windows, bin/python elsewhere.
    """
    candidate = REPO_ROOT / ".venv" / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    return str(candidate) if candidate.is_file() else sys.executable


# -- processes ---------------------------------------------------------------------

def detached_popen_kwargs() -> dict:
    """Popen arguments that let a child outlive the console that started it.

    POSIX: its own session, so it survives the console exiting and does not
    take a Ctrl-C aimed at the console with it.

    Windows: `start_new_session` is silently ignored there, and a child left
    attached to the console's window dies when that window is closed (Windows
    sends CTRL_CLOSE_EVENT to every process on the console). A new process
    group keeps Ctrl-C off it; CREATE_NO_WINDOW gives it a console of its own
    that is never shown, so closing the operator's window cannot reach it and
    no black window pops up per camera.
    """
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def no_window_kwargs() -> dict:
    """For short-lived helpers (ping, arp): no console window flashing up on Windows."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WINDOWS else {}


def _windows_process_image(pid: int) -> str | None:
    """The executable path of a live process, or None if it is not running.

    Asked through the Win32 API rather than by parsing `tasklist`: it is a
    single call instead of a subprocess per status check (the console polls
    every camera every few seconds), and it does not depend on tasklist's
    output language. STILL_ACTIVE is how a process that has not exited reports
    its exit code.
    """
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # Access denied still means it exists -- but then it is not one of
        # ours (we start our children as the same user), which is the same
        # answer as "not running" for every caller here.
        return None
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != STILL_ACTIVE:
            return None
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int) -> bool:
    """Is this pid still one of our Python services?

    POSIX: signal 0 checks existence without touching the process; EPERM
    means it exists but belongs to somebody else (recycled), still "alive".

    Windows recycles pids aggressively, and a pid recorded yesterday can belong
    to anything today. Since stop() kills the whole tree of whatever pid this
    approves, the bar is higher there: it must be running *and* be a Python
    interpreter, or it is not ours.
    """
    if pid <= 0:
        return False
    if IS_WINDOWS:
        image = _windows_process_image(pid)
        return image is not None and "python" in Path(image).name.lower()
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def terminate_tree(pid: int, grace_seconds: float) -> None:
    """Stop a service and anything it spawned.

    POSIX: SIGTERM to the whole session, `grace_seconds` to exit, then
    SIGKILL -- unchanged from what runner.py always did.

    Windows: there is no SIGTERM to send to a process with no shared console
    (CTRL_BREAK only reaches processes on the caller's console, and these were
    deliberately given their own). `taskkill /T /F` ends the tree at once. That
    is no harsher than SIGTERM is for almost every service here: Python's
    default SIGTERM action is also immediate exit, every row is committed as it
    is written, and the only module with a SIGTERM handler (the belt counter,
    item_groups.py) is run from its own script rather than from the console.
    """
    if IS_WINDOWS:
        if pid_alive(pid):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                           capture_output=True, **no_window_kwargs())
        deadline = time.monotonic() + grace_seconds
        while time.monotonic() < deadline and pid_alive(pid):
            time.sleep(0.2)
        return
    try:
        # The whole session, so a child the service itself spawned goes too.
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline and pid_alive(pid):
        time.sleep(0.2)
    if pid_alive(pid):
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


# -- ports -------------------------------------------------------------------------

class LocalHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that fails loudly when its port is taken, on every OS.

    The standard library sets SO_REUSEADDR, which on POSIX only lets a restart
    reuse a port still in TIME_WAIT. On Windows the same flag lets a second
    process bind a port another process is actively listening on, and the two
    then share incoming connections unpredictably -- a second console started
    by accident would answer half the browser's requests with nothing obviously
    wrong. SO_EXCLUSIVEADDRUSE is Windows' "this port is mine", which turns that
    into the ordinary "port already in use" error the callers already handle.
    """

    allow_reuse_address = not IS_WINDOWS

    def server_bind(self) -> None:
        if IS_WINDOWS and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class LocalHTTPServer6(LocalHTTPServer):
    address_family = socket.AF_INET6


def also_listen_on_ipv6_loopback(host: str, port: int, handler) -> LocalHTTPServer6 | None:
    """For a server bound to 127.0.0.1, answer on ::1 too. Returns it, or None.

    Browsers resolve "localhost" to ::1 first. With nothing listening there,
    Windows does not refuse the connection at once -- it retries for about two
    seconds before the browser falls back to 127.0.0.1 -- so every new
    connection to http://localhost:8800 stalls, and a page that opens a few
    looks broken. Measured on the edge PC: 2.3 s for ::1 to fail, 12 ms on
    127.0.0.1. Listening on ::1 as well removes the stall and is still
    loopback only: nothing on the network can reach either address.
    """
    if host not in ("127.0.0.1", "localhost") or not socket.has_ipv6:
        return None
    try:
        server = LocalHTTPServer6(("::1", port), handler)
    except OSError:
        return None  # no IPv6 loopback on this machine; 127.0.0.1 still works
    server.daemon_threads = True
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def port_in_use_hint(port: int) -> str:
    """How to find whatever is holding `port`, in this platform's own terms."""
    if IS_WINDOWS:
        return f"netstat -ano | findstr :{port}"
    return f"lsof -nP -iTCP:{port} -sTCP:LISTEN"


# -- network -----------------------------------------------------------------------

def primary_ipv4() -> str | None:
    """This machine's LAN address -- the one its default route leaves from.

    A UDP "connect" sends nothing; it only asks the OS which local address it
    would use to reach the destination. That answer is right on every
    platform and on whatever the interface happens to be called (en0 on a
    MacBook, "Ethernet 2" on a Windows edge PC), which `ipconfig getifaddr en0`
    was not.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            address = probe.getsockname()[0]
    except OSError:
        return None
    return None if address.startswith("127.") else address


def ping_args(address: str, timeout_ms: int = 150) -> list[str]:
    """One ping, short timeout. Only its side effect (an ARP entry) is wanted."""
    if IS_WINDOWS:
        return ["ping", "-n", "1", "-w", str(timeout_ms), address]
    if sys.platform == "darwin":
        return ["ping", "-c1", f"-W{timeout_ms}", address]       # macOS: -W in ms
    return ["ping", "-c1", f"-W{max(1, round(timeout_ms / 1000))}", address]   # Linux: seconds
