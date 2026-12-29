"""
AnimeshaAI Modular AI Capabilities Package.
Provides decoupled interfaces and registries for Object Detection, Face Detection,
Face Recognition, OCR, Visual Feature Extraction, and Combined Orchestration.
"""

from .base import (
    BoundingBox, Detection, FaceDetection, FaceEmbedding, TextDetection, InferenceResult,
    BaseModelProvider, ObjectDetectorProvider, FaceDetectorProvider, FaceRecognitionProvider,
    OCRProvider, FeatureExtractionProvider
)
from .model_registry import ModelRegistry, ModelMetadata, ModelCapability
from .object_detector import YOLOXObjectDetector, YOLOv8WorldObjectDetector
from .face_detector import YuNetFaceDetector
from .face_recognition import SFaceFaceRecognizer
from .feature_extractor import MobileNetV2FeatureExtractor
from .combined_orchestrator import CombinedDetectionOrchestrator

__all__ = [
    "BoundingBox", "Detection", "FaceDetection", "FaceEmbedding", "TextDetection", "InferenceResult",
    "BaseModelProvider", "ObjectDetectorProvider", "FaceDetectorProvider", "FaceRecognitionProvider",
    "OCRProvider", "FeatureExtractionProvider",
    "ModelRegistry", "ModelMetadata", "ModelCapability",
    "YOLOXObjectDetector", "YOLOv8WorldObjectDetector",
    "YuNetFaceDetector", "SFaceFaceRecognizer",
    "MobileNetV2FeatureExtractor", "CombinedDetectionOrchestrator"
]
