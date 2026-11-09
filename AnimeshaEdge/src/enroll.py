"""Register a known face, so the live app has something to match against.

    python -m src.enroll --name "Phani Adiraju" --source rtsps://user:pass@192.168.1.45:554/video/live?channel=1
    python -m src.enroll --name "Alice" --images ~/Pictures/alice1.jpg ~/Pictures/alice2.jpg

Camera mode shows a live preview from an external camera; SPACE grabs the
face currently in frame. Take a few from slightly different angles and
lighting -- matching gets noticeably more reliable with 3-5 samples than
with 1. No local webcam support -- use --images for photos already on disk.

The site console enrols through this same code, without a screen:
    --images ... --json            photos uploaded or taken on a phone
    --source URL --auto --json     the face in front of a camera, captured
                                   hands-free over a few seconds
--json makes the last line of output a JSON report the console reads.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2

from .camera import CameraError, open_capture
from .draw import draw_face, draw_footer, draw_hud
from .gallery import Gallery, next_index, person_dir
from .pipeline import FacePipeline, crop_face

KEY_SPACE, KEY_ENTER, KEY_ESC = 32, 13, 27
CROP_PADDING = 0.4  # keep context around the face so it re-detects cleanly


def save_face_crop(frame, face, directory: Path) -> Path:
    """Write a padded crop of the detected face as the next numbered sample."""
    path = directory / f"{next_index(directory):03d}.jpg"
    cv2.imwrite(str(path), crop_face(frame, face, CROP_PADDING))
    return path


def enroll_from_images(image_paths: list[str], directory: Path, pipeline: FacePipeline,
                       report: list | None = None) -> int:
    saved = 0
    for raw_path in image_paths:
        image = cv2.imread(str(Path(raw_path).expanduser()))
        if image is None:
            print(f"  unreadable, skipped: {raw_path}")
            _note(report, raw_path, False, "not a picture that could be read")
            continue
        face = pipeline.largest(pipeline.detect(image))
        if face is None:
            print(f"  no face found, skipped: {raw_path}")
            _note(report, raw_path, False, "no face found")
            continue
        path = save_face_crop(image, face, directory)
        print(f"  saved {path.name}  <- {Path(raw_path).name}")
        _note(report, raw_path, True, "", path)
        saved += 1
    return saved


def _note(report, source, ok: bool, reason: str, path: Path | None = None) -> None:
    if report is not None:
        report.append({"source": Path(str(source)).name, "ok": ok, "reason": reason,
                       "file": str(path) if path else None})


def enroll_auto(source: str, directory: Path, pipeline: FacePipeline, samples: int,
                seconds: float, report: list) -> int:
    """No screen: keep the clearest face in front of the camera, a few times over.

    For the site console's "capture from a camera": the person stands in
    front of it and turns a little while this takes `samples` shots, at least
    MIN_GAP seconds apart so they differ. A face narrower than MIN_FACE pixels
    is too far away to make a good sample, so it waits for them to step closer.
    """
    MIN_GAP, MIN_FACE = 0.8, 60
    capture = open_capture(source)
    saved, last, too_small = 0, 0.0, False
    deadline = time.monotonic() + seconds
    try:
        while saved < samples and time.monotonic() < deadline:
            ok, frame = capture.read()
            if not ok:
                _note(report, "camera", False, "the camera stopped sending pictures")
                break
            if time.monotonic() - last < MIN_GAP:
                continue
            face = pipeline.largest(pipeline.detect(frame))
            if face is None:
                continue
            if face.box[2] < MIN_FACE:
                too_small = True
                continue
            last = time.monotonic()
            saved += 1
            _note(report, f"shot {saved}", True, "", save_face_crop(frame, face, directory))
    finally:
        capture.release()
    if saved == 0:
        _note(report, "camera", False, "the face was too far from the camera -- stand closer"
              if too_small else "no face was seen in front of the camera")
    return saved


def enroll_from_stream(args, directory: Path, pipeline: FacePipeline) -> int:
    capture = open_capture(args.source)
    window = f"Enroll: {args.name}"
    cv2.namedWindow(window, cv2.WINDOW_AUTOSIZE)
    saved = 0

    print("\n  SPACE  capture a sample")
    print("  ENTER  finish early")
    print("  ESC/q  abort without saving\n")

    try:
        while saved < args.samples:
            ok, frame = capture.read()
            if not ok:
                print("Camera stopped returning frames.")
                break

            face = pipeline.largest(pipeline.detect(frame))
            preview = frame.copy()
            if face is not None:
                # Label it as a detection, not a match -- nothing is being
                # recognised yet, and "<name> 0.99" would imply otherwise.
                face.name = "Face"
                face.similarity = face.score
                draw_face(preview, face)

            draw_hud(
                preview,
                [
                    f"Enrolling: {args.name}",
                    f"Captured:  {saved}/{args.samples}",
                    "Face detected" if face is not None else "No face in frame",
                ],
            )
            draw_footer(preview, "SPACE capture   ENTER finish   ESC abort")
            cv2.imshow(window, preview)

            key = cv2.waitKey(1) & 0xFF
            if key in (KEY_ESC, ord("q")):
                print("Aborted.")
                break
            if key == KEY_ENTER:
                break
            if key == KEY_SPACE:
                if face is None:
                    print("  no face in frame -- not captured")
                    continue
                saved += 1
                print(f"  captured {saved}/{args.samples} -> {save_face_crop(frame, face, directory).name}")
    finally:
        capture.release()
        cv2.destroyAllWindows()

    return saved


def main() -> int:
    parser = argparse.ArgumentParser(description="Add a person to the known-face database.")
    parser.add_argument("--name", required=True, help='person to enroll, e.g. "Phani Adiraju"')
    parser.add_argument("--samples", type=int, default=5, help="camera shots to capture (default 5)")
    parser.add_argument("--images", nargs="+", help="enroll from existing photo files instead of a camera")
    parser.add_argument("--source",
                        help="an RTSP/RTSPS/RTMP/HTTP URL, or a video file, to capture samples from "
                             "-- required unless --images is given. No local webcam support.")
    parser.add_argument("--known-faces", default="known_faces")
    parser.add_argument("--models", default="models")
    parser.add_argument("--cache", default="data/gallery.npz")
    parser.add_argument("--auto", action="store_true",
                        help="with --source: no window -- capture --samples shots of the face in front of the camera")
    parser.add_argument("--seconds", type=float, default=12.0, help="with --auto: give up after this long")
    parser.add_argument("--json", action="store_true", help="end with a one-line JSON report (for the site console)")
    args = parser.parse_args()

    if not args.images and not args.source:
        parser.error("--source is required unless --images is given (no local webcam support)")

    report: list[dict] = []

    def finish(saved: int, error: str | None = None) -> int:
        if args.json:
            print(json.dumps({"saved": saved, "error": error, "results": report}))
        return 0 if saved else 1

    pipeline = FacePipeline(args.models)
    directory = person_dir(Path(args.known_faces), args.name)

    if args.images:
        saved = enroll_from_images(args.images, directory, pipeline, report)
    else:
        try:
            saved = (enroll_auto(args.source, directory, pipeline, args.samples, args.seconds, report)
                     if args.auto else enroll_from_stream(args, directory, pipeline))
        except CameraError as error:
            print(error, file=sys.stderr)
            _remove_if_empty(directory)
            return finish(0, f"could not open the camera: {error}")

    if saved == 0:
        print("\nNothing saved.")
        _remove_if_empty(directory)
        return finish(0)

    print(f"\nSaved {saved} sample(s) to {directory}")
    Gallery.build(args.known_faces, pipeline).save(args.cache)
    print("Gallery updated. Run:  python -m src.app")
    return finish(saved)


def _remove_if_empty(directory: Path) -> None:
    """A first enrolment that found no face must not leave an empty person behind."""
    try:
        directory.rmdir()
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main())
