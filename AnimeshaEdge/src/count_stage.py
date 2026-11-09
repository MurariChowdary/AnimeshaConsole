"""Counting people in and out across a line -- one of the jobs a camera can take on.

    Camera -> person detect -> track -> line crossing -> entries / exits

This is the body of what used to be count.py's frame loop, moved here so that
any camera can count *alongside* its other jobs (see run.py) rather than
counting being a separate program on a separate camera. Nothing about how a
crossing is decided changed in the move.

**No identity is needed to count.** A body crossing a line has a direction by
construction, and needs no face at all -- which is why entries and exits never
depend on whether anybody was recognised. When the camera is also identifying
people, a recognised face inside a track's box is credited to that track (see
identify.py) and the name is written on the crossing row; an anonymous track
counts exactly the same.

**One camera per direction is supported** with `--direction`. A store with a
camera that watches people coming in (and sees their faces) and another that
watches them leaving gives each camera one direction to report:

    --direction in    this camera records entries only
    --direction out   this camera records exits only
    --direction both  (default) one camera records both

Crossings in the other direction are still *seen* -- the state machine needs
them to stay consistent -- but they are not written, so the two cameras never
count the same transit twice. The HUD and the summary say how many were left
to the other camera, so a camera pointed the wrong way is noticed rather than
silently recording nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import time
from collections import deque

from .crossing import (
    DEFAULT_BAND_FRACTION,
    DEFAULT_MIN_HITS,
    DEFAULT_MIN_SIDE_DWELL,
    CountingLine,
    CrossingCounter,
)
from .detect import DEFAULT_INPUT_SIZE, PersonDetector
from .draw import draw_counting_line, draw_track
from .events import CrossingLog
from .identify import TrackIdentifier
from .reid import DEFAULT_REID_THRESHOLD, DEFAULT_WINDOW_MINUTES, BodyEmbedder, VisitRegistry
from .s2t_sync import notify_new_data
from .tracker import MultiObjectTracker

# Below this, association starts failing for an ordinary walking pace -- see
# the measurements in tracker.py. Warn rather than fail: a slow machine still
# counts, just less reliably, and the operator should know which it is.
DETECTION_RATE_FLOOR = 10.0

DIRECTIONS = ("both", "in", "out")


def parse_line(text: str) -> tuple[tuple[float, float], tuple[float, float]]:
    """"x1,y1,x2,y2" as fractions of the frame."""
    try:
        x1, y1, x2, y2 = (float(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"--line wants four comma-separated fractions, got {text!r}"
        ) from None
    return (x1, y1), (x2, y2)


def parse_roi(text: str) -> tuple[float, float, float, float]:
    try:
        x, y, w, h = (float(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"--roi wants x,y,w,h as fractions, got {text!r}"
        ) from None
    return x, y, w, h


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The counting flags. Shared by run.py's every preset, so `count` and `run`
    accept exactly the same spelling of each one."""
    group = parser.add_argument_group(
        "Counting (with --count)",
        "Where the line is and how a crossing is decided. See src/crossing.py.")
    group.add_argument("--direction", choices=DIRECTIONS, default="both",
                       help="which crossings this camera records: 'in' or 'out' when a "
                            "store has one camera per direction, 'both' when one camera "
                            "does the whole door (default both)")
    group.add_argument("--line", type=parse_line, default="0.5,0,0.5,1",
                       help="counting line as x1,y1,x2,y2 in frame fractions "
                            "(default 0.5,0,0.5,1; place it by clicking with ./start.sh line)")
    group.add_argument("--band", type=float, default=DEFAULT_BAND_FRACTION,
                       help=f"hysteresis half-width, as a fraction of frame width "
                            f"(default {DEFAULT_BAND_FRACTION})")
    group.add_argument("--flip", action="store_true",
                       help="swap which side of the line counts as inside")
    group.add_argument("--anchor", choices=("feet", "centroid"), default="feet",
                       help="point on the body the crossing is measured at; 'centroid' "
                            "suits a true overhead mount, 'feet' a tilted one (default feet)")
    group.add_argument("--roi", type=parse_roi, default=None,
                       help="restrict detection to x,y,w,h (fractions). Not a speed "
                            "optimisation -- use it to exclude a window, mirror or poster")
    group.add_argument("--input-size", type=int, default=DEFAULT_INPUT_SIZE,
                       help=f"person detector input resolution; smaller is faster "
                            f"(default {DEFAULT_INPUT_SIZE}; see detect.py)")
    group.add_argument("--min-hits", type=int, default=DEFAULT_MIN_HITS,
                       help=f"observations before a track's crossings are trusted "
                            f"(default {DEFAULT_MIN_HITS})")
    group.add_argument("--min-side-dwell", type=int, default=DEFAULT_MIN_SIDE_DWELL,
                       help=f"consecutive observations before a side is committed "
                            f"(default {DEFAULT_MIN_SIDE_DWELL})")

    visits = parser.add_argument_group(
        "Visits (with --visits)",
        "Groups repeat entries by the same person into one visit, using whole-body "
        "appearance. Never affects entries or exits; see src/reid.py.")
    visits.add_argument("--dedup-window", type=float, default=DEFAULT_WINDOW_MINUTES,
                        help=f"minutes within which a re-entry rejoins the same visit "
                             f"(default {DEFAULT_WINDOW_MINUTES:g})")
    visits.add_argument("--reid-threshold", type=float, default=DEFAULT_REID_THRESHOLD,
                        help=f"cosine similarity at which two bodies are the same person "
                             f"(default {DEFAULT_REID_THRESHOLD})")


