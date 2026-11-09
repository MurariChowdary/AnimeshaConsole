"""Live face identification from an external camera.

    python -m src.app --source "rtsps://admin:pw@192.168.1.45:554/video/live?channel=1&subtype=0"
    python -m src.app --source clip.mp4    # a recorded file instead of a live camera
    python -m src.app --source rtsps://... --threshold 0.45   # stricter matching
    python -m src.app --source 0           # local camera 0 -- testing only, see camera.py

--source is an RTSP/RTSPS/RTMP/HTTP camera URL, a video file, or (testing
only) a bare local device index like "0" for a laptop's built-in webcam.

Runs the full pipeline once per frame:
    Frame Capture -> Face Detection -> Embedding -> Matching -> Event Storage

This is the face preset of run.py: identification with stranger ids
(`--no-stranger-ids` turns those off), logging every face it sees. The work
itself lives in face_stage.py, shared with every other way of running a
camera -- so this accepts run.py's other jobs too, e.g. `--count` or
`--track-attendance` on the same frames.
"""

from __future__ import annotations

import sys

from .run import main as run


def main(argv: list[str] | None = None) -> int:
    return run(argv, preset="face")


if __name__ == "__main__":
    sys.exit(main())
