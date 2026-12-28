"""
Modular Object Detector Providers for YOLOX-S and YOLO-World v2.
Supports configurable Non-Maximum Suppression, independent ROI cropping,
and optional, configurable containment filtering and class masking safeguards.
"""

import os
import time
import json
import logging
from typing import List, Dict, Any, Optional, Tuple
import numpy as np
import cv2
import onnxruntime as ort

from .base import ObjectDetectorProvider, InferenceResult, Detection, BoundingBox

log = logging.getLogger("animesha.ai.object_detector")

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

BASE_LOGISTICS_SYNONYMS: Dict[str, List[str]] = {
    "box / package": ["cardboard box", "flat cardboard box", "shipping carton", "package", "parcel", "box", "carton"],
    "sack / bag": [
        "sack", "jute sack", "jute bag", "burlap bag", "burlap sack", "gunny bag",
        "woven sack", "woven bag", "polypropylene bag", "cement bag", "rice bag",
        "filled industrial bag", "industrial pouch", "paper gift bag", "plastic bag", "bag",
    ],
    "sack": [
        "sack", "jute sack", "jute bag", "burlap bag", "burlap sack", "gunny bag",
        "woven sack", "woven bag", "polypropylene bag", "cement bag", "rice bag",
        "filled industrial bag",
    ],
    "bag": ["plastic bag", "paper gift bag", "bag", "sack", "jute bag", "burlap bag", "gunny bag", "woven sack", "woven bag"],
    "package": ["package", "parcel", "shipping carton", "cardboard box", "box", "carton"],
}

CONVEYOR_ALIAS_ADDONS: Dict[str, List[str]] = {
    "box / package": ["suitcase", "backpack", "handbag", "book", "pillow"],
    "sack / bag": ["suitcase", "backpack", "handbag", "pillow"],
    "sack": ["suitcase", "backpack", "handbag", "pillow"],
    "package": ["suitcase", "backpack", "handbag", "pillow"],
}

# Backward-compatible export preserving historical alias dict
LOGISTICS_SYNONYMS: Dict[str, List[str]] = {
    k: list(dict.fromkeys(v + CONVEYOR_ALIAS_ADDONS.get(k, [])))
    for k, v in BASE_LOGISTICS_SYNONYMS.items()
}


def expand_allowed_classes(
    allowed_classes: Optional[List[str]],
    conveyor_alias_fallback: bool = False,
) -> Optional[set[str]]:
    """Normalize and expand allowed class tokens into a lowercase match set.

    Generic categories like 'box / package' or 'sack / bag' expand to genuine packaging
    subclasses. Ambiguous retail classes ('handbag', 'backpack', 'suitcase') are included
    only when explicitly requested or when conveyor_alias_fallback=True.
    """
    if not allowed_classes:
        return None
    expanded: set[str] = set()
    for raw in allowed_classes:
        tok = str(raw).strip().lower()
        if not tok:
            continue
        expanded.add(tok)
        if tok in BASE_LOGISTICS_SYNONYMS:
            expanded.update(BASE_LOGISTICS_SYNONYMS[tok])
        if conveyor_alias_fallback and tok in CONVEYOR_ALIAS_ADDONS:
            expanded.update(CONVEYOR_ALIAS_ADDONS[tok])
    return expanded


def is_class_allowed(
    class_name: str,
    allowed_set: Optional[set[str]],
    conveyor_alias_fallback: bool = False,
) -> bool:
    """Return True if class_name matches allowed_set (with optional synonym expansion)."""
    if allowed_set is None:
        return True
    cname = str(class_name).strip().lower()
    if cname in allowed_set:
        return True
    for target_cat in allowed_set:
        if target_cat in BASE_LOGISTICS_SYNONYMS and cname in BASE_LOGISTICS_SYNONYMS[target_cat]:
            return True
        if conveyor_alias_fallback and target_cat in CONVEYOR_ALIAS_ADDONS and cname in CONVEYOR_ALIAS_ADDONS[target_cat]:
            return True
    return False


