"""Upgraded Motion-Assisted Conveyor Object Detector (Mode B).

Designed as a drop-in ObjectDetectorProvider that generalizes across conveyor speeds,
belt colors, bright or dark/brown matte jute sacks, cartons, lighting shifts, and
portrait/landscape resolutions while suppressing empty belts and camera shadows.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Tuple

import cv2
import numpy as np

from .base import BoundingBox, Detection, InferenceResult, ObjectDetectorProvider
from .object_detector import (
    _apply_size_and_containment_filters,
    expand_allowed_classes,
    is_class_allowed,
)


class ConveyorMotionDetector(ObjectDetectorProvider):
    """Adaptive MOG2 + Lab contrast + optical-flow motion detector for conveyor items."""

    DEFAULT_CLASSES = ["sack", "moving_item"]

    def __init__(
        self,
        work_width: int = 420,
        mog2_history: int = 240,
        mog2_var_threshold: float = 28.0,
        lab_delta_threshold: float = 18.0,
        min_persistence_frames: int = 2,
        enable_belt_flow_gate: bool = True,
        min_object_area_pct: float = 0.85,
        max_object_area_pct: float = 48.0,
        default_class_name: str = "moving_item",
    ):
        self.work_width = int(work_width)
        self.mog2_history = int(mog2_history)
        self.mog2_var_threshold = float(mog2_var_threshold)
        self.lab_delta_threshold = float(lab_delta_threshold)
        self.min_persistence_frames = max(1, int(min_persistence_frames))
        self.enable_belt_flow_gate = bool(enable_belt_flow_gate)
        self.min_object_area_pct = float(min_object_area_pct)
        self.max_object_area_pct = float(max_object_area_pct)
        self.default_class_name = default_class_name

        self._loaded = True
        self._mog2 = cv2.createBackgroundSubtractorMOG2(
            history=self.mog2_history,
            varThreshold=self.mog2_var_threshold,
            detectShadows=True,
        )
        self._bg_lab: Optional[np.ndarray] = None
        self._prev_gray_small: Optional[np.ndarray] = None
        self._belt_energy: Optional[np.ndarray] = None
        self._flow_updates = 0
        self._frame_count = 0
        self._last_shape_key: Optional[Tuple[int, int]] = None
        self._recent_boxes: Deque[List[BoundingBox]] = deque(maxlen=4)

    def load(self, model_path: str = "", **kwargs) -> bool:
        self.reset()
        self._loaded = True
        return True

    def reset(self) -> None:
        self._mog2 = cv2.createBackgroundSubtractorMOG2(
            history=self.mog2_history,
            varThreshold=self.mog2_var_threshold,
            detectShadows=True,
        )
        self._bg_lab = None
        self._prev_gray_small = None
        self._belt_energy = None
        self._flow_updates = 0
        self._frame_count = 0
        self._last_shape_key = None
        self._recent_boxes.clear()

    def unload(self) -> None:
        self._loaded = False
        self._recent_boxes.clear()

    def is_loaded(self) -> bool:
        return self._loaded

    def get_info(self) -> Dict[str, Any]:
        return {
            "provider": "ConveyorMotionDetector",
            "mode": "motion",
            "work_width": self.work_width,
            "classes": list(self.DEFAULT_CLASSES),
            "min_persistence_frames": self.min_persistence_frames,
            "enable_belt_flow_gate": self.enable_belt_flow_gate,
        }

    def _split_merged_blob(
        self, mask_roi: np.ndarray, x: int, y: int, bw: int, bh: int, roi_area: float
    ) -> List[Tuple[int, int, int, int, float]]:
        """Split unusually large merged multi-item blobs along distance minima when safe."""
        sub = mask_roi[y : y + bh, x : x + bw]
        blob_area = float(cv2.countNonZero(sub))
        aspect = max(bw / max(1.0, bh), bh / max(1.0, bw))
        if blob_area < max(roi_area * 0.14, 1600.0) and aspect < 2.3:
            return [(x, y, bw, bh, blob_area)]

        dist = cv2.distanceTransform(sub, cv2.DIST_L2, 5)
        max_d = float(dist.max()) if dist.size else 0.0
        if max_d < 10.0:
            return [(x, y, bw, bh, blob_area)]

        # Threshold peaks above 58% of max radius to check for multiple distinct item cores
        _, peaks = cv2.threshold(dist, 0.58 * max_d, 255, cv2.THRESH_BINARY)
        peaks_u8 = peaks.astype(np.uint8)
        n_labels, _, stats, _ = cv2.connectedComponentsWithStats(peaks_u8, connectivity=8)
        valid_peaks = [
            i for i in range(1, n_labels) if int(stats[i, cv2.CC_STAT_AREA]) >= 25
        ]
        if len(valid_peaks) < 2 or len(valid_peaks) > 6:
            return [(x, y, bw, bh, blob_area)]

        # Partition pixels of the sub-mask to nearest peak center cleanly along watershed
        centers = []
        for idx in valid_peaks:
            cx = stats[idx, cv2.CC_STAT_LEFT] + stats[idx, cv2.CC_STAT_WIDTH] / 2.0
            cy = stats[idx, cv2.CC_STAT_TOP] + stats[idx, cv2.CC_STAT_HEIGHT] / 2.0
            centers.append((cx, cy))

        yy, xx = np.nonzero(sub)
        if xx.size == 0:
            return []
        d_mat = np.stack(
            [(xx - cx) ** 2 + (yy - cy) ** 2 for cx, cy in centers], axis=0
        )
        nearest = np.argmin(d_mat, axis=0)
        parts: List[Tuple[int, int, int, int, float]] = []
        for p_idx in range(len(centers)):
            sel = nearest == p_idx
            px_coords = xx[sel]
            py_coords = yy[sel]
            if px_coords.size < 40:
                continue
            px1, px2 = int(px_coords.min()), int(px_coords.max()) + 1
            py1, py2 = int(py_coords.min()), int(py_coords.max()) + 1
            parts.append((x + px1, y + py1, px2 - px1, py2 - py1, float(px_coords.size)))
        return parts or [(x, y, bw, bh, blob_area)]

    def _persistence_hits(self, box: BoundingBox) -> int:
        """Count how many recent frames contained a matching candidate box."""
        hits = 1
        cx, cy = box.center
        tol = max(0.08, max(box.width, box.height) * 0.75)
        for prev_frame_boxes in self._recent_boxes:
            matched = False
            for pb in prev_frame_boxes:
                if box.iou(pb) >= 0.12:
                    matched = True
                    break
                pcx, pcy = pb.center
                if ((cx - pcx) ** 2 + (cy - pcy) ** 2) ** 0.5 <= tol:
                    matched = True
                    break
            if matched:
                hits += 1
        return hits

    @staticmethod
    def _overlaps_person(box: BoundingBox, person_boxes: List[BoundingBox]) -> bool:
        cx, cy = box.center
        for pb in person_boxes:
            if pb.x1 <= cx <= pb.x2 and pb.y1 <= cy <= pb.y2:
                return True
            if box.containment_ratio(pb) >= 0.50 or box.iou(pb) >= 0.35:
                return True
        return False

    def detect(
        self,
        frame: np.ndarray,
        confidence_threshold: float = 0.20,
        roi: Optional[BoundingBox] = None,
        containment_filter_enabled: bool = False,
        containment_threshold: float = 0.60,
        class_masking_enabled: bool = False,
        allowed_classes: Optional[List[str]] = None,
        nms_threshold: float = 0.50,
        duplicate_iou_threshold: float = 0.80,
        min_object_area_pct: Optional[float] = None,
        max_object_height_pct: float = 85.0,
        min_aspect_ratio: float = 0.20,
        max_aspect_ratio: float = 4.5,
        conveyor_alias_fallback: bool = True,
        person_boxes: Optional[List[BoundingBox]] = None,
        **kwargs,
    ) -> InferenceResult:
        t0 = time.perf_counter()
        if frame is None or frame.size == 0:
            return InferenceResult(self.default_class_name, 0.0, 0, 0, error="Empty frame")

        orig_h, orig_w = frame.shape[:2]
        if roi is not None:
            rx1, ry1, rx2, ry2 = roi.to_pixel(orig_w, orig_h)
            crop = frame[ry1:ry2, rx1:rx2] if (rx2 - rx1 > 16 and ry2 - ry1 > 16) else frame
            if crop is frame:
                rx1, ry1, rx2, ry2 = 0, 0, orig_w, orig_h
        else:
            rx1, ry1, rx2, ry2 = 0, 0, orig_w, orig_h
            crop = frame

        crop_h, crop_w = crop.shape[:2]
        scale = min(1.0, float(self.work_width) / float(max(1, crop_w, crop_h)))
        ww = max(32, int(round(crop_w * scale)))
        wh = max(32, int(round(crop_h * scale)))
        if (ww, wh) != self._last_shape_key:
            self.reset()
            self._last_shape_key = (ww, wh)

        work = cv2.resize(crop, (ww, wh), interpolation=cv2.INTER_AREA) if scale < 0.99 else crop
        blur = cv2.GaussianBlur(work, (5, 5), 0)
        gray = cv2.cvtColor(blur, cv2.COLOR_BGR2GRAY)
        lab = cv2.cvtColor(blur, cv2.COLOR_BGR2LAB).astype(np.float32)

        self._frame_count += 1
        roi_area = float(ww * wh)

        # 1. Optical flow & global flash / lighting-jump check
        small_w = max(48, min(160, ww))
        small_h = max(36, int(round(wh * (small_w / ww))))
        gray_small = cv2.resize(gray, (small_w, small_h), interpolation=cv2.INTER_AREA)
        lighting_jump = False
        if self._prev_gray_small is not None:
            mean_diff = float(np.mean(cv2.absdiff(gray_small, self._prev_gray_small)))
            if mean_diff > 40.0:
                lighting_jump = True
            elif self.enable_belt_flow_gate:
                flow = cv2.calcOpticalFlowFarneback(
                    self._prev_gray_small, gray_small, None, 0.5, 2, 11, 2, 5, 1.1, 0
                )
                mag = np.sqrt(flow[..., 0] ** 2 + flow[..., 1] ** 2)
                active_flow = (mag > 0.55).astype(np.float32)
                if self._belt_energy is None:
                    self._belt_energy = active_flow
                else:
                    self._belt_energy = 0.90 * self._belt_energy + 0.10 * active_flow
                self._flow_updates += 1
        self._prev_gray_small = gray_small

        # 2. MOG2 shadow-suppressed foreground mask
        fg_mog = self._mog2.apply(blur, learningRate=0.25 if lighting_jump else 0.008)
        fg_strict = (fg_mog == 255).astype(np.uint8) * 255

        # 3. Illumination-tolerant Lab contrast vs slow EMA background (catches brown jute & matte boxes)
        if self._bg_lab is None or lighting_jump:
            self._bg_lab = lab.copy()
            lab_fg = np.zeros((wh, ww), dtype=np.uint8)
        else:
            diff_lab = lab - self._bg_lab
            delta = np.sqrt(
                0.55 * (diff_lab[..., 0] ** 2)
                + 1.35 * (diff_lab[..., 1] ** 2 + diff_lab[..., 2] ** 2)
            )
            lab_fg = ((delta >= self.lab_delta_threshold) & (fg_mog != 127)).astype(np.uint8) * 255
            # Update background faster where static, very slowly inside active foreground
            fg_bool = (fg_strict > 0) | (lab_fg > 0)
            alpha = np.where(fg_bool, 0.004, 0.035)[..., None].astype(np.float32)
            self._bg_lab = (1.0 - alpha) * self._bg_lab + alpha * lab

        # Reject sudden whole-frame shifts & bootstrap warmup frames (allow MOG2/flow to stabilize)
        fg_ratio = float(cv2.countNonZero(fg_strict)) / max(1.0, roi_area)
        is_warmup = self._frame_count <= 5
        if is_warmup or lighting_jump or fg_ratio > 0.60:
            self._recent_boxes.append([])
            dt_ms = (time.perf_counter() - t0) * 1000.0
            return InferenceResult(
                model_name="ConveyorMotionDetector",
                inference_time_ms=dt_ms,
                frame_width=orig_w,
                frame_height=orig_h,
                detections=[],
                diagnostics={
                    "raw_candidates": 0,
                    "accepted": 0,
                    "rejected_lighting_jump": 1 if (lighting_jump or fg_ratio > 0.60) else 0,
                    "warmup": 1 if is_warmup else 0,
                },
            )

        # Combine MOG2 strict + Lab delta, intersect with motion activity or immediate fg_strict
        fused = cv2.bitwise_or(fg_strict, cv2.bitwise_and(lab_fg, cv2.dilate(fg_strict, np.ones((7, 7), np.uint8))))
        belt_gate_used = False
        if (
            self.enable_belt_flow_gate
            and self._belt_energy is not None
            and self._flow_updates >= 12
        ):
            belt_small = (self._belt_energy > 0.06).astype(np.uint8) * 255
            belt_full = cv2.resize(belt_small, (ww, wh), interpolation=cv2.INTER_NEAREST)
            belt_full = cv2.dilate(belt_full, np.ones((15, 15), np.uint8))
            if float(cv2.countNonZero(belt_full)) / max(1.0, roi_area) >= 0.03:
                fused = cv2.bitwise_and(fused, belt_full)
                belt_gate_used = True

        # Morphological cleanup: strip noise, seal textured print inside single bags
        fused = cv2.morphologyEx(fused, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        fused = cv2.morphologyEx(fused, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))

        contours, _ = cv2.findContours(fused, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        allowed_set = (
            expand_allowed_classes(allowed_classes, conveyor_alias_fallback=conveyor_alias_fallback)
            if (class_masking_enabled and allowed_classes)
            else None
        )

        raw_blobs: List[Tuple[int, int, int, int, float]] = []
        for cnt in contours:
            c_area = float(cv2.contourArea(cnt))
            if c_area < max(40.0, roi_area * 0.0025):
                continue
            x, y, bw, bh = cv2.boundingRect(cnt)
            fill = c_area / max(1.0, float(bw * bh))
            if fill < 0.25:
                continue
            raw_blobs.extend(self._split_merged_blob(fused, x, y, bw, bh, roi_area))

        min_area_pct_val = float(min_object_area_pct) if min_object_area_pct is not None else self.min_object_area_pct
        candidates: List[Detection] = []
        current_frame_boxes: List[BoundingBox] = []
        rejected_person = 0
        rejected_persistence = 0
        rejected_class = 0
        rejected_area = 0

        for x, y, bw, bh, b_area in raw_blobs:
            area_pct_val = (b_area / max(1.0, roi_area)) * 100.0
            if area_pct_val < min_area_pct_val or area_pct_val > self.max_object_area_pct:
                rejected_area += 1
                continue

            fx1 = (rx1 + (x / ww) * crop_w) / orig_w
            fy1 = (ry1 + (y / wh) * crop_h) / orig_h
            fx2 = (rx1 + ((x + bw) / ww) * crop_w) / orig_w
            fy2 = (ry1 + ((y + bh) / wh) * crop_h) / orig_h
            box = BoundingBox(
                max(0.0, min(1.0, fx1)),
                max(0.0, min(1.0, fy1)),
                max(0.0, min(1.0, fx2)),
                max(0.0, min(1.0, fy2)),
            )

            if person_boxes and self._overlaps_person(box, person_boxes):
                rejected_person += 1
                continue

            current_frame_boxes.append(box)
            persist_hits = self._persistence_hits(box)
            if persist_hits < self.min_persistence_frames:
                rejected_persistence += 1
                continue

            fill_ratio = min(1.0, b_area / max(1.0, float(bw * bh)))
            conf = min(0.92, 0.35 + 0.15 * min(3, persist_hits - 1) + 0.25 * fill_ratio)
            if conf < confidence_threshold:
                continue

            c_name = self.default_class_name
            if allowed_set is not None:
                # Moving conveyor candidates represent generic sacks/items unless filtered strictly out
                if (
                    not is_class_allowed(c_name, allowed_set, conveyor_alias_fallback=conveyor_alias_fallback)
                    and not is_class_allowed("sack", allowed_set, conveyor_alias_fallback=conveyor_alias_fallback)
                ):
                    rejected_class += 1
                    continue

            candidates.append(
                Detection(
                    box=box,
                    class_id=0,
                    class_name=c_name,
                    confidence=float(round(conf, 3)),
                    metadata={"source": "motion", "persistence": persist_hits, "belt_gate": belt_gate_used},
                )
            )

        self._recent_boxes.append(current_frame_boxes)

        final_dets, diag = _apply_size_and_containment_filters(
            candidates=candidates,
            nms_fn=self._nms,
            nms_threshold=nms_threshold,
            containment_filter_enabled=containment_filter_enabled,
            containment_threshold=containment_threshold,
            duplicate_iou_threshold=duplicate_iou_threshold,
            min_object_area_pct=min_area_pct_val,
            max_object_height_pct=max_object_height_pct,
            min_aspect_ratio=min_aspect_ratio,
            max_aspect_ratio=max_aspect_ratio,
            roi=roi,
            rejected_class_count=rejected_class,
        )
        diag["raw_candidates"] = len(raw_blobs)
        diag["rejected_person_overlap"] = rejected_person
        diag["rejected_persistence"] = rejected_persistence
        diag["rejected_area"] = rejected_area
        diag["belt_flow_gate"] = belt_gate_used

        dt_ms = (time.perf_counter() - t0) * 1000.0
        return InferenceResult(
            model_name="ConveyorMotionDetector",
            inference_time_ms=dt_ms,
            frame_width=orig_w,
            frame_height=orig_h,
            detections=final_dets,
            diagnostics=diag,
        )

    @staticmethod
    def _nms(dets: List[Detection], nms_threshold: float = 0.50) -> List[Detection]:
        if not dets:
            return []
        ordered = sorted(dets, key=lambda d: d.confidence, reverse=True)
        keep: List[Detection] = []
        while ordered:
            cur = ordered.pop(0)
            keep.append(cur)
            ordered = [d for d in ordered if cur.box.iou(d.box) < nms_threshold]
        return keep
