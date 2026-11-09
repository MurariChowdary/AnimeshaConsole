"""Belt-independent object detection using YOLOX-s and Motion Segmentation.

Combines YOLOX-s across all 80 COCO classes with intelligent foreground motion
detection, ensuring everyday office desk items (cardboard boxes, packages,
containers, bottles, phones) are reliably detected and tracked when moved across
the virtual line, without requiring a conveyor belt.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

MODEL_FILE = "object_detection_yolox_2022nov.onnx"

COCO_CLASSES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat",
    "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack",
    "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket",
    "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake",
    "chair", "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop",
    "mouse", "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush"
]

CLASS_ALIASES = {
    "suitcase": "box / package",
    "book": "box / package",
    "backpack": "box / package",
    "handbag": "box / package",
    "dining table": "table / desk",
    "cell phone": "mobile phone",
    "tv": "monitor / screen",
}

DEFAULT_CONF_FLOOR = 0.12
DEFAULT_NMS_THRESHOLD = 0.45
DEFAULT_INPUT_SIZE = 416
STRIDES = (8, 16, 32)
PAD_VALUE = 114.0

EXCLUDED_CLASSES = {
    "chair", "couch", "bed", "dining table", "refrigerator",
    "microwave", "sink", "tv", "monitor / screen", "cup", "potted plant", "toilet"
}
GOODS_CLASSES = {"box / package", "bottle", "backpack", "suitcase", "handbag", "book", "mobile phone"}


@dataclass
class Detection:
    """One detected object in full-frame pixel coordinates."""

    box: tuple[int, int, int, int]  # x, y, w, h
    score: float
    class_id: int = 0
    label: str = "object"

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


def box_iou(box1: tuple[int, int, int, int], box2: tuple[int, int, int, int]) -> float:
    x1, y1, w1, h1 = box1
    x2, y2, w2, h2 = box2
    xi1 = max(x1, x2)
    yi1 = max(y1, y2)
    xi2 = min(x1 + w1, x2 + w2)
    yi2 = min(y1 + h1, y2 + h2)
    inter = max(0, xi2 - xi1) * max(0, yi2 - yi1)
    union = w1 * h1 + w2 * h2 - inter
    return inter / union if union > 0 else 0.0


class ObjectDetector:
    """Hybrid AI + Motion Object Detector for desk and room testing."""

    def __init__(
        self,
        models_dir: str | Path = "models",
        conf_floor: float = DEFAULT_CONF_FLOOR,
        nms_threshold: float = DEFAULT_NMS_THRESHOLD,
        input_size: int = DEFAULT_INPUT_SIZE,
        allowed_classes: set[int] | set[str] | None = None,
    ) -> None:
        model_path = Path(models_dir) / MODEL_FILE
        if not model_path.exists():
            raise FileNotFoundError(
                f"Model not found: {model_path}\nExpected at {model_path.resolve()}"
            )
        self.net = cv2.dnn.readNet(str(model_path))
        self.conf_floor = conf_floor
        self.nms_threshold = nms_threshold
        self.input_size = input_size

        # MOG2 background subtractor for moving objects on desk/room
        self.fgbg = cv2.createBackgroundSubtractorMOG2(
            history=250, varThreshold=28, detectShadows=False
        )
        self.morph_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))

        self.allowed_class_ids: set[int] | None = None
        if allowed_classes:
            self.allowed_class_ids = set()
            for c in allowed_classes:
                if isinstance(c, int):
                    self.allowed_class_ids.add(c)
                elif isinstance(c, str):
                    c_clean = c.strip().lower()
                    if c_clean in COCO_CLASSES:
                        self.allowed_class_ids.add(COCO_CLASSES.index(c_clean))

    def _detect_desk_boxes(self, frame: np.ndarray) -> list[Detection]:
        """Detect cardboard boxes and packages resting on or moving across the desk."""
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (480, 270), interpolation=cv2.INTER_LINEAR)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        s, v = hsv[:, :, 1], hsv[:, :, 2]
        # Tan/yellow-brown cardboard, white packages, or colored boxes on dark desk
        mask = (((v > 100) & (s > 40)) | (v > 135)).astype(np.uint8) * 255
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        sx, sy = w / 480.0, h / 270.0
        small_area = 480 * 270
        boxes = []
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if 350 < area < (small_area * 0.40):
                bx, by, bw, bh = cv2.boundingRect(cnt)
                aspect = bw / float(bh)
                if 0.25 < aspect < 4.5 and bw > 18 and bh > 18:
                    boxes.append(
                        Detection(
                            box=(int(round(bx * sx)), int(round(by * sy)), int(round(bw * sx)), int(round(bh * sy))),
                            score=0.70,
                            class_id=28,
                            label="box / package",
                        )
                    )
        return boxes

    def detect(
        self, frame: np.ndarray, roi: tuple[int, int, int, int] | None = None
    ) -> list[Detection]:
        """Detect objects using fused YOLOX AI + Fast 360p Motion segmentation."""
        # 1. AI Detections via YOLOX
        ai_dets = self._detect_ai(frame, roi)

        # 2. Motion Detections via MOG2
        motion_dets = self._detect_motion(frame, roi)

        # 3. Fuse Detections:
        fused: list[Detection] = []
        used_ai = set()

        for md in motion_dets:
            matched_ai = None
            best_iou = 0.0
            for idx, ad in enumerate(ai_dets):
                iou = box_iou(md.box, ad.box)
                if iou > 0.15 and iou > best_iou:
                    best_iou = iou
                    matched_ai = (idx, ad)

            if matched_ai is not None:
                idx, ad = matched_ai
                used_ai.add(idx)
                fused.append(
                    Detection(
                        box=md.box,
                        score=max(ad.score, 0.75),
                        class_id=ad.class_id,
                        label=ad.label,
                    )
                )
            else:
                fused.append(md)

        # Add remaining high-confidence AI detections that weren't moving
        for idx, ad in enumerate(ai_dets):
            if idx not in used_ai and ad.score >= 0.25:
                fused.append(ad)

        return fused

    def _detect_motion(
        self, frame: np.ndarray, roi: tuple[int, int, int, int] | None = None
    ) -> list[Detection]:
        orig_h, orig_w = frame.shape[:2]
        # Fast downscaled motion subtraction (11ms vs 81ms on 1080p)
        target_w, target_h = 640, 360
        small = cv2.resize(frame, (target_w, target_h), interpolation=cv2.INTER_LINEAR)
        fgmask = self.fgbg.apply(small)
        fgmask = cv2.morphologyEx(fgmask, cv2.MORPH_OPEN, self.morph_kernel)
        fgmask = cv2.morphologyEx(fgmask, cv2.MORPH_CLOSE, self.morph_kernel)

        contours, _ = cv2.findContours(fgmask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        dets = []
        scale_x = orig_w / float(target_w)
        scale_y = orig_h / float(target_h)
        small_area = target_w * target_h

        # Active desk area cutoffs (ignore ceiling lights, door top lintel, floor edge reflection)
        top_cutoff = int(target_h * 0.20)
        bottom_cutoff = int(target_h * 0.95)

        for cnt in contours:
            area = cv2.contourArea(cnt)
            # Detect boxes & packages sliding on desk (threshold 250 px at 360p)
            if 250 < area < (small_area * 0.45):
                bx, by, bw, bh = cv2.boundingRect(cnt)
                # Ignore top ceiling / door frame and bottom-most reflection
                if by < top_cutoff or (by + bh) > bottom_cutoff:
                    continue
                if bw < 20 or bh < 20:
                    continue
                aspect = bw / float(bh)
                # Only keep reasonable item aspects (rejection of long door beams or light streaks)
                if 0.35 <= aspect <= 2.8:
                    dets.append(
                        Detection(
                            box=(
                                int(round(bx * scale_x)),
                                int(round(by * scale_y)),
                                int(round(bw * scale_x)),
                                int(round(bh * scale_y)),
                            ),
                            score=0.75,
                            class_id=28,  # suitcase/box
                            label="box / package",
                        )
                    )
        return dets

    def _detect_ai(
        self, frame: np.ndarray, roi: tuple[int, int, int, int] | None = None
    ) -> list[Detection]:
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

        return self._decode(raw, ratio, rx, ry, orig_h=frame.shape[0])

    def _decode(
        self, raw: np.ndarray, ratio: float, offset_x: int, offset_y: int, orig_h: int = 1080
    ) -> list[Detection]:
        predictions = raw[0].astype(np.float32)
        grids, strides = _anchor_grid(self.input_size)

        centres = (predictions[:, :2] + grids[0]) * strides[0]
        sizes = np.exp(predictions[:, 2:4]) * strides[0]

        obj_conf = predictions[:, 4]
        class_probs = predictions[:, 5:]
        scores = obj_conf[:, None] * class_probs

        class_ids = np.argmax(scores, axis=1)
        max_scores = scores[np.arange(len(scores)), class_ids]

        # Class-specific confidence thresholds:
        # person (0): >= 0.38 (rejects chair backrests and ambient false positives)
        # goods/packages (suitcase 28, book 73, backpack 24, handbag 26): >= 0.12
        # bottle (39): >= 0.20
        # others: >= 0.25
        thresh_arr = np.full(len(class_ids), 0.25, dtype=np.float32)
        thresh_arr[class_ids == 0] = 0.38
        package_cids = [28, 73, 24, 26]
        thresh_arr[np.isin(class_ids, package_cids)] = 0.12
        thresh_arr[class_ids == 39] = 0.20

        keep = max_scores >= thresh_arr
        if self.allowed_class_ids is not None:
            class_mask = np.isin(class_ids, list(self.allowed_class_ids))
            keep = keep & class_mask

        if not np.any(keep):
            return []

        centres = centres[keep]
        sizes = sizes[keep]
        max_scores = max_scores[keep]
        class_ids = class_ids[keep]

        boxes = np.empty_like(centres)
        boxes[:, 0] = centres[:, 0] - sizes[:, 0] / 2.0
        boxes[:, 1] = centres[:, 1] - sizes[:, 1] / 2.0

        rects = np.concatenate([boxes, sizes], axis=1)
        indices = cv2.dnn.NMSBoxes(
            rects.tolist(), max_scores.tolist(), self.conf_floor, self.nms_threshold
        )
        if len(indices) == 0:
            return []

        detections = []
        for i in np.array(indices).flatten():
            x, y, w, h = rects[i] / ratio
            score = float(max_scores[i])
            cid = int(class_ids[i])
            base_label = COCO_CLASSES[cid] if cid < len(COCO_CLASSES) else f"class_{cid}"

            # Exclude furniture and non-item clutter
            if base_label in EXCLUDED_CLASSES:
                continue

            label = CLASS_ALIASES.get(base_label, base_label)

            box_x = int(round(x)) + offset_x
            box_y = int(round(y)) + offset_y
            box_w = int(round(w))
            box_h = int(round(h))

            if box_w < 15 or box_h < 15:
                continue

            # Ceiling exclusion: skip any object centered in the upper 18% of frame
            if (box_y + box_h * 0.5) < (orig_h * 0.18):
                continue

            # Person geometric sanity:
            # Reject office chair backrest or distant people 100m away
            if label == "person":
                if box_h < 135 or box_w < 50 or (box_h / max(1, box_w)) < 1.15:
                    continue

            # Box / package aspect ratio sanity: reject long thin beams
            if label == "box / package":
                if (box_w / max(1, box_h)) > 3.5 or (box_h / max(1, box_w)) > 3.5:
                    continue

            detections.append(
                Detection(
                    box=(box_x, box_y, box_w, box_h),
                    score=score,
                    class_id=cid,
                    label=label,
                )
            )
        return detections