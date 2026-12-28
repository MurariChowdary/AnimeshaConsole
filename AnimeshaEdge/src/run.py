"""Run one camera with whichever jobs its flags give it.

    ./start.sh run --camera door --count --visits --track-attendance
    ./start.sh run --camera entrance --count --direction in  --track-attendance
    ./start.sh run --camera exit     --count --direction out --track-attendance
    ./start.sh run --camera billing  --identify --strangers --body-reid --save-faces

A camera's responsibilities are flags, not a choice of program. The same
frames can be counted, named, and written down in any combination, so one
camera can do everything a small store needs, and a store with more cameras
can split the work between them:

    --count             count people crossing the line, IN and OUT (count_stage.py)
      --direction       record only 'in' or only 'out' -- one camera per direction
      --visits          group re-entries by the same person into one visit
    --identify          recognise enrolled people; names go on crossings and sightings
    --strangers         give unrecognised faces an Unknown-NNN id (face_stage.py)
      --body-reid       check body appearance before minting a new id
    --track-attendance  record each enrolled person's arrival and departure per day
    --save-faces        keep face crops as evidence

The older commands are presets of this one, and behave as they always have:
`./start.sh` / `watch` (app.py) is the face job with stranger ids, and
`./start.sh count` (count.py) is the counting job. Each accepts every flag
here, so `./start.sh count --identify --track-attendance` works too.

**What runs, and what it costs.** Each job loads only the models it needs,
and work is shared rather than repeated: when a camera counts *and*
identifies, faces are found, gated and named once per frame by the face job,
and the counting job only credits the named ones to the tracks holding them
(identify.py's credit()). While counting, faces are looked for only on frames
where somebody is being tracked -- an empty doorway costs the person detector
and nothing else.

**Counting never depends on a name.** Entries and exits come from bodies, so
switching identification off changes no count by one; switching it on adds a
name to the crossings a worker's face was seen on. That is what lets the
reports split visitors from workers (see events.py and api.py) without the
count itself ever waiting on a face.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2

from . import count_stage, face_stage
from .attendance import AttendanceLog
from .camera import (
    DEFAULT_RECONNECT_ATTEMPTS,
    DEFAULT_RECONNECT_DELAY,
    DEFAULT_RECONNECT_MAX_DELAY,
    DEFAULT_RTSP_TRANSPORT,
    CameraError,
    ResilientCapture,
    describe,
    mask_credentials,
)
from .count_stage import CountStage, geometry_error
from .draw import draw_footer, draw_hud
from .face_stage import FaceStage
from .onvif_device import (
    DEFAULT_PATH as ONVIF_DEFAULT_PATH,
    DEFAULT_PORT as ONVIF_DEFAULT_PORT,
    DEFAULT_TIMEOUT as ONVIF_DEFAULT_TIMEOUT,
    resolve_camera_id,
)
from .stream import FrameStreamer, lan_ip

KEY_ESC = 27


@dataclass(frozen=True)
class Preset:
    """What a command implies before any flag is read."""

    description: str
    stream_port: int
    # Used only when --camera-id is omitted and the camera has no answer for
    # us either -- see resolve_camera_id() and --no-onvif.
    fallback_id: str
    window: str


PRESETS = {
    "run": Preset(
        "Run one camera with whichever jobs its flags give it: counting, names, "
        "stranger ids, attendance.",
        8778, "store-camera", "Store camera"),
    # app.py -- `./start.sh`, `./start.sh watch`
    "face": Preset("Identify faces from a live camera.", 8778, "ip-camera", "Face Recognition"),
    # count.py -- `./start.sh count`
    "count": Preset("Count people in and out through a doorway.", 8779, "door-overhead",
                    "Footfall"),
}

EXAMPLES = """\
Examples:
  one camera does the whole store:
    ./start.sh run --camera door --count --visits --track-attendance
  one camera per direction:
    ./start.sh run --camera entrance --count --direction in  --track-attendance
    ./start.sh run --camera exit     --count --direction out --track-attendance
  a face camera inside the store:
    ./start.sh run --camera billing --identify --strangers --body-reid --save-faces"""

NOTHING_TO_DO = f"""\
Nothing to do: give this camera at least one job.

  --count               count people crossing the line, IN and OUT
  --identify            recognise enrolled people (workers)
  --strangers           give unrecognised faces an Unknown-NNN id
  --track-attendance    record each enrolled person's arrival and departure

