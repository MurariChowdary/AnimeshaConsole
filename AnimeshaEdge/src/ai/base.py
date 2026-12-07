"""
Modular AI Provider Base Interfaces for AnimeshaAI Unified Vision Platform.
Defines clean, decoupled contracts for:
- Object Detection
- Face Detection (detection only)
- Face Recognition (embedding & matching)
- OCR (text detection & recognition)
- Visual Feature Extraction
- Motion Analysis
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Tuple
import numpy as np


@dataclass
class BoundingBox:
    """Normalized [0.0, 1.0] bounding box: x1, y1, x2, y2."""
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def center(self) -> Tuple[float, float]:
        return ((self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0)

    def to_pixel(self, img_w: int, img_h: int) -> Tuple[int, int, int, int]:
        px1 = int(round(self.x1 * img_w))
        py1 = int(round(self.y1 * img_h))
        px2 = int(round(self.x2 * img_w))
        py2 = int(round(self.y2 * img_h))
        return (max(0, px1), max(0, py1), min(img_w, px2), min(img_h, py2))

    def iou(self, other: 'BoundingBox') -> float:
        ix1 = max(self.x1, other.x1)
        iy1 = max(self.y1, other.y1)
        ix2 = min(self.x2, other.x2)
        iy2 = min(self.y2, other.y2)
        iw = max(0.0, ix2 - ix1)
        ih = max(0.0, iy2 - iy1)
        inter = iw * ih
        union = self.area + other.area - inter
        if union <= 0:
            return 0.0
        return inter / union

    def containment_ratio(self, outer: 'BoundingBox') -> float:
        """Computes fraction of self that lies inside outer."""
        if self.area <= 0:
            return 0.0
        ix1 = max(self.x1, outer.x1)
        iy1 = max(self.y1, outer.y1)
        ix2 = min(self.x2, outer.x2)
        iy2 = min(self.y2, outer.y2)
        iw = max(0.0, ix2 - ix1)
        ih = max(0.0, iy2 - iy1)
        inter = iw * ih
        return inter / self.area


@dataclass
class Detection:
    """Individual object detection item."""
    box: BoundingBox
    class_id: int
    class_name: str
    confidence: float
    track_id: Optional[int] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class FaceDetection:
    """Individual face detection item (zero identity)."""
    box: BoundingBox
    confidence: float
    landmarks: Optional[List[Tuple[float, float]]] = None  # 5 facial landmarks (norm)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class FaceEmbedding:
    """Face embedding feature vector for recognition/matching."""
    embedding: np.ndarray  # 128D or 512D float vector
    quality_score: float
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TextDetection:
    """OCR text detection item."""
    polygon: List[Tuple[float, float]]  # 4 corner points (norm)
    text: str
    confidence: float


@dataclass
class InferenceResult:
    """Standardized response from any model provider."""
    model_name: str
    inference_time_ms: float
    frame_width: int
    frame_height: int
    detections: List[Detection] = field(default_factory=list)
    faces: List[FaceDetection] = field(default_factory=list)
    texts: List[TextDetection] = field(default_factory=list)
    features: Optional[np.ndarray] = None
    error: Optional[str] = None
    diagnostics: Dict[str, Any] = field(default_factory=dict)


class BaseModelProvider(ABC):
    """Abstract base class for all AI capability providers."""

    @abstractmethod
    def load(self, model_path: str, **kwargs) -> bool:
        """Load model weights and initialize inference session."""
        pass

    @abstractmethod
    def unload(self) -> None:
        """Release GPU/CPU memory and unload runtime session."""
        pass

    @abstractmethod
    def is_loaded(self) -> bool:
        """Return True if session is ready for inference."""
        pass

    @abstractmethod
    def get_info(self) -> Dict[str, Any]:
        """Return metadata: provider type, input resolution, classes, etc."""
        pass


class ObjectDetectorProvider(BaseModelProvider):
    """Provider for general object detection."""

    @abstractmethod
    def detect(self, frame: np.ndarray, 
               confidence_threshold: float = 0.25,
               roi: Optional[BoundingBox] = None,
               containment_filter_enabled: bool = False,
               containment_threshold: float = 0.60,
               class_masking_enabled: bool = False,
               allowed_classes: Optional[List[str]] = None) -> InferenceResult:
        """Execute object detection on frame with configurable safeguards."""
        pass


class FaceDetectorProvider(BaseModelProvider):
    """Provider for face detection ONLY (no recognition/identification)."""

    @abstractmethod
    def detect_faces(self, frame: np.ndarray, 
                     confidence_threshold: float = 0.50,
                     roi: Optional[BoundingBox] = None) -> InferenceResult:
        """Detect faces and landmarks without identity lookup."""
        pass


class FaceRecognitionProvider(BaseModelProvider):
    """Provider for face embedding extraction and similarity comparison."""

    @abstractmethod
    def compute_embedding(self, face_crop: np.ndarray) -> Optional[FaceEmbedding]:
        """Compute normalized face feature embedding."""
        pass

    @abstractmethod
    def compare(self, emb1: np.ndarray, emb2: np.ndarray) -> float:
        """Compute cosine similarity score in range [-1.0, 1.0]."""
        pass


class OCRProvider(BaseModelProvider):
    """Provider for scene text detection and recognition."""

    @abstractmethod
    def read_text(self, frame: np.ndarray, 
                  roi: Optional[BoundingBox] = None) -> List[TextDetection]:
        """Extract text boxes and decoded strings from image."""
        pass


class FeatureExtractionProvider(BaseModelProvider):
    """Provider for visual feature extraction (MobileNetV2, Person ReID)."""

    @abstractmethod
    def extract_features(self, crop: np.ndarray) -> np.ndarray:
        """Extract L2-normalized feature vector from image crop."""
        pass
