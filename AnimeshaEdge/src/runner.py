"""Starting and stopping the capture service from the console.

The console configures cameras, so it should be able to turn them on. This is
the bit that does it: one detached child process per camera, tracked by pid in
the same config database the camera lives in.

**The children outlive the console, deliberately.** They are started detached
(their own session on POSIX, their own hidden console and process group on
Windows -- see platform_compat.detached_popen_kwargs), so closing the browser,
closing the console's window, restarting the app, or the console crashing does
not stop the thing that is counting people. A customer
who closes a window does not expect their footfall to stop, and an operator
restarting the UI should not have to think about it. The pid in the database is
how the console finds its children again after its own restart.

That also means stopping is explicit -- there is no cleanup on exit that would
take the cameras down with the UI. `stop()` is the only thing that ends a run.

**This is a stopgap for a supervisor, not a replacement for one.** On a real
edge box the capture service should be a systemd unit (or a launchd job), which
gets restart-on-failure, start-on-boot and log rotation for free. What is here
covers the case that matters first -- a customer with a UI and no shell -- and
deliberately does not reimplement any of that.
"""

from __future__ import annotations

import socket
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from .platform_compat import (
    IS_WINDOWS,
    detached_popen_kwargs,
    pid_alive,
    terminate_tree,
    venv_python,
)

DEFAULT_LOG_DIR = Path("data/logs")

# The sync agent (s2t_sync.py) is one process for the whole site, not one per
# camera -- a device key authorises a PC, not a single camera. It shares the
# same processes table as the per-camera services under this fixed slot, which
# is what lets status()/stop()/tail() -- already keyed by slot with no
# camera-specific logic in any of them -- work for it unchanged.
SYNC_SLOT = "__s2t_sync__"

# How long SIGTERM gets to bring a capture service down cleanly before SIGKILL.
# The loop closes the event log and prints a summary on the way out, which is
# worth waiting for; it is not worth waiting for a wedged RTSP read.
STOP_GRACE_SECONDS = 6.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS processes (
    slot        TEXT PRIMARY KEY,
    pid         INTEGER NOT NULL,
    role        TEXT    NOT NULL,
    started     TEXT    NOT NULL,
    log         TEXT    NOT NULL,
    stream_port INTEGER
);
"""

# Where per-camera preview ports start. Each running capture service binds one
# on loopback and the console reads its frames from there; see stream.py for
# why the console must not open its own connection to the camera instead.
STREAM_PORT_BASE = 8790


def free_port(preferred: int) -> int:
    """`preferred` if it is free, otherwise whatever the OS hands out.

    Preferring a stable per-camera number keeps logs and `lsof` readable
    across restarts; falling back to an ephemeral one means a port left in
    TIME_WAIT by the previous run cannot stop a camera starting.
    """
    for candidate in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            # Not on Windows: there SO_REUSEADDR lets this probe bind a port a
            # live stream already holds, so every port would look free.
            if not IS_WINDOWS:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", candidate))
                return probe.getsockname()[1]
            except OSError:
                continue
    return preferred


def _child_env() -> dict:
    """The console's environment, with Python's I/O pinned to UTF-8.

    A child writing to a log file gets the platform's default encoding for
    print(), which on Windows is cp1252 -- and the services print arrows,
    em dashes and customers' names. One unencodable character there raises
    UnicodeEncodeError and takes the camera down, which is the worst possible
    reaction to a cosmetic character.
    """
    import os
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    return env


def alive(pid: int) -> bool:
    """Is this pid still running? See platform_compat.pid_alive for how, per OS.

    (On POSIX the old `os.kill(pid, 0)` check, unchanged. On Windows that call
    is not a probe at all -- os.kill there *terminates* the process -- which is
    why this goes through platform_compat rather than calling it directly.)
    """
    return pid_alive(pid)


class Runner:
    """The capture processes this console has started, one per camera."""

    def __init__(
        self,
        config_db: str | Path,
        events_db: str | Path = "data/events.db",
        log_dir: str | Path | None = None,
    ) -> None:
        self.config_db = Path(config_db)
        if log_dir is None:
            # Beside config_db, not a bare "data/logs" relative to whatever
            # this process's cwd happens to be. A second Runner pointed at a
            # second config_db -- another site, a test instance -- otherwise
            # writes its services' console output into the *first* instance's
            # log files, since start() pins every child's cwd to the repo
            # root regardless of which database it was actually configured
            # with. That collision is silent: both files exist, lines just
            # interleave from two unrelated processes.
            log_dir = self.config_db.resolve().parent / "logs"
        # Passed explicitly to every spawned service below -- a capture
        # process's own --db/--config-db defaults are relative to *its*
        # working directory, which start() pins to the repo root regardless
        # of what path this console was actually given. Without passing these
        # through, a console run against any non-default database would still
        # spawn services that quietly read and write the default one instead.
        self.events_db = Path(events_db)
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # slot -> the status of a service that died on its own, kept until the
        # next start/stop of that slot; see status().
        self._exited: dict[str, dict] = {}
        # slot -> (consecutive failed scheduled starts, not before); see apply_schedules.
        self._schedule_backoff: dict[str, tuple[int, datetime | None]] = {}
        # slot -> cameras explicitly stopped by the user; apply_schedules will not auto-start them.
        self._manual_stopped: set[str] = set()
        with self._connect() as connection:
            connection.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        with self._connect() as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(processes)")}
            if "stream_port" not in columns:
                connection.execute("ALTER TABLE processes ADD COLUMN stream_port INTEGER")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.config_db), timeout=10.0)
        connection.row_factory = sqlite3.Row
        return connection

    # -- state ------------------------------------------------------------

    def _record(self, slot: str) -> sqlite3.Row | None:
        with self._connect() as connection:
            return connection.execute(
                "SELECT * FROM processes WHERE slot = ?", (slot,)
            ).fetchone()

    def _forget(self, slot: str) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM processes WHERE slot = ?", (slot,))

    def status(self, slot: str) -> dict:
        """Whether this camera is running, and what to show if it is not.

        A recorded pid that is no longer alive means the service exited on its
        own -- a camera that went away, bad credentials, a crash. That is the
        case a customer most needs to see, so the row is cleared and the tail
        of the log comes back with it rather than a bare "stopped".
        """
        row = self._record(slot)
        if row is None:
            # Still report a crash already noticed, until the camera is started
            # or stopped again. The console polls status from more than one
            # place (the preview hub as well as the page), and whichever asked
            # first used to be the only one ever told -- so the card a person
            # was looking at said a bland "not running" with no log, for a
            # service that had in fact died with a reason.
            return self._exited.get(slot) or {"running": False, "since": None, "log": None}
        if alive(row["pid"]):
            return {
                "running": True,
                "pid": row["pid"],
                "since": row["started"],
                "role": row["role"],
                "log": row["log"],
                "stream_port": row["stream_port"] if "stream_port" in row.keys() else None,
            }
        self._forget(slot)
        exited = {
            "running": False,
            "since": None,
            "log": row["log"],
            "exited": True,
            "tail": self.tail(slot),
        }
        self._exited[slot] = exited
        return exited

    def tail(self, slot: str, lines: int = 25) -> str:
        path = self.log_dir / f"{slot}.log"
        if not path.is_file():
            return ""
        try:
            return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
        except OSError:
            return ""

    # -- control ----------------------------------------------------------

    def command(
        self, slot: str, role: str, body_reid: bool = False,
        stream_port: int | None = None, extra: list[str] | None = None,
    ) -> list[str]:
        """The argv for one camera's capture service.

        Routes per camera's independent AI configuration in config.db while preserving
        face recognition (src.app), bright optical-flow belt mode (src.item_groups),
        and Test Mode (src.test_mode) backward compatibility.
        """
        if role == "test":
            return self._test_command(slot, stream_port, extra)

        # Inspect camera's independent AI config if present
        ai_cfg = None
        purpose = None
        try:
            from .config_store import ConfigStore
            cs = ConfigStore(self.config_db)
            cam = cs.camera(slot)
            if cam:
                purpose = cam.purpose
                ai_cfg = cam.ai_config
            cs.close()
        except Exception:
            cam = None

        if purpose == "conveyor_counting" and ai_cfg:
            mot_mode = (ai_cfg.get("motion", {}).get("mode") or "off").lower()
            mod_id = (ai_cfg.get("model", {}).get("model_id") or "").lower()
            if mot_mode == "bright_belt" or mod_id == "bright_belt_motion":
                return self._belt_command(slot, stream_port) + (extra or [])
            return self._unified_command(slot, stream_port) + (extra or [])

        if purpose in ("people_counting", "general_detection", "custom") and ai_cfg:
            return self._unified_command(slot, stream_port) + (extra or [])

        if purpose == "face_recognition":
            role = "face"

        if role == "belt":
            return self._belt_command(slot, stream_port) + (extra or [])
        module = "src.count" if role == "count" else "src.app"
        argv = [venv_python(), "-u", "-m", module, "--camera", slot, "--no-preview",
                "--db", str(self.events_db), "--config-db", str(self.config_db)]
        if role != "count":
            argv.append("--save-faces")
            if body_reid:
                argv.append("--body-reid")
        if stream_port:
            argv += ["--stream", "--stream-host", "127.0.0.1",
                     "--stream-port", str(stream_port)]
        return argv + (extra or [])

    def _unified_command(self, slot: str, stream_port: int | None) -> list[str]:
        """The unified config-driven worker (src.unified_worker) for one camera."""
        argv = [
            venv_python(), "-u", "-m", "src.unified_worker",
            "--camera", slot,
            "--config-db", str(self.config_db),
            "--events-db", str(self.events_db),
            "--belt-db", str(self.belt_db),
        ]
        if stream_port:
            argv += ["--stream", "--stream-host", "127.0.0.1", "--stream-port", str(stream_port)]
        return argv

    @property
    def belt_db(self) -> Path:
        """The belt counter's database, beside the events database."""
        return self.events_db.parent / "belt_items.db"

    def _belt_command(self, slot: str, stream_port: int | None) -> list[str]:
        """The belt counter (item_groups.py) for one camera, as the console runs it.

        The delivery it counts into is the one set for this camera in the
        console (`belt.<slot>.delivery`, with optional `belt.<slot>.expected`).
        With none set, a reference per camera per day -- so a belt left running
        still files its counts somewhere a report can find, rather than under a
        timestamp nobody chose.

        The 'bright' stand-in detector is used until a trained item model is
        installed (models/belt_items.onnx): it finds the moving belt and counts
        whatever crosses it, which is what a site without a model can do.
        """
        from .config_store import ConfigStore

        config = ConfigStore(self.config_db)
        try:
            delivery = (config.setting(f"belt.{slot}.delivery") or "").strip()
            expected = (config.setting(f"belt.{slot}.expected") or "").strip()
            # Up AND down the belt (loading and unloading on one conveyor). Set by a
            # Stock2Track conveyor session (belt_sessions.py), or by hand.
            both_ways = config.setting(f"belt.{slot}.both_ways") == "1"
        finally:
            config.close()
        delivery = delivery or f"{slot}-{datetime.now():%Y%m%d}"
        argv = [venv_python(), "-u", "-m", "src.item_groups", "run", "--camera", slot,
                "--config-db", str(self.config_db), "--no-preview", "--quiet",
                "--db", str(self.belt_db), "--pictures", str(self.events_db.parent / "belt_items"),
                "--delivery", delivery]
        if expected:
            argv += ["--expected", expected]
        if both_ways:
            argv += ["--both-ways"]
        model_dir = Path(__file__).resolve().parent.parent / "models"
        if not (model_dir / "belt_items.onnx").is_file():
            argv += ["--detector", "bright"]
        if stream_port:
            argv += ["--stream", "--stream-host", "127.0.0.1", "--stream-port", str(stream_port)]
        return argv

    def _test_command(self, slot: str, stream_port: int | None, extra: list[str] | None = None) -> list[str]:
        """The test mode runner (test_mode.py) for belt-independent object counting."""
        from .config_store import ConfigStore

        config = ConfigStore(self.config_db)
        try:
            line = (config.setting("test.line") or "0.5,0.0,0.5,1.0").strip()
            flip = config.setting("test.flip") == "1"
            conf = (config.setting("test.conf") or "0.25").strip()
        finally:
            config.close()
        argv = [venv_python(), "-u", "-m", "src.test_mode", "--camera", slot,
                "--config-db", str(self.config_db), "--line", line, "--conf", conf]
        if flip:
            argv.append("--flip")
        if stream_port:
            argv += ["--stream-host", "127.0.0.1", "--stream-port", str(stream_port)]
        return argv + (extra or [])

    def stream_port_for(self, slot: str) -> int:
        """A stable-ish loopback port for this camera's preview stream.

        Derived from the slot's position among the configured cameras so it
        does not move on every restart -- readable in a log or in `lsof` --
        then checked for availability before it is used.
        """
        with self._connect() as connection:
            has_cameras = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='cameras'"
            ).fetchone()
            slots = sorted(
                row[0] for row in connection.execute("SELECT slot FROM cameras")
            ) if has_cameras else []
        index = slots.index(slot) if slot in slots else len(slots)
        return free_port(STREAM_PORT_BASE + index)

    def start(
        self,
        slot: str,
        role: str = "face",
        body_reid: bool = False,
        extra: list[str] | None = None,
    ) -> dict:
        self._manual_stopped.discard(slot)
        with self._lock:
            current = self.status(slot)
            if current["running"]:
                return {"already": True, **current}
            self._exited.pop(slot, None)

            log_path = self.log_dir / f"{slot}.log"
            stream_port = self.stream_port_for(slot)
            argv = self.command(slot, role, body_reid, stream_port, extra)
            # Append rather than truncate: the reason a service died is in the
            # previous run's output, and a restart is exactly when somebody
            # wants to read it.
            handle = open(log_path, "a", buffering=1, encoding="utf-8", errors="replace")
            handle.write(
                f"\n=== {datetime.now().isoformat(timespec='seconds')} "
                f"starting {' '.join(argv[1:])} ===\n"
            )
            process = subprocess.Popen(
                argv,
                stdout=handle,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                # Detached, so it survives the console exiting and does not
                # take Ctrl-C aimed at the console with it.
                cwd=str(Path(__file__).resolve().parent.parent),
                env=_child_env(),
                **detached_popen_kwargs(),
            )
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO processes (slot, pid, role, started, log, stream_port) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(slot) DO UPDATE SET pid=excluded.pid, role=excluded.role, "
                    "  started=excluded.started, log=excluded.log, "
                    "  stream_port=excluded.stream_port",
                    (slot, process.pid, role,
                     datetime.now().isoformat(timespec="seconds"), str(log_path),
                     stream_port),
                )

        # Give it a moment to fall over on a bad address or bad credentials, so
        # the reply can say so instead of reporting a success that lasted 200ms.
        time.sleep(1.5)
        if not alive(process.pid):
            self._forget(slot)
            return {"started": False, "error": "the service exited immediately",
                    "tail": self.tail(slot)}
        return {"started": True, "pid": process.pid, "log": str(log_path),
                "stream_port": stream_port}

    def resume(self, cameras) -> list[str]:
        """Restart the services that were running when this machine went down.

        A row in `processes` whose pid is dead, found when the console starts,
        means one of two things: the PC rebooted (power cut, Windows update) with
        that camera running, or it crashed while nobody had the console open.
        Either way the site wanted it running -- a camera somebody stopped has no
        row, because stop() deletes it. So those come back, which is what makes
        an edge PC that restarts unattended resume counting instead of sitting
        idle until someone notices.

        `cameras` is the configured list (ConfigStore.cameras()); a row for a
        camera since deleted or disabled is dropped rather than resurrected. The
        sync agent is not handled here -- the console restarts it from the
        s2t.enabled setting, which is the switch that owns it.
        """
        configured = {camera.slot: camera for camera in cameras if camera.enabled}
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT slot, pid FROM processes WHERE slot != ?", (SYNC_SLOT,)
            ).fetchall()
        resumed = []
        for row in rows:
            if alive(row["pid"]):
                continue
            camera = configured.get(row["slot"])
            self._forget(row["slot"])
            if camera is None:
                continue
            result = self.start(camera.slot, camera.role, camera.body_reid)
            if result.get("started"):
                resumed.append(camera.slot)
        return resumed

    def apply_schedules(self, cameras, now: datetime | None = None) -> list[str]:
        """Start or stop cameras to match their schedules. Returns what was done.

        Called by the console every half minute. "manual" cameras are never
        touched -- their Start/Stop buttons stay the only control. "always"
        and "hours" cameras are started when due and, for "hours", stopped
        when the window closes.

        A camera that keeps dying (unplugged, wrong password) is retried with
        a growing pause -- 1, 2, 4 ... up to 30 minutes -- rather than every
        30 seconds forever: each failed start costs an RTSP handshake and a
        log entry, and a crash loop buries the one log line that says why.
        """
        from .config_store import schedule_allows

        now = now or datetime.now()
        actions = []
        for camera in cameras:
            if camera.slot in self._manual_stopped:
                continue
            due = schedule_allows(camera.schedule, now) if camera.enabled else False
            if due is None:
                continue
            running = self.status(camera.slot).get("running")
            if due and not running:
                failures, retry_at = self._schedule_backoff.get(camera.slot, (0, None))
                if retry_at and now < retry_at:
                    continue
                result = self.start(camera.slot, camera.role, camera.body_reid)
                if result.get("started") or result.get("already"):
                    self._schedule_backoff.pop(camera.slot, None)
                    actions.append(f"started {camera.slot} (schedule)")
                else:
                    pause = min(30, 2 ** failures)
                    self._schedule_backoff[camera.slot] = (
                        failures + 1, now + timedelta(minutes=pause))
                    actions.append(f"{camera.slot} failed to start; retrying in {pause} min")
            elif not due and running and camera.schedule.get("mode") == "hours":
                self.stop(camera.slot)
                self._schedule_backoff.pop(camera.slot, None)
                actions.append(f"stopped {camera.slot} (outside its hours)")
        return actions

    def start_sync(self) -> dict:
        """Start the S2T sync agent, the one process that is site-wide, not per-camera."""
        with self._lock:
            current = self.status(SYNC_SLOT)
            if current["running"]:
                return {"already": True, **current}
            self._exited.pop(SYNC_SLOT, None)

            log_path = self.log_dir / f"{SYNC_SLOT}.log"
            # --db as well as --config-db, for the reason __init__ gives:
            # without it the agent reads the default events.db relative to its
            # own cwd, not the database this console was pointed at.
            argv = [venv_python(), "-u", "-m", "src.s2t_sync",
                    "--db", str(self.events_db), "--config-db", str(self.config_db)]
            handle = open(log_path, "a", buffering=1, encoding="utf-8", errors="replace")
            handle.write(
                f"\n=== {datetime.now().isoformat(timespec='seconds')} "
                f"starting {' '.join(argv[1:])} ===\n"
            )
            process = subprocess.Popen(
                argv, stdout=handle, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                cwd=str(Path(__file__).resolve().parent.parent), env=_child_env(),
                **detached_popen_kwargs(),
            )
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO processes (slot, pid, role, started, log) "
                    "VALUES (?, ?, 'sync', ?, ?) "
                    "ON CONFLICT(slot) DO UPDATE SET pid=excluded.pid, "
                    "  started=excluded.started, log=excluded.log",
                    (SYNC_SLOT, process.pid,
                     datetime.now().isoformat(timespec="seconds"), str(log_path)),
                )

        time.sleep(1.0)
        if not alive(process.pid):
            self._forget(SYNC_SLOT)
            return {"started": False, "error": "the sync agent exited immediately",
                    "tail": self.tail(SYNC_SLOT)}
        return {"started": True, "pid": process.pid, "log": str(log_path)}

    def stop_sync(self) -> dict:
        return self.stop(SYNC_SLOT)

    def sync_status(self) -> dict:
        return self.status(SYNC_SLOT)

    def sync_tail(self, lines: int = 25) -> str:
        return self.tail(SYNC_SLOT, lines)

    def halt(self, slot: str) -> dict:
        """Stop a service but remember it was running, so resume() brings it back.

        stop() is a person pressing Stop: the row goes, the camera stays off.
        This is the edge server itself going down -- services.msc Stop or
        Restart, Windows shutting down -- when the site still wants the camera
        on, so the row stays and the next console start resumes it.
        """
        self._exited.pop(slot, None)
        row = self._record(slot)
        if row is None or not alive(row["pid"]):
            return {"stopped": False, "error": "not running"}
        terminate_tree(row["pid"], STOP_GRACE_SECONDS)
        return {"stopped": True, "pid": row["pid"]}

    def stop(self, slot: str) -> dict:
        self._manual_stopped.add(slot)
        self._exited.pop(slot, None)
        row = self._record(slot)
        if row is None or not alive(row["pid"]):
            self._forget(slot)
            return {"stopped": False, "error": "not running"}
        pid = row["pid"]
        # SIGTERM to the session then SIGKILL on POSIX; taskkill /T on Windows.
        terminate_tree(pid, STOP_GRACE_SECONDS)
        self._forget(slot)
        return {"stopped": True, "pid": pid}

    def restart(self, slot: str, role: str = "face", body_reid: bool = False) -> dict:
        """Restart only the named camera slot without disturbing other cameras."""
        if self.status(slot).get("running"):
            self.stop(slot)
            time.sleep(0.3)
        return self.start(slot, role=role, body_reid=body_reid)

    def start_test_video(self, slot: str, video_path: str, config_json_path: str) -> dict:
        """Launch isolated Test Mode worker against a recorded video file without affecting production cameras."""
        with self._lock:
            if self.status(slot).get("running"):
                self.stop(slot)
                time.sleep(0.3)
            self._exited.pop(slot, None)
            log_path = self.log_dir / f"{slot}.log"
            stream_port = free_port(STREAM_PORT_BASE + 20)
            argv = [
                venv_python(), "-u", "-m", "src.unified_worker",
                "--camera", slot,
                "--source", str(video_path),
                "--config-db", str(self.config_db),
                "--events-db", str(self.events_db),
                "--belt-db", str(self.belt_db),
                "--config-json", str(config_json_path),
                "--test-mode",
                "--stream", "--stream-host", "127.0.0.1", "--stream-port", str(stream_port),
            ]
            handle = open(log_path, "a", buffering=1, encoding="utf-8", errors="replace")
            handle.write(f"\n=== {datetime.now().isoformat(timespec='seconds')} starting {' '.join(argv[1:])} ===\n")
            process = subprocess.Popen(
                argv,
                stdout=handle,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=str(Path(__file__).resolve().parent.parent),
                env=_child_env(),
                **detached_popen_kwargs(),
            )
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO processes (slot, pid, role, started, log, stream_port) "
                    "VALUES (?, ?, 'test', ?, ?, ?) "
                    "ON CONFLICT(slot) DO UPDATE SET pid=excluded.pid, role='test', "
                    "  started=excluded.started, log=excluded.log, stream_port=excluded.stream_port",
                    (slot, process.pid, datetime.now().isoformat(timespec="seconds"), str(log_path), stream_port),
                )
        time.sleep(1.2)
        if not alive(process.pid):
            self._forget(slot)
            return {"started": False, "error": "Test video worker exited immediately", "tail": self.tail(slot)}
        return {"started": True, "pid": process.pid, "log": str(log_path), "stream_port": stream_port}

    def check_resource_budget(self, candidate_slot: str | None = None) -> str | None:
        """Warn when too many concurrent heavy ONNX camera workers are active on CPU-only hardware."""
        import os
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT slot, pid FROM processes WHERE slot != ?", (SYNC_SLOT,)
            ).fetchall()
        active_slots = [r["slot"] for r in rows if alive(r["pid"]) and r["slot"] != candidate_slot]
        cpu_count = os.cpu_count() or 4
        if len(active_slots) >= 2:
            return (
                f"Hardware load warning: {len(active_slots)} other camera pipeline(s) ({', '.join(active_slots)}) "
                f"are already active on {cpu_count} CPU threads. Running 3+ simultaneous neural pipelines may reduce FPS; "
                f"consider setting Frame Stride = 2x or lower resolution (416p/512p)."
            )
        return None
