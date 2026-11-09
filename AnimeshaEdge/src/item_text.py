"""Read the printed text off a belt item -- the brand and weight on a sack or carton.

    python -m src.item_text picture.jpg [more.jpg ...]

item_groups.py groups identical items without knowing what they are ("Type 3").
This reads what is printed on them, so the console can show "EPPEN MSG 25KG"
under a group's sample picture and offer it as the name, instead of somebody
typing it off the sack.

    reader = ItemTextReader()
    if reader.available:
        lines = reader.read(crop)            # list[TextLine]
        suggestion = label_from_texts(lines) # "EPPEN MSG 25KG" or None

**Two models, both optional.** A PP-OCRv3 text detector finds where text is (as
rotated boxes); a CRNN reads each box as one line. Both come from OpenCV Zoo
under Apache-2.0 and run through cv2.dnn -- no new dependency. They are fetched
only by `python -m src.download_models --ocr`; without them `available` is
False and read() returns [], so nothing that captures items ever fails over a
missing nice-to-have.

**English letters and digits only.** The CRNN knows 0-9 and a-z, nothing else:
no punctuation, no case, no Hindi, no Chinese. Whatever else is printed comes
back as nothing or as junk letters, which is what label_from_texts' filters
are for. (The zoo's CRNN_CH model adds upper case and some symbols, not
scripts, so it would not change that.)

**What it gets off real footage.** Measured on the two belt clips in the repo
root (474x850 phone video; sack crops 150-400 px, print ~8-15 px tall, motion
blur). The MSG sacks (clip 1) are mostly Chinese; their English is
"Monosodium Glutamate" and a small vertical "EPPEN MSG" on the edge. Over 36
crops, MONOSODIUM was read correctly with confidence 0.9+ on a handful, and
misread (MONOSODIYM, MONOREDIUM, GLUTOMOLE, GLUTAMALE) on many more; the
edge print was never found -- its letters are ~8 px, and only a hand-cut,
4x-enlarged crop of it reads ("msg" 0.99). The red Flavarich sacks (clip 2)
gave FLAVARISH 0.89, DEVARICH 0.87, SKYENTERPRISEM 0.78 (the maker, Sky
Enterprise). Whole frames give next to nothing: the print is too small.
So on footage like this a single picture rarely names an item; pooled over all
of a clip's crops, label_from_texts gets close -- "MONOSODIUM GLUTOMOLE
CLUTEMALDY" and "SKY FLAVARISH DEVARICH" -- which is a suggestion a person
corrects, not a name to trust.
Sharper, closer pictures are what would change that, not a different model.

**Cost.** One detector pass (55 ms at the default 480 px on an i7-1165G7 when
idle, 100-160 ms with the machine busy) plus ~30-60 ms per word read, two
reads for the few lines that vote on which way is up (see read()). A sack crop
takes 0.35-0.9 s depending on load and how much print it has. That is fine
for a group's sample pictures, read once in the background; it is not for
every frame of a capture loop.
"""

from __future__ import annotations

import argparse
import difflib
import re
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

DETECTOR_FILE = "text_detection_en_ppocrv3_2023may.onnx"
RECOGNIZER_FILE = "text_recognition_CRNN_EN_2021sep.onnx"
DEFAULT_MODELS_DIR = Path(__file__).resolve().parent.parent / "models"

# The CRNN's alphabet, in its output order after the CTC blank at index 0.
CHARSET = "0123456789abcdefghijklmnopqrstuvwxyz"
RECOGNIZER_SIZE = (100, 32)  # fixed by the model: one line squashed to 100x32 grey

# Pictures are scaled so their long side is this many pixels before detection.
# Up as well as down: a 200 px sack crop with 6 px print is below what the
# detector finds; at 480 the same print is ~15 px. On the 36 clip-1 sack crops
# 480, 640 and 736 (the zoo's own size) read MONOSODIUM / GLUTAMATE equally
# often -- the blur, not the scale, is the limit -- and the detector's cost
# grows with the square: 55 / 100 / 130 ms. Whole frames want more, but whole
# frames have nothing readable at this camera's resolution anyway.
DEFAULT_DETECT_SIDE = 480

