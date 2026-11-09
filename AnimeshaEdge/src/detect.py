"""Person detection -- the stage the face pipeline never had.

`pipeline.py` detects *faces*, which is the right primitive for "who is this?"
and the wrong one for "how many people came in?". A face is optional: people
walk into a shop looking at the door handle, at a phone, at a shelf, and every
one of those is a visitor a face detector never sees. A body is not optional.

This module is stage B of the counting chain (Camera -> detect -> track ->
cross -> count). It runs YOLOX-s from OpenCV Zoo through the same `cv2.dnn`
path the rest of this repo already uses, so it adds an .onnx file and no new
dependency.

**Why YOLOX and not the obvious choice.** Ultralytics YOLOv8/v11 is AGPL-3.0
or a paid enterprise licence with no public pricing, and the network clause
reaches a hosted dashboard, not just shipped binaries. YOLOX is Apache 2.0.
This is the same licensing rule that picked YuNet and SFace (see
person-detection-system-journey.md section 6) and it is worth defending if
anyone proposes switching "because it's easier".

**Preprocessing follows OpenCV Zoo's own yolox.py verbatim**, because getting
it subtly wrong produces plausible-looking boxes in the wrong places rather
than an error. Three details that are easy to guess wrong:

  * The image is letterboxed to 640x640 anchored at the *top left*, padded
    with 114 -- not centred. That is why mapping a box back is a plain divide
    by the scale ratio with no offset term.
  * There is no mean/std normalisation. The zoo defines `self.mean`/`self.std`
    and then never uses them; the network takes raw 0-255 BGR. Applying
    ImageNet normalisation here silently destroys the detections.
  * The network's raw output is in grid units and has to be decoded against
    the anchor grid and strides for all three feature levels before it means
    anything in pixels.

**The confidence floor is deliberately low.** ByteTrack's association (see
tracker.py) wants the weak detections too -- a person who is motion-blurred or
half-behind the door frame produces a low-confidence box that is nonetheless a
real person, and an existing track is the prior that makes it believable.
Dropping those here would throw away exactly the evidence that keeps a track
alive through the middle of its transit. So this returns everything above
DEFAULT_CONF_FLOOR and lets the tracker decide what is strong and what is weak.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

MODEL_FILE = "object_detection_yolox_2022nov.onnx"

# COCO class index for "person". YOLOX here is the stock 80-class COCO model;
# every other class is discarded (see PersonDetector.detect).
PERSON_CLASS = 0

# Anything below this is dropped outright. It sits well under the "strong
# detection" bar the tracker uses, on purpose -- see the module docstring on
# why weak detections are worth keeping this far down the pipeline.
DEFAULT_CONF_FLOOR = 0.10

# NMS across overlapping boxes of the same class. Two people standing close
# together at a doorway is the case that matters: too strict and the pair
# collapses to one box (an undercount that no later stage can recover), too
# loose and one person yields two boxes (which the tracker mostly absorbs, and
# which the crossing guards catch). The asymmetry in those costs is why this
# leans loose rather than strict.
DEFAULT_NMS_THRESHOLD = 0.55

# YOLOX is fully convolutional and this export keeps its input axes dynamic,
# so the network input size is a real dial rather than a property of the file.
# Measured here (CPU, 1280x720 source, best of five, and scored against the
# 640 fp32 output as ground truth over this repo's own photos):
#
#     fp32 @640   117 ms   8.6 fps   -- baseline
#     fp32 @416    33 ms  30.1 fps   10/10 people found, mean IoU 0.934
#     fp32 @320    22 ms  44.5 fps   10/10 found, 1 spurious, mean IoU 0.918
#
# 416 is the default: it is a 3.5x speedup over 640 for no measurable loss,
# and it leaves the detection rate with real headroom over what the tracker
# needs. That headroom is the point -- see tracker.py, where the number of
# detections during a transit decides whether association works at all, and
# where 640's 8.6 fps would have quietly under-run the design.
#
# **The int8 weights in OpenCV Zoo do not work through cv2.dnn and are not
# used here.** They load, they run, and they are fast (64 ms @640), which is
# exactly what makes them dangerous: the objectness head comes back
# *identically zero* across all 8400 anchors -- one unique value -- while the
# box regression head still produces plausible numbers. There is no error and
# no warning, just a detector that never detects anything. OpenCV's dnn module
# cannot execute the quantisation ops and silently yields zeros instead. If a
# future OpenCV gains support, re-measure before trusting it.
#
# Smaller still is tempting and shouldn't be taken on this evidence alone:
# these test images are close-up portraits where people fill the frame. A
# doorway camera at 3 m sees roughly 2.7 m of head-plane coverage across 1920
# px, so shoulders land around 77 px at a 416 input -- comfortable, but worth
# re-checking against real footage from the actual mounting before going lower.
DEFAULT_INPUT_SIZE = 416
STRIDES = (8, 16, 32)
PAD_VALUE = 114.0


@dataclass
class Detection:
    """One detected person in full-frame pixel coordinates."""

    box: tuple[int, int, int, int]  # x, y, w, h
    score: float

    @property
    def xyxy(self) -> tuple[float, float, float, float]:
        x, y, w, h = self.box
        return (float(x), float(y), float(x + w), float(y + h))

    @property
    def centroid(self) -> tuple[float, float]:
        x, y, w, h = self.box
        return (x + w / 2.0, y + h / 2.0)


@lru_cache(maxsize=4)
def _anchor_grid(input_size: int) -> tuple[np.ndarray, np.ndarray]:
    """Grid offsets and per-cell stride for all three feature levels.

    YOLOX predicts box centres as an offset from the cell they fall in, in
    units of that level's stride, so decoding needs both. It depends only on
    the input size, so it is built once per size and cached -- getting this
    out of step with the actual network input is the failure that produces
    confident boxes in entirely the wrong places rather than an error.
    """
    grids, expanded = [], []
    for stride in STRIDES:
        size = input_size // stride
        xv, yv = np.meshgrid(np.arange(size), np.arange(size))
        grid = np.stack((xv, yv), 2).reshape(1, -1, 2)
        grids.append(grid)
        expanded.append(np.full((1, grid.shape[1], 1), stride))
    return (
        np.concatenate(grids, 1).astype(np.float32),
        np.concatenate(expanded, 1).astype(np.float32),
    )


def letterbox(image: np.ndarray, input_size: int) -> tuple[np.ndarray, float]:
    """Scale to fit 640x640 without distorting, padding bottom and right.

    Returns the padded image and the scale ratio. Because the content is
    anchored at the top left, undoing it later is a division by `ratio` with
    no translation -- see the module docstring.
    """
    height, width = image.shape[:2]
    ratio = min(input_size / height, input_size / width)
    resized = cv2.resize(
        image,
        (int(width * ratio), int(height * ratio)),
        interpolation=cv2.INTER_LINEAR,
    ).astype(np.float32)

    padded = np.full((input_size, input_size, 3), PAD_VALUE, dtype=np.float32)
    padded[: resized.shape[0], : resized.shape[1]] = resized
    return padded, ratio


class PersonDetector:
    """YOLOX-s, filtered to people, in full-frame coordinates."""

    def __init__(
        self,
        models_dir: str | Path = "models",
        conf_floor: float = DEFAULT_CONF_FLOOR,
        nms_threshold: float = DEFAULT_NMS_THRESHOLD,
        input_size: int = DEFAULT_INPUT_SIZE,
    ) -> None:
        model_path = Path(models_dir) / MODEL_FILE
        if not model_path.exists():
            raise FileNotFoundError(
                f"Model not found: {model_path}\nRun: python -m src.download_models"
            )
        if input_size % max(STRIDES) != 0:
            raise ValueError(
                f"input_size must be a multiple of {max(STRIDES)}, got {input_size}"
            )
        self.net = cv2.dnn.readNet(str(model_path))
        self.conf_floor = conf_floor
        self.nms_threshold = nms_threshold
        self.input_size = input_size

    def detect(
        self, frame: np.ndarray, roi: tuple[int, int, int, int] | None = None
    ) -> list[Detection]:
        """Find every person in the frame, or within `roi` if given.

        `roi` is (x, y, w, h), and boxes come back in full-frame coordinates
        either way, so nothing downstream needs to know whether one was used.

        **An ROI does not make inference cheaper**, which is worth stating
        because the opposite is the natural assumption. The network input is a
        fixed square; a crop is letterboxed up to exactly the same tensor as
        the full frame, so the forward pass costs the same and the extra
        resize makes it marginally *worse* -- measured here at 125 ms against
        111 ms for the whole frame. Input size is the dial that changes cost
        (see DEFAULT_INPUT_SIZE).

        What an ROI is genuinely for is precision, not speed: excluding a
        window, a mirror, a TV screen or a poster of a person from the frame
        stops it generating detections that the tracker would otherwise have
        to be taught to ignore.
        """
        if roi is not None:
            rx, ry, rw, rh = roi
            rx, ry = max(rx, 0), max(ry, 0)
            rw = min(rw, frame.shape[1] - rx)
            rh = min(rh, frame.shape[0] - ry)
            if rw <= 0 or rh <= 0:
                return []
            region = frame[ry : ry + rh, rx : rx + rw]
        else:
            rx, ry = 0, 0
            region = frame

        padded, ratio = letterbox(region, self.input_size)
        blob = np.transpose(padded, (2, 0, 1))[np.newaxis, ...]
        self.net.setInput(blob)
        raw = self.net.forward(self.net.getUnconnectedOutLayersNames())[0]

        return self._decode(raw, ratio, rx, ry)

    def _decode(
        self, raw: np.ndarray, ratio: float, offset_x: int, offset_y: int
    ) -> list[Detection]:
        """Grid-decode, keep people, NMS, map back to frame pixels."""
        predictions = raw[0].astype(np.float32)  # (n_anchors, 85)
        grids, strides = _anchor_grid(self.input_size)

        centres = (predictions[:, :2] + grids[0]) * strides[0]
        sizes = np.exp(predictions[:, 2:4]) * strides[0]

        # objectness * class probability, for the person column only -- there
        # is no reason to run NMS over 79 classes we are about to discard.
        scores = predictions[:, 4] * predictions[:, 5 + PERSON_CLASS]
        keep = scores >= self.conf_floor
        if not np.any(keep):
            return []

        centres, sizes, scores = centres[keep], sizes[keep], scores[keep]

        # NMS wants top-left xywh, still in letterboxed 640-space.
        boxes = np.empty_like(centres)
        boxes[:, 0] = centres[:, 0] - sizes[:, 0] / 2.0
        boxes[:, 1] = centres[:, 1] - sizes[:, 1] / 2.0
        boxes_wh = sizes

        rects = np.concatenate([boxes, boxes_wh], axis=1)
        indices = cv2.dnn.NMSBoxes(
            rects.tolist(), scores.tolist(), self.conf_floor, self.nms_threshold
        )
        if len(indices) == 0:
            return []

        detections = []
        for i in np.array(indices).flatten():
            x, y, w, h = rects[i] / ratio
            score = float(scores[i])

            # Filter out non-human false positives: narrow vertical furniture
            # slivers (e.g., office chair backrests, poles) with marginal confidence.
            # Real standing/sitting humans have aspect ratio w/h >= 0.30.
            aspect = w / max(float(h), 1.0)
            if (aspect < 0.30 or aspect > 2.5) and score < 0.65:
                continue

            detections.append(
                Detection(
                    box=(
                        int(round(x)) + offset_x,
                        int(round(y)) + offset_y,
                        int(round(w)),
                        int(round(h)),
                    ),
                    score=score,
                )
            )
        return detections
