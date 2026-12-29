"""Opt-in colour and shape detector for bright printed sacks on a dark belt."""
import time

import cv2
import numpy as np

from .base import BoundingBox, Detection, InferenceResult


class PrintedSackDetector:
    def detect(self, frame, roi=None, confidence_threshold=0.25, **kwargs):
        start = time.perf_counter()
        height, width = frame.shape[:2]
        left, top, right, bottom = (roi or BoundingBox(0, 0, 1, 1)).to_pixel(width, height)
        result = InferenceResult("printed_sacks", 0, width, height)
        if min(right - left, bottom - top) < 8:
            return result
        scale = min(1.0, 384 / max(right - left, bottom - top))
        lane = cv2.resize(frame[top:bottom, left:right], None, fx=scale, fy=scale,
                          interpolation=cv2.INTER_AREA)
        rows, cols = lane.shape[:2]
        dx, dy = (right - left) / cols, (bottom - top) / rows
        hsv = cv2.cvtColor(lane, cv2.COLOR_BGR2HSV)
        # Include light fabric and warm print. Red wraps around the HSV hue axis.
        white = cv2.inRange(lane, (169, 160, 160), (255, 255, 255))
        warm = (cv2.inRange(hsv, (0, 94, 120), (33, 255, 255)) |
                cv2.inRange(hsv, (163, 94, 120), (180, 255, 255)))
        fabric = white | warm
        k = max(3, round(0.025 * min(rows, cols)) | 1)
        kernel = np.ones((k, k), np.uint8)
        mask = cv2.morphologyEx(fabric, cv2.MORPH_CLOSE, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, bw, bh = cv2.boundingRect(contour)
            # Scale to the configured lane and reject thin cleats and small fragments.
            area = bw * bh
            if area < 0.065 * cols * rows or min(bw, bh) < 0.18 * min(cols, rows):
                continue
            region = np.s_[y:y+bh, x:x+bw]
            fill = cv2.countNonZero(fabric[region]) / area
            if fill < 0.42 or max(bw, bh) > 3.6 * min(bw, bh):
                continue
            # White panels on the blue cartons can look like a sack silhouette.
            blue = cv2.inRange(hsv[region], (86, 75, 70), (135, 255, 255))
            if cv2.countNonZero(blue) > 0.13 * area:
                continue
            score = min(0.99, fill)
            if score >= confidence_threshold:
                box = BoundingBox((left + x * dx) / width, (top + y * dy) / height,
                                  (left + (x + bw) * dx) / width, (top + (y + bh) * dy) / height)
                result.detections.append(Detection(box, 0, "sack", score, metadata={"printed_sack": True}))
        result.inference_time_ms = (time.perf_counter() - start) * 1000
        return result