# The detector's own thresholds, as the zoo's demo sets them: a pixel is "text"
# above 0.3, a box is kept if its average is above 0.5, and boxes are grown by
# 2x their shrunk outline because the model is trained on shrunk text kernels.
BINARY_THRESHOLD = 0.3
POLYGON_THRESHOLD = 0.5
UNCLIP_RATIO = 2.0
MAX_CANDIDATES = 200

# Boxes read per picture, largest first -- see _read(). The clip-1 sack crops
# averaged 7-9 boxes, nearly all Chinese or creases beyond the first few.
MAX_LINES = 8

# Boxes whose short side is under this many pixels *in the caller's picture* are
# skipped: there is no letter in 5 px, only a guess, and upscaling for the
# detector does not put one there.
MIN_TEXT_PX = 6

# Boxes whose long sides lie within this many degrees of each other are taken
# to be printed the same way up -- lines on one face of a sack share an "up".
SAME_AXIS_DEGREES = 30

# How many of each such set of boxes (largest first) are read both ways up to
# vote on which way is up; the rest are read once, the winning way. See read().
VOTERS = 3

# Cutting a line into words before reading it -- see _word_spans(). Lines up to
# this many times as wide as tall are read whole (the recogniser's own input
# is 100x32, ~3:1); a gap this fraction of the letters' height is a word space.
SPLIT_ASPECT = 4.0
WORD_GAP = 0.3


@dataclass
class TextLine:
    """One line of text found on an item."""

    text: str                         # as read: a-z and 0-9, words split by single spaces
    confidence: float                 # recogniser's mean per-character probability, 0-1
    box: tuple[int, int, int, int]    # x, y, w, h in the input image's pixels (axis-aligned)


