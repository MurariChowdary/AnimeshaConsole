"""Animesha as an always-on service: keeps the console running, forever.

    python -m src.service            run in the foreground (what the boot task runs)
    python -m src.service --status   is the service up? what has it done?
    python -m src.service --stop     stop the service, the console, every camera and sync

What runs where once installed (start.ps1 install-service):

  Windows service         "Animesha Edge Server" (services.msc; service\AnimeshaService.cs)
                          starts this at boot as LocalSystem -- nobody needs to log
                          in -- and starts it again if it ever exits
  src.service (this)      the supervisor: starts the console, checks every
                          HEALTH_INTERVAL that it answers, restarts it if not
  src.console             the web app at http://localhost:8800, plus the camera
                          scheduler, reboot-resume and sync auto-start
  capture services        one per camera, started by the console, detached
  src.s2t_sync            the Stock2Track agent, started by the console

The browser page is only a window onto this: open it, close it, nothing stops.

**Why a supervisor and not the console itself.** The console owns the camera
schedules and the restart-after-reboot logic, so it is the process that must
not stay down. But it is also the biggest moving part -- an HTTP server with
threads, previews and an API -- and the thing least able to restart itself.
This module does one small job and holds no camera, model or database, so the
chance of *it* failing is tiny; and if it does, the Windows service host
starts it again within seconds (and Windows restarts the host itself if it fails).

**Health, not just liveness.** A console process can be alive and wedged (a
stuck thread, a full disk). Each check is a real HTTP request to the console;
HEALTH_FAILURES misses in a row restart it, the same as if it had exited.

**One supervisor at a time.** Two would fight over port 8800 and restart each
other's console. A loopback socket bound to LOCK_PORT is the lock: the OS
releases it the instant the process dies, so a crash can never leave a stale
lock behind the way a lock file can.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from .platform_compat import detached_popen_kwargs, pid_alive, terminate_tree, venv_python

REPO = Path(__file__).resolve().parent.parent
LOCK_PORT = 8798
HEALTH_INTERVAL = 30.0
HEALTH_FAILURES = 3
STARTUP_GRACE = 45.0          # a console starting cold (resuming cameras) may be slow to answer
BACKOFF = (5, 10, 30, 60)     # seconds before restarting after consecutive quick failures
LOG_LIMIT = 5 * 1024 * 1024   # console.log rotates to console.log.1 past this


def status_path(data_dir: Path) -> Path:
    return data_dir / "service.json"


def write_status(data_dir: Path, **fields) -> None:
    path = status_path(data_dir)
    try:
        current = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        current = {}
    current.update(fields, updated=datetime.now().isoformat(timespec="seconds"))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(current, indent=2), encoding="utf-8")
    os.replace(tmp, path)  # atomic, so the console never reads half a file


def lock_held(port: int = LOCK_PORT) -> bool:
    """Is a supervisor holding the lock? True whoever it runs as.

    Asked the way the supervisor itself asks -- can the port be taken? -- and
    let go at once. (Connecting instead would fill the lock's tiny backlog,
    which nobody ever accepts from, and then read "not held".)
    """
    probe = acquire_lock(port)
    if probe is None:
        return True
    probe.close()
    return False


def read_status(data_dir: Path, lock_port: int = LOCK_PORT) -> dict:
    """The supervisor's last word about itself, plus whether it is actually alive.

    The installed service runs as SYSTEM, and Windows will not let an ordinary
    user look inside a SYSTEM process, so pid_alive says no from a normal
    window. The lock is the fallback: only a running supervisor holds it.
    """
    path = status_path(data_dir)
    try:
        status = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        status = {}
    status["running"] = bool(status.get("pid")) and (pid_alive(int(status["pid"])) or lock_held(lock_port))
    return status


def acquire_lock(port: int = LOCK_PORT) -> socket.socket | None:
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", port))
        lock.listen(1)
    except OSError:
        lock.close()
        return None
    return lock


def console_healthy(port: int, timeout: float = 10.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/auth/state", timeout=timeout) as reply:
            return reply.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def _rotate(log: Path) -> None:
    if log.is_file() and log.stat().st_size > LOG_LIMIT:
        old = log.with_suffix(log.suffix + ".1")
        old.unlink(missing_ok=True)
        log.rename(old)


def start_console(args, log: Path) -> subprocess.Popen:
    _rotate(log)
    handle = open(log, "a", buffering=1, encoding="utf-8", errors="replace")
    handle.write(f"\n=== {datetime.now().isoformat(timespec='seconds')} service starting the console ===\n")
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    return subprocess.Popen(
        [venv_python(), "-u", "-m", "src.console", "--no-open", "--host", "127.0.0.1",
         "--port", str(args.port), "--db", str(args.db), "--config-db", str(args.config_db)],
        stdout=handle, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        cwd=str(REPO), env=env, **detached_popen_kwargs())


def supervise(args) -> int:
    data_dir = Path(args.db).resolve().parent
    data_dir.mkdir(parents=True, exist_ok=True)
    log_dir = data_dir / "logs"
    log_dir.mkdir(exist_ok=True)
    lock = acquire_lock(args.lock_port)
    if lock is None:
        print(f"Another Animesha service is already running (lock port {args.lock_port} is held). Nothing to do.")
        return 0

    log = log_dir / "console.log"
    restarts, quick_failures = 0, 0
    write_status(data_dir, pid=os.getpid(), started=datetime.now().isoformat(timespec="seconds"),
                 port=args.port, restarts=0, console_pid=None, last_restart=None, last_reason=None,
                 user=os.environ.get("USERNAME") or os.environ.get("USER"))
    print(f"Animesha service up (pid {os.getpid()}); console on http://localhost:{args.port}/")
    try:
        while True:
            if console_healthy(args.port, timeout=3.0):
                # Someone already runs a console on this port (by hand, before the
                # service was installed). Leave it be and watch it instead of
                # starting a second one that could only fail to bind.
                process = None
                write_status(data_dir, console_pid=None, note="watching a console started outside the service")
            else:
                process = start_console(args, log)
                write_status(data_dir, console_pid=process.pid, note=None)
            started = time.monotonic()
            misses = 0
            reason = None
            while True:
                time.sleep(args.interval)
                if process is not None and process.poll() is not None:
                    reason = f"console exited with code {process.returncode}"
                    break
                if console_healthy(args.port):
                    misses = 0
                    continue
                if time.monotonic() - started < args.grace:
                    continue
                misses += 1
                if misses >= HEALTH_FAILURES:
                    reason = f"console did not answer {misses} checks in a row"
                    break
            if process is not None and process.poll() is None:
                terminate_tree(process.pid, 6.0)
            restarts += 1
            # A console that dies within a minute of starting is failing, not
            # flaking -- pause longer each time rather than spin.
            quick_failures = quick_failures + 1 if time.monotonic() - started < 60 else 0
            pause = BACKOFF[min(quick_failures, len(BACKOFF) - 1)] if quick_failures else 2
            stamp = datetime.now().isoformat(timespec="seconds")
            print(f"[{stamp}] {reason}; restarting in {pause}s (restart #{restarts})", flush=True)
            write_status(data_dir, restarts=restarts, last_restart=stamp, last_reason=reason, console_pid=None)
            time.sleep(pause)
    except KeyboardInterrupt:
        print("Animesha service stopping (cameras keep running until stopped from the console).")
    finally:
        write_status(data_dir, pid=None, console_pid=None, stopped=datetime.now().isoformat(timespec="seconds"))
        lock.close()
    return 0


def stop_everything(args) -> int:
    """Stop the supervisor, the console, every camera service and the sync agent.

    Cameras are halted, not stopped: the ones that were running come back by
    themselves the next time the service starts (Runner.resume), which is what
    services.msc Restart -- and a Windows update -- should mean.
    """
    data_dir = Path(args.db).resolve().parent
    status = read_status(data_dir, args.lock_port)
    for key in ("pid", "console_pid"):
        if status.get(key) and pid_alive(int(status[key])):
            terminate_tree(int(status[key]), 6.0)
            print(f"stopped {key.replace('_', ' ')} {status[key]}")
    from .config_store import ConfigStore
    from .runner import SYNC_SLOT, Runner

    runner = Runner(args.config_db, events_db=args.db)
    config = ConfigStore(args.config_db)
    try:
        for camera in config.cameras():
            if runner.status(camera.slot).get("running"):
                runner.halt(camera.slot)
                print(f"stopped camera {camera.slot} (resumes when the service starts again)")
        if runner.sync_status().get("running"):
            runner.halt(SYNC_SLOT)
            print("stopped the Stock2Track sync agent")
    finally:
        config.close()
    write_status(data_dir, pid=None, console_pid=None, stopped=datetime.now().isoformat(timespec="seconds"))
    return 0


def print_status(args) -> int:
    data_dir = Path(args.db).resolve().parent
    status = read_status(data_dir, args.lock_port)
    up = console_healthy(args.port, timeout=3.0)
    print(f"Service:  {'running (pid ' + str(status['pid']) + ')' if status['running'] else 'not running'}")
    print(f"Console:  {'answering on http://localhost:' + str(args.port) + '/' if up else 'not answering'}")
    if status.get("started"):
        print(f"Started:  {status['started']}   restarts since: {status.get('restarts', 0)}")
    if status.get("last_restart"):
        print(f"Last restart: {status['last_restart']} -- {status.get('last_reason')}")
    return 0 if status["running"] and up else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Keep the Animesha console running.")
    parser.add_argument("--port", type=int, default=8800)
    parser.add_argument("--db", default=str(REPO / "data" / "events.db"))
    parser.add_argument("--config-db", default=str(REPO / "data" / "config.db"))
    parser.add_argument("--interval", type=float, default=HEALTH_INTERVAL, help=argparse.SUPPRESS)
    parser.add_argument("--grace", type=float, default=STARTUP_GRACE, help=argparse.SUPPRESS)
    # Tests run their own supervisor beside an installed service, so they need their own lock.
    parser.add_argument("--lock-port", type=int, default=LOCK_PORT, help=argparse.SUPPRESS)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="report whether the service is up")
    group.add_argument("--stop", action="store_true",
                       help="stop the service, the console, every camera and sync")
    args = parser.parse_args(argv)
    if args.status:
        return print_status(args)
    if args.stop:
        return stop_everything(args)
    return supervise(args)


if __name__ == "__main__":
    sys.exit(main())
