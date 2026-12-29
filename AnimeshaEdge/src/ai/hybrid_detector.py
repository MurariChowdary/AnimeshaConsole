"""Experimental Hybrid Conveyor Detector (Mode C).

Combines neural YOLO semantic detections with upgraded motion-assisted
foreground detections inside the conveyor ROI:
1. Strong neural labels are preserved with semantic classes.
2. Neural 'person' detections act strictly as worker-exclusion masks for motion
   candidates (without blocking genuine sacks outside worker cores).
3. Overlapping neural + motion candidates are deduplicated.
4. Persistent moving conveyor blobs missed by zero-shot YOLO are promoted as
   'moving_item' so tracking and directional counting remain intact.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import numpy as np

from .base import BoundingBox, Detection, InferenceResult, ObjectDetectorProvider
from .motion_detector import ConveyorMotionDetector
from .object_detector import _apply_size_and_containment_filters, expand_allowed_classes, is_class_allowed


class HybridConveyorDetector(ObjectDetectorProvider):
    """Fuses neural object detection with ConveyorMotionDetector."""

    def __init__(
        self,
        ai_detector: ObjectDetectorProvider,
        motion_detector: Optional[ConveyorMotionDetector] = None,
        dedup_iou_threshold: float = 0.25,
        dedup_containment_threshold: float = 0.50,
        motion_promote_min_conf: float = 0.40,
        person_min_conf: float = 0.18,
    ):
        self.ai_detector = ai_detector
        self.motion_detector = motion_detector or ConveyorMotionDetector()
        self.dedup_iou_threshold = float(dedup_iou_threshold)
        self.dedup_containment_threshold = float(dedup_containment_threshold)
        self.motion_promote_min_conf = float(motion_promote_min_conf)
        self.person_min_conf = float(person_min_conf)

    def load(self, model_path: str = "", **kwargs) -> bool:
        ok_m = self.motion_detector.load()
        ok_ai = self.ai_detector.is_loaded() or (bool(model_path) and self.ai_detector.load(model_path, **kwargs))
        return bool(ok_m and ok_ai)

    def unload(self) -> None:
        self.motion_detector.unload()

    def is_loaded(self) -> bool:
        return bool(self.ai_detector and self.ai_detector.is_loaded() and self.motion_detector.is_loaded())

    def reset_motion_state(self) -> None:
        self.motion_detector.reset()

    def get_info(self) -> Dict[str, Any]:
        return {
            "provider": "HybridConveyorDetector",
            "mode": "hybrid",
            "ai_provider": self.ai_detector.get_info() if self.ai_detector else {},
            "motion_provider": self.motion_detector.get_info(),
            "dedup_iou_threshold": self.dedup_iou_threshold,
            "motion_promote_min_conf": self.motion_promote_min_conf,
        }

    def detect(
        self,
        frame: np.ndarray,
        confidence_threshold: float = 0.20,
        roi: Optional[BoundingBox] = None,
        containment_filter_enabled: bool = False,
        containment_threshold: float = 0.60,
        class_masking_enabled: bool = False,
        allowed_classes: Optional[List[str]] = None,
        nms_threshold: float = 0.45,
        duplicate_iou_threshold: float = 0.80,
        min_object_area_pct: float = 0.2,
        max_object_height_pct: float = 85.0,
        min_aspect_ratio: float = 0.18,
        max_aspect_ratio: float = 4.5,
        conveyor_alias_fallback: bool = True,
        **kwargs,
    ) -> InferenceResult:
        t0 = time.perf_counter()
        if frame is None or frame.size == 0:
            return InferenceResult("HybridConveyorDetector", 0.0, 0, 0, error="Empty frame")

        orig_h, orig_w = frame.shape[:2]

        # 1. Run Neural Detector including 'person' internally so we can mask workers safely
        ai_allowed = None
        if class_masking_enabled and allowed_classes:
            ai_allowed = list(dict.fromkeys(list(allowed_classes) + ["person"]))

        ai_res = self.ai_detector.detect(
            frame,
            confidence_threshold=confidence_threshold,
            roi=roi,
            containment_filter_enabled=containment_filter_enabled,
            containment_threshold=containment_threshold,
            class_masking_enabled=bool(ai_allowed),
            allowed_classes=ai_allowed,
            nms_threshold=nms_threshold,
            duplicate_iou_threshold=duplicate_iou_threshold,
            min_object_area_pct=min_object_area_pct,
            max_object_height_pct=max_object_height_pct,
            min_aspect_ratio=min_aspect_ratio,
            max_aspect_ratio=max_aspect_ratio,
            conveyor_alias_fallback=conveyor_alias_fallback,
        )

        # Separate non-person product detections from worker exclusion boxes
        allowed_set = (
            expand_allowed_classes(allowed_classes, conveyor_alias_fallback=conveyor_alias_fallback)
            if (class_masking_enabled and allowed_classes)
            else None
        )
        person_allowed_explicitly = bool(allowed_set and "person" in allowed_set)

        person_boxes: List[BoundingBox] = []
        ai_items: List[Detection] = []
        rejected_person_ai = 0
        for d in ai_res.detections:
            cname_low = (d.class_name or "").strip().lower()
            if cname_low == "person":
                if d.confidence >= self.person_min_conf:
                    person_boxes.append(d.box)
                if person_allowed_explicitly:
                    ai_items.append(d)
                else:
                    rejected_person_ai += 1
                continue

            if allowed_set is not None and not is_class_allowed(
                cname_low, allowed_set, conveyor_alias_fallback=conveyor_alias_fallback
            ):
                continue
            meta = dict(d.metadata or {})
            meta["source"] = "ai"
            ai_items.append(
                Detection(
                    box=d.box,
                    class_id=d.class_id,
                    class_name=d.class_name,
                    confidence=d.confidence,
                    metadata=meta,
                )
            )

        # 2. Run Motion Detector with worker exclusion boxes
        mot_res = self.motion_detector.detect(
            frame,
            confidence_threshold=min(confidence_threshold, self.motion_promote_min_conf),
            roi=roi,
            containment_filter_enabled=False,
            class_masking_enabled=False,
            min_object_area_pct=max(0.35, min_object_area_pct),
            max_object_height_pct=max_object_height_pct,
            min_aspect_ratio=min_aspect_ratio,
            max_aspect_ratio=max_aspect_ratio,
            person_boxes=person_boxes,
        )

        # 3. Fusion & Deduplication
        fused: List[Detection] = list(ai_items)
        matched_motion = 0
        promoted_motion = 0
        rejected_motion_low_conf = 0

        for m_det in mot_res.detections:
            matched_idx = None
            mcx, mcy = m_det.box.center
            for idx, a_det in enumerate(ai_items):
                center_inside = (
                    a_det.box.x1 <= mcx <= a_det.box.x2 and a_det.box.y1 <= mcy <= a_det.box.y2
                )
                if (
                    center_inside
                    or m_det.box.iou(a_det.box) >= min(self.dedup_iou_threshold, 0.05)
                    or m_det.box.containment_ratio(a_det.box) >= min(self.dedup_containment_threshold, 0.25)
                    or a_det.box.containment_ratio(m_det.box) >= min(self.dedup_containment_threshold, 0.25)
                ):
                    matched_idx = idx
                    break

            if matched_idx is not None:
                matched_motion += 1
                fused[matched_idx].metadata["motion_confirmed"] = True
                continue

            if m_det.confidence < self.motion_promote_min_conf:
                rejected_motion_low_conf += 1
                continue

            meta = dict(m_det.metadata or {})
            meta["source"] = "hybrid_motion_promoted"
            fused.append(
                Detection(
                    box=m_det.box,
                    class_id=99,
                    class_name="moving_item",
                    confidence=min(float(m_det.confidence), 0.39),
                    metadata=meta,
                )
            )
            promoted_motion += 1

        final_dets, diag = _apply_size_and_containment_filters(
            candidates=fused,
            nms_fn=ConveyorMotionDetector._nms,
            nms_threshold=max(nms_threshold, 0.45),
            containment_filter_enabled=containment_filter_enabled,
            containment_threshold=containment_threshold,
            duplicate_iou_threshold=duplicate_iou_threshold,
            min_object_area_pct=min_object_area_pct,
            max_object_height_pct=max_object_height_pct,
            min_aspect_ratio=min_aspect_ratio,
            max_aspect_ratio=max_aspect_ratio,
            roi=roi,
            rejected_class_count=ai_res.diagnostics.get("rejected_class", 0) + rejected_person_ai,
        )
        diag["ai_raw_candidates"] = ai_res.diagnostics.get("raw_candidates", len(ai_items))
        diag["ai_accepted"] = len(ai_items)
        diag["person_guards"] = len(person_boxes)
        diag["motion_raw"] = mot_res.diagnostics.get("raw_candidates", len(mot_res.detections))
        diag["motion_matched_ai"] = matched_motion
        diag["motion_promoted"] = promoted_motion
        diag["motion_low_conf_skipped"] = rejected_motion_low_conf
        diag["accepted"] = len(final_dets)

        dt_ms = (time.perf_counter() - t0) * 1000.0
        return InferenceResult(
            model_name="HybridConveyorDetector",
            inference_time_ms=dt_ms,
            frame_width=orig_w,
            frame_height=orig_h,
            detections=final_dets,
            diagnostics=diag,
        )