def _apply_size_and_containment_filters(
    candidates: List[Detection],
    nms_fn,
    nms_threshold: float,
    containment_filter_enabled: bool,
    containment_threshold: float,
    duplicate_iou_threshold: float,
    min_object_area_pct: Optional[float],
    max_object_height_pct: Optional[float],
    min_aspect_ratio: Optional[float],
    max_aspect_ratio: Optional[float],
    roi: Optional[BoundingBox],
    rejected_class_count: int,
) -> Tuple[List[Detection], Dict[str, Any]]:
    """Shared NMS, resolution-relative size filter, and containment suppression with exact rejection counts."""
    passed_class = len(candidates)
    raw_candidates = passed_class + rejected_class_count
    nms_dets = nms_fn(candidates, nms_threshold=nms_threshold)
    rejected_nms = max(0, passed_class - len(nms_dets))

    ref_area = roi.area if (roi is not None and roi.area > 0) else 1.0
    ref_h = roi.height if (roi is not None and roi.height > 0) else 1.0

    size_filtered: List[Detection] = []
    rejected_size = 0
    for d in nms_dets:
        bw = d.box.width
        bh = d.box.height
        b_area = d.box.area
        area_pct = (b_area / ref_area) * 100.0
        h_pct = (bh / ref_h) * 100.0
        asp = bw / max(1e-5, bh)

        if min_object_area_pct is not None and area_pct < float(min_object_area_pct):
            rejected_size += 1
            continue
        if max_object_height_pct is not None and h_pct > float(max_object_height_pct):
            rejected_size += 1
            continue
        if min_aspect_ratio is not None and asp < float(min_aspect_ratio):
            rejected_size += 1
            continue
        if max_aspect_ratio is not None and asp > float(max_aspect_ratio):
            rejected_size += 1
            continue
        size_filtered.append(d)

    rejected_containment = 0
    final_dets = size_filtered
    if containment_filter_enabled and len(size_filtered) > 1:
        dets_by_area = sorted(size_filtered, key=lambda d: d.box.area, reverse=True)
        suppressed = set()
        for i, parent in enumerate(dets_by_area):
            if id(parent) in suppressed:
                continue
            for child in dets_by_area[i + 1 :]:
                if id(child) in suppressed:
                    continue
                if child.box.containment_ratio(parent.box) >= containment_threshold or child.box.iou(parent.box) >= duplicate_iou_threshold:
                    suppressed.add(id(child))
        final_dets = [d for d in size_filtered if id(d) not in suppressed]
        rejected_containment = len(size_filtered) - len(final_dets)

    diag = {
        "raw_candidates": raw_candidates,
        "passed_confidence": raw_candidates,
        "rejected_class": rejected_class_count,
        "passed_class": passed_class,
        "rejected_nms": rejected_nms,
        "rejected_size": rejected_size,
        "rejected_containment": rejected_containment,
        "accepted": len(final_dets),
    }
    return final_dets, diag


