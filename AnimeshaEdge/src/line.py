"""Place the counting line by clicking on the picture.

    ./start.sh line --source rtsp://user:pass@192.168.1.45:554/stream1
    ./start.sh line --source doorway.mp4 --line 0.5,0,0.5,1   # start from an existing one

Click two points, walk someone through, press `s`. It prints the `--line`
flag to paste into `./start.sh count`. It writes nothing and counts nothing.

**Why this exists rather than a note in the README.** The line is configured
as four fractions of the frame, which is the right thing to store -- it
survives a resolution change -- and a hopeless thing to arrive at by
arithmetic. Getting it wrong is not loud: the count is simply too low, or too
high, forever.

**The thing worth understanding before clicking.** Counting measures a signed
distance to the *infinite* line through your two points, not to the segment
you drew. Two consequences, and they surprise people in opposite directions:

  * Sliding both endpoints along the line, or making the segment shorter,
    changes nothing at all. The drawn segment is a sight-line for you; only
    the line's *position across the traffic* and its *angle* are arithmetic.
  * A short segment neatly spanning the doorway still counts someone walking
    past ten metres behind it, because they are still on the far side of the
    infinite line. That is what `--roi` is for: it stops the detector looking
    outside a box, which is the only thing that actually bounds the count.

**Put the line where the feet go, not where the door is.** The count measures
a track's anchor point, which with the default `--anchor feet` is the
bottom-centre of the body box -- a point that travels across the *floor*. A
line drawn across the door frame or the wall above it sits in a different
plane, and under perspective the floor threshold is somewhere else in the
image entirely. So draw along the tiles, along the physical threshold as it
appears underfoot. The preview marks each detected person's anchor with a dot
for exactly this reason: put the line where those dots cross it.
"""

from __future__ import annotations

import argparse
import sys

import cv2
import numpy as np

from .camera import CameraError, ResilientCapture, mask_credentials
from .crossing import DEFAULT_BAND_FRACTION, CountingLine
from .detect import DEFAULT_INPUT_SIZE, PersonDetector
from .draw import draw_counting_line, draw_footer, draw_hud

KEY_ESC = 27
BAND_STEP = 0.005
DOT = (0, 255, 255)
HANDLE = (255, 255, 255)


