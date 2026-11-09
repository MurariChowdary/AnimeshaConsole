"""Naming what colour a sack is, and settling it by vote across frames.

The belt counter finds sacks with a detector and counts each one once as it
crosses the line (goods_stage.py). This answers the other half of "40 white
and 25 red": which colour was that one?

**By area, not by corner.** A sack is judged on the colour that covers most of
its box. A white sack with red printing is a white sack; a red sack is red.
Looking for "any red" would call every printed white sack red, which is the
mistake that matters here, since printed white sacks are the common case.

**Hue is read in HSV, and white is a statement about saturation, not
brightness.** Under warm light a white sack reads cream -- measured in HSV that
is a pixel with high value and saturation well under ~60 -- while a genuinely
yellow bag is far past that. Calling "white" by brightness alone would lose
every sack in shadow; calling it by "close to (255,255,255) in RGB" would lose
every sack under a yellow bulb, which is exactly the lighting this install
started with. The thresholds are named constants below, with what each one
trades off.

**The box edge is not the sack.** The detector's box is loose, so its outer
band is belt, frame and floor. Only the central part of the crop is read.

**One frame never decides.** A single frame can be motion-blurred, glared on, or
half hidden by a hand. Each tracked sack accumulates a vote per frame, weighted
by how much of the crop agreed, and the type is whatever won over the whole
transit. That is what stops one bad frame flipping a red sack to white.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

# Share of the crop trimmed from each side before reading it. Boxes from a
# trained detector are tight, but never perfectly; this keeps belt out of the
# reading without cutting so deep that a small sack has nothing left.
CROP_MARGIN = 0.15

# Below this many pixels a side is too small to say anything about colour.
MIN_SIDE_PX = 12

# Value under this is black, whatever the saturation: at that brightness hue
# is mostly sensor noise.
DARK_VALUE = 60

# Saturation at or under this is "no colour": white or grey. 60 (of 255) keeps
# a cream sack under a warm bulb (measured ~45) on the white side and a
# yellow bag (~100+) on the other. Raise it if white sacks are being read as
# yellow; lower it if pale sacks are being read as white.
ACHROMATIC_SATURATION = 60

# Of the achromatic pixels, brighter than this is white, the rest grey. A white
# sack in shadow sits at 100-140, so this stays low on purpose.
WHITE_VALUE = 100

# Hue (OpenCV 0-179), upper bound of each band, in order. Red wraps round zero
# and is handled separately. Brown is orange-hued but dark -- jute sacks.
HUE_BANDS = (
    (8, "red"),
    (22, "orange"),
    (38, "yellow"),
    (85, "green"),
    (130, "blue"),
    (165, "purple"),
)
BROWN_MAX_VALUE = 170

COLOURS = ("white", "grey", "black", "red", "orange", "yellow", "green", "blue", "purple", "brown")


@dataclass(frozen=True)
class ColourReading:
    name: str
    share: float  # fraction of the read pixels that agreed, 0-1


def read_colour(crop: np.ndarray, margin: float = CROP_MARGIN) -> ColourReading | None:
    """The dominant colour of a BGR crop, or None if it is too small to say."""
    if crop is None or crop.ndim != 3:
        return None
    height, width = crop.shape[:2]
    if height < MIN_SIDE_PX or width < MIN_SIDE_PX:
        return None
    trim_y, trim_x = int(height * margin), int(width * margin)
    core = crop[trim_y: height - trim_y, trim_x: width - trim_x]
    if core.size == 0:
        return None

    hsv = cv2.cvtColor(core, cv2.COLOR_BGR2HSV)
    hue = hsv[..., 0].astype(np.int16)
    sat, val = hsv[..., 1], hsv[..., 2]

    dark = val < DARK_VALUE
    achromatic = ~dark & (sat <= ACHROMATIC_SATURATION)
    chromatic = ~dark & ~achromatic

    counts = {name: 0 for name in COLOURS}
    counts["black"] = int(dark.sum())
    counts["white"] = int((achromatic & (val >= WHITE_VALUE)).sum())
    counts["grey"] = int((achromatic & (val < WHITE_VALUE)).sum())

    lower = 0
    for upper, name in HUE_BANDS:
        in_band = chromatic & (hue >= lower) & (hue < upper)
        if name == "orange":
            brown = in_band & (val < BROWN_MAX_VALUE)
            counts["brown"] = int(brown.sum())
            in_band = in_band & ~brown
        counts[name] += int(in_band.sum())
        lower = upper
    counts["red"] += int((chromatic & (hue >= HUE_BANDS[-1][0])).sum())  # the wrap past purple

    total = sum(counts.values())
    if total == 0:
        return None
    name = max(counts, key=counts.get)
    return ColourReading(name, counts[name] / total)


class Vote:
    """Weighted votes for what one tracked sack is, settled over its whole transit."""

    def __init__(self) -> None:
        self.weights: dict[str, float] = {}

    def add(self, name: str, weight: float = 1.0) -> None:
        self.weights[name] = self.weights.get(name, 0.0) + weight

    def add_reading(self, reading: ColourReading | None) -> None:
        # Weighted by agreement, so a frame where one colour owns the crop
        # counts for more than one split between two.
        if reading is not None:
            self.add(reading.name, reading.share)

    def __bool__(self) -> bool:
        return bool(self.weights)

    def winner(self) -> tuple[str, float] | None:
        """(name, share of all weight it won), or None with no votes."""
        if not self.weights:
            return None
        name = max(self.weights, key=self.weights.get)
        return name, self.weights[name] / sum(self.weights.values())