def geometry_error(args: argparse.Namespace) -> str | None:
    """Why the line or band cannot work, or None.

    Checked before a camera is opened. Both of these are ordinary config typos,
    and both used to surface as a traceback several seconds into a run -- or,
    worse, as a run that counted nothing and said nothing.
    """
    if isinstance(args.line, str):  # the default never went through the type hook
        args.line = parse_line(args.line)
    (x1, y1), (x2, y2) = args.line
    if (x1, y1) == (x2, y2):
        return ("--line has identical endpoints, so it defines no line. "
                "Give two different points, e.g. --line 0.5,0,0.5,1")
    if not all(0.0 <= v <= 1.0 for v in (x1, y1, x2, y2)):
        return (f"--line {x1},{y1},{x2},{y2} falls outside the frame: these are "
                "fractions of the frame, so every value must be between 0 and 1. "
                "Nothing would ever cross it.")
    if not 0.0 < args.band < 0.5:
        return (f"--band {args.band} is outside (0, 0.5). It is a half-width as a "
                "fraction of frame width; at 0.5 the band fills the frame and no "
                "track could ever establish a side.")
    return None


def config_version_for(args: argparse.Namespace) -> str:
    """A version string that changes the moment the counting geometry does.

    Stock2Track's own integration guide is blunt about this: "change
    configVersion whenever the line or camera angle changes -- otherwise In
    and Out can silently swap and months of comparisons become wrong with
    nothing to show for it." A human remembering to bump a version string by
    hand is exactly the discipline that guide is warning will lapse, so this
    derives one instead: two cameras with identical geometry legitimately
    share a version, which a manually-assigned one would not guarantee.
    """
    return "line-" + hashlib.sha1(
        f"{args.line}|{args.band}|{args.flip}|{args.anchor}".encode()
    ).hexdigest()[:8]