class YOLOXObjectDetector(ObjectDetectorProvider):
    """YOLOX-S Object Detector implementation via ONNX Runtime."""

    def __init__(self, input_size: int = 640):
        self.input_size = input_size
        self.session: Optional[ort.InferenceSession] = None
        self.model_path: Optional[str] = None
        self._strides = (8, 16, 32)
        self._grids, self._expanded_strides = self._generate_grids()

    def _generate_grids(self):
        grids, expanded = [], []
        for stride in self._strides:
            size = self.input_size // stride
            xv, yv = np.meshgrid(np.arange(size), np.arange(size))
            grid = np.stack((xv, yv), 2).reshape(1, -1, 2)
            grids.append(grid)
            expanded.append(np.full((1, grid.shape[1], 1), stride))
        return (
            np.concatenate(grids, 1).astype(np.float32),
            np.concatenate(expanded, 1).astype(np.float32)
        )

    def load(self, model_path: str, **kwargs) -> bool:
        try:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = min(8, os.cpu_count() or 4)
            opts.inter_op_num_threads = 1
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self.session = ort.InferenceSession(model_path, opts, providers=["CPUExecutionProvider"])
            self.model_path = model_path
            try:
                in_shape = self.session.get_inputs()[0].shape
                if len(in_shape) == 4 and isinstance(in_shape[2], int) and in_shape[2] > 0:
                    if self.input_size != int(in_shape[2]):
                        self.input_size = int(in_shape[2])
                        self._grids, self._expanded_strides = self._generate_grids()
            except Exception:
                pass
            return True
        except Exception as e:
            log.error(f"Failed to load YOLOX from {model_path}: {e}")
            return False

    def unload(self) -> None:
        self.session = None

    def is_loaded(self) -> bool:
        return self.session is not None

    def get_info(self) -> Dict[str, Any]:
        return {
            "type": "YOLOX-S",
            "classes": COCO_CLASSES,
            "input_resolution": [self.input_size, self.input_size]
        }

    def detect(self, frame: np.ndarray, 
               confidence_threshold: float = 0.25,
               roi: Optional[BoundingBox] = None,
               containment_filter_enabled: bool = False,
               containment_threshold: float = 0.60,
               class_masking_enabled: bool = False,
               allowed_classes: Optional[List[str]] = None,
               nms_threshold: float = 0.45,
               duplicate_iou_threshold: float = 0.35,
               min_object_area_pct: Optional[float] = None,
               max_object_height_pct: Optional[float] = None,
               min_aspect_ratio: Optional[float] = None,
               max_aspect_ratio: Optional[float] = None,
               conveyor_alias_fallback: bool = False) -> InferenceResult:
        t0 = time.perf_counter()
        orig_h, orig_w = frame.shape[:2]
        
        # Crop ROI if specified
        crop_x1, crop_y1 = 0, 0
        if roi is not None:
            px1, py1, px2, py2 = roi.to_pixel(orig_w, orig_h)
            if px2 > px1 + 2 and py2 > py1 + 2:
                crop = frame[py1:py2, px1:px2]
                crop_w, crop_h = px2 - px1, py2 - py1
                crop_x1, crop_y1 = px1, py1
            else:
                crop = frame
                crop_w, crop_h = orig_w, orig_h
        else:
            crop = frame
            crop_w, crop_h = orig_w, orig_h

        # Preprocessing: letterbox top-left padding with 114
        scale = min(self.input_size / crop_h, self.input_size / crop_w)
        resized_w, resized_h = int(crop_w * scale), int(crop_h * scale)
        resized = cv2.resize(crop, (resized_w, resized_h), interpolation=cv2.INTER_LINEAR)
        padded = np.full((self.input_size, self.input_size, 3), 114.0, dtype=np.float32)
        padded[:resized_h, :resized_w] = resized.astype(np.float32)

        # HWC to BCHW
        blob = np.ascontiguousarray(padded.transpose(2, 0, 1)[np.newaxis, ...])

        # Inference
        input_name = self.session.get_inputs()[0].name
        outputs = self.session.run(None, {input_name: blob})[0]  # [1, 8400, 85]

        # Decode output
        boxes = outputs[..., :4]
        boxes[..., :2] = (boxes[..., :2] + self._grids) * self._expanded_strides
        boxes[..., 2:4] = np.exp(boxes[..., 2:4]) * self._expanded_strides
        
        # Bounding boxes to cx, cy, w, h
        obj_conf = outputs[..., 4:5]
        class_conf = outputs[..., 5:]
        scores = obj_conf * class_conf  # [1, 8400, 80]

        max_scores = np.max(scores[0], axis=-1)
        class_ids = np.argmax(scores[0], axis=-1)
        valid_mask = max_scores >= confidence_threshold

        candidates = []
        rejected_class = 0
        if np.any(valid_mask):
            v_boxes = boxes[0, valid_mask]
            v_scores = max_scores[valid_mask]
            v_classes = class_ids[valid_mask]

            allowed_set = expand_allowed_classes(allowed_classes, conveyor_alias_fallback=conveyor_alias_fallback) if (class_masking_enabled and allowed_classes) else None

            for b, s, c in zip(v_boxes, v_scores, v_classes):
                cx, cy, bw, bh = b
                bx1 = (cx - bw / 2.0) / scale
                by1 = (cy - bh / 2.0) / scale
                bx2 = (cx + bw / 2.0) / scale
                by2 = (cy + bh / 2.0) / scale

                fx1 = max(0.0, min(orig_w, bx1 + crop_x1)) / orig_w
                fy1 = max(0.0, min(orig_h, by1 + crop_y1)) / orig_h
                fx2 = max(0.0, min(orig_w, bx2 + crop_x1)) / orig_w
                fy2 = max(0.0, min(orig_h, by2 + crop_y1)) / orig_h

                c_name = COCO_CLASSES[c] if c < len(COCO_CLASSES) else f"class_{c}"

                if allowed_set is not None and not is_class_allowed(c_name, allowed_set, conveyor_alias_fallback=conveyor_alias_fallback):
                    rejected_class += 1
                    continue

                candidates.append(Detection(
                    box=BoundingBox(fx1, fy1, fx2, fy2),
                    class_id=int(c),
                    class_name=c_name,
                    confidence=float(s)
                ))

        final_detections, diag = _apply_size_and_containment_filters(
            candidates=candidates,
            nms_fn=self._apply_nms,
            nms_threshold=nms_threshold,
            containment_filter_enabled=containment_filter_enabled,
            containment_threshold=containment_threshold,
            duplicate_iou_threshold=duplicate_iou_threshold,
            min_object_area_pct=min_object_area_pct,
            max_object_height_pct=max_object_height_pct,
            min_aspect_ratio=min_aspect_ratio,
            max_aspect_ratio=max_aspect_ratio,
            roi=roi,
            rejected_class_count=rejected_class,
        )

        t1 = time.perf_counter()
        return InferenceResult(
            model_name="YOLOX-S",
            inference_time_ms=(t1 - t0) * 1000.0,
            frame_width=orig_w,
            frame_height=orig_h,
            detections=final_detections,
            diagnostics=diag,
        )

    def _apply_nms(self, dets: List[Detection], nms_threshold: float = 0.45) -> List[Detection]:
        if not dets:
            return []
        dets = sorted(dets, key=lambda d: d.confidence, reverse=True)
        keep = []
        while dets:
            current = dets.pop(0)
            keep.append(current)
            dets = [d for d in dets if (d.class_id != current.class_id or current.box.iou(d.box) < nms_threshold)]
        return keep

    def _apply_containment_filter(self, dets: List[Detection], threshold: float = 0.60) -> List[Detection]:
        """Suppresses child detections largely inside parent container objects and overlapping candidate duplicates."""
        if len(dets) <= 1:
            return dets
        # Sort by area descending so largest objects are tested as containers first
        dets_by_area = sorted(dets, key=lambda d: d.box.area, reverse=True)
        suppressed = set()
        for i, parent in enumerate(dets_by_area):
            if id(parent) in suppressed:
                continue
            for child in dets_by_area[i+1:]:
                if id(child) in suppressed:
                    continue
                # If child is enclosed in parent >= threshold (e.g. nested bottle/logo on sack)
                # OR child has significant IoU with parent (e.g. duplicate stacked box on same bag)
                if child.box.containment_ratio(parent.box) >= threshold or child.box.iou(parent.box) >= 0.35:
                    suppressed.add(id(child))
        return [d for d in dets if id(d) not in suppressed]


