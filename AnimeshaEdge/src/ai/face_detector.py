"""
YuNet Face Detector Provider for AnimeshaAI Unified Vision Platform.
Pure face detection ONLY. Zero face recognition or identity matching.
"""

import time
import logging
from typing import Dict, Any, Optional, List
import numpy as np
import cv2

from .base import FaceDetectorProvider, InferenceResult, FaceDetection, BoundingBox

log = logging.getLogger("animesha.ai.face_detector")


class YuNetFaceDetector(FaceDetectorProvider):
    """OpenCV YuNet face detector implementation."""

    def __init__(self):
        self.detector: Optional[cv2.FaceDetectorYN] = None
        self.model_path: Optional[str] = None
        self._current_size = (320, 320)

    def load(self, model_path: str, **kwargs) -> bool:
        try:
            self.model_path = model_path
            self.detector = cv2.FaceDetectorYN.create(
                model=model_path,
                config="",
                input_size=self._current_size,
                score_threshold=kwargs.get("score_threshold", 0.50),
                nms_threshold=kwargs.get("nms_threshold", 0.30),
                top_k=kwargs.get("top_k", 5000),
                backend_id=cv2.dnn.DNN_BACKEND_OPENCV,
                target_id=cv2.dnn.DNN_TARGET_CPU
            )
            return True
        except Exception as e:
            log.error(f"Failed to load YuNet from {model_path}: {e}")
            return False

    def unload(self) -> None:
        self.detector = None

    def is_loaded(self) -> bool:
        return self.detector is not None

    def get_info(self) -> Dict[str, Any]:
        return {
            "type": "YuNet Face Detector",
            "capability": "Face Detection Only (zero recognition)",
            "output": "BoundingBox + 5 Landmarks"
        }

    def detect_faces(self, frame: np.ndarray, 
                     confidence_threshold: float = 0.50,
                     roi: Optional[BoundingBox] = None) -> InferenceResult:
        t0 = time.perf_counter()
        orig_h, orig_w = frame.shape[:2]

        crop_x1, crop_y1 = 0, 0
        if roi is not None:
            px1, py1, px2, py2 = roi.to_pixel(orig_w, orig_h)
            crop = frame[py1:py2, px1:px2]
            crop_w, crop_h = max(1, px2 - px1), max(1, py2 - py1)
            crop_x1, crop_y1 = px1, py1
        else:
            crop = frame
            crop_w, crop_h = orig_w, orig_h

        # Update input size if changed
        if (crop_w, crop_h) != self._current_size:
            self._current_size = (crop_w, crop_h)
            self.detector.setInputSize(self._current_size)

        self.detector.setScoreThreshold(confidence_threshold)

        _, raw_faces = self.detector.detect(crop)
        faces: List[FaceDetection] = []

        if raw_faces is not None and len(raw_faces) > 0:
            for face in raw_faces:
                bx, by, bw, bh = face[:4]
                conf = float(face[-1])
                
                # Full frame normalized coordinates
                fx1 = max(0.0, min(orig_w, bx + crop_x1)) / orig_w
                fy1 = max(0.0, min(orig_h, by + crop_y1)) / orig_h
                fx2 = max(0.0, min(orig_w, bx + bw + crop_x1)) / orig_w
                fy2 = max(0.0, min(orig_h, by + bh + crop_y1)) / orig_h

                landmarks = []
                # 5 landmarks: right eye, left eye, nose tip, right mouth corner, left mouth corner
                for i in range(5):
                    lx = (face[4 + i * 2] + crop_x1) / orig_w
                    ly = (face[5 + i * 2] + crop_y1) / orig_h
                    landmarks.append((float(lx), float(ly)))

                faces.append(FaceDetection(
                    box=BoundingBox(fx1, fy1, fx2, fy2),
                    confidence=conf,
                    landmarks=landmarks
                ))

        t1 = time.perf_counter()
        return InferenceResult(
            model_name="YuNet",
            inference_time_ms=(t1 - t0) * 1000.0,
            frame_width=orig_w,
            frame_height=orig_h,
            faces=faces
        )