def parse_line(text: str) -> tuple[tuple[float, float], tuple[float, float]]:
    try:
        x1, y1, x2, y2 = (float(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"--line wants four comma-separated fractions, got {text!r}"
        ) from None
    return (x1, y1), (x2, y2)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Click two points to place the counting line.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--source", required=True)
    parser.add_argument("--line", type=parse_line, default="0.5,0,0.5,1",
                        help="Line to start from, as x1,y1,x2,y2 in frame fractions")
    parser.add_argument("--band", type=float, default=DEFAULT_BAND_FRACTION)
    parser.add_argument("--flip", action="store_true")
    parser.add_argument("--anchor", choices=("feet", "centroid"), default="feet",
                        help="Anchor to mark on each person -- match what you will count with")
    parser.add_argument("--no-detect", action="store_true",
                        help="Skip the person detector. Faster, but you lose the "
                             "anchor dots, which are the point of this tool")
    parser.add_argument("--input-size", type=int, default=DEFAULT_INPUT_SIZE)
    parser.add_argument("--models-dir", default="models")
    parser.add_argument("--rtsp-transport", default="tcp", choices=("tcp", "udp"))
    parser.add_argument("--tls-verify", action="store_true")
    return parser.parse_args()


class _Placement:
    """The line being edited, plus the click state that builds it."""

    def __init__(self, p1, p2, band: float, flip: bool) -> None:
        self.p1, self.p2 = p1, p2
        self.band = band
        self.flip = flip
        self.pending: tuple[float, float] | None = None  # first click of a new pair
        self.hover: tuple[float, float] | None = None

    def on_mouse(self, event, x, y, flags, frame_shape) -> None:
        height, width = frame_shape[0], frame_shape[1]
        point = (x / width, y / height)
        if event == cv2.EVENT_MOUSEMOVE:
            self.hover = point
        elif event == cv2.EVENT_LBUTTONDOWN:
            if self.pending is None:
                self.pending = point
            else:
                # Two identical points define no line, and the geometry raises
                # on it. Treat a double-click as "start over" rather than
                # letting it through to a traceback several steps later.
                if point != self.pending:
                    self.p1, self.p2 = self.pending, point
                self.pending = None

    @property
    def flag(self) -> str:
        (x1, y1), (x2, y2) = self.p1, self.p2
        text = f"--line {x1:.3f},{y1:.3f},{x2:.3f},{y2:.3f}"
        if abs(self.band - DEFAULT_BAND_FRACTION) > 1e-9:
            text += f" --band {self.band:.3f}"
        if self.flip:
            text += " --flip"
        return text


def _anchor_of(box: tuple[int, int, int, int], anchor: str) -> tuple[int, int]:
    x, y, w, h = box
    return (int(x + w / 2), int(y + h) if anchor == "feet" else int(y + h / 2))


def main() -> int:
    args = parse_args()
    if isinstance(args.line, str):
        args.line = parse_line(args.line)

    detector = None
    if not args.no_detect:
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

    place = _Placement(args.line[0], args.line[1], args.band, args.flip)

    print(f"Source : {mask_credentials(args.source)}")
    print("\nClick two points to draw the line -- along the floor, where feet cross.")
    print("  f  swap which side is IN        [ ]  narrower / wider band")
    print("  r  back to the starting line    s    print the flag and quit")
    print("  q  quit without printing\n")

    window = "Place the counting line"
    cv2.namedWindow(window, cv2.WINDOW_AUTOSIZE)
    shape_holder: list = [None]
    cv2.setMouseCallback(
        window,
        lambda e, x, y, f, _: (
            place.on_mouse(e, x, y, f, shape_holder[0]) if shape_holder[0] else None
        ),
    )

    saved = False
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                # A still image or a short clip is a perfectly reasonable thing
                # to aim this at, so ending the file is not an error -- hold the
                # last frame and keep the editor usable.
                if shape_holder[0] is None:
                    print("Could not read a frame from that source.", file=sys.stderr)
                    return 1
                frame = last.copy()
            else:
                last = frame.copy()
            shape_holder[0] = frame.shape

            if detector is not None:
                for detection in detector.detect(frame):
                    x, y, w, h = detection.box
                    cv2.rectangle(frame, (x, y), (x + w, y + h), (120, 120, 120), 1)
                    cv2.circle(frame, _anchor_of(detection.box, args.anchor), 6, DOT, -1)

            line = CountingLine(place.p1, place.p2, band=place.band, flip=place.flip)
            draw_counting_line(frame, line)

            height, width = frame.shape[:2]
            for point in (place.p1, place.p2):
                cv2.circle(frame, (int(point[0] * width), int(point[1] * height)),
                           5, HANDLE, 2)
            if place.pending is not None:
                start = (int(place.pending[0] * width), int(place.pending[1] * height))
                cv2.circle(frame, start, 6, HANDLE, -1)
                if place.hover is not None:
                    end = (int(place.hover[0] * width), int(place.hover[1] * height))
                    cv2.line(frame, start, end, HANDLE, 1)

            draw_hud(frame, [
                place.flag,
                f"anchor {args.anchor} -- put the line where the yellow dots cross",
                "click, click = new line    f flip    [ ] band    r reset    s save",
            ])
            draw_footer(frame, "s print the flag and quit  /  q quit")

            cv2.imshow(window, frame)
            key = cv2.waitKey(1) & 0xFF
            if key in (KEY_ESC, ord("q")):
                break
            if key == ord("s"):
                saved = True
                break
            if key == ord("f"):
                place.flip = not place.flip
            elif key == ord("r"):
                place.p1, place.p2 = args.line
                place.band, place.flip = args.band, args.flip
                place.pending = None
            elif key == ord("["):
                place.band = max(0.005, place.band - BAND_STEP)
            elif key == ord("]"):
                place.band = min(0.495, place.band + BAND_STEP)
    except KeyboardInterrupt:
        pass
    finally:
        capture.release()
        cv2.destroyAllWindows()

    if not saved:
        print("\nNothing saved.")
        return 0

    print(f"\n  {place.flag}\n")
    print("Count with it:")
    print(f"  ./start.sh count --source '{mask_credentials(args.source)}' {place.flag}")
    print("\nThe geometry uses the infinite line through those two points, not the")
    print("segment you drew -- so anyone on the far side counts, however far off to")
    print("the side they are. Add --roi x,y,w,h to bound what the detector looks at.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