class YOLOv8WorldObjectDetector(ObjectDetectorProvider):
    """YOLO-World v2 Object Detector with pre-compiled logistics dictionary."""

    def __init__(self, input_size: int = 640):
        self.input_size = input_size
        self.session: Optional[ort.InferenceSession] = None
        self.classes: List[str] = []
        self.model_path: Optional[str] = None

    def load(self, model_path: str, **kwargs) -> bool:
        try:
            opts = ort.SessionOptions()
            # Empirically on multi-core CPUs, 4 intra-op threads outperforms 2 or 6+ threads
            # by avoiding hyperthread contention in YOLO-World dynamic convolutions.
            opts.intra_op_num_threads = 4 if (os.cpu_count() or 4) >= 4 else 2
            opts.inter_op_num_threads = 1
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self.session = ort.InferenceSession(model_path, opts, providers=["CPUExecutionProvider"])
            self.model_path = model_path

            # Detect fixed square input size directly from ONNX input tensor if defined
            from .belt_inference import accelerator
            self.belt_backend = accelerator(model_path)
            try:
                inp_shape = self.session.get_inputs()[0].shape
                if len(inp_shape) >= 4 and isinstance(inp_shape[2], int) and inp_shape[2] > 0:
                    self.input_size = int(inp_shape[2])
            except Exception:
                pass
            
            # Load companion classes file if present
            classes_file = model_path.replace(".onnx", ".classes.json")
            if os.path.exists(classes_file):
                with open(classes_file, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                    if isinstance(meta, dict) and "classes" in meta and isinstance(meta["classes"], list):
                        self.classes = [str(c).strip().lower() for c in meta["classes"]]
                        if isinstance(meta.get("input_size"), int):
                            self.input_size = int(meta["input_size"])
                    elif isinstance(meta, list):
                        self.classes = [str(c).strip().lower() for c in meta]
                    else:
                        self.classes = [
                            "cardboard box", "shipping carton", "person", "bottle", "backpack",
                            "suitcase", "handbag", "chair", "laptop", "mobile phone", "book",
                            "sofa", "curtain", "picture frame", "table", "paper gift bag", "plastic bag"
                        ]
            else:
                self.classes = [
                    "cardboard box", "shipping carton", "person", "bottle", "backpack",
                    "suitcase", "handbag", "chair", "laptop", "mobile phone", "book",
                    "sofa", "curtain", "picture frame", "table", "paper gift bag", "plastic bag"
                ]
            return True
        except Exception as e:
            log.error(f"Failed to load YOLO-World from {model_path}: {e}")
            return False

    def unload(self) -> None:
        self.belt_backend = None
        self.session = None

    def is_loaded(self) -> bool:
        return self.session is not None

    def get_info(self) -> Dict[str, Any]:
        return {
            "type": "YOLO-World-v2",
            "classes": self.classes,
            "input_resolution": [self.input_size, self.input_size]
        }

    def detect(self, frame: np.ndarray, 
               confidence_threshold: float = 0.25,
               roi: Optional[BoundingBox] = None,
               containment_filter_enabled: bool = False,
               containment_threshold: float = 0.60,
               class_masking_enabled: bool = False,
               allowed_classes: Optional[List[str]] = None,
               nms_threshold: float = 0.45,
               duplicate_iou_threshold: float = 0.35,
               min_object_area_pct: Optional[float] = None,
               max_object_height_pct: Optional[float] = None,
               min_aspect_ratio: Optional[float] = None,
               max_aspect_ratio: Optional[float] = None,
               conveyor_alias_fallback: bool = False) -> InferenceResult:
        t0 = time.perf_counter()
        orig_h, orig_w = frame.shape[:2]

        crop_x1, crop_y1 = 0, 0
        if roi is not None:
            px1, py1, px2, py2 = roi.to_pixel(orig_w, orig_h)
            if px2 > px1 + 2 and py2 > py1 + 2:
                crop = frame[py1:py2, px1:px2]
                crop_w, crop_h = px2 - px1, py2 - py1
                crop_x1, crop_y1 = px1, py1
            else:
                crop = frame
                crop_w, crop_h = orig_w, orig_h
        else:
            crop = frame
            crop_w, crop_h = orig_w, orig_h

        # Preprocessing
        scale = min(self.input_size / crop_h, self.input_size / crop_w)
        resized_w, resized_h = int(crop_w * scale), int(crop_h * scale)
        resized = cv2.resize(crop, (resized_w, resized_h), interpolation=cv2.INTER_LINEAR)
        # Keep the exact 640 input and top-left letterbox. Convert only the
        # visible pixels, directly into the final contiguous RGB planes.
        blob = np.full((1, 3, self.input_size, self.input_size), np.float32(114)/255, dtype=np.float32)
        np.divide(resized[:, :, ::-1].transpose(2, 0, 1), np.float32(255),
                  out=blob[0, :, :resized_h, :resized_w], dtype=np.float32)

        input_name = self.session.get_inputs()[0].name
        backend = getattr(self, "belt_backend", None)
        outputs = (backend.run(self.session, input_name, blob) if backend else
                   self.session.run(None, {input_name: blob})[0])
        
        # Transpose to [num_anchors, 4 + num_classes]
        predictions = outputs[0].T
        boxes = predictions[:, :4]
        class_scores = predictions[:, 4:]
        
        max_scores = np.max(class_scores, axis=-1)
        class_ids = np.argmax(class_scores, axis=-1)
        valid = max_scores >= confidence_threshold

        candidates = []
        rejected_class = 0
        if np.any(valid):
            v_boxes = boxes[valid]
            v_scores = max_scores[valid]
            v_classes = class_ids[valid]
            allowed_set = expand_allowed_classes(allowed_classes, conveyor_alias_fallback=conveyor_alias_fallback) if (class_masking_enabled and allowed_classes) else None

            for b, s, c in zip(v_boxes, v_scores, v_classes):
                cx, cy, bw, bh = b
                bx1 = (cx - bw / 2.0) / scale
                by1 = (cy - bh / 2.0) / scale
                bx2 = (cx + bw / 2.0) / scale
                by2 = (cy + bh / 2.0) / scale

                fx1 = max(0.0, min(orig_w, bx1 + crop_x1)) / orig_w
                fy1 = max(0.0, min(orig_h, by1 + crop_y1)) / orig_h
                fx2 = max(0.0, min(orig_w, bx2 + crop_x1)) / orig_w
                fy2 = max(0.0, min(orig_h, by2 + crop_y1)) / orig_h

                c_name = self.classes[c] if c < len(self.classes) else f"class_{c}"

                if allowed_set is not None and not is_class_allowed(c_name, allowed_set, conveyor_alias_fallback=conveyor_alias_fallback):
                    rejected_class += 1
                    continue

                candidates.append(Detection(
                    box=BoundingBox(fx1, fy1, fx2, fy2),
                    class_id=int(c),
                    class_name=c_name,
                    confidence=float(s)
                ))

        final_detections, diag = _apply_size_and_containment_filters(
            candidates=candidates,
            nms_fn=self._apply_nms,
            nms_threshold=nms_threshold,
            containment_filter_enabled=containment_filter_enabled,
            containment_threshold=containment_threshold,
            duplicate_iou_threshold=duplicate_iou_threshold,
            min_object_area_pct=min_object_area_pct,
            max_object_height_pct=max_object_height_pct,
            min_aspect_ratio=min_aspect_ratio,
            max_aspect_ratio=max_aspect_ratio,
            roi=roi,
            rejected_class_count=rejected_class,
        )

        t1 = time.perf_counter()
        return InferenceResult(
            model_name="YOLO-World-v2",
            inference_time_ms=(t1 - t0) * 1000.0,
            frame_width=orig_w,
            frame_height=orig_h,
            detections=final_detections,
            diagnostics=diag,
        )

    def _apply_nms(self, dets: List[Detection], nms_threshold: float = 0.45) -> List[Detection]:
        if not dets:
            return []
        dets = sorted(dets, key=lambda d: d.confidence, reverse=True)
        keep = []
        while dets:
            current = dets.pop(0)
            keep.append(current)
            dets = [d for d in dets if current.box.iou(d.box) < nms_threshold]
        return keep

    def _apply_containment_filter(self, dets: List[Detection], threshold: float = 0.60) -> List[Detection]:
        if len(dets) <= 1:
            return dets
        dets_by_area = sorted(dets, key=lambda d: d.box.area, reverse=True)
        suppressed = set()
        for i, parent in enumerate(dets_by_area):
            if id(parent) in suppressed:
                continue
            for child in dets_by_area[i+1:]:
                if id(child) in suppressed:
                    continue
                if child.box.containment_ratio(parent.box) >= threshold or child.box.iou(parent.box) >= 0.35:
                    suppressed.add(id(child))
        return [d for d in dets if id(d) not in suppressed]