class CountStage:
    """Detect bodies, track them, and record each line crossing once."""

    def __init__(
        self,
        args: argparse.Namespace,
        camera_id: str,
        identify: bool,
        visits: bool,
        attendance=None,
        log_crossings: bool = True,
        detector=None,
    ) -> None:
        self.args = args
        self.camera_id = camera_id
        self.direction = args.direction
        self.attendance = attendance
        self.config_version = config_version_for(args)

        # Injectable so the tests can drive this with scripted detections.
        self.detector = detector or PersonDetector(args.models, input_size=args.input_size)
        self.line = CountingLine(*args.line, band=args.band, flip=args.flip)
        self.tracker = MultiObjectTracker()
        self.counter = CrossingCounter(
            self.line,
            min_hits=args.min_hits,
            min_side_dwell=args.min_side_dwell,
            anchor=args.anchor,
        )
        self.log = CrossingLog(args.db) if log_crossings else None

        # Visits and names are switched off unless asked for. Both cost a model
        # load and per-crossing work, and neither changes a single entry or exit.
        self.embedder = self.visits = None
        if visits:
            self.embedder = BodyEmbedder(args.models)
            self.visits = VisitRegistry(
                args.db, threshold=args.reid_threshold, window_minutes=args.dedup_window
            )
        # Faces are found and named by the face stage; this only credits the
        # named ones to whichever track holds them -- see identify.py.
        self.identifier = TrackIdentifier() if identify else None

        self.detect_times: deque[float] = deque(maxlen=30)
        self.roi_px = None
        # One body crop per live track, kept for visits. The largest the track
        # has offered so far, since a bigger crop carries more of the appearance
        # the embedding depends on -- and embedding once at the crossing rather
        # than every frame is what keeps a 44 ms model affordable.
        self.best_crops: dict = {}
        self.track_visits: dict[int, int] = {}
        self.seen_visits: set[int] = set()
        self.tracks: list = []
        # Crossings this camera saw but leaves to the camera covering the
        # other direction -- see the module docstring.
        self.left_to_other: dict[str, int] = {"in": 0, "out": 0}

    # -- per frame ----------------------------------------------------------

    def track(self, frame, now: float) -> list:
        """Detect people and advance the tracks. Returns the live tracks."""
        if self.args.roi is not None and self.roi_px is None:
            height, width = frame.shape[:2]
            rx, ry, rw, rh = self.args.roi
            self.roi_px = (int(rx * width), int(ry * height), int(rw * width), int(rh * height))

        stage = time.perf_counter()
        detections = self.detector.detect(frame, roi=self.roi_px)
        self.detect_times.append(time.perf_counter() - stage)
        self.tracks = self.tracker.update(detections, now=now)

        if self.embedder is not None:
            for track in self.tracks:
                x1, y1, x2, y2 = (int(v) for v in track.box)
                x1, y1 = max(x1, 0), max(y1, 0)
                crop = frame[y1:y2, x1:x2]
                if crop.size == 0:
                    continue
                held = self.best_crops.get(track.track_id)
                if held is None or crop.size > held.size:
                    self.best_crops[track.track_id] = crop.copy()
        return self.tracks

    def cross(self, frame_shape, now: float, faces=None) -> list:
        """Credit this frame's named faces to tracks, then record crossings.

        Returns the crossings that were recorded (after the direction filter).
        """
        if self.identifier is not None and faces:
            self.identifier.credit(faces, self.tracks)

        recorded = []
        for crossing in self.counter.update(self.tracks, frame_shape, now):
            if self.direction != "both" and crossing.direction != self.direction:
                self.left_to_other[crossing.direction] += 1
                continue
            recorded.append(crossing)

            visit_id = None
            if self.visits is not None:
                # A track keeps the visit it was first assigned: a person
                # going in and back out is one visit with two crossings,
                # not two attempts at recognising the same body.
                visit_id = self.track_visits.get(crossing.track_id)
                if visit_id is None:
                    vector = None
                    crop = self.best_crops.get(crossing.track_id)
                    if crop is not None:
                        vector = self.embedder.embed(crop)
                    if vector is not None:
                        visit_id, is_new, score = self.visits.resolve(vector, self.camera_id)
                        self.track_visits[crossing.track_id] = visit_id
                        self.seen_visits.add(visit_id)
                        if not is_new:
                            print(f"           ... rejoins visit #{visit_id} "
                                  f"(similarity {score:.2f})")

            identity = None
            if self.identifier is not None:
                identity, _ = self.identifier.label_for(crossing.track_id)

            flag = "  [provisional]" if crossing.provisional else ""
            who = f"  {identity}" if identity else ""
            stamp = time.strftime("%H:%M:%S")
            print(f"[{stamp}] track #{crossing.track_id:<4} "
                  f"{crossing.direction.upper():<3}  "
                  f"in={self.counter.entries} out={self.counter.exits} "
                  f"occupancy={self.counter.occupancy}{who}{flag}")
            if self.log is not None:
                self.log.record(
                    crossing.track_id,
                    crossing.direction,
                    camera_id=self.camera_id,
                    provisional=crossing.provisional,
                    visit_id=visit_id,
                    identity=identity,
                    config_version=self.config_version,
                )
                # A fire-and-forget local nudge, not a request to anything
                # -- costs nothing if no sync agent is running, and does
                # not touch the network itself (that's the agent's job,
                # in its own process). See s2t_sync.notify_new_data().
                notify_new_data()
            if identity and self.attendance is not None:
                self.attendance.crossed(identity, crossing.direction, self.camera_id)

        live = {t.track_id for t in self.tracker.tracks}
        for stale in [k for k in self.best_crops if k not in live]:
            del self.best_crops[stale]
        for stale in [k for k in self.track_visits if k not in live]:
            del self.track_visits[stale]
        if self.identifier is not None:
            self.identifier.forget(live)
        return recorded

    # -- display ------------------------------------------------------------

    def draw(self, frame) -> None:
        draw_counting_line(frame, self.line)
        for track in self.tracks:
            draw_track(frame, track, anchor=self.args.anchor)

    def detect_fps(self) -> float:
        if not self.detect_times:
            return 0.0
        return 1.0 / (sum(self.detect_times) / len(self.detect_times))

    def hud_lines(self, loop_fps: float) -> list[str]:
        counter = self.counter
        lines = [
            f"IN {counter.entries}    OUT {counter.exits}    OCCUPANCY {counter.occupancy}",
            f"tracks {len(self.tracks)}   loop {loop_fps:4.1f} fps   "
            f"detect {self.detect_fps():4.1f} fps",
        ]
        if self.direction != "both":
            other = "out" if self.direction == "in" else "in"
            lines.append(f"recording {self.direction.upper()} only -- "
                         f"{self.left_to_other[other]} {other.upper()} left to the other camera")
        if loop_fps and loop_fps < DETECTION_RATE_FLOOR:
            lines.append(f"LOW DETECTION RATE -- association degrades below "
                         f"{DETECTION_RATE_FLOOR:.0f} fps")
        if self.visits is not None:
            lines.append(f"visits {len(self.seen_visits)}   "
                         f"(entries {counter.entries}, "
                         f"{self.args.dedup_window:.0f} min window)")
        if self.identifier is not None:
            lines.append(f"faces {self.identifier.faces_matched}/{self.identifier.faces_seen} "
                         f"matched to enrolled people")
        if counter.provisional:
            lines.append(f"provisional {counter.provisional} "
                         f"({counter.provisional_rate:.0%}) -- check coverage")
        return lines

    def banner(self) -> list[str]:
        args = self.args
        recording = {"both": "entries and exits", "in": "entries only",
                     "out": "exits only"}[self.direction]
        return [
            f"Line       : {args.line[0]} -> {args.line[1]}  band {args.band}  "
            f"{'flipped' if args.flip else 'normal'}",
            f"Anchor     : {args.anchor}",
            f"Recording  : {recording}",
            f"Logging    : {args.db if self.log is not None else 'off'}",
            f"Visits     : "
            f"{f'on, {args.dedup_window:g} min window' if self.visits is not None else 'off'}",
            f"Names      : {'on crossings' if self.identifier is not None else 'off'}",
        ]

    def summary(self) -> None:
        counter = self.counter
        print(f"entries     {counter.entries}")
        print(f"exits       {counter.exits}")
        print(f"occupancy   {counter.occupancy}")
        if self.direction != "both":
            other = "out" if self.direction == "in" else "in"
            print(f"not recorded {self.left_to_other[other]} {other} crossing(s) -- "
                  f"--direction {self.direction} leaves those to the other camera")
        if counter.provisional:
            print(f"provisional {counter.provisional} ({counter.provisional_rate:.0%}) "
                  f"-- tracks first seen inside the band; >5% means the camera sees "
                  f"too little floor either side of the line")
        if self.visits is not None:
            print(f"visits      {len(self.seen_visits)}  "
                  f"({counter.entries - len(self.seen_visits)} entries were re-entries "
                  f"within {self.args.dedup_window:.0f} min)")
        if self.identifier is not None:
            print(f"faces       {self.identifier.faces_matched}/{self.identifier.faces_seen} "
                  f"matched to an enrolled person")

    def close(self) -> None:
        if self.visits is not None:
            self.visits.close()
        if self.log is not None:
            self.log.close()
