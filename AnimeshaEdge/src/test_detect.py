"""Belt-independent multi-instance object detection for AnimeshaAI Test Mode.

Primary engine: YOLO-World v2 ONNX (`yolov8m-worldv2_boxes.onnx` / `yolov8s-worldv2_boxes.onnx`)
running via ONNX Runtime with custom cardboard-box/carton/package vocabulary baked into the
graph, class-aware NMS, and composite-container de-nesting so every individual physical box
(stacked vertically, touching side-by-side, partially occluded, or carried by a person) is
detected as an independent instance without colour-mask merging.

Legacy fallback: YOLOX-s COCO ONNX (`object_detection_yolox_2022nov.onnx`) via OpenCV DNN,
preserved for backward compatibility and A/B experiments.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("test_detect")

PREFERRED_MODEL_FILE = "yolov8s-worldv2_boxes.onnx"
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

DEFAULT_YOLO_WORLD_CLASSES = [
    "cardboard box",
    "shipping carton",
    "person",
    "bottle",
    "backpack",
    "suitcase",
    "handbag",
    "chair",
    "laptop",
    "mobile phone",
    "book",
    "sofa",
    "curtain",
    "picture frame",
    "table",
    "paper gift bag",
    "plastic bag",
]

YOLO_WORLD_BOX_NAMES = {"cardboard box", "flat cardboard box", "shipping carton", "box", "carton", "package", "suitcase", "sack", "bag"}
YOLO_WORLD_IGNORE_NAMES = {
    "sofa", "couch", "curtain", "picture frame", "table", "dining table",
    "bed", "refrigerator", "microwave",
    "sink", "tv", "monitor", "toilet", "potted plant",
}

# Canonical COCO class IDs so tracker, crossing counter, and UI stay 100% unified
CANONICAL_NAME_MAP: dict[str, tuple[int, str]] = {
    "cardboard box": (28, "box / package"),
    "flat cardboard box": (28, "box / package"),
    "shipping carton": (28, "box / package"),
    "box": (28, "box / package"),
    "carton": (28, "box / package"),
    "package": (28, "box / package"),
    "suitcase": (28, "box / package"),
    "paper gift bag": (28, "sack / bag"),
    "plastic bag": (28, "sack / bag"),
    "sack": (28, "sack / bag"),
    "bag": (28, "sack / bag"),
    "fertilizer bag": (28, "sack / bag"),
    "pouch": (28, "sack / bag"),
    "handbag": (28, "sack / bag"),
    "backpack": (28, "sack / bag"),
    "person": (0, "person"),
    "bottle": (39, "bottle"),
    "chair": (56, "chair"),
    "laptop": (63, "laptop"),
    "mobile phone": (67, "mobile phone"),
    "cell phone": (67, "mobile phone"),
    "book": (73, "book"),
}

CLASS_ALIASES = {
    "dining table": "table / desk",
    "cell phone": "mobile phone",
    "tv": "monitor / screen",
}

DEFAULT_CONF_FLOOR = 0.16
DEFAULT_NMS_THRESHOLD = 0.50
DEFAULT_INPUT_SIZE = 640
STRIDES = (8, 16, 32)
PAD_VALUE = 114.0

EXCLUDED_CLASSES = {
    "couch", "bed", "dining table", "refrigerator",
    "microwave", "sink", "tv", "monitor / screen", "cup", "potted plant", "toilet"
}
GOODS_CLASSES = {
    "box / package", "sack / bag", "bottle", "backpack", "suitcase",
    "handbag", "book", "mobile phone", "chair", "laptop"
}


@dataclass
class Detection:
    """One independently detected object instance in full-frame pixel coordinates."""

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


def letterbox_yolo(image: np.ndarray, input_size: int = 640) -> tuple[np.ndarray, float, int, int]:
    """Centered letterbox + RGB [0,1] NCHW preprocessing for YOLOv8 / YOLO-World ONNX."""
    h, w = image.shape[:2]
    ratio = min(input_size / float(h), input_size / float(w))
    nw, nh = int(round(w * ratio)), int(round(h * ratio))
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    dw = (input_size - nw) / 2.0
    dh = (input_size - nh) / 2.0
    top, bottom = int(round(dh - 0.1)), int(round(dh + 0.1))
    left, right = int(round(dw - 0.1)), int(round(dw + 0.1))
    padded = cv2.copyMakeBorder(
        resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=(114, 114, 114)
    )
    rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
    blob = rgb.transpose(2, 0, 1)[np.newaxis, ...].astype(np.float32) / 255.0
    return blob, ratio, left, top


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


def _containment_ratio(child: tuple[int, int, int, int], parent: tuple[int, int, int, int]) -> float:
    cx, cy, cw, ch = child
    px, py, pw, ph = parent
    ix1, iy1 = max(cx, px), max(cy, py)
    ix2, iy2 = min(cx + cw, px + pw), min(cy + ch, py + ph)
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    c_area = max(1, cw * ch)
    return inter / float(c_area)


def _denest_composite_boxes(dets: list[Detection]) -> list[Detection]:
    """Suppress merged parent containers when 2+ separate physical child boxes exist inside them.

    On tight vertical stacks or side-by-side touching boxes, neural detectors sometimes emit
    both an enclosing group box AND each individual box inside it. Whenever a larger box
    contains >=2 mostly non-overlapping smaller boxes covering >=60% of its area, drop the
    composite container and retain the individual physical box instances.
    """
    if len(dets) < 3:
        return dets

    drop: set[int] = set()
    for i, parent in enumerate(dets):
        px, py, pw, ph = parent.box
        p_area = float(pw * ph)
        children: list[tuple[int, tuple[int, int, int, int], float]] = []
        for j, child in enumerate(dets):
            if i == j:
                continue
            c_area = float(child.box[2] * child.box[3])
            if c_area < p_area * 0.78 and _containment_ratio(child.box, parent.box) >= 0.72:
                children.append((j, child.box, c_area))

        if len(children) >= 2:
            non_ov: list[tuple[int, tuple[int, int, int, int], float]] = []
            for c in sorted(children, key=lambda x: -x[2]):
                if all(box_iou(c[1], k[1]) < 0.30 for k in non_ov):
                    non_ov.append(c)
            if len(non_ov) >= 2:
                covered = sum(c[2] for c in non_ov)
                if covered >= p_area * 0.60:
                    drop.add(i)

    return [d for idx, d in enumerate(dets) if idx not in drop]


DEFAULT_MODELS_DIR = Path(__file__).resolve().parent.parent / "models"


class ObjectDetector:
    """Multi-instance neural object detector for Test Mode (YOLO-World ONNX + YOLOX fallback)."""

    @staticmethod
    def _parse_allowed_classes(allowed_classes) -> set[int] | None:
        if allowed_classes is None:
            return None
        cids: set[int] = set()
        for c in allowed_classes:
            if isinstance(c, int):
                cids.add(c)
                continue
            c_clean = str(c).strip().lower()
            if c_clean in ("box / package", "package", "box", "cardboard box", "carton"):
                cids.add(28)
                for pkg in ("suitcase", "backpack", "handbag", "book"):
                    if pkg in COCO_CLASSES:
                        cids.add(COCO_CLASSES.index(pkg))
            elif c_clean in ("table / desk", "desk"):
                if "dining table" in COCO_CLASSES:
                    cids.add(COCO_CLASSES.index("dining table"))
            elif c_clean in ("mobile phone", "phone"):
                if "cell phone" in COCO_CLASSES:
                    cids.add(COCO_CLASSES.index("cell phone"))
            elif c_clean in COCO_CLASSES:
                cids.add(COCO_CLASSES.index(c_clean))
        return cids

    def __init__(
        self,
        models_dir: str | Path | None = None,
        conf_floor: float = DEFAULT_CONF_FLOOR,
        nms_threshold: float = DEFAULT_NMS_THRESHOLD,
        input_size: int = DEFAULT_INPUT_SIZE,
        allowed_classes: set[int] | set[str] | None = None,
        enable_motion: bool = False,
        model_filename: str | None = None,
    ) -> None:
        mdir = Path(models_dir) if models_dir and str(models_dir) != "models" else DEFAULT_MODELS_DIR
        self.models_dir = mdir

        # Select preferred YOLO-World box detector if available, else fallback to YOLOX
        candidates = []
        if model_filename:
            candidates.append(mdir / model_filename)
        candidates.extend([
            mdir / PREFERRED_MODEL_FILE,
            mdir / "yolov8s-worldv2_boxes.onnx",
            mdir / MODEL_FILE,
            Path("models") / PREFERRED_MODEL_FILE,
            Path("models") / MODEL_FILE,
        ])
        model_path = next((p for p in candidates if p.exists()), None)
        if model_path is None:
            raise FileNotFoundError(
                f"No supported ONNX detection model found in {mdir.resolve()}"
            )

        self.conf_floor = conf_floor
        self.nms_threshold = nms_threshold
        self.input_size = input_size
        self.enable_motion = enable_motion
        self.allowed_class_ids = self._parse_allowed_classes(allowed_classes)

        self.backend = "yolox"
        self.net = None
        self.ort_session = None
        self.ort_input_name = ""
        self.ort_input_size = 640
        self.yw_classes: list[str] = list(DEFAULT_YOLO_WORLD_CLASSES)
        self.model_filename = ""

        # Optional MOG2 subtractor for motion diagnostics (never creates object identities)
        self.fgbg = cv2.createBackgroundSubtractorMOG2(
            history=250, varThreshold=28, detectShadows=False
        )
        self.morph_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))

        if not self._load_model(model_path):
            raise RuntimeError(f"Failed to load ONNX detection model: {model_path}")

    def _load_model(self, target: Path) -> bool:
        """Load ONNX weights into either ONNX Runtime (YOLO-World/YOLOv8/YOLO11) or OpenCV DNN (YOLOX)."""
        name_lower = target.name.lower()
        sidecar = target.with_suffix(".classes.json")
        is_yolo_world = (
            "world" in name_lower
            or "yoloe" in name_lower
            or sidecar.exists()
            or "yolov8" in name_lower
            or "yolo11" in name_lower
        )

        if is_yolo_world:
            try:
                import onnxruntime as ort

                # Prevent OpenCV from competing with ONNX Runtime & FFmpeg across all 12 CPU threads
                cv2.setNumThreads(2)
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 4
                opts.inter_op_num_threads = 1
                opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                sess = ort.InferenceSession(
                    str(target), sess_options=opts, providers=["CPUExecutionProvider"]
                )
                inp = sess.get_inputs()[0]
                in_shape = inp.shape
                fixed_sz = int(in_shape[2]) if len(in_shape) >= 4 and isinstance(in_shape[2], int) else 640

                classes = list(DEFAULT_YOLO_WORLD_CLASSES)
                if sidecar.exists():
                    try:
                        meta = json.loads(sidecar.read_text(encoding="utf-8"))
                        if isinstance(meta.get("classes"), list) and meta["classes"]:
                            classes = [str(c).strip().lower() for c in meta["classes"]]
                    except Exception as e:
                        log.warning(f"Failed reading class sidecar {sidecar}: {e}")

                self.ort_session = sess
                self.ort_input_name = inp.name
                self.ort_input_size = fixed_sz
                self.input_size = fixed_sz
                self.yw_classes = classes
                self.net = None
                self.backend = "yolo_world"
                self.model_filename = target.name
                log.info(
                    f"Loaded YOLO-World ONNX model: {target.name} ({fixed_sz}p, {len(classes)} classes)"
                )
                return True
            except Exception as e:
                log.error(f"ONNX Runtime failed to load {target.name}: {e}")
                return False

        # Legacy YOLOX path via OpenCV DNN
        try:
            new_net = cv2.dnn.readNet(str(target))
            self.net = new_net
            self.ort_session = None
            self.backend = "yolox"
            self.model_filename = target.name
            log.info(f"Loaded YOLOX DNN model: {target.name}")
            return True
        except Exception as e:
            log.error(f"OpenCV DNN failed to load {target.name}: {e}")
            return False

    def update_params(
        self,
        input_size: int | None = None,
        conf_floor: float | None = None,
        nms_threshold: float | None = None,
        allowed_classes: list[str] | set[str] | None = None,
        enable_motion: bool | None = None,
    ) -> None:
        """Update detection hyperparameters at runtime without restarting."""
        if input_size is not None and self.backend == "yolox" and int(input_size) != self.input_size:
            self.input_size = int(input_size)
        if conf_floor is not None:
            self.conf_floor = float(conf_floor)
        if nms_threshold is not None:
            self.nms_threshold = float(nms_threshold)
        if enable_motion is not None:
            self.enable_motion = bool(enable_motion)
        if allowed_classes is not None:
            self.allowed_class_ids = self._parse_allowed_classes(allowed_classes)

    def switch_model(self, model_filename: str, models_dir: Path | str | None = None) -> bool:
        """Load and hot-swap detection weights at runtime."""
        mdir = Path(models_dir) if models_dir else self.models_dir
        target = mdir / model_filename
        if not target.exists():
            return False
        return self._load_model(target)

    def detect(
        self, frame: np.ndarray, roi: tuple[int, int, int, int] | None = None
    ) -> list[Detection]:
        """Detect independent object instances in the frame."""
        if self.backend == "yolo_world" and self.ort_session is not None:
            dets = self._detect_yolo_world(frame, roi)
        else:
            dets = self._detect_ai(frame, roi)

        if self.enable_motion:
            _ = self._detect_motion(frame, roi)

        return dets

    def _detect_yolo_world(
        self, frame: np.ndarray, roi: tuple[int, int, int, int] | None = None
    ) -> list[Detection]:
        """Pure neural multi-instance detection via YOLO-World ONNX Runtime."""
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

        reg_h, reg_w = region.shape[:2]
        blob, ratio, pad_x, pad_y = letterbox_yolo(region, self.ort_input_size)
        raw = self.ort_session.run(None, {self.ort_input_name: blob})[0]  # (1, 4+nc, N)
        preds = raw[0].T  # (N, 4+nc)
        xywh = preds[:, :4]
        cls_scores = preds[:, 4:]
        raw_cids = np.argmax(cls_scores, axis=1)
        max_scores = cls_scores[np.arange(len(raw_cids)), raw_cids]

        base_floor = max(0.08, float(self.conf_floor))
        box_floor = base_floor
        person_floor = max(base_floor, 0.30)
        chair_floor = max(base_floor, 0.35)
        min_keep = min(base_floor, box_floor)

        keep = max_scores >= min_keep
        if not np.any(keep):
            return []

        xywh = xywh[keep]
        raw_cids = raw_cids[keep]
        max_scores = max_scores[keep]

        x1 = (xywh[:, 0] - xywh[:, 2] / 2.0 - pad_x) / ratio
        y1 = (xywh[:, 1] - xywh[:, 3] / 2.0 - pad_y) / ratio
        bw = xywh[:, 2] / ratio
        bh = xywh[:, 3] / ratio

        x1 = np.clip(x1, 0, reg_w - 1)
        y1 = np.clip(y1, 0, reg_h - 1)
        bw = np.clip(bw, 1, reg_w - x1)
        bh = np.clip(bh, 1, reg_h - y1)

        # Group by canonical class ID for class-aware NMS
        by_canonical: dict[int, tuple[str, list[list[float]], list[float]]] = {}
        n_classes = len(self.yw_classes)

        for i in range(len(raw_cids)):
            rcid = int(raw_cids[i])
            sc = float(max_scores[i])
            cname = self.yw_classes[rcid] if rcid < n_classes else f"class_{rcid}"
            if cname in YOLO_WORLD_IGNORE_NAMES:
                continue

            canon_cid, canon_label = CANONICAL_NAME_MAP.get(cname, (rcid, cname))
            if self.allowed_class_ids is not None and canon_cid not in self.allowed_class_ids:
                continue

            # Per-category confidence gate
            if canon_cid == 28:
                if sc < box_floor:
                    continue
            elif canon_cid == 0:
                if sc < person_floor:
                    continue
            elif canon_cid == 56 or canon_label == "chair":
                if sc < chair_floor:
                    continue
            else:
                if sc < base_floor:
                    continue

            rw_i, rh_i = float(bw[i]), float(bh[i])
            if rw_i < 16 or rh_i < 16:
                continue

            # Reject degenerate ceiling-light detections (top 12% of frame)
            if (float(y1[i]) + rh_i * 0.5) < (reg_h * 0.12):
                continue

            # Reject impossibly thin edge slivers for boxes
            if canon_cid == 28:
                asp = rw_i / max(1.0, rh_i)
                if asp > 4.2 or asp < 0.24:
                    continue

            rect = [float(x1[i]) + rx, float(y1[i]) + ry, rw_i, rh_i]
            entry = by_canonical.get(canon_cid)
            if entry is None:
                by_canonical[canon_cid] = (canon_label, [rect], [sc])
            else:
                entry[1].append(rect)
                entry[2].append(sc)

        detections: list[Detection] = []
        box_dets: list[Detection] = []
        nms_base = float(self.nms_threshold)

        for canon_cid, (canon_label, rects, scores) in by_canonical.items():
            nms_iou = min(nms_base, 0.45)
            thresh = (
                box_floor
                if canon_cid == 28
                else (
                    person_floor
                    if canon_cid == 0
                    else (chair_floor if (canon_cid == 56 or canon_label == "chair") else base_floor)
                )
            )
            indices = cv2.dnn.NMSBoxes(rects, scores, thresh, nms_iou)
            if len(indices) == 0:
                continue
            for k in np.array(indices).flatten():
                bx, by, bbw, bbh = [int(round(v)) for v in rects[k]]
                det = Detection(
                    box=(bx, by, bbw, bbh),
                    score=float(scores[k]),
                    class_id=canon_cid,
                    label=canon_label,
                )
                if canon_cid == 28:
                    box_dets.append(det)
                else:
                    detections.append(det)

        # De-nest composite box containers when individual physical child boxes exist inside them
        box_dets = _denest_composite_boxes(box_dets)
        detections.extend(box_dets)
        return detections

    def _detect_motion(
        self, frame: np.ndarray, roi: tuple[int, int, int, int] | None = None
    ) -> list[tuple[int, int, int, int]]:
        """Extract foreground motion bounding boxes for diagnostic analysis only."""
        orig_h, orig_w = frame.shape[:2]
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

        top_cutoff = int(target_h * 0.20)
        bottom_cutoff = int(target_h * 0.95)

        for cnt in contours:
            area = cv2.contourArea(cnt)
            if 250 < area < (small_area * 0.45):
                bx, by, bw, bh = cv2.boundingRect(cnt)
                if by < top_cutoff or (by + bh) > bottom_cutoff:
                    continue
                if bw < 20 or bh < 20:
                    continue
                aspect = bw / float(bh)
                if 0.35 <= aspect <= 2.8:
                    dets.append(
                        (
                            int(round(bx * scale_x)),
                            int(round(by * scale_y)),
                            int(round(bw * scale_x)),
                            int(round(bh * scale_y)),
                        )
                    )
        return dets

    def _detect_ai(
        self, frame: np.ndarray, roi: tuple[int, int, int, int] | None = None
    ) -> list[Detection]:
        """Legacy YOLOX COCO detection via OpenCV DNN."""
        if self.net is None:
            return []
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

        base_floor = max(0.08, float(self.conf_floor))
        thresh_arr = np.full(len(class_ids), base_floor, dtype=np.float32)
        thresh_arr[class_ids == 0] = max(0.35, base_floor)

        target_cids = [24, 26, 28, 39, 67, 73]
        target_floor = min(base_floor, 0.14)
        thresh_arr[np.isin(class_ids, target_cids)] = target_floor
        thresh_arr[class_ids == 56] = max(0.35, base_floor)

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
        thresh_arr = thresh_arr[keep]

        boxes = np.empty_like(centres)
        boxes[:, 0] = centres[:, 0] - sizes[:, 0] / 2.0
        boxes[:, 1] = centres[:, 1] - sizes[:, 1] / 2.0
        rects = np.concatenate([boxes, sizes], axis=1)

        keep_indices = []
        for cid in np.unique(class_ids):
            c_mask = np.where(class_ids == cid)[0]
            c_rects = rects[c_mask]
            c_scores = max_scores[c_mask]
            c_thresh = float(thresh_arr[c_mask[0]])
            c_indices = cv2.dnn.NMSBoxes(
                c_rects.tolist(), c_scores.tolist(), c_thresh, self.nms_threshold
            )
            if len(c_indices) > 0:
                keep_indices.extend(c_mask[np.array(c_indices).flatten()])

        if len(keep_indices) == 0:
            return []

        detections = []
        for i in keep_indices:
            x, y, w, h = rects[i] / ratio
            score = float(max_scores[i])
            cid = int(class_ids[i])
            base_label = COCO_CLASSES[cid] if cid < len(COCO_CLASSES) else f"class_{cid}"
            if base_label in EXCLUDED_CLASSES:
                continue

            label = CLASS_ALIASES.get(base_label, base_label)
            box_x = int(round(x)) + offset_x
            box_y = int(round(y)) + offset_y
            box_w = int(round(w))
            box_h = int(round(h))

            if box_w < 15 or box_h < 15:
                continue
            if (box_y + box_h * 0.5) < (orig_h * 0.18):
                continue
            if label == "person":
                if box_h < 135 or box_w < 50 or (box_h / max(1, box_w)) < 1.15:
                    continue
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