{EXAMPLES}"""


class PlanError(ValueError):
    """A combination of flags that cannot work, with the reason."""


@dataclass
class Plan:
    """The jobs one camera will do, resolved from its flags and its preset."""

    count: bool = False
    direction: str = "both"
    visits: bool = False
    identify: bool = False
    strangers: bool = False
    body_reid: bool = False
    attendance: bool = False
    save_faces: bool = False
    events: bool = True
    # Whether unrecognised faces are written to the event log at all -- see
    # face_stage.py. Only the face preset (and --strangers) does.
    log_unknown: bool = False

    def jobs(self) -> list[str]:
        jobs = []
        if self.count:
            jobs.append({"both": "count IN and OUT", "in": "count IN only",
                         "out": "count OUT only"}[self.direction])
        if self.visits:
            jobs.append("visits")
        if self.identify:
            jobs.append("names")
        if self.strangers:
            jobs.append("stranger ids" + (" + body re-id" if self.body_reid else ""))
        if self.attendance:
            jobs.append("attendance")
        if self.save_faces:
            jobs.append("save faces")
        if not self.events:
            jobs.append("nothing written (--no-events)")
        return jobs


def make_plan(args: argparse.Namespace, preset: str = "run") -> tuple[Plan, list[str]]:
    """Resolve flags into jobs. Returns (plan, notes); raises PlanError.

    `run` is strict: a flag that would do nothing is an error that says why,
    because a camera silently not doing a job it was asked for is the worst
    way to find out. The older presets keep their old, forgiving behaviour
    (e.g. app.py ignoring --body-reid without stranger ids, with a note).
    """
    strict = preset == "run"
    notes: list[str] = []
    errors: list[str] = []

    events = not args.no_events
    count = args.count or preset == "count"
    strangers = (args.strangers or preset == "face") and not args.no_stranger_ids
    attendance = args.track_attendance
    # Telling a worker or a stranger apart needs the enrolled faces either way.
    identify = args.identify or preset == "face" or strangers or attendance
    if strict and identify and not args.identify:
        needs = " and ".join(flag for flag, on in (("--strangers", strangers),
                                                   ("--track-attendance", attendance)) if on)
        notes.append(f"Recognising enrolled people too -- {needs} needs to know who is enrolled.")

    if not count and not identify:
        errors.append(NOTHING_TO_DO)
    if args.visits and not count:
        errors.append("--visits groups crossings into visits, so it needs --count.")
    if args.direction != "both" and not count:
        errors.append("--direction picks which crossings to record, so it needs --count.")
    if attendance and not events:
        errors.append("--track-attendance writes to the database -- drop --no-events.")
    if strangers and not events:
        if strict:
            errors.append("--strangers keeps a register of unrecognised people in the "
                          "database -- drop --no-events.")
        strangers = False
    body_reid = args.body_reid
    if body_reid and not strangers:
        if strict:
            errors.append("--body-reid decides whether an unrecognised face is a new "
                          "stranger, so it needs --strangers. To group re-entries by body "
                          "while counting, use --visits.")
        else:
            notes.append("--body-reid needs the stranger register; ignoring it.")
        body_reid = False
    if args.save_faces and not identify:
        errors.append("--save-faces keeps face crops, so it needs a face job: --identify, "
                      "--strangers or --track-attendance.")
    if errors:
        raise PlanError("\n".join(errors))

    return Plan(
        count=count,
        direction=args.direction,
        visits=args.visits,
        identify=identify,
        strangers=strangers,
        body_reid=body_reid,
        attendance=attendance,
        save_faces=args.save_faces,
        events=events,
        log_unknown=preset == "face" or strangers,
    ), notes


def build_parser(preset: str = "run") -> argparse.ArgumentParser:
    spec = PRESETS[preset]
    parser = argparse.ArgumentParser(
        description=spec.description,
        epilog=EXAMPLES if preset == "run" else None,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    jobs = parser.add_argument_group(
        "What this camera does",
        {"run": "Give at least one of these. Any combination works.",
         "face": "This mode always identifies faces and gives strangers ids; add more.",
         "count": "This mode always counts; add more."}[preset])
    jobs.add_argument("--count", action="store_true",
                      help="count people crossing the line, IN and OUT, from their bodies "
                           "-- no face needed (see the Counting flags below)")
    jobs.add_argument("--visits", "--reid", dest="visits", action="store_true",
                      help="with --count: group a person's re-entries within --dedup-window "
                           "into one visit, by body appearance")
    jobs.add_argument("--identify", action="store_true",
                      help="recognise people enrolled in known_faces/ (workers). Names are "
                           "written on crossings and logged as sightings; unrecognised faces "
                           "are not written anywhere unless --strangers is also given")
    jobs.add_argument("--strangers", action="store_true",
                      help="give each unrecognised face a stable Unknown-NNN id, log it and "
                           "keep one crop -- face-based unique visitors")
    jobs.add_argument("--track-attendance", action="store_true",
                      help="record each enrolled person's first and last sighting and "
                           "crossing per day; read it with ./start.sh attendance")

    camera = parser.add_argument_group("Camera")
    camera.add_argument("--camera",
                        help="a camera configured in the console (./start.sh console) -- "
                             "its address is looked up by MAC at start, so this survives "
                             "the router reassigning it. Replaces --source")
    camera.add_argument("--source",
                        help="an RTSP/RTSPS/RTMP/HTTP URL, a video file -- "
                             "e.g. rtsps://user:pass@192.168.1.45:554/video/live?channel=1 -- "
                             "or (testing only) a local device index like 0 for a laptop webcam")
    camera.add_argument("--camera-id", default=None,
                        help="name recorded against every row this camera writes (default: "
                             "ask the camera over ONVIF for its serial number, falling back "
                             f"to {spec.fallback_id!r} if it doesn't answer -- see --no-onvif)")
    camera.add_argument("--no-onvif", action="store_true",
                        help=f"skip the ONVIF identity lookup and use {spec.fallback_id!r} "
                             "outright (only matters when --camera-id isn't given)")
    camera.add_argument("--onvif-port", type=int, default=ONVIF_DEFAULT_PORT,
                        help=f"ONVIF service port (default {ONVIF_DEFAULT_PORT})")
    camera.add_argument("--onvif-path", default=ONVIF_DEFAULT_PATH,
                        help=f"ONVIF device service path (default {ONVIF_DEFAULT_PATH})")
    camera.add_argument("--onvif-timeout", type=float, default=ONVIF_DEFAULT_TIMEOUT,
                        help=f"seconds to wait for the camera's ONVIF reply "
                             f"(default {ONVIF_DEFAULT_TIMEOUT})")
    camera.add_argument("--reconnect-attempts", type=int, default=DEFAULT_RECONNECT_ATTEMPTS,
                        help=f"for a live camera/stream: retries after a dropped read before "
                             f"giving up (default {DEFAULT_RECONNECT_ATTEMPTS} = retry forever "
                             f"-- pass a positive number to give up after that many failures)")
    camera.add_argument("--reconnect-delay", type=float, default=DEFAULT_RECONNECT_DELAY,
                        help=f"seconds before the first reconnect attempt (default "
                             f"{DEFAULT_RECONNECT_DELAY}); doubles after each consecutive failure")
    camera.add_argument("--reconnect-max-delay", type=float, default=DEFAULT_RECONNECT_MAX_DELAY,
                        help=f"cap on that backoff, in seconds (default {DEFAULT_RECONNECT_MAX_DELAY})")
    camera.add_argument("--rtsp-transport", default=DEFAULT_RTSP_TRANSPORT, choices=["tcp", "udp"],
                        help=f"RTP transport for an RTSP camera (default {DEFAULT_RTSP_TRANSPORT}); "
                             f"udp is routinely dropped by home routers")
    camera.add_argument("--tls-verify", action="store_true",
                        help="verify the camera's TLS certificate on rtsps:// (off by default -- "
                             "a camera on your LAN has a self-signed certificate that cannot validate)")

    output = parser.add_argument_group("Output")
    output.add_argument("--db", default="data/events.db",
                        help="the database every job writes to (default data/events.db)")
    output.add_argument("--no-events", "--no-log", dest="no_events", action="store_true",
                        help="run every job but write nothing to the database")
    output.add_argument("--config-db", default="data/config.db",
                        help="where the console keeps camera and S2T config -- only "
                             "matters with --camera, to resolve that slot")
    output.add_argument("--no-preview", action="store_true",
                        help="run without the OpenCV window, for a background service. The "
                             "q/s/r keys go with it, so pair it with --stream if you still want "
                             "to see the annotated feed")
    output.add_argument("--stream", action="store_true",
                        help="serve the annotated video as an MJPEG stream so another device "
                             "(e.g. your phone) can watch it in a browser -- also how the "
                             "console shows this camera live")
    output.add_argument("--stream-host", default="0.0.0.0",
                        help="bind address for --stream (default 0.0.0.0 -- reachable from your "
                             "whole Wi-Fi network; there is no login on this stream)")
    output.add_argument("--stream-port", type=int, default=spec.stream_port,
                        help=f"port for --stream (default {spec.stream_port})")
    output.add_argument("--stream-quality", type=int, default=80,
                        help="JPEG quality (1-100) for --stream; lower is faster, less bandwidth")
    output.add_argument("--models", "--models-dir", dest="models", default="models")

    count_stage.add_arguments(parser)
    face_stage.add_arguments(parser)
    return parser


# The console's per-camera "Counting line" choice -> (line endpoints, flip).
# CountingLine counts the side its normal points to as "in": for a line drawn
# top-to-bottom that is the right-hand side, for one drawn left-to-right it is
# the top, which is why the two horizontal presets read flipped.
_LINE_PRESETS = {
    "vertical":        (((0.5, 0.0), (0.5, 1.0)), False),   # left -> right is IN
    "vertical_flip":   (((0.5, 0.0), (0.5, 1.0)), True),    # right -> left is IN
    "horizontal":      (((0.0, 0.5), (1.0, 0.5)), True),    # top -> bottom is IN
    "horizontal_flip": (((0.0, 0.5), (1.0, 0.5)), False),   # bottom -> top is IN
}


def _apply_counting_line_preset(args: argparse.Namespace, preset: str | None,
                                drawn: dict | None = None) -> None:
    """Use the camera's configured line unless --line was given on the command line.

    An explicit --line always wins: it is how a site with an angled doorway
    gets exact coordinates from `src.line`. `--line` still being the raw
    default string is how "not given" is told apart (see geometry_error). A
    line drawn on the picture in the console (`drawn`, see
    config_store.parse_line) beats the preset, which is only an orientation.
    An explicit --flip inverts whatever was chosen, so it keeps meaning "the
    other way round" either way. Either only changes the geometry, and
    count_stage derives configVersion from the geometry -- so changing it in
    the console is automatically a new config version for Stock2Track.
    """
    if not hasattr(args, "line"):
        return
    cli_line = getattr(args, "line", None)
    if cli_line not in (None, "0.5,0,0.5,1", ((0.5, 0.0), (0.5, 1.0))):
        return
    if drawn:
        line = (tuple(drawn["p1"]), tuple(drawn["p2"]))
        flip = bool(drawn.get("flip"))
    elif preset in _LINE_PRESETS:
        line, flip = _LINE_PRESETS[preset]
    else:
        return
    args.line = line
    args.flip = flip != bool(getattr(args, "flip", False))


def _resolve_camera(args: argparse.Namespace, fallback_id: str) -> None:
    """Fill in args.source and args.camera_id, the same way every preset always has."""
    if args.camera:
        from .config_store import source_for
        args.source, configured = source_for(args.camera, path=args.config_db)
        if args.camera_id is None:
            args.camera_id = configured.slot
        _apply_counting_line_preset(args, getattr(configured, "counting_line", None),
                                    getattr(configured, "line", None))
        from .camera_info import cache_onvif_info
        onvif = cache_onvif_info(args.source, args.camera, config_db=args.config_db)
        if onvif["available"]:
            print(f"ONVIF: {onvif.get('manufacturer') or '?'} {onvif.get('model') or '?'} "
                  f"-- serial {onvif.get('serial_number') or '?'}")
        else:
            print(f"ONVIF: not available ({onvif.get('error')})")
    elif not args.source:
        raise SystemExit("Pass --source, or --camera to use one configured in the console.")

    if args.camera_id is None:
        if args.no_onvif:
            args.camera_id = fallback_id
        else:
            args.camera_id, device_info = resolve_camera_id(
                args.source, fallback_id,
                port=args.onvif_port, path=args.onvif_path, timeout=args.onvif_timeout,
            )
            if device_info is not None:
                print(f"ONVIF: {device_info.manufacturer} {device_info.model} "
                      f"(serial {device_info.serial_number or 'n/a'}) "
                      f"-> camera id {args.camera_id!r}")
            else:
                print(f"ONVIF: no reply -- using camera id {args.camera_id!r}")


def main(argv: list[str] | None = None, preset: str = "run") -> int:
    spec = PRESETS[preset]
    args = build_parser(preset).parse_args(argv)
    try:
        plan, notes = make_plan(args, preset)
    except PlanError as error:
        print(error, file=sys.stderr)
        return 2
    for note in notes:
        print(note)

    # Validate the line before opening a camera -- see geometry_error().
    if plan.count:
        problem = geometry_error(args)
        if problem:
            print(problem, file=sys.stderr)
            return 1

    _resolve_camera(args, spec.fallback_id)
    camera_id = args.camera_id

    attendance = AttendanceLog(args.db) if plan.attendance else None
    counting = faces = None
    try:
        if plan.count:
            counting = CountStage(
                args, camera_id, identify=plan.identify, visits=plan.visits,
                attendance=attendance, log_crossings=plan.events,
            )
        if plan.identify:
            faces = FaceStage(
                args, camera_id,
                events=plan.events,
                strangers=plan.strangers,
                log_unknown=plan.log_unknown,
                body_reid=plan.body_reid,
                attendance=attendance,
                person_detector=counting.detector if counting is not None else None,
            )
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        return 1

    try:
        from .config_store import build_camera_recovery_hooks
        hooks = build_camera_recovery_hooks(args.camera, config_db=args.config_db) if getattr(args, "camera", None) else None
        capture = ResilientCapture(
            args.source,
            max_attempts=args.reconnect_attempts,
            delay_seconds=args.reconnect_delay,
            max_delay_seconds=args.reconnect_max_delay,
            rtsp_transport=args.rtsp_transport,
            tls_verify=args.tls_verify,
            source_resolver=hooks["source_resolver"] if hooks else None,
            on_reconnect=hooks["on_reconnect"] if hooks else None,
            on_failure=hooks["on_failure"] if hooks else None,
            allow_initial_offline=bool(hooks),
        )
    except CameraError as error:
        print(error, file=sys.stderr)
        return 1

    print(f"\nSource: {mask_credentials(args.source)}  ({describe(capture.raw) if capture.raw else 'offline — waiting for recovery'})")
    print(f"Camera id: {camera_id}")
    print(f"Jobs:   {', '.join(plan.jobs())}")
    if counting is not None:
        for line in counting.banner():
            print(line)
    if faces is not None:
        for line in faces.banner():
            print(line)
    if attendance is not None:
        print(f"Attendance:      on -- arrivals and departures of enrolled people, "
              f"./start.sh attendance to read them")

    streamer = None
    if args.stream:
        streamer = FrameStreamer(args.stream_host, args.stream_port, args.stream_quality)
        print(f"Live preview: http://127.0.0.1:{args.stream_port}/")
        if args.stream_host == "0.0.0.0":
            ip = lan_ip()
            if ip:
                print(f"On your phone (same Wi-Fi): http://{ip}:{args.stream_port}/")
            print("No login on this stream -- anyone on your Wi-Fi can watch it.")

    keys = "q / ESC quit    s snapshot" + ("    r reload known faces" if faces is not None else "")
    print(f"\n  {keys}\n")

    window = f"{spec.window} - {camera_id}"
    if not args.no_preview:
        cv2.namedWindow(window, cv2.WINDOW_AUTOSIZE)
    loop_times: deque[float] = deque(maxlen=30)
    frames = 0

    try:
        while True:
            loop_start = time.perf_counter()
            ok, frame = capture.read()
            if not ok:
                print("End of stream." if not capture.is_live
                      else "Stream unreachable -- giving up.")
                break
            frames += 1
            now = time.time()

            tracks = counting.track(frame, now) if counting is not None else None
            # While counting, a face is only worth looking for when somebody is
            # being tracked: a face with no body around it belongs to nobody the
            # count has seen, and an empty doorway then costs the person
            # detector alone instead of both detectors.
            face_frame = None
            if faces is not None and (counting is None or tracks):
                face_frame = faces.process(frame, loop_start)
            if counting is not None:
                counting.cross(frame.shape, now,
                               faces=face_frame.faces if face_frame is not None else None)
            if faces is not None:
                faces.housekeep(loop_start)
            loop_times.append(time.perf_counter() - loop_start)

            # Drawn when there is somewhere for the picture to go: the local
            # window, or a stream someone is currently watching. Headless with
            # nobody looking, this whole block is skipped.
            if args.no_preview and not (streamer is not None and streamer.watched):
                continue
            raw_frame = frame.copy() if (streamer is not None and streamer.watched) else None
            fps = len(loop_times) / sum(loop_times) if loop_times else 0.0
            lines: list[str] = []
            if counting is not None:
                counting.draw(frame)
                lines += counting.hud_lines(fps)
            if faces is not None:
                faces.draw(frame, face_frame)
                lines += faces.hud_lines(fps, len(face_frame.faces) if face_frame else 0)
            draw_hud(frame, lines)
            # Those keys only exist when there is a window to press them in.
            # Headless, this frame's only audience is the console's Live tab,
            # where naming keyboard shortcuts would be actively misleading.
            if not args.no_preview:
                draw_footer(frame, keys)
            if streamer is not None:
                streamer.update(frame, raw=raw_frame)
            if args.no_preview:
                # No window means no waitKey, which is also the only thing that
                # pumps OpenCV's event loop -- so there is nothing to poll and
                # the loop just runs. Stopping is SIGTERM's job here.
                continue

            cv2.imshow(window, frame)
            key = cv2.waitKey(1) & 0xFF
            if key in (KEY_ESC, ord("q")):
                break
            if key == ord("s"):
                snapshots = Path("data/snapshots")
                snapshots.mkdir(parents=True, exist_ok=True)
                path = snapshots / f"{datetime.now():%Y%m%d-%H%M%S}.jpg"
                from . import evidence
                evidence.imwrite(str(path), frame)
                print(f"  snapshot -> {path}")
            if key == ord("r") and faces is not None:
                faces.reload_gallery()
            # The window's close button should end the run, not leave it headless.
            if cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
                break
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        capture.release()
        if streamer is not None:
            streamer.close()
        if not args.no_preview:
            cv2.destroyAllWindows()
        if attendance is not None:
            attendance.close()
        if faces is not None:
            faces.summary()
            faces.close()
        if counting is not None:
            print(f"\n{frames} frames")
            counting.summary()
            counting.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
