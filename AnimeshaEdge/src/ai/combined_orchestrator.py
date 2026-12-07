"""
Combined Detection Orchestrator for AnimeshaAI.
Executes Object Detection and Face Detection in decoupled parallel pipelines
with independent ROIs and isolated error domains.
"""

import time
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Any, Optional, Tuple
import numpy as np

from .base import ObjectDetectorProvider, FaceDetectorProvider, InferenceResult, BoundingBox

log = logging.getLogger("animesha.ai.combined_orchestrator")


class CombinedDetectionOrchestrator:
    """Orchestrates independent Object and Face detection pipelines."""

    def __init__(self, object_detector: ObjectDetectorProvider, 
                 face_detector: FaceDetectorProvider):
        self.object_detector = object_detector
        self.face_detector = face_detector
        self._executor = ThreadPoolExecutor(max_workers=2)

    def execute(self, frame: np.ndarray,
                roi_objects: Optional[BoundingBox] = None,
                roi_faces: Optional[BoundingBox] = None,
                object_confidence: float = 0.25,
                face_confidence: float = 0.50,
                containment_filter_enabled: bool = False,
                class_masking_enabled: bool = False) -> Dict[str, Any]:
        """
        Executes both detectors concurrently with independent ROIs.
        Errors in one pipeline never abort the other.
        """
        t0 = time.perf_counter()
        
        # Submit both tasks
        fut_obj = self._executor.submit(
            self._safe_detect_objects, frame, object_confidence, roi_objects,
            containment_filter_enabled, class_masking_enabled
        )
        fut_face = self._executor.submit(
            self._safe_detect_faces, frame, face_confidence, roi_faces
        )

        obj_result = fut_obj.result()
        face_result = fut_face.result()

        t1 = time.perf_counter()
        return {
            "orchestrator": "CombinedDetectionOrchestrator",
            "total_latency_ms": (t1 - t0) * 1000.0,
            "objects": obj_result,
            "faces": face_result
        }

    def _safe_detect_objects(self, frame: np.ndarray, conf: float, roi: Optional[BoundingBox],
                             containment_filter_enabled: bool, class_masking_enabled: bool) -> InferenceResult:
        try:
            return self.object_detector.detect(
                frame, confidence_threshold=conf, roi=roi,
                containment_filter_enabled=containment_filter_enabled,
                class_masking_enabled=class_masking_enabled
            )
        except Exception as e:
            log.error(f"Object detection failed in combined orchestrator: {e}")
            return InferenceResult(
                model_name="ObjectDetector_Error",
                inference_time_ms=0.0,
                frame_width=frame.shape[1],
                frame_height=frame.shape[0],
                error=str(e)
            )

    def _safe_detect_faces(self, frame: np.ndarray, conf: float, roi: Optional[BoundingBox]) -> InferenceResult:
        try:
            return self.face_detector.detect_faces(
                frame, confidence_threshold=conf, roi=roi
            )
        except Exception as e:
            log.error(f"Face detection failed in combined orchestrator: {e}")
            return InferenceResult(
                model_name="FaceDetector_Error",
                inference_time_ms=0.0,
                frame_width=frame.shape[1],
                frame_height=frame.shape[0],
                error=str(e)
            )
