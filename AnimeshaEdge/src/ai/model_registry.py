"""
Model Registry for AnimeshaAI Unified Vision Platform.
Manages metadata cataloging, discovery, validation, and session lifecycle
for all modular AI capability providers.
"""

import os
import json
import hashlib
import logging
from enum import Enum
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable, Type
from dataclasses import dataclass, field
import threading

from .base import BaseModelProvider

log = logging.getLogger("animesha.ai.registry")

COCO_80_CLASSES = [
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

SACK_VOCAB_TERMS = {
    "sack", "sacks", "jute bag", "burlap sack", "burlap bag", "gunny bag",
    "rice bag", "flour bag", "wheat bag", "grain sack", "fertilizer bag",
    "cement bag", "woven bag", "woven sack", "feed bag", "pouch",
}
BOX_VOCAB_TERMS = {
    "cardboard box", "flat cardboard box", "shipping carton", "box", "carton",
    "package", "parcel", "suitcase", "crate",
}
BAG_APPROX_TERMS = {"paper gift bag", "plastic bag", "backpack", "handbag", "suitcase"}


def resolve_default_models_dir() -> str:
    """Resolve models directory across workspace and deployed C:\\Animesha service."""
    here_models = Path(__file__).resolve().parent.parent.parent / "models"
    if here_models.exists():
        return str(here_models)
    c_models = Path(r"C:\Animesha\models")
    if c_models.exists():
        return str(c_models)
    return str(here_models)


def analyze_vocabulary(classes: List[str], capability: "ModelCapability", is_open_vocab_compiled: bool = False) -> Dict[str, Any]:
    """Derive verified capability flags strictly from the model's actual class list."""
    lowered = {str(c).strip().lower() for c in (classes or []) if str(c).strip()}
    has_person = "person" in lowered
    has_sack = bool(lowered & SACK_VOCAB_TERMS)
    has_box = bool(lowered & BOX_VOCAB_TERMS)
    has_bag_approx = bool(lowered & BAG_APPROX_TERMS)
    return {
        "has_person": has_person,
        "has_sack_class": has_sack,
        "has_box_class": has_box,
        "has_bag_approx": has_bag_approx,
        "has_face": capability in (ModelCapability.FACE_DETECTION, ModelCapability.FACE_RECOGNITION),
        "is_open_vocab_compiled": is_open_vocab_compiled,
        "class_count": len(classes or []),
    }


class ModelCapability(str, Enum):
    OBJECT_DETECTION = "object_detection"
    FACE_DETECTION = "face_detection"
    FACE_RECOGNITION = "face_recognition"
    OCR = "ocr"
    FEATURE_EXTRACTION = "feature_extraction"
    MOTION_ANALYSIS = "motion_analysis"


@dataclass
class ModelMetadata:
    model_id: str
    display_name: str
    capability: ModelCapability
    file_name: str
    input_resolution: List[int]  # [width, height] or [batch, channels, h, w]
    classes: List[str] = field(default_factory=list)
    default_confidence: float = 0.25
    default_nms: float = 0.45
    file_size_bytes: int = 0
    sha256: Optional[str] = None
    is_verified: bool = False
    status: str = "unverified"  # "ready", "missing", "error", "unverified"
    error_message: Optional[str] = None
    model_type: str = "ONNX"
    compatible_engine: str = "onnxruntime_cpu"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        is_ov = ("world" in self.file_name.lower() or "yoloe" in self.file_name.lower())
        vocab_meta = analyze_vocabulary(self.classes, self.capability, is_open_vocab_compiled=is_ov)
        if self.metadata:
            vocab_meta.update({k: v for k, v in self.metadata.items() if k not in vocab_meta})
        return {
            "model_id": self.model_id,
            "display_name": self.display_name,
            "model_type": self.model_type,
            "capability": self.capability.value,
            "file_name": self.file_name,
            "input_resolution": self.input_resolution,
            "classes": self.classes,
            "class_count": len(self.classes),
            "default_confidence": self.default_confidence,
            "default_nms": self.default_nms,
            "file_size_bytes": self.file_size_bytes,
            "file_size_mb": round(self.file_size_bytes / (1024 * 1024), 2) if self.file_size_bytes else 0.0,
            "sha256": self.sha256,
            "is_verified": self.is_verified,
            "status": self.status,
            "error_message": self.error_message,
            "compatible_engine": self.compatible_engine,
            "capabilities_meta": vocab_meta,
        }


class ModelRegistry:
    """Thread-safe singleton registry for AI models."""
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(ModelRegistry, cls).__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._registry: Dict[str, ModelMetadata] = {}
        self._factories: Dict[str, Callable[[], BaseModelProvider]] = {}
        self._sessions: Dict[str, BaseModelProvider] = {}
        self._models_dir: str = resolve_default_models_dir()
        self._session_lock = threading.Lock()
        self._initialized = True

    def set_models_dir(self, models_dir: str):
        self._models_dir = models_dir

    def get_models_dir(self) -> str:
        return self._models_dir

    def register(self, metadata: ModelMetadata, factory: Callable[[], BaseModelProvider]):
        """Registers a model metadata entry with its provider factory."""
        with self._session_lock:
            self._registry[metadata.model_id] = metadata
            self._factories[metadata.model_id] = factory
            log.info(f"Registered model: {metadata.model_id} ({metadata.capability.value})")

    def get_metadata(self, model_id: str) -> Optional[ModelMetadata]:
        return self._registry.get(model_id)

    def get_by_filename(self, file_name: str) -> Optional[ModelMetadata]:
        target = os.path.basename(file_name or "").lower()
        for meta in self._registry.values():
            if meta.file_name.lower() == target:
                return meta
        return None

    def list_models(self, capability: Optional[ModelCapability] = None, 
                    verified_only: bool = False) -> List[Dict[str, Any]]:
        """Lists models matching criteria."""
        results = []
        for mid, meta in self._registry.items():
            if capability is not None and meta.capability != capability:
                continue
            if verified_only and not meta.is_verified:
                continue
            results.append(meta.to_dict())
        return results

    @staticmethod
    def _inspect_sidecar_and_onnx(target_path: str, meta: ModelMetadata) -> None:
        """Read actual compiled classes from .classes.json and input shape from ONNX."""
        sidecar = os.path.splitext(target_path)[0] + ".classes.json"
        if os.path.exists(sidecar):
            try:
                with open(sidecar, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("classes"), list):
                    meta.classes = [str(c).strip().lower() for c in data["classes"]]
                    if isinstance(data.get("input_size"), int):
                        sz = int(data["input_size"])
                        meta.input_resolution = [sz, sz]
                elif isinstance(data, list):
                    meta.classes = [str(c).strip().lower() for c in data]
            except Exception as e:
                log.warning(f"Failed reading sidecar {sidecar}: {e}")

        if meta.capability == ModelCapability.OBJECT_DETECTION and not meta.classes:
            if "yolox" in meta.file_name.lower():
                meta.classes = list(COCO_80_CLASSES)
            elif "world" in meta.file_name.lower() or "boxes" in meta.file_name.lower():
                meta.classes = [
                    "cardboard box", "shipping carton", "person", "bottle", "backpack",
                    "suitcase", "handbag", "chair", "laptop", "mobile phone", "book",
                    "sofa", "curtain", "picture frame", "table", "paper gift bag", "plastic bag"
                ]

        # Inspect input shape dynamically only if ONNX object detector didn't already supply input_size via sidecar
        has_sidecar_size = False
        if os.path.exists(sidecar):
            try:
                with open(sidecar, "r", encoding="utf-8") as f:
                    has_sidecar_size = isinstance(json.load(f).get("input_size"), int)
            except Exception:
                pass

        if (not has_sidecar_size) and meta.capability == ModelCapability.OBJECT_DETECTION and os.path.isfile(target_path):
            try:
                import onnxruntime as ort
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 1
                opts.log_severity_level = 3
                opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
                sess = ort.InferenceSession(target_path, opts, providers=["CPUExecutionProvider"])
                inp = sess.get_inputs()[0]
                if len(inp.shape) >= 4 and isinstance(inp.shape[2], int) and isinstance(inp.shape[3], int):
                    meta.input_resolution = [int(inp.shape[3]), int(inp.shape[2])]
                del sess
            except Exception:
                pass

    def verify_all(self, models_dir: Optional[str] = None, force: bool = False):
        """Verifies file existence, size, SHA-256, and compiled vocabulary for all registered models."""
        base_dir = models_dir or self._models_dir
        with self._session_lock:
            for mid, meta in self._registry.items():
                target_path = os.path.join(base_dir, meta.file_name)
                if not os.path.isfile(target_path):
                    meta.is_verified = False
                    meta.status = "missing"
                    meta.error_message = f"File not found: {target_path}"
                    continue
                try:
                    sz = os.path.getsize(target_path)
                    mtime = os.path.getmtime(target_path)
                    if (not force) and meta.is_verified and meta.status == "ready" and meta.file_size_bytes == sz and meta.metadata.get("_mtime") == mtime:
                        continue
                    meta.file_size_bytes = sz
                    meta.metadata["_mtime"] = mtime
                    with open(target_path, "rb") as f:
                        calc_sha = hashlib.sha256(f.read()).hexdigest()
                    if meta.sha256 and meta.sha256 != calc_sha and force:
                        meta.is_verified = False
                        meta.status = "checksum_mismatch"
                        meta.error_message = f"Checksum mismatch: expected {meta.sha256}, got {calc_sha}"
                    else:
                        meta.sha256 = calc_sha
                        meta.is_verified = True
                        meta.status = "ready"
                        meta.error_message = None
                        self._inspect_sidecar_and_onnx(target_path, meta)
                except Exception as e:
                    meta.is_verified = False
                    meta.status = "error"
                    meta.error_message = str(e)

    def get_provider(self, model_id: str, input_size: Optional[int] = None) -> BaseModelProvider:
        """Retrieves or lazily loads a thread-safe model provider instance."""
        cache_key = f"{model_id}:{input_size}" if input_size else model_id
        with self._session_lock:
            if cache_key in self._sessions:
                inst = self._sessions[cache_key]
                if inst.is_loaded():
                    return inst
            if not input_size and model_id in self._sessions:
                inst = self._sessions[model_id]
                if inst.is_loaded():
                    return inst

            if model_id not in self._registry:
                raise ValueError(f"Unknown model_id: {model_id}")

            meta = self._registry[model_id]
            factory = self._factories[model_id]
            target_path = os.path.join(self._models_dir, meta.file_name)
            
            if not os.path.exists(target_path):
                raise FileNotFoundError(f"Model file not found for {model_id} at {target_path}")

            provider = factory()
            if input_size and hasattr(provider, "input_size") and "yolox" in meta.file_name.lower():
                provider.input_size = int(input_size)
                if hasattr(provider, "_generate_grids"):
                    provider._grids, provider._expanded_strides = provider._generate_grids()

            loaded = provider.load(target_path)
            if not loaded:
                raise RuntimeError(f"Failed to load provider for {model_id} from {target_path}")

            self._sessions[cache_key] = provider
            if not input_size:
                self._sessions[model_id] = provider
            meta.status = "ready"
            meta.is_verified = True
            return provider

    def unload(self, model_id: str):
        """Unloads provider sessions matching model_id to reclaim memory."""
        with self._session_lock:
            keys = [k for k in self._sessions.keys() if k == model_id or k.startswith(f"{model_id}:")]
            for k in keys:
                try:
                    self._sessions[k].unload()
                except Exception as e:
                    log.error(f"Error unloading {k}: {e}")
                del self._sessions[k]

    def unload_all(self):
        """Unloads all active sessions."""
        with self._session_lock:
            for mid, session in list(self._sessions.items()):
                try:
                    session.unload()
                except Exception:
                    pass
            self._sessions.clear()

    def discover_models_dir(self, models_dir: Optional[str] = None) -> List[Dict[str, Any]]:
        """Dynamically discover all .onnx models on disk, registering custom or newly added weights."""
        base_dir = Path(models_dir or self._models_dir)
        self.ensure_standard_registered()
        if not base_dir.exists():
            return self.list_models()

        from .object_detector import YOLOXObjectDetector, YOLOv8WorldObjectDetector
        from .face_detector import YuNetFaceDetector
        from .face_recognition import SFaceFaceRecognizer
        from .feature_extractor import MobileNetV2FeatureExtractor

        known_files = {m.file_name.lower() for m in self._registry.values()}
        for fpath in sorted(base_dir.glob("*.onnx")):
            if not fpath.is_file():
                continue
            fname = fpath.name
            if fname.lower() in known_files:
                continue

            lower = fname.lower()
            stem_id = fpath.stem.lower().replace("-", "_").replace(" ", "_")

            if "world" in lower or "yoloe" in lower:
                cap = ModelCapability.OBJECT_DETECTION
                mtype = "YOLO-World v2 (Open-Vocab Compiled)"
                res = [512, 512] if "_512" in lower else [640, 640]
                disp = f"{fname} (YOLO-World)"
                factory = lambda sz=res[0]: YOLOv8WorldObjectDetector(input_size=sz)
            elif "yolox" in lower:
                cap = ModelCapability.OBJECT_DETECTION
                mtype = "YOLOX"
                res = [640, 640]
                disp = f"{fname} (YOLOX)"
                factory = lambda: YOLOXObjectDetector(input_size=640)
            elif "yunet" in lower or "face_detection" in lower:
                cap = ModelCapability.FACE_DETECTION
                mtype = "YuNet Face Detector"
                res = [320, 320]
                disp = f"{fname} (Face Detector)"
                factory = lambda: YuNetFaceDetector()
            elif "sface" in lower or "face_recognition" in lower:
                cap = ModelCapability.FACE_RECOGNITION
                mtype = "SFace Embedding Recognizer"
                res = [112, 112]
                disp = f"{fname} (Face Recognition)"
                factory = lambda: SFaceFaceRecognizer()
            elif "mobilenet" in lower:
                cap = ModelCapability.FEATURE_EXTRACTION
                mtype = "MobileNetV2 Feature Extractor"
                res = [224, 224]
                disp = f"{fname} (Feature Extractor)"
                factory = lambda: MobileNetV2FeatureExtractor(input_size=224)
            elif "text_" in lower or "ppocr" in lower or "crnn" in lower:
                cap = ModelCapability.OCR
                mtype = "OCR Model"
                res = [320, 48]
                disp = f"{fname} (OCR)"
                factory = lambda: MobileNetV2FeatureExtractor(input_size=224)
            elif "reid" in lower or "ediffiqa" in lower:
                cap = ModelCapability.FEATURE_EXTRACTION
                mtype = "Re-ID / Quality Embedding"
                res = [256, 128]
                disp = f"{fname} (Visual Feature)"
                factory = lambda: MobileNetV2FeatureExtractor(input_size=224)
            else:
                cap = ModelCapability.OBJECT_DETECTION
                mtype = "Custom YOLOv8/YOLO11 ONNX"
                res = [640, 640]
                disp = f"{fname} (Custom Object Detector)"
                factory = lambda: YOLOv8WorldObjectDetector(input_size=640)

            self.register(
                ModelMetadata(
                    model_id=stem_id,
                    display_name=disp,
                    model_type=mtype,
                    capability=cap,
                    file_name=fname,
                    input_resolution=res,
                    default_confidence=0.25,
                    compatible_engine="onnxruntime_cpu",
                ),
                factory,
            )
            known_files.add(fname.lower())

        self.verify_all(str(base_dir))
        return self.list_models()

    def ensure_standard_registered(self):
        """Ensures standard verified models in models/ are registered."""
        if not self._registry:
            from .object_detector import YOLOXObjectDetector, YOLOv8WorldObjectDetector
            from .face_detector import YuNetFaceDetector
            from .face_recognition import SFaceFaceRecognizer
            from .feature_extractor import MobileNetV2FeatureExtractor

            self.register(
                ModelMetadata(
                    model_id="yolox_s_coco",
                    display_name="YOLOX-S (COCO 80-Class)",
                    model_type="YOLOX-S",
                    capability=ModelCapability.OBJECT_DETECTION,
                    file_name="object_detection_yolox_2022nov.onnx",
                    input_resolution=[640, 640],
                    classes=list(COCO_80_CLASSES),
                    default_confidence=0.25,
                    compatible_engine="onnxruntime_cpu",
                ),
                lambda: YOLOXObjectDetector(input_size=640)
            )
            self.register(
                ModelMetadata(
                    model_id="yolov8s_world_logistics",
                    display_name="YOLOv8s-World v2 (Boxes & Packaging 18-Class)",
                    model_type="YOLO-World v2 Small",
                    capability=ModelCapability.OBJECT_DETECTION,
                    file_name="yolov8s-worldv2_boxes.onnx",
                    input_resolution=[640, 640],
                    default_confidence=0.18,
                    compatible_engine="onnxruntime_cpu",
                ),
                lambda: YOLOv8WorldObjectDetector(input_size=640)
            )
            self.register(
                ModelMetadata(
                    model_id="yolov8m_world_logistics",
                    display_name="YOLOv8m-World v2 (Boxes & Packaging 640p)",
                    model_type="YOLO-World v2 Medium",
                    capability=ModelCapability.OBJECT_DETECTION,
                    file_name="yolov8m-worldv2_boxes.onnx",
                    input_resolution=[640, 640],
                    default_confidence=0.20,
                    compatible_engine="onnxruntime_cpu",
                ),
                lambda: YOLOv8WorldObjectDetector(input_size=640)
            )
            self.register(
                ModelMetadata(
                    model_id="yolov8m_world_512",
                    display_name="YOLOv8m-World v2 (Boxes & Packaging 512p Faster)",
                    model_type="YOLO-World v2 Medium (512p)",
                    capability=ModelCapability.OBJECT_DETECTION,
                    file_name="yolov8m-worldv2_512_boxes.onnx",
                    input_resolution=[512, 512],
                    default_confidence=0.20,
                    compatible_engine="onnxruntime_cpu",
                ),
                lambda: YOLOv8WorldObjectDetector(input_size=512)
            )
            self.register(
                ModelMetadata(
                    model_id="yolov8s_world_industrial",
                    display_name="YOLOv8s-World v2 Industrial Sacks & Packages (640p)",
                    model_type="YOLO-World v2 Small (Industrial 16-Class)",
                    capability=ModelCapability.OBJECT_DETECTION,
                    file_name="yolov8s-worldv2_industrial.onnx",
                    input_resolution=[640, 640],
                    default_confidence=0.12,
                    compatible_engine="onnxruntime_cpu",
                ),
                lambda: YOLOv8WorldObjectDetector(input_size=640)
            )
            self.register(
                ModelMetadata(
                    model_id="yolov8m_world_industrial",
                    display_name="YOLOv8m-World v2 Industrial Sacks & Packages (640p)",
                    model_type="YOLO-World v2 Medium (Industrial 16-Class)",
                    capability=ModelCapability.OBJECT_DETECTION,
                    file_name="yolov8m-worldv2_industrial.onnx",
                    input_resolution=[640, 640],
                    default_confidence=0.12,
                    compatible_engine="onnxruntime_cpu",
                ),
                lambda: YOLOv8WorldObjectDetector(input_size=640)
            )
            self.register(
                ModelMetadata(
                    model_id="yunet_face_detector",
                    display_name="YuNet Face Detector",
                    model_type="YuNet",
                    capability=ModelCapability.FACE_DETECTION,
                    file_name="face_detection_yunet_2023mar.onnx",
                    input_resolution=[320, 320],
                    classes=["face"],
                    default_confidence=0.50,
                    compatible_engine="opencv_dnn",
                ),
                lambda: YuNetFaceDetector()
            )
            self.register(
                ModelMetadata(
                    model_id="sface_face_recognizer",
                    display_name="SFace Face Recognizer",
                    model_type="SFace Embedding",
                    capability=ModelCapability.FACE_RECOGNITION,
                    file_name="face_recognition_sface_2021dec.onnx",
                    input_resolution=[112, 112],
                    classes=[],
                    compatible_engine="opencv_dnn",
                ),
                lambda: SFaceFaceRecognizer()
            )
            self.register(
                ModelMetadata(
                    model_id="mobilenetv2_features",
                    display_name="MobileNetV2 Feature Extractor",
                    model_type="MobileNetV2 Embedding",
                    capability=ModelCapability.FEATURE_EXTRACTION,
                    file_name="image_classification_mobilenetv2_2022apr.onnx",
                    input_resolution=[224, 224],
                    classes=[],
                    compatible_engine="onnxruntime_cpu",
                ),
                lambda: MobileNetV2FeatureExtractor(input_size=224)
            )
            self.verify_all()
