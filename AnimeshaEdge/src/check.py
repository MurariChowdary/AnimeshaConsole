"""Will this camera actually count? -- point it at a mount before trusting it.

    ./start.sh check --source rtsp://user:pass@192.168.1.45:554/stream1
    ./start.sh check --source doorway.mp4 --seconds 60

Run this **before** the first real count, and again after anything that changes
what the camera sees. It walks people past the door for a minute and measures
the four things that decide whether the chain works at all, none of which are
visible by looking at the picture:

  1. **Detection rate.** The tracker associates by predicted overlap. Below
     about 10 detections per second a walking person moves further than their
     own body between ticks and tracks shatter -- see tracker.py.
  2. **Detections per transit.** A crossing needs a side established either
     side of the band, so a track that only gets a handful of observations
     cannot commit one. This is the number the coverage table is really about.
  3. **Whether the detector sees anyone at all.** The person detector is COCO
     trained, which is overwhelmingly ground-level photography. **A true
     straight-down mount presents head and shoulders with no vertical body
     axis, no limbs and no face -- close to nothing COCO contains.** If this
     report finds few or no people from a nadir mount, that is the expected
     failure and not a broken install: tilt the camera 15-25 degrees off
     vertical, which restores enough body silhouette to work untuned.
  4. **Whether tracks survive.** Short fragmented tracks mean association is
     failing even when detection is fine.

It writes nothing and counts nothing. It is safe to run against a live camera
mid-trade.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import defaultdict

import numpy as np

from .camera import CameraError, ResilientCapture, mask_credentials
from .detect import DEFAULT_INPUT_SIZE, PersonDetector
from .tracker import MultiObjectTracker

# Below this, association degrades for an ordinary walking pace (tracker.py).
RATE_FLOOR = 10.0
# A crossing needs a committed side each side of the band. Fewer observations
# than this and tracks arrive at the line without an origin.
TRANSIT_FLOOR = 15
# Under this, the mount is very likely pointed straight down at a detector that
# was never trained for it.
DETECTION_FRACTION_FLOOR = 0.15


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Measure whether a camera mount can actually be counted from.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--source", required=True)
    parser.add_argument("--seconds", type=float, default=60.0,
                        help="How long to watch (walk people past during this)")
    parser.add_argument("--input-size", type=int, default=DEFAULT_INPUT_SIZE)
    parser.add_argument("--models-dir", default="models")
    parser.add_argument("--rtsp-transport", default="tcp", choices=("tcp", "udp"))
    parser.add_argument("--tls-verify", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        detector = PersonDetector(args.models_dir, input_size=args.input_size)
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        return 1
    try:
        capture = ResilientCapture(args.source, rtsp_transport=args.rtsp_transport,
                                   tls_verify=args.tls_verify)
    except CameraError as error:
        print(error, file=sys.stderr)
        return 1

    tracker = MultiObjectTracker()
    print(f"Source  : {mask_credentials(args.source)}")
    print(f"Watching for {args.seconds:.0f}s -- walk people through the doorway now.\n")

    started = time.time()
    frames = 0
    frames_with_person = 0
    detect_seconds = 0.0
    scores: list[float] = []
    heights: list[int] = []
    widths: list[int] = []
    per_track: dict[int, int] = defaultdict(int)

    try:
        while time.time() - started < args.seconds:
            ok, frame = capture.read()
            if not ok:
                print("Stream ended." if not capture.is_live else "Stream unreachable.")
                break
            frames += 1

            stage = time.perf_counter()
            detections = detector.detect(frame)
            detect_seconds += time.perf_counter() - stage

            strong = [d for d in detections if d.score >= 0.5]
            if strong:
                frames_with_person += 1
            for d in strong:
                scores.append(d.score)
                widths.append(d.box[2])
                heights.append(d.box[3])

            for track in tracker.update(detections, now=time.time()):
                per_track[track.track_id] += 1
    except KeyboardInterrupt:
        print("\nStopped early.")
    finally:
        capture.release()

    elapsed = time.time() - started
    if not frames:
        print("No frames read at all -- the camera or file is unreadable.", file=sys.stderr)
        return 1

    loop_rate = frames / elapsed
    detect_rate = frames / detect_seconds if detect_seconds else 0.0
    seen_fraction = frames_with_person / frames
    transits = sorted(per_track.values())
    median_transit = int(np.median(transits)) if transits else 0

    print(f"{'frames read':28} {frames}  ({loop_rate:.1f}/s over {elapsed:.0f}s)")
    print(f"{'detector capability':28} {detect_rate:.1f} fps "
          f"({detect_seconds / frames * 1000:.0f} ms/frame)")
    print(f"{'frames containing a person':28} {frames_with_person} ({seen_fraction:.0%})")
    if scores:
        print(f"{'detection confidence':28} median {np.median(scores):.2f}, "
              f"min {min(scores):.2f}")
        print(f"{'person box':28} {int(np.median(widths))} x {int(np.median(heights))} px "
              f"(median)")
    print(f"{'tracks formed':28} {len(per_track)}")
    if transits:
        print(f"{'detections per track':28} median {median_transit}, "
              f"shortest {transits[0]}, longest {transits[-1]}")

    print()
    problems: list[str] = []

    if seen_fraction < DETECTION_FRACTION_FLOOR:
        problems.append(
            f"A person was found in only {seen_fraction:.0%} of frames.\n"
            "   If this camera points straight down, that is the expected result and\n"
            "   not a fault: the detector is COCO-trained and a nadir view shows it\n"
            "   head and shoulders with no vertical body axis. Tilt the camera 15-25\n"
            "   degrees off vertical and run this again. If it is already tilted,\n"
            "   check the lighting and that people actually walked through."
        )
    if loop_rate < RATE_FLOOR:
        problems.append(
            f"Only {loop_rate:.1f} detections per second. Below {RATE_FLOOR:.0f} a\n"
            "   walking person moves further than their own body between ticks and\n"
            "   tracks fragment. Drop --input-size to 320, or use a faster machine."
        )
    if transits and median_transit < TRANSIT_FLOOR:
        problems.append(
            f"Tracks get a median of only {median_transit} detections. A crossing\n"
            f"   needs a settled side either side of the band, which needs ~{TRANSIT_FLOOR}.\n"
            "   The camera sees too little floor: use a wider lens or mount higher."
        )
    if not transits:
        problems.append("No tracks formed at all -- nothing was followed across frames.")

    if problems:
        print("NOT READY\n")
        for i, problem in enumerate(problems, 1):
            print(f" {i}. {problem}\n")
        return 1

    print("LOOKS WORKABLE")
    print(f"  Detection is healthy at {loop_rate:.1f}/s and tracks last a median of")
    print(f"  {median_transit} detections, which is enough to commit a crossing.")
    print("\n  This checks the camera, not the count. Draw the line with --line,")
    print("  then hand-count a busy hour and score it with `./start.sh validate`.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