class ItemTextReader:
    """Finds and reads text lines in a picture of one item. Models load on first use.

    One instance can be shared between threads: cv2.dnn nets are not safe to run
    concurrently, so read() holds a lock -- callers queue rather than corrupt
    each other's output.
    """

    def __init__(self, models_dir: str | Path = DEFAULT_MODELS_DIR,
                 detect_side: int = DEFAULT_DETECT_SIDE) -> None:
        self.models_dir = Path(models_dir)
        self.detect_side = max(32, int(detect_side) // 32 * 32)
        self._lock = threading.Lock()
        self._loaded = False      # tried to load (successfully or not)
        self._detector = None
        self._recognizer = None
        self.error: str | None = None   # why `available` is False, for a status line

    # -- loading -------------------------------------------------------------------

    @property
    def available(self) -> bool:
        """True once both models are loaded; loads them on first ask."""
        with self._lock:
            self._load()
            return self._detector is not None

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        detector_path = self.models_dir / DETECTOR_FILE
        recognizer_path = self.models_dir / RECOGNIZER_FILE
        missing = [p.name for p in (detector_path, recognizer_path) if not p.exists()]
        if missing:
            self.error = f"missing {', '.join(missing)} -- run: python -m src.download_models --ocr"
            return
        try:
            detector = cv2.dnn_TextDetectionModel_DB(_read_net(detector_path, "ENGINE_AUTO"))
            detector.setBinaryThreshold(BINARY_THRESHOLD)
            detector.setPolygonThreshold(POLYGON_THRESHOLD)
            detector.setUnclipRatio(UNCLIP_RATIO)
            detector.setMaxCandidates(MAX_CANDIDATES)
            # ImageNet normalisation, as PaddleOCR trained it (zoo ppocr_det.py).
            detector.setInputMean((123.675, 116.28, 103.53))
            detector.setInputScale(1.0 / 255.0 / np.array([0.229, 0.224, 0.225]))
            # The recogniser is a plain net rather than cv2.dnn_TextRecognitionModel:
            # that wrapper returns only the string, and the confidence is what lets
            # read() choose between a box read one way up and the other, and lets
            # label_from_texts drop junk.
            recognizer = _read_net(recognizer_path, "ENGINE_CLASSIC")
        except cv2.error as exc:   # a truncated download, an OpenCV too old for the op set
            self.error = f"could not load OCR models: {exc}".strip()
            return
        self._detector, self._recognizer = detector, recognizer

    # -- reading -------------------------------------------------------------------

    def read(self, image: np.ndarray | None) -> list[TextLine]:
        """Every text line in a BGR (or grey) picture, top to bottom. [] if unavailable.

        Rotation: the detector runs once, on the picture as given. It finds
        text at any angle -- it segments text pixels rather than sliding an
        upright window -- so a sack lying at 30 or 90 degrees still gives
        boxes. Each box is turned so its long side is horizontal; which way up
        is then voted on by the largest lines along each axis (_read_group).
        The painted test sack reads the same at 0, 90, 180, 270, 30 and 200
        degrees. That costs one extra recognition for each of up to VOTERS
        lines per axis. Running the detector on the picture turned 90/180/270
        as well was tried on a clip-1 crop: 4x the detector's cost, and it
        found the same words (MONOSODIUM, GLUTAMATE) and no new ones -- the
        side print it missed upright was too small at any angle -- so it is
        not done.

        Lines are cut into words (_word_spans) and the words joined with
        spaces: "net wt 25kg". Never raises: a missing model or an OpenCV
        failure on an odd picture is "no text", so a capture service cannot
        die over a label.
        """
        if image is None or image.size == 0:
            return []
        with self._lock:
            self._load()
            if self._detector is None:
                return []
            try:
                return self._read(image)
            except (cv2.error, ValueError, IndexError):
                # A capture service must not die over a label: an OpenCV failure
                # or an odd array (float, 5 channels) is "no text found".
                return []

    def _read(self, image: np.ndarray) -> list[TextLine]:
        if image.ndim == 2 or image.shape[2] == 1:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        elif image.shape[2] == 4:
            image = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
        height, width = image.shape[:2]

        # Scale so the long side is detect_side, both sides multiples of 32 (the
        # detector downsamples by 32). Coordinates come back in this scaled
        # picture and are mapped to the caller's at the end.
        scale = self.detect_side / max(height, width)
        in_w = max(32, round(width * scale / 32) * 32)
        in_h = max(32, round(height * scale / 32) * 32)
        scaled = cv2.resize(image, (in_w, in_h),
                            interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA)
        self._detector.setInputSize((in_w, in_h))
        quads, _ = self._detector.detect(scaled)
        grey = cv2.cvtColor(scaled, cv2.COLOR_BGR2GRAY)

        sx, sy = width / in_w, height / in_h
        boxes = [np.asarray(quad, np.float32).reshape(4, 2) for quad in quads]
        # Biggest first, and only so many: each word costs a recogniser pass
        # (30-60 ms) and the brand is the biggest print, so a picture full of
        # small print (ingredients, addresses) is cut short where it matters least.
        boxes.sort(key=lambda quad: -cv2.contourArea(quad))
        boxes = [quad for quad in boxes
                 if _short_side(quad) * min(sx, sy) >= MIN_TEXT_PX][:MAX_LINES]

        lines = []
        for group in _same_axis_groups([_long_side_first(quad) for quad in boxes]):
            for corners, (text, confidence) in self._read_group(grey, group):
                if not text:
                    continue
                x0, y0 = corners.min(axis=0)
                x1, y1 = corners.max(axis=0)
                x0, y0 = max(0, int(x0 * sx)), max(0, int(y0 * sy))
                x1 = min(width, int(np.ceil(x1 * sx)))
                y1 = min(height, int(np.ceil(y1 * sy)))
                lines.append(TextLine(text, confidence, (x0, y0, x1 - x0, y1 - y0)))
        lines.sort(key=lambda line: (line.box[1] + line.box[3] / 2, line.box[0]))
        return lines

    def _read_group(self, grey: np.ndarray, group: list[np.ndarray]):
        """Read boxes that share an axis, all the same way up: the way the biggest ones vote for.

        A single box read both ways is a poor judge of which way is up: upside
        down, "TATA" reads "vivi" at confidence 0.99 and "5KG" reads "oxs" at
        0.98. The recogniser's certainty -- how far its chosen letter's score
        stands above the runner-up's -- is the better judge: on 360 printed
        test words (30 words x 4 fonts x 3 print styles) it picked the right
        way up 90% of the time, against 86% for the confidence. Several lines
        on one face of a sack agree on "up", so the VOTERS biggest boxes are
        read both ways and their certainties summed; that decides for the
        whole set, and the rest are read once.
        """
        votes = 0.0
        both_ways = []
        for corners in group[:VOTERS]:
            forward = self._recognise(grey, corners)
            backward = self._recognise(grey, np.roll(corners, 2, axis=0))
            votes += forward[2] - backward[2]
            both_ways.append((forward, backward))
        upright = votes >= 0
        for i, corners in enumerate(group):
            if not upright:
                corners = np.roll(corners, 2, axis=0)
            reading = both_ways[i][0 if upright else 1] if i < len(both_ways)                 else self._recognise(grey, corners)
            yield corners, reading[:2]

    def _recognise(self, grey: np.ndarray, corners: np.ndarray) -> tuple[str, float, float]:
        """Read one box, its first edge laid along the top: (text, confidence, certainty).

        Text like "net wt 25kg"; confidence is the mean character probability,
        certainty the mean logit margin (see _ctc_decode and _read_group).

        The recogniser's input is a fixed 100x32, room for about 8 letters at a
        legible width. A whole line such as "NET WT 25KG" squashed into it
        comes back "netwt2skg" -- the 5 is too narrow to be a 5. So the box is
        first laid out at its own proportions and cut at the gaps between
        words (_word_spans), and each word is read on its own.
        """
        long_side = np.linalg.norm(corners[1] - corners[0])
        short_side = np.linalg.norm(corners[3] - corners[0]) or 1.0
        h = RECOGNIZER_SIZE[1]
        w = int(np.clip(round(h * long_side / short_side), h, 20 * h))
        target = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
        warp = cv2.getPerspectiveTransform(corners.astype(np.float32), target)
        strip = cv2.warpPerspective(grey, warp, (w, h), flags=cv2.INTER_LINEAR,
                                    borderMode=cv2.BORDER_REPLICATE)
        words, scores, margins = [], [], []
        for x0, x1 in _word_spans(strip):
            blob = cv2.dnn.blobFromImage(strip[:, x0:x1], scalefactor=1 / 127.5,
                                         size=RECOGNIZER_SIZE, mean=127.5)
            self._recognizer.setInput(blob)
            text, char_scores, char_margins = _ctc_decode(self._recognizer.forward()[:, 0, :])
            if text:
                words.append(text)
                scores.extend(char_scores)
                margins.extend(char_margins)
        if not words:
            return "", 0.0, 0.0
        return " ".join(words), float(np.mean(scores)), float(np.mean(margins))


def _word_spans(strip: np.ndarray) -> list[tuple[int, int]]:
    """Column ranges of the words in a 32 px tall line of text, cut at the wide gaps.

    Ink is whichever of Otsu's two classes is the smaller -- dark print on a
    pale sack and pale print on a red one alike. A run of ink-free columns at
    least WORD_GAP x the height of the letters is a space between words. The
    letters' height, not the strip's: the detector's box overhangs the text by
    up to half again. Measured on "NET WT 25KG" in Hershey Simplex: letters 19
    px tall, gaps between letters 1-3 px, between words 7 px. A line no wider than SPLIT_ASPECT x its height
    already fits the recogniser and is not cut at all, which also keeps short
    words from being split on a wide letter gap.
    """
    h, w = strip.shape
    if w <= SPLIT_ASPECT * h:
        return [(0, w)]
    _, binary = cv2.threshold(strip, 0, 1, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    ink = binary if binary.mean() < 0.5 else 1 - binary
    # Ignore the top and bottom rows: the detector's box overhangs the line, and
    # a neighbouring line or the sack's seam would bridge every gap there.
    margin = h // 8
    has_ink = ink[margin:h - margin].sum(axis=0) > 0
    letter_rows = np.count_nonzero(ink.sum(axis=1) > 0.02 * w)
    gap = max(3, int(round(WORD_GAP * letter_rows)))
    spans, start, blank = [], None, 0
    for x, inked in enumerate(has_ink):
        if inked:
            if start is None:
                start = x
            blank = 0
        elif start is not None:
            blank += 1
            if blank >= gap:
                spans.append((start, x - blank + 1))
                start, blank = None, 0
    if start is not None:
        spans.append((start, w - blank))
    # A little background either side, as the recogniser was trained with.
    pad = h // 4
    spans = [(max(0, a - pad), min(w, b + pad)) for a, b in spans if b - a >= h // 4]
    return spans or [(0, w)]


def _read_net(path: Path, engine: str):
    """cv2.dnn.readNet on the engine that runs this model fastest, where there is a choice.

    OpenCV 5 has two DNN engines and they disagree on speed per model, by a lot.
    Measured on this repo's 8-core laptop CPU (median of 8, OpenCV 5.0.0):

        detector, 736x480     new engine 130 ms    classic 800 ms
        recogniser, 1 line    new engine 120 ms    classic  32 ms

    Outputs match to 1e-4 either way. OpenCV 4.x has only the classic engine
    and no engine argument, hence the fallback.
    """
    flag = getattr(cv2.dnn, engine, None)
    if flag is not None:
        try:
            return cv2.dnn.readNet(str(path), "", "", flag)
        except TypeError:
            pass
    return cv2.dnn.readNet(str(path))


def _short_side(quad: np.ndarray) -> float:
    return float(min(np.linalg.norm(quad - np.roll(quad, -1, axis=0), axis=1)))


def _long_side_first(quad: np.ndarray) -> np.ndarray:
    """Order a box's corners clockwise so the first edge is a long side, running rightwards.

    The detector returns corners in a fixed rotation of the box outline, so for
    a vertical line the "top" edge it hands back is the short one; warping that
    to 100x32 squashes a column of letters into a smear. Starting from the
    corner that makes the first edge a long one lays the line out horizontally
    whichever way the sack lies. Of the two long edges, the one running left
    to right (or downwards, for an exactly vertical box) comes first, so
    upright horizontal text is read the right way up without a flip and boxes
    along one axis agree on which way "forward" is.
    """
    # Clockwise in image coordinates (y down) is a positive shoelace sum.
    x, y = quad[:, 0], quad[:, 1]
    if np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y) < 0:
        quad = quad[::-1]
    edges = np.linalg.norm(quad - np.roll(quad, -1, axis=0), axis=1)
    start = 0 if edges[0] + edges[2] >= edges[1] + edges[3] else 1
    dx, dy = quad[(start + 1) % 4] - quad[start]
    if dx < 0 or (dx == 0 and dy < 0):
        start += 2
    return np.roll(quad, -start, axis=0).astype(np.float32)


def _same_axis_groups(boxes: list[np.ndarray]) -> list[list[np.ndarray]]:
    """Split boxes (largest first, from _long_side_first) into sets along one axis.

    Each box joins the first set whose leading box's line runs within
    SAME_AXIS_DEGREES of its own, either way along. A box that runs the
    opposite way along the axis -- possible near vertical, where "rightwards"
    flips between +89 and -89 degrees -- is turned 180 to match, so "forward"
    means the same thing for every box in a set.
    """
    limit = np.cos(np.radians(SAME_AXIS_DEGREES))
    groups: list[tuple[np.ndarray, list[np.ndarray]]] = []
    for corners in boxes:
        direction = corners[1] - corners[0]
        direction = direction / (np.linalg.norm(direction) or 1.0)
        for reference, members in groups:
            alignment = float(np.dot(direction, reference))
            if abs(alignment) >= limit:
                members.append(corners if alignment > 0 else np.roll(corners, 2, axis=0))
                break
        else:
            groups.append((direction, [corners]))
    return [members for _, members in groups]


def _ctc_decode(logits: np.ndarray) -> tuple[str, list[float], list[float]]:
    """Greedy CTC: best class per time step, collapse repeats, drop blanks.

    Each character's score is the softmax probability at the step it was
    emitted from; a line's confidence is their mean. Blank steps are left out
    on purpose: a box with no text in it is almost all confident blanks, and
    counting those would score junk high. Each character's margin is its
    logit's lead over the runner-up class at that step: softmax saturates near
    1.0 for a confident misreading too, the raw lead keeps growing.
    """
    exp = np.exp(logits - logits.max(axis=1, keepdims=True))
    probs = exp / exp.sum(axis=1, keepdims=True)
    best = probs.argmax(axis=1)
    ranked = np.sort(logits, axis=1)
    lead = ranked[:, -1] - ranked[:, -2]
    chars, scores, margins, previous = [], [], [], 0
    for step, cls in enumerate(best):
        if cls != 0 and cls != previous:
            chars.append(CHARSET[cls - 1])
            scores.append(float(probs[step, cls]))
            margins.append(float(lead[step]))
        previous = cls
    return "".join(chars), scores, margins


# -- naming suggestion -------------------------------------------------------------

# Readings below this are left out of a label. Measured on 36 sack crops from
# the first belt clip: the ~215 junk readings (Chinese print, creases, the
# belt) scored median 0.43, and 2% of them reached 0.8; correct readings of
# MONOSODIUM scored 0.74-0.98, median ~0.85. Clean painted print reads at
# 0.84-1.0 (tests/test_item_text.py). 0.8 lets through a little junk and keeps
# most real words -- and junk that gets through is outvoted once a group's
# pictures are pooled (step 4 of label_from_texts).
DEFAULT_MIN_CONFIDENCE = 0.8

# Pack weights: "25KG", "500G", "5LTR", also at the end of a merged line like
# "NETWT25KG" (the detector often boxes "NET WT 25KG" as one line). The digits
# must follow a letter or start the token, so a batch number ending in G is not
# taken for 345678 grams. The CRNN cannot read a ".", so "1.5kg" arrives as
# "15KG" -- wrong, but weight-shaped, and a person confirms the name anyway.
_UNITS = "KGS|KG|GMS|GM|GRAMS|GRAM|G|LTR|LT|L|ML"
_WEIGHT = re.compile(rf"(?:^|(?<=[A-Z]))([1-9]\d{{0,3}})({_UNITS})$")
_UNIT = re.compile(rf"^({_UNITS})$")

# What every pack says and no tag needs: regulatory boilerplate, not product.
_BOILERPLATE = {
    "NET", "WT", "WEIGHT", "NETWT", "NETWEIGHT", "MRP", "RS", "INCL", "OF", "ALL",
    "TAXES", "BATCH", "LOT", "NO", "MFG", "MFD", "EXP", "DATE", "BEST", "BEFORE",
    "USE", "BY", "PACKED", "PKD", "ON", "MADE", "IN", "INDIA", "CHINA", "THE",
    "AND", "FOR", "QTY", "CONTENT", "CONTENTS", "PRODUCT", "STORE", "KEEP", "DRY",
    "PLACE", "CUSTOMER", "CARE", "WWW", "COM", "LTD", "PVT", "CO",
}

MAX_LABEL_WORDS = 3   # brand + product is the useful part; more is a sentence

# Two readings this similar (difflib ratio) are taken for one word misread.
# Measured on the belt clip's MSG sacks: MONOSODIUM / MONOREDIUM 0.80,
# GLUTAMATE / GLUTOMOLE 0.78, while different words on one pack sit far below
# (MONOSODIUM / GLUTAMATE 0.11). Chained: MONOSODIYM joins via MONOSODIUM even
# though it is only 0.70 from MONOREDIUM.
SAME_WORD = 0.75

# A reading this close to a boilerplate word is that word misread ("NETI").
# Stricter than SAME_WORD, so real product words near boilerplate survive:
# KEEN is 0.75 from KEEP, INDIAN is 0.91 from INDIA (and is dropped).
LIKE_BOILERPLATE = 0.8


def _similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def _is_boilerplate(word: str) -> bool:
    if word in _BOILERPLATE:
        return True
    # Misreadings too, but only against words of 3+ letters: "ONE" is not "ON".
    return any(len(common) >= 3 and _similarity(word, common) >= LIKE_BOILERPLATE
               for common in _BOILERPLATE)


def _tokens(lines: list[TextLine], min_confidence: float):
    """(WORD, weight of evidence, line index) for each word of each confident line."""
    for index, line in enumerate(lines):
        if line.confidence < min_confidence:
            continue
        # Evidence = print height x confidence. Height is the box's short side,
        # so a vertical line on a sack lying sideways is not mistaken for giant
        # print. (A tilted line's axis-aligned box overstates it a little.)
        evidence = max(1, min(line.box[2], line.box[3])) * line.confidence
        for word in line.text.upper().split():
            word = re.sub(r"[^0-9A-Z]", "", word)
            if word:
                yield word, evidence, index


def label_from_texts(lines: list[TextLine],
                     min_confidence: float = DEFAULT_MIN_CONFIDENCE) -> str | None:
    """A short tag for an item from its OCR lines, e.g. "EPPEN MSG 25KG", or None.

    `lines` can be one picture's read() or several pictures' pooled -- pooling
    the samples of one item group is the better use, see step 4.

    The heuristic, in order:

    1. Drop readings below `min_confidence`; upper-case the rest, letters and
       digits only.
    2. Find the pack weight: a word ending in one ("25KG", "NETWT25KG"), or a
       number followed by a unit ("25" then "KG", in one line or the next). The weight is what tells two sizes of one brand apart, so it is
       kept; when pictures disagree the best-supported weight wins.
    3. Drop everything else that is not a word: pure numbers (batch, MRP,
       dates, phone numbers), letter/digit mixes (batch codes like "B2304"),
       anything under 3 letters (usually a misread stroke), and packaging
       boilerplate ("NET", "MRP", "PACKED", ...), misread or not: "NETI" is
       "NET" with the T's crossbar read as an extra letter.
    4. Fold misreadings of one word together (SAME_WORD) and rank the words by
       evidence -- print height x confidence, summed over every reading. The
       brand is the biggest print on a pack, and across pooled pictures a word
       read on several of them outranks a one-off misreading. The word is
       spelt as the reading the others agree with most, so MONOSODIUM beats
       MONOSODIYM and MONOREDIUM even when each was read once.
    5. Tag = the top MAX_LABEL_WORDS words, biggest print first -- usually
       brand then product, and the same order whichever way up the item was
       pictured -- then the weight.

    Returns None when nothing survives, so the caller keeps "Type N" rather
    than offering a junk name.
    """
    tokens = list(_tokens(lines, min_confidence))

    weights: dict[str, float] = {}
    words: list[tuple[str, float, int]] = []
    skip_next = False
    for i, (word, evidence, index) in enumerate(tokens):
        if skip_next:
            skip_next = False
            continue
        found = _WEIGHT.search(word)
        if found:
            weight = found.group(1) + found.group(2)
            weights[weight] = weights.get(weight, 0.0) + evidence
            continue      # whatever preceded it on that line is "NET WT"
        if word.isdigit() and len(word) <= 4 and word[0] != "0" and i + 1 < len(tokens)                 and _UNIT.match(tokens[i + 1][0]) and tokens[i + 1][2] - index <= 1:
            weight = word + tokens[i + 1][0]
            weights[weight] = weights.get(weight, 0.0) + evidence
            skip_next = True
            continue
        if word.isalpha() and len(word) >= 3 and not _is_boilerplate(word):
            words.append((word, evidence))

    # Evidence per distinct spelling, then spellings chained into words: any two
    # within SAME_WORD of each other are one word (single linkage).
    evidence_of: dict[str, float] = {}
    for word, evidence in words:
        evidence_of[word] = evidence_of.get(word, 0.0) + evidence
    spellings = sorted(evidence_of, key=lambda w: -evidence_of[w])
    cluster_of = list(range(len(spellings)))

    def root(i: int) -> int:
        while cluster_of[i] != i:
            i = cluster_of[i]
        return i

    for i, a in enumerate(spellings):
        for j in range(i):
            if _similarity(a, spellings[j]) >= SAME_WORD:
                cluster_of[root(i)] = root(j)
    clusters: dict[int, list[str]] = {}
    for i, word in enumerate(spellings):
        clusters.setdefault(root(i), []).append(word)

    def spelling(members: list[str]) -> str:
        # The reading the others agree with most, weighted by evidence: each
        # misreading gets a different letter wrong, so the true spelling sits
        # closest to all of them -- and wins even when no single reading of it
        # outnumbers the misreadings.
        return max(members, key=lambda a: sum(evidence_of[b] * _similarity(a, b) for b in members))

    ranked = sorted(clusters.values(), key=lambda m: -sum(evidence_of[w] for w in m))
    label = [spelling(members) for members in ranked[:MAX_LABEL_WORDS]]
    if weights:
        label.append(max(weights, key=weights.get))
    return " ".join(label) if label else None


# -- convenience -------------------------------------------------------------------

_default_reader: ItemTextReader | None = None


def default_reader() -> ItemTextReader:
    """One shared reader for the process, so the 36 MB of models load once."""
    global _default_reader
    if _default_reader is None:
        _default_reader = ItemTextReader()
    return _default_reader


def load_image(path: str | Path) -> np.ndarray | None:
    """cv2.imread that also copes with non-ASCII Windows paths; None if unreadable."""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def read_image_file(path: str | Path, reader: ItemTextReader | None = None) -> list[TextLine]:
    """Text lines in a picture on disk, e.g. an item_groups sample. [] if unreadable."""
    return (reader or default_reader()).read(load_image(path))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read the printed text off item pictures.")
    parser.add_argument("images", nargs="+", help="picture files (item crops work best)")
    parser.add_argument("--models", default=str(DEFAULT_MODELS_DIR), help="models directory")
    parser.add_argument("--side", type=int, default=DEFAULT_DETECT_SIDE,
                        help="long side the picture is scaled to for detection")
    parser.add_argument("--min-confidence", type=float, default=DEFAULT_MIN_CONFIDENCE,
                        help="readings below this are left out of the suggested label")
    args = parser.parse_args(argv)

    reader = ItemTextReader(args.models, detect_side=args.side)
    if not reader.available:
        print(f"OCR unavailable: {reader.error}", file=sys.stderr)
        return 1

    pooled: list[TextLine] = []
    for path in args.images:
        image = load_image(path)
        if image is None:
            print(f"{path}: cannot read picture", file=sys.stderr)
            continue
        started = time.perf_counter()
        lines = reader.read(image)
        took = (time.perf_counter() - started) * 1000
        print(f"{path}  ({image.shape[1]}x{image.shape[0]}, {took:.0f} ms)")
        for line in lines:
            mark = " " if line.confidence >= args.min_confidence else "?"
            print(f"  {mark} {line.text.upper():<24} {line.confidence:.2f}  box {line.box}")
        if not lines:
            print("    (no text found)")
        print(f"  label: {label_from_texts(lines, args.min_confidence) or '-'}")
        pooled.extend(lines)

    if len(args.images) > 1:
        print(f"\nlabel over all pictures: {label_from_texts(pooled, args.min_confidence) or '-'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
