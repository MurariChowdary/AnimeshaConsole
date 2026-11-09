"""Wait until the camera sees the belt running, then exit -- the gate belt_site.sh starts behind.

    python -m src.belt_watch --source rtsp://...           # exits 0 once the belt runs
    python -m src.belt_watch --source belt.mp4 --timeout 0  # a clip: does it ever run?

**"Running" is the bright stand-in's own belt test** (BrightItemDetector.learn
in item_groups.py), not a new one: a region of the picture, at least 2% of it,
whose optical flow keeps pointing the same way for ~150 frames. On both belt
clips that region is the belt at coherence 0.98-0.99; shake, flicker and people
moving about score 0.34-0.46. So a still belt, an empty godown and a worker
walking about do not open the gate; the belt moving, loaded or not, does.

**Two windows in a row, the same way.** One window can be fooled by a worker
carrying a sack straight across the picture for five seconds. The belt keeps
going, and keeps going the same way, so the gate opens only when CONFIRM
consecutive windows each find it and their directions agree.

It opens its own connection to the camera and closes it on exit; it counts and
records nothing.
"""

from __future__ import annotations

import argparse
import sys
import time

import cv2
import numpy as np

from .camera import CameraError, ResilientCapture, mask_credentials
from .count_stage import parse_line
from .crossing import CountingLine
from .draw import draw_counting_line
from .item_groups import BrightItemDetector

DEFAULT_CONFIRM = 2
# Directions of two windows, as the cosine between them, at or above which they
# are the same belt running the same way.
SAME_WAY_MIN = 0.8
# Exit codes, so the caller can tell "never ran" from "could not look".
RUNNING, NOT_RUNNING, NO_CAMERA = 0, 1, 2
# At most this long without a word while waiting.
HEARTBEAT_SECONDS = 30
PREVIEW_WIDTH = 960
WINDOW = "Belt watch"


def _preview(line: CountingLine | None = None):
    """The waiting picture, with the counting line on it. Returns False on q.

    The camera shown while waiting is how you check the view and the line
    before the truck starts: the arrow points the way that counts as IN.
    """
    def show(frame, status: str) -> bool:
        height, width = frame.shape[:2]
        if width > PREVIEW_WIDTH:
            frame = cv2.resize(frame, (PREVIEW_WIDTH, round(height * PREVIEW_WIDTH / width)),
                               interpolation=cv2.INTER_AREA)
        else:
            frame = frame.copy()
        if line is not None:
            draw_counting_line(frame, line)
        cv2.putText(frame, status, (12, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4)
        cv2.putText(frame, status, (12, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
        cv2.imshow(WINDOW, frame)
        return (cv2.waitKey(1) & 0xFF) != ord("q")
    return show


def watch(capture, confirm: int = DEFAULT_CONFIRM, timeout: float = 0.0,
          say=print, show=None) -> bool:
    """Read frames until `confirm` windows in a row see the belt run the same way.

    False if the source ends, or `timeout` seconds pass (0: wait for ever).
    `show(frame, status)`, if given, is called with every frame; it returns
    False to give up (the preview window's q).
    """
    started = time.monotonic()
    last_said = started
    found: list[np.ndarray] = []
    learner = BrightItemDetector()
    while True:
        elapsed = time.monotonic() - started
        if timeout and elapsed > timeout:
            say(f"No running belt seen in {timeout:.0f}s.")
            return False
        # A quiet wait looks like a hung camera; say it is still looking.
        if time.monotonic() - last_said >= HEARTBEAT_SECONDS:
            say(f"Still watching -- no running belt yet ({elapsed:.0f}s).")
            last_said = time.monotonic()
        ok, frame = capture.read()
        if ok and show is not None:
            status = (f"Belt moving {len(found)}/{confirm}" if found
                      else f"Waiting for the belt to run  {elapsed:.0f}s")
            if show(frame, status) is False:
                return False
        if not ok:
            learner.stop_learning()
        elif not learner.learn(frame):
            continue
        if learner.ready:
            if found and float(np.dot(found[-1], learner.direction)) < SAME_WAY_MIN:
                found = []                       # moved another way: start the run again
            found.append(learner.direction)
            say(f"Belt moving ({learner.belt_fraction:.0%} of the picture) -- "
                f"{len(found)} of {confirm}.")
            if len(found) >= confirm:
                return True
        else:
            if found:
                say("Belt stopped again -- waiting.")
            found = []
        if not ok:
            return False
        learner = BrightItemDetector()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", required=True, help="an RTSP/HTTP URL or a video file")
    parser.add_argument("--confirm", type=int, default=DEFAULT_CONFIRM,
                        help="windows of ~150 frames in a row that must see the belt run")
    parser.add_argument("--timeout", type=float, default=0.0,
                        help="give up after this many seconds (default: wait for ever)")
    parser.add_argument("--preview", action="store_true",
                        help="show the camera while waiting; q gives up")
    parser.add_argument("--line", type=parse_line, default=None,
                        help="x1,y1,x2,y2 in frame fractions: draw the counting line on the preview")
    parser.add_argument("--flip", action="store_true", help="swap which side is IN")
    args = parser.parse_args(argv)

    try:
        capture = ResilientCapture(args.source)
    except CameraError as error:
        print(error, file=sys.stderr)
        return NO_CAMERA
    print(f"Watching {mask_credentials(args.source)} for the belt to start ...", flush=True)
    try:
        running = watch(capture, confirm=args.confirm, timeout=args.timeout,
                        say=lambda text: print(text, flush=True),
                        show=_preview(CountingLine(*args.line, flip=args.flip) if args.line else None)
                        if args.preview else None)
    except KeyboardInterrupt:
        running = False
    finally:
        capture.release()
        if args.preview:
            cv2.destroyWindow(WINDOW)
            cv2.waitKey(1)
    if running:
        print("The belt is running.")
    return RUNNING if running else NOT_RUNNING


if __name__ == "__main__":
    sys.exit(main())
