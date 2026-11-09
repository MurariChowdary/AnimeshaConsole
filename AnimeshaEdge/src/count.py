"""Footfall counting from a doorway camera -- Stage 1, end to end.

    python -m src.count --source "rtsp://admin:pw@192.168.1.45:554/stream1"
    python -m src.count --source clip.mp4 --line 0.5,0,0.5,1 --flip
    python -m src.count --source clip.mp4 --no-preview        # headless

    Camera -> person detect -> track -> line crossing -> entries / exits

**No identity is needed for this.** That is the point of it. The face stack
answers "who is this?", and deriving a footfall number from that answer is
what produced 24 unique visitors in a house of four: a face is optional, a
sighting has no direction, and per-frame identity fragments one visitor into
several. This chain answers "how many people crossed, and which way?" using
only bodies, which are never optional and whose direction is simply the sign
of their motion.

Names can be added on the same camera (`--identify`), and they only annotate
crossings: turning identification off loses you names and changes no count by
one, which is what makes the whole identity layer optional and consent-gated
rather than load-bearing.

**Watch the detection rate in the HUD.** It is the number that decides whether
any of the rest works: the tracker associates by predicted overlap, and below
roughly 10 detections per second a walking person moves further than their own
body between ticks. The preview warns when it drops under that, because the
symptom of a starved detection rate is not an error -- it is a slowly wrong
count, which is much harder to notice.

This is the counting preset of run.py. The work itself lives in
count_stage.py, shared with every other way of running a camera -- so this
accepts run.py's other jobs too, e.g. `--direction in`, `--identify` or
`--track-attendance`.
"""

from __future__ import annotations

import sys

from .count_stage import parse_line, parse_roi  # noqa: F401 -- kept importable from here
from .run import main as run


def main(argv: list[str] | None = None) -> int:
    return run(argv, preset="count")


if __name__ == "__main__":
    sys.exit(main())
