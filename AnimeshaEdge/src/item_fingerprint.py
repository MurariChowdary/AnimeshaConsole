"""What an item on the belt looks like, as numbers two items can be compared by.

Part of item_groups.py -- counting identical items off a conveyor belt without
being told in advance what the items are. This module answers one question:
*are these two items the same product?* It does not count, track or store.

A fingerprint has three parts, and each one exists because the others fail
somewhere measurable:

**Look** -- a 1280-number description of the whole item from MobileNetV2
(OpenCV Zoo, Apache 2.0), taken from the layer before its ImageNet classifier.
It is averaged over the item turned 0/90/180/270 degrees, because a sack lies on
the belt whichever way it was thrown, and the same sack upside down must not
read as a different product. Measured on the first belt clip (9 sacks of one
MSG product, some showing the printed front and some the plainer back), the
four-way average lifted the worst same-product pair from 0.73 to 0.77 and the
median from 0.82 to 0.89.

**Print colour** -- a hue histogram of the item's saturated pixels: what colour
its printing is, regardless of how much of it shows. This is here because look
alone *failed* the one hard case on record: another brand's white woven sack
(Sangam, blue print) scored 0.87 against the MSG group's average look, while
two genuine MSG sacks scored only 0.89. Two white sacks with print look alike to
a model trained on ImageNet. Their print colour does not: MSG sacks scored
0.54-0.91 against their own group and every other product 0.09 or less.

**Size** -- the box area when the item crosses the line. Measured at the line
and nowhere else, so perspective is the same for every item: a 25 kg and a
50 kg sack in the same print differ only here. It can only be trusted from a
fixed camera; see item_groups.py.

What is *not* proven: two products with the same print colour and nearly the
same look (one brand's 1 kg and 5 kg cartons, say) rest on look and size alone,
where the margin was thin. Measure on real deliveries before trusting the
defaults -- item_groups.py logs every score it decides on for exactly that.
"""

from __future__ import annotations



import urllib.request
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

MODEL_FILE = "image_classification_mobilenetv2_2022apr.onnx"
MODEL_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/"
             "image_classification_mobilenet/" + MODEL_FILE)
# The global-average-pool output, before the 1000-way classifier. OpenCV 5's
# importer prefixes node names with "onnx_node!"; 4.x does not -- so it is found
# by suffix rather than spelled out.
FEATURE_NODE = "GlobalAveragePool_97"
INPUT_SIZE = 224
MEAN = np.array([0.485, 0.456, 0.406])
STD = np.array([0.229, 0.224, 0.225])

HUE_BINS = 18
# A pixel is print if it is coloured enough to have a hue worth reading.
PRINT_SATURATION = 60
PRINT_VALUE = 60
# Fewer print pixels than this and there is no print colour to read -- a plain
# sack, a carton's blank side, a cleat. Counted in pixels, not as a share of the
# item, and that distinction was measured: how much print *shows* varied 20-fold
# between sacks of the one MSG product (0.5% to 9% of the crop, depending on
# which face was up), while a plain white sack in a photo reached 8.5% from
# floor at its edges. A share threshold of 3% split the MSG sacks into two
# groups. The *colour* of the print was stable; the amount never was.
PRINT_MIN_PIXELS = 150
# The outer band of a box is belt, not item.
CROP_MARGIN = 0.10


@dataclass
class Fingerprint:
    look: np.ndarray        # (1280,), unit length
    hue: np.ndarray         # (HUE_BINS,), sums to 1 when printed, zeros otherwise
    printed: bool           # enough print to read its colour -- see PRINT_MIN_PIXELS
    area: float             # box area in pixels at the line


def print_colour(crop: np.ndarray, margin: float = CROP_MARGIN) -> tuple[np.ndarray, int]:
    """(hue histogram of the print, how many print pixels it was read from)."""
    height, width = crop.shape[:2]
    core = crop[int(height * margin): height - int(height * margin),
                int(width * margin): width - int(width * margin)]
    if core.size == 0:
        return np.zeros(HUE_BINS), 0
    hsv = cv2.cvtColor(core, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(np.int32)
    printed = (hsv[:, 1] > PRINT_SATURATION) & (hsv[:, 2] > PRINT_VALUE)
    hist = np.bincount(hsv[printed, 0] * HUE_BINS // 180, minlength=HUE_BINS).astype(np.float64)
    total = int(hist.sum())
    return (hist / total if total else hist), total


def colour_similarity(a_printed: bool, a_hue: np.ndarray,
                      b_printed: bool, b_hue: np.ndarray) -> float | None:
    """How alike two print colours are, 0-1 -- or None when there is nothing to compare.

    If either item has too little print to read a colour from, colour is no
    evidence either way and the caller decides on look and size. Treating "one
    printed, one not" as *different* was tried and measured wrong: the same
    MSG sack reads as printed with its text face up and as nearly blank with
    its back up, so that rule split one product into two groups.
    """
    if not a_printed or not b_printed:
        return None
    return float(np.minimum(a_hue, b_hue).sum())


def ensure_model(models_dir: str | Path = "models") -> Path:
    """The MobileNetV2 weights, downloaded once (14 MB) if they are not there."""
    path = Path(models_dir) / MODEL_FILE
    if path.exists() and path.stat().st_size > 1_000_000:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading the item fingerprint model (14 MB, once) -> {path}")
    partial = path.with_suffix(".part")
    urllib.request.urlretrieve(MODEL_URL, partial)
    partial.rename(path)
    return path


class LookModel:
    """MobileNetV2's pooled features, averaged over four rotations."""

    def __init__(self, models_dir: str | Path = "models") -> None:
        path = ensure_model(models_dir)
        engine = getattr(cv2.dnn, "ENGINE_CLASSIC", None)
        # OpenCV 5's default engine can only return the graph's final output;
        # the classic one can return an intermediate layer, which is the whole
        # point here. 4.x has only the classic one and no `engine` argument.
        self.net = (cv2.dnn.readNetFromONNX(str(path), engine=engine) if engine is not None
                    else cv2.dnn.readNetFromONNX(str(path)))
        names = [n for n in self.net.getLayerNames() if n.endswith(FEATURE_NODE)]
        if not names:
            raise RuntimeError(f"{path} has no {FEATURE_NODE} layer -- not the expected model")
        self.feature_layer = names[0]

    def _embed_one(self, bgr: np.ndarray) -> np.ndarray:
        rgb = cv2.cvtColor(cv2.resize(bgr, (INPUT_SIZE, INPUT_SIZE)), cv2.COLOR_BGR2RGB) / 255.0
        self.net.setInput(((rgb - MEAN) / STD).transpose(2, 0, 1)[np.newaxis].astype(np.float32))
        vector = self.net.forward(self.feature_layer).reshape(-1)
        return vector / (np.linalg.norm(vector) or 1.0)

    def embed(self, crop: np.ndarray) -> np.ndarray:
        vectors = [self._embed_one(np.ascontiguousarray(np.rot90(crop, k))) for k in range(4)]
        mean = np.mean(vectors, axis=0)
        return mean / (np.linalg.norm(mean) or 1.0)


def fingerprint(crop: np.ndarray, area: float, model) -> Fingerprint:
    """Everything item_groups.py compares, from one crop of the item."""
    hue, pixels = print_colour(crop)
    printed = pixels >= PRINT_MIN_PIXELS
    return Fingerprint(
        look=model.embed(crop),
        hue=hue if printed else np.zeros(HUE_BINS),
        printed=printed,
        area=float(area),
    )
