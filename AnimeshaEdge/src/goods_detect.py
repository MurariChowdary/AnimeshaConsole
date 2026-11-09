"""Finding sacks and cartons on a belt -- the goods counterpart of detect.py.

`detect.py` runs the stock COCO YOLOX and keeps one class, `person`. COCO has no
class for a sack or a carton, so the same file cannot find goods: this one runs
a YOLOX that *you trained* on photos of your own stock, with whatever classes
you gave it. GOODS.md says how to train and export one.

**Nothing here works until that model exists.** There is no pretrained "sack"
detector to download, and this module does not pretend otherwise -- it refuses
to start without `models/goods_yolox.onnx`, and says what to do.

**The decoding is detect.py's, generalised from one class column to many.** The
export format is the same (YOLOX's own `export_onnx.py` without
`--decode_in_inference`): per anchor, four box numbers in grid units, an
objectness, then one probability per class. Same letterbox, same anchor grid,
same "raw 0-255 BGR, no normalisation" -- see detect.py for why each of those is
load-bearing. What changes:

  * The class with the highest probability names the detection, and the score
    is objectness times *that* probability.
  * NMS runs across all classes together. A sack is one object whichever class
    it is called, so two overlapping boxes on it are one sack and not two.

**The class file must match the model, and is checked.** A model trained on three
classes read with a four-line class file does not fail -- it labels sacks with
the wrong names. So the output width is compared against the file on every
decode and a mismatch raises, instead of producing a plausible wrong label.

**Input size must match the export.** A YOLOX exported with a fixed 640 input
needs `--input-size 640`; the zoo's person model keeps its axes dynamic, which is
why detect.py can pick 416, but a model you train and export is not guaranteed
to. The anchor count is checked against the input size for the same reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .detect import (
    DEFAULT_CONF_FLOOR,
    DEFAULT_INPUT_SIZE,
    DEFAULT_NMS_THRESHOLD,
    STRIDES,
    Detection,
    _anchor_grid,
    letterbox,
)

MODEL_FILE = "goods_yolox.onnx"
CLASSES_FILE = "goods_classes.txt"

NO_MODEL = (
    "No goods detector at {path}.\n"
    "This needs a YOLOX trained on photos of your own sacks and cartons -- there is no\n"
    "pretrained one to download. See GOODS.md for how to label, train and export it."
)


@dataclass
class GoodsDetection(Detection):
    """A detection that also says which class the model called it."""

    label: str = ""


def load_classes(path: str | Path) -> list[str]:
    """One class name per line, in the order the model was trained with."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"Class list not found: {path}\n"
            "It is one class name per line, in the order the model was trained with.")
    names = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not names:
        raise ValueError(f"{path} has no class names in it")
    return names


def decode(
    raw: np.ndarray,
    input_size: int,
    ratio: float,
    offset: tuple[int, int],
    classes: list[str],
    conf_floor: float = DEFAULT_CONF_FLOOR,
    nms_threshold: float = DEFAULT_NMS_THRESHOLD,
) -> list[GoodsDetection]:
    """Grid-decode a YOLOX output, name each box, NMS, map back to frame pixels."""
    predictions = raw[0].astype(np.float32)  # (n_anchors, 5 + n_classes)
    n_classes = predictions.shape[1] - 5
    if n_classes != len(classes):
        raise ValueError(
            f"The model predicts {n_classes} class(es) but the class list has "
            f"{len(classes)}. They must be the same list, in the same order -- a mismatch "
            "does not fail, it labels sacks with the wrong names.")
    grids, strides = _anchor_grid(input_size)
    if predictions.shape[0] != grids.shape[1]:
        raise ValueError(
            f"The model produced {predictions.shape[0]} anchors but --input-size "
            f"{input_size} implies {grids.shape[1]}. Use the input size the model was "
            "exported with.")

    class_scores = predictions[:, 5:]
    best = class_scores.argmax(axis=1)
    scores = predictions[:, 4] * class_scores[np.arange(len(best)), best]
    keep = scores >= conf_floor
    if not np.any(keep):
        return []

    centres = ((predictions[:, :2] + grids[0]) * strides[0])[keep]
    sizes = (np.exp(predictions[:, 2:4]) * strides[0])[keep]
    scores, best = scores[keep], best[keep]

    rects = np.concatenate([centres - sizes / 2.0, sizes], axis=1)
    indices = cv2.dnn.NMSBoxes(rects.tolist(), scores.tolist(), conf_floor, nms_threshold)
    if len(indices) == 0:
        return []

    offset_x, offset_y = offset
    detections = []
    for i in np.array(indices).flatten():
        x, y, w, h = rects[i] / ratio
        detections.append(GoodsDetection(
            box=(int(round(x)) + offset_x, int(round(y)) + offset_y,
                 int(round(w)), int(round(h))),
            score=float(scores[i]),
            label=classes[int(best[i])],
        ))
    return detections


class GoodsDetector:
    """A user-trained YOLOX, in full-frame coordinates, with its own class names."""

    def __init__(
        self,
        models_dir: str | Path = "models",
        model_file: str = MODEL_FILE,
        classes_file: str = CLASSES_FILE,
        conf_floor: float = DEFAULT_CONF_FLOOR,
        nms_threshold: float = DEFAULT_NMS_THRESHOLD,
        input_size: int = DEFAULT_INPUT_SIZE,
    ) -> None:
        model_path = Path(models_dir) / model_file
        if not model_path.exists():
            raise FileNotFoundError(NO_MODEL.format(path=model_path))
        if input_size % max(STRIDES) != 0:
            raise ValueError(f"input_size must be a multiple of {max(STRIDES)}, got {input_size}")
        self.classes = load_classes(Path(models_dir) / classes_file)
        self.net = cv2.dnn.readNet(str(model_path))
        self.conf_floor = conf_floor
        self.nms_threshold = nms_threshold
        self.input_size = input_size

    def detect(
        self, frame: np.ndarray, roi: tuple[int, int, int, int] | None = None
    ) -> list[GoodsDetection]:
        """Every sack the model finds in the frame, or within `roi` if given.

        An ROI is for excluding what should not be counted -- a second belt in
        shot, a worker's station -- not for speed; see detect.py on why a crop
        costs the same forward pass as the whole frame.
        """
        if roi is not None:
            rx, ry, rw, rh = roi
            rx, ry = max(rx, 0), max(ry, 0)
            rw = min(rw, frame.shape[1] - rx)
            rh = min(rh, frame.shape[0] - ry)
            if rw <= 0 or rh <= 0:
                return []
            region = frame[ry: ry + rh, rx: rx + rw]
        else:
            rx = ry = 0
            region = frame

        padded, ratio = letterbox(region, self.input_size)
        self.net.setInput(np.transpose(padded, (2, 0, 1))[np.newaxis, ...])
        raw = self.net.forward(self.net.getUnconnectedOutLayersNames())[0]
        return decode(raw, self.input_size, ratio, (rx, ry), self.classes,
                      self.conf_floor, self.nms_threshold)
