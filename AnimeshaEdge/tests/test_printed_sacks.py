"""Exercise the camera detector and tracker without connecting a camera or production DB."""
import copy
from pathlib import Path
import sys
import tempfile

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.camera_ai_config import BUILTIN_PRESETS
from src.unified_worker import UnifiedCameraWorker


def worker(root, bounds, line):
    w = UnifiedCameraWorker("test", "", root/"config.db", root/"events.db", root/"belt.db", test_mode=True)
    cfg = copy.deepcopy(BUILTIN_PRESETS["conveyor_printed_sacks"]["config"])
    cfg["roi"]["bounds"] = bounds
    w._apply_ai_config(cfg, {"p1": line[:2], "p2": line[2:]}, "custom")
    return w


def process(w, frame, ts):
    detections = w.detector.detect(frame, roi=w.roi_box).detections
    tracks = w.tracker.update(detections, timestamp=ts)
    return w.counting_engine.update(tracks, timestamp=ts, frame_width=frame.shape[1], frame_height=frame.shape[0])


def test_both_directions():
    with tempfile.TemporaryDirectory() as tmp:
        for start, step, expected in [(10, 4, "OUT"), (190, -4, "IN")]:
            w = worker(Path(tmp), [0, 0, 1, 1], [0.5, 0, 0.5, 1])
            seen = []
            for i in range(45):
                f = np.full((200, 320, 3), 60, np.uint8)
                x = start + step*i
                f[50:145, x:x+104] = 235
                seen.extend(e.direction for e in process(w, f, 1+i/20))
            assert seen == [expected], seen
        for i in range(45):
            f = np.full((200, 320, 3), 55, np.uint8)
            x = 5*i
            f[45:165, x:x+8] = 245
            assert not w.detector.detect(f).detections
            f[45:165, x:x+90] = (210, 105, 15)
            assert not w.detector.detect(f).detections


def replay(path, bounds, line, direction, expected):
    with tempfile.TemporaryDirectory() as tmp:
        w = worker(Path(tmp), bounds, line)
        v = cv2.VideoCapture(str(path))
        assert v.isOpened()
        events = []
        for i in range(int(v.get(cv2.CAP_PROP_FRAME_COUNT))):
            ok, frame = v.read()
            assert ok
            ts = v.get(cv2.CAP_PROP_POS_MSEC)/1000
            events.extend((round(ts, 2), e.direction) for e in process(w, frame, ts))
        v.release()
        print(path.name, events, flush=True)
        assert len(events) == len(expected)
        for (ts, label), ref in zip(events, expected):
            assert label == direction and abs(ts - ref) < 1.0


if __name__ == "__main__":
    test_both_directions()
    print("PASS reverse, forward, cleats and blue carton", flush=True)
    if len(sys.argv) == 3:
        replay(Path(sys.argv[1]), [.14, .22, .63, .78], [0, .46, 1, .46], "OUT", [1, 11, 13, 19.5, 29.4, 31, 37.7])
        replay(Path(sys.argv[2]), [.02, .015, .635, .59], [.31, 0, .31, .7], "IN", [3.3, 18, 31, 46.7, 65.5, 82.3])
