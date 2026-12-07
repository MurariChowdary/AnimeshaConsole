"""
SFace Face Recognition Provider for AnimeshaAI.
Extracts 128-dimensional face embeddings and performs cosine distance matching.
Completely decoupled from face detection.
"""

import logging
from typing import Dict, Any, Optional
import numpy as np
import cv2

from .base import FaceRecognitionProvider, FaceEmbedding

log = logging.getLogger("animesha.ai.face_recognition")


class SFaceFaceRecognizer(FaceRecognitionProvider):
    """OpenCV SFace 128D embedding generator and cosine matcher."""

    def __init__(self):
        self.recognizer: Optional[cv2.FaceRecognizerSF] = None
        self.model_path: Optional[str] = None

    def load(self, model_path: str, **kwargs) -> bool:
        try:
            self.model_path = model_path
            self.recognizer = cv2.FaceRecognizerSF.create(
                model=model_path,
                config="",
                backend_id=cv2.dnn.DNN_BACKEND_OPENCV,
                target_id=cv2.dnn.DNN_TARGET_CPU
            )
            return True
        except Exception as e:
            log.error(f"Failed to load SFace from {model_path}: {e}")
            return False

    def unload(self) -> None:
        self.recognizer = None

    def is_loaded(self) -> bool:
        return self.recognizer is not None

    def get_info(self) -> Dict[str, Any]:
        return {
            "type": "SFace Face Recognizer",
            "embedding_dimension": 128,
            "metric": "Cosine Similarity"
        }

    def compute_embedding(self, face_crop: np.ndarray) -> Optional[FaceEmbedding]:
        if not self.is_loaded() or face_crop.size == 0:
            return None
        try:
            aligned = cv2.resize(face_crop, (112, 112))
            feature = self.recognizer.feature(aligned)
            # Feature comes as [1, 128] float32
            emb = feature.flatten()
            norm = np.linalg.norm(emb)
            if norm > 0:
                emb = emb / norm
            return FaceEmbedding(embedding=emb, quality_score=1.0)
        except Exception as e:
            log.error(f"SFace embedding error: {e}")
            return None

    def compare(self, emb1: np.ndarray, emb2: np.ndarray) -> float:
        """Computes cosine similarity between two 128D embeddings [-1.0, 1.0]."""
        dot = np.dot(emb1, emb2)
        norm1 = np.linalg.norm(emb1)
        norm2 = np.linalg.norm(emb2)
        if norm1 <= 0 or norm2 <= 0:
            return 0.0
        return float(dot / (norm1 * norm2))
