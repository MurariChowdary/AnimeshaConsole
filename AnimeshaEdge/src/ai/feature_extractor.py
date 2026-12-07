"""
Visual Feature Extraction Provider (MobileNetV2 / Person ReID).
Extracts dense feature vectors for appearance matching and re-identification.
"""

import logging
from typing import Dict, Any, Optional
import numpy as np
import cv2
import onnxruntime as ort

from .base import FeatureExtractionProvider

log = logging.getLogger("animesha.ai.feature_extractor")


class MobileNetV2FeatureExtractor(FeatureExtractionProvider):
    """MobileNetV2 visual feature extractor for color/texture appearance."""

    def __init__(self, input_size: int = 224):
        self.input_size = input_size
        self.session: Optional[ort.InferenceSession] = None
        self.model_path: Optional[str] = None

    def load(self, model_path: str, **kwargs) -> bool:
        try:
            self.model_path = model_path
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            self.session = ort.InferenceSession(model_path, opts, providers=["CPUExecutionProvider"])
            return True
        except Exception as e:
            log.error(f"Failed to load MobileNetV2 from {model_path}: {e}")
            return False

    def unload(self) -> None:
        self.session = None

    def is_loaded(self) -> bool:
        return self.session is not None

    def get_info(self) -> Dict[str, Any]:
        return {
            "type": "MobileNetV2 Feature Extractor",
            "input_resolution": [self.input_size, self.input_size]
        }

    def extract_features(self, crop: np.ndarray) -> np.ndarray:
        if not self.is_loaded() or crop.size == 0:
            return np.zeros((1000,), dtype=np.float32)
        try:
            resized = cv2.resize(crop, (self.input_size, self.input_size))
            rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
            mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
            std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
            normed = (rgb - mean) / std
            blob = normed.transpose(2, 0, 1)[np.newaxis, ...]
            
            input_name = self.session.get_inputs()[0].name
            raw_out = self.session.run(None, {input_name: blob})[0].flatten()
            norm = np.linalg.norm(raw_out)
            if norm > 0:
                raw_out = raw_out / norm
            return raw_out
        except Exception as e:
            log.error(f"Feature extraction error: {e}")
            return np.zeros((1000,), dtype=np.float32)
