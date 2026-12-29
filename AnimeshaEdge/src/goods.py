"""Count what comes off the conveyor belt into the godown, by type.

    ./start.sh goods --source rtsp://... --delivery INV-1042 --expected white=40,red=25
    ./start.sh goods --source belt.mp4 --line 0.5,0,0.5,1 --no-preview
    ./start.sh deliveries                      # what was counted, against what was expected

    Camera -> goods detect -> track -> line crossing -> sacks received, by type

One camera over the belt, one line across it. Every sack that crosses is counted
once, given a type (its colour, or the class a trained detector names it), and
written against a *delivery* -- the consignment being unloaded. At the end it is
set against `--expected`, so a short delivery shows as SHORT while the truck is
still at the door.

This is its own program rather than a flag on run.py, deliberately. A belt camera
has its own line, its own detector and its own table, and run.py's counting flags
(--line, --band, --anchor) belong to the *door* job: put both on one camera and
they would share a line that is right for neither. A camera that watches a belt
does only this.

**It needs a trained detector.** See goods_detect.py and GOODS.md; without
`models/goods_yolox.onnx` this stops at start and says so.

**For a video file, time is the video's own.** Frames are stamped with
`frame / fps` rather than the wall clock, because a file is processed faster or
slower than it was filmed and the tracker's speed estimates -- pixels per second
-- would otherwise be those of the computer, not the belt.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import cv2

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
from .count_stage import geometry_error, parse_line, parse_roi
from .crossing import DEFAULT_BAND_FRACTION, DEFAULT_MIN_HITS, DEFAULT_MIN_SIDE_DWELL, CountingLine
from .detect import DEFAULT_CONF_FLOOR, DEFAULT_INPUT_SIZE
from .draw import draw_footer, draw_hud
from .goods_detect import CLASSES_FILE, MODEL_FILE, GoodsDetector
from .goods_log import GoodsLog, parse_expected
from .goods_stage import TYPE_BY, GoodsStage
from .stream import FrameStreamer

KEY_ESC = 27
WINDOW = "Goods belt"
DEFAULT_CAMERA_ID = "belt-1"
DEFAULT_STREAM_PORT = 8780
DEFAULT_EVIDENCE_DIR = "data/goods"


def _expected(text: str) -> dict[str, int]:
    try:
        return parse_expected(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Count sacks and cartons coming off a conveyor belt, by type.",
        epilog="Example:\n  ./start.sh goods --source rtsp://user:pw@192.168.1.60/stream1 "
               "--delivery INV-1042 --expected white=40,red=25",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--source", required=True,
                        help="an RTSP/RTSPS/HTTP URL or a video file")
    parser.add_argument("--camera-id", default=DEFAULT_CAMERA_ID,
                        help=f"name recorded against every count (default {DEFAULT_CAMERA_ID})")

    delivery = parser.add_argument_group(
        "Delivery", "What is being unloaded. Counts are written against it.")
    delivery.add_argument("--delivery", default=None,
                          help="reference for this delivery -- an invoice or challan number. "
                               "Starting the same reference on the same camera again resumes "
                               "it. Default: one named by the date and time")
    delivery.add_argument("--expected", type=_expected, default=None,
                          help="what the invoice says, e.g. white=40,red=25; the summary "
                               "marks each type ok, SHORT or OVER against it")

    belt = parser.add_argument_group(
        "Belt", "Where the line is and how a crossing is decided. See src/crossing.py.")
    belt.add_argument("--line", type=parse_line, default="0.5,0,0.5,1",
                      help="counting line as x1,y1,x2,y2 in frame fractions, across the "
                           "belt (default 0.5,0,0.5,1; place it with ./start.sh line)")
    belt.add_argument("--band", type=float, default=DEFAULT_BAND_FRACTION,
                      help=f"hysteresis half-width, as a fraction of frame width "
                           f"(default {DEFAULT_BAND_FRACTION})")
    belt.add_argument("--flip", action="store_true",
                      help="swap which side of the line is 'received' -- the preview draws "
                           "an arrow labelled IN; it should point the way the belt carries")
    belt.add_argument("--anchor", choices=("centroid", "feet"), default="centroid",
                      help="point on the box measured against the line; 'centroid' suits a "
                           "camera looking down at the belt (default)")
    belt.add_argument("--roi", type=parse_roi, default=None,
                      help="restrict detection to x,y,w,h (fractions) -- to leave out a "
                           "second belt or a worker's station")
    belt.add_argument("--min-hits", type=int, default=DEFAULT_MIN_HITS,
                      help=f"observations before a sack's crossing is trusted "
                           f"(default {DEFAULT_MIN_HITS})")
    belt.add_argument("--min-side-dwell", type=int, default=DEFAULT_MIN_SIDE_DWELL,
                      help=f"consecutive observations before a side is committed "
                           f"(default {DEFAULT_MIN_SIDE_DWELL})")

    detector = parser.add_argument_group(
        "Detector", "A YOLOX trained on your own stock -- see GOODS.md.")
    detector.add_argument("--models", "--models-dir", dest="models", default="models")
    detector.add_argument("--model", default=MODEL_FILE,
                          help=f"model file inside --models (default {MODEL_FILE})")
    detector.add_argument("--classes", default=CLASSES_FILE,
                          help=f"class list inside --models, one name per line "
                               f"(default {CLASSES_FILE})")
    detector.add_argument("--input-size", type=int, default=DEFAULT_INPUT_SIZE,
                          help=f"must match the size the model was exported with "
                               f"(default {DEFAULT_INPUT_SIZE})")
    detector.add_argument("--conf", type=float, default=DEFAULT_CONF_FLOOR,
                          help=f"weakest detection kept (default {DEFAULT_CONF_FLOOR}; the "
                               f"tracker wants the weak ones too)")
    detector.add_argument("--type-by", choices=TYPE_BY, default="colour",
                          help="what names a sack: 'colour' of its box, voted over its transit, "
                               "or the 'class' the detector gave it (default colour)")

    output = parser.add_argument_group("Output")
    output.add_argument("--db", default="data/events.db")
    output.add_argument("--no-events", "--no-log", dest="no_events", action="store_true",
                        help="count and show, but write nothing to the database or disk")
    output.add_argument("--evidence-dir", default=DEFAULT_EVIDENCE_DIR,
                        help=f"where one picture per counted sack is kept "
                             f"(default {DEFAULT_EVIDENCE_DIR}/<delivery>)")
    output.add_argument("--no-preview", action="store_true",
                        help="run without the OpenCV window, for a background service")
    output.add_argument("--stream", action="store_true",
                        help="serve the annotated video as MJPEG, to watch in a browser")
    output.add_argument("--stream-host", default="127.0.0.1",
                        help="bind address for --stream (default 127.0.0.1; there is no "
                             "login, so widen it knowingly)")
    output.add_argument("--stream-port", type=int, default=DEFAULT_STREAM_PORT)
    output.add_argument("--reconnect-attempts", type=int, default=DEFAULT_RECONNECT_ATTEMPTS)
    output.add_argument("--reconnect-delay", type=float, default=DEFAULT_RECONNECT_DELAY)
    output.add_argument("--reconnect-max-delay", type=float, default=DEFAULT_RECONNECT_MAX_DELAY)
    output.add_argument("--rtsp-transport", default=DEFAULT_RTSP_TRANSPORT, choices=["tcp", "udp"])
    return parser


def main(argv: list[str] | None = None, detector=None) -> int:
    """Run the belt counter. `detector` replaces the trained model, for tests."""
    args = build_parser().parse_args(argv)

    problem = geometry_error(args)
    if problem:
        print(problem, file=sys.stderr)
        return 1

    try:
        if detector is None:
            detector = GoodsDetector(
                args.models, model_file=args.model, classes_file=args.classes,
                conf_floor=args.conf, input_size=args.input_size)
    except (FileNotFoundError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1

    ref = args.delivery or f"auto-{datetime.now():%Y%m%d-%H%M%S}"
    log = delivery_id = None
    resumed = False
    if not args.no_events:
        log = GoodsLog(args.db)
        delivery_id, resumed = log.start_delivery(ref, args.camera_id, args.expected)
    expected = args.expected
    if expected is None and log is not None:
        expected = log.expected(delivery_id)  # a resumed delivery keeps what it was told

    evidence = (Path(args.evidence_dir) / ref) if not args.no_events else None
    stage = GoodsStage(
        detector,
        CountingLine(*args.line, band=args.band, flip=args.flip),
        args.camera_id,
        log=log,
        delivery_id=delivery_id,
        type_by=args.type_by,
        anchor=args.anchor,
        min_hits=args.min_hits,
        min_side_dwell=args.min_side_dwell,
        roi=args.roi,
        evidence_dir=evidence,
    )
    if resumed:
        # Seed the live totals from what is already written, so the HUD and the
        # summary describe the whole delivery rather than only this run.
        stage.totals = log.totals(delivery_id)

    try:
        capture = ResilientCapture(
            args.source,
            max_attempts=args.reconnect_attempts,
            delay_seconds=args.reconnect_delay,
            max_delay_seconds=args.reconnect_max_delay,
            rtsp_transport=args.rtsp_transport,
        )
    except CameraError as error:
        print(error, file=sys.stderr)
        stage.close()
        return 1

    print(f"\nSource:   {mask_credentials(args.source)}  ({describe(capture.raw)})")
    print(f"Camera:   {args.camera_id}")
    if log is not None:
        counted = sum(t.received + t.returned for t in stage.totals.values())
        print(f"Delivery: {ref}" + (f"  (resuming -- {counted} already counted)" if resumed else ""))
        if expected:
            print("Expected: " + ", ".join(f"{k}={v}" for k, v in expected.items()))
    else:
        print("Delivery: none -- --no-events, nothing is written")
    print(f"Line:     {args.line[0]} -> {args.line[1]}  band {args.band}  "
          f"{'flipped' if args.flip else 'normal'}")
    print(f"Types:    by {args.type_by}\n")

    streamer = None
    if args.stream:
        streamer = FrameStreamer(args.stream_host, args.stream_port, 80)
        print(f"Live preview: http://127.0.0.1:{args.stream_port}/")

    keys = "q / ESC quit    s snapshot"
    if not args.no_preview:
        cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)

    video_fps = capture.raw.get(cv2.CAP_PROP_FPS) or 0.0
    if not capture.is_live and video_fps <= 0:
        video_fps = 30.0
    clock_start = time.time()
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
            now = time.time() if capture.is_live else clock_start + frames / video_fps
            frames += 1

            stage.track(frame, now)
            stage.cross(frame.shape, now)
            loop_times.append(time.perf_counter() - loop_start)

            if args.no_preview and not (streamer is not None and streamer.watched):
                continue
            raw_frame = frame.copy() if (streamer is not None and streamer.watched) else None
            fps = len(loop_times) / sum(loop_times) if loop_times else 0.0
            stage.draw(frame)
            draw_hud(frame, stage.hud_lines(fps, ref if log is not None else None))
            if not args.no_preview:
                draw_footer(frame, keys)
            if streamer is not None:
                streamer.update(frame, raw=raw_frame)
            if args.no_preview:
                continue

            cv2.imshow(WINDOW, frame)
            key = cv2.waitKey(1) & 0xFF
            if key in (KEY_ESC, ord("q")):
                break
            if key == ord("s"):
                snapshots = Path("data/snapshots")
                snapshots.mkdir(parents=True, exist_ok=True)
                path = snapshots / f"goods-{datetime.now():%Y%m%d-%H%M%S}.jpg"
                from . import evidence
                evidence.imwrite(str(path), frame)
                print(f"  snapshot -> {path}")
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        capture.release()
        if streamer is not None:
            streamer.close()
        if not args.no_preview:
            cv2.destroyAllWindows()
        print(f"\n{frames} frames" + (f", delivery {ref}" if log is not None else ""))
        stage.summary(expected)
        if log is not None:
            log.end_delivery(delivery_id)
        stage.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
