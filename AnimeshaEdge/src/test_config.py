"""Test Mode AI Configuration and Experiment Profile Manager.

Provides independent runtime configuration for Test Mode AI experimentation,
completely decoupled from production conveyor-belt settings.
"""

from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger("test_config")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
CONFIG_FILE = DATA_DIR / "test_config.json"
PROFILES_FILE = DATA_DIR / "test_profiles.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "model": {
        "selected_file": "yolov8s-worldv2_boxes.onnx",
        "architecture": "yolo_world",
        "device": "cpu",
    },
    "detection": {
        "target_mode": "objects_only",  # "objects_only" (Recommended) | "all_entities"
        "detection_method": "ai",  # "ai" | "motion" | "hybrid"
        "input_size": 640,
        "confidence_floor": 0.18,
        "nms_threshold": 0.62,
        "frame_stride": 1,
        "class_masking_enabled": True,
        "conveyor_alias_fallback": True,
        "product_similarity_threshold": 0.78,
        "allowed_classes": [
            "box / package",
            "bottle",
            "backpack",
            "chair",
            "laptop",
            "mobile phone",
            "handbag",
            "suitcase",
            "book",
            "person",
        ],
    },
    "roi": {
        "enabled": False,
        "polygon": [],
    },
    "tracking": {
        "class_aware": True,
        "high_threshold": 0.14,
        "low_threshold": 0.08,
        "min_hits": 2,
        "max_age_seconds": 5.0,
        "max_weak_streak": 30,
    },
    "motion": {
        "enabled": False,
    },
    "crossing": {
        "min_hits": 3,
        "min_side_dwell": 2,
        "min_displacement": 65.0,
    },
}

DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "YOLO-World Boxes (640p) - Multi-Instance (Recommended)": copy.deepcopy(DEFAULT_CONFIG),
    "YOLO-World Fast (640p) - Higher FPS": {
        **copy.deepcopy(DEFAULT_CONFIG),
        "model": {
            "selected_file": "yolov8s-worldv2_boxes.onnx",
            "architecture": "yolo_world",
            "device": "cpu",
        },
    },
    "Legacy YOLOX (416p) - COCO": {
        **copy.deepcopy(DEFAULT_CONFIG),
        "model": {
            "selected_file": "object_detection_yolox_2022nov.onnx",
            "architecture": "yolox",
            "device": "cpu",
        },
        "detection": {
            **DEFAULT_CONFIG["detection"],
            "input_size": 416,
            "confidence_floor": 0.25,
            "nms_threshold": 0.45,
        },
    },
}


def discover_available_models(models_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Scan models directory for compatible detection weights (.onnx, .pt) and classify their roles."""
    mdir = Path(models_dir) if models_dir else MODELS_DIR
    if not mdir.exists():
        return []

    found = []
    for item in sorted(mdir.glob("*.*")):
        name_lower = item.name.lower()
        if not (name_lower.endswith(".onnx") or name_lower.endswith(".pt")):
            continue

        arch = "custom"
        family = "YOLO"
        if "world" in name_lower or "yoloe" in name_lower:
            arch = "yolo_world"
            family = "YOLO-World"
        elif "yolox" in name_lower:
            arch = "yolox"
            family = "YOLOX"
        elif "yolov8" in name_lower or "yolo8" in name_lower:
            arch = "yolov8"
            family = "YOLOv8"
        elif "yolo11" in name_lower or "yolov11" in name_lower:
            arch = "yolo11"
            family = "YOLO11"
        elif "yunet" in name_lower:
            arch = "yunet"
            family = "YuNet"
        elif "sface" in name_lower:
            arch = "sface"
            family = "SFace"
        elif "mobilenet" in name_lower:
            arch = "mobilenet"
            family = "MobileNet"

        dataset_type = "COCO Pretrained"
        if "animesha_sacks" in name_lower or ("sack" in name_lower and "world" not in name_lower):
            dataset_type = "Custom Trained Sacks"
        elif "industrial" in name_lower:
            dataset_type = "Industrial Sacks"
        elif "world" in name_lower or "boxes" in name_lower:
            dataset_type = "Open-Vocab Boxes"
        elif "logistics" in name_lower or "package" in name_lower or "conveyor" in name_lower:
            dataset_type = "Logistics Fine-tuned"

        # Determine intended detection category / role
        is_face = any(k in name_lower for k in ["face", "yunet", "sface"])
        is_obj = any(k in name_lower for k in ["object", "yolox", "yolo", "world", "boxes", "package", "logistics", "industrial", "sack", "custom"])
        is_person = any(k in name_lower for k in ["reid", "person_reid"])
        is_ocr = any(k in name_lower for k in ["text", "ocr", "crnn", "ppocr"])

        if is_face and is_obj:
            role = "Face + Object"
        elif is_face:
            role = "Face"
        elif is_obj:
            role = "Object"
        elif is_person:
            role = "Person"
        elif is_ocr:
            role = "Text / OCR"
        else:
            role = "Object"

        is_recommended = ("yolov8s-worldv2_boxes" in name_lower)
        size_mb = round(item.stat().st_size / (1024 * 1024), 1)

        # Build clean display label with intended detection category
        rec_tag = " (Recommended)" if is_recommended else ""
        display_label = f"{item.name} ({family} · {dataset_type} · {size_mb} MB) - {role}{rec_tag}"

        classes: list[str] = []
        sidecar = item.with_suffix(".classes.json")
        if sidecar.exists():
            try:
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and isinstance(meta.get("classes"), list):
                    classes = [str(c).strip().lower() for c in meta["classes"]]
            except Exception:
                pass

        found.append({
            "filename": item.name,
            "display_label": display_label,
            "role": role,
            "recommended": is_recommended,
            "path": str(item),
            "size_mb": size_mb,
            "architecture": arch,
            "family": family,
            "dataset": dataset_type,
            "classes": classes,
            "format": item.suffix.lstrip(".").upper(),
            "installed": True,
        })
    return found


class TestConfigManager:
    """Manages reading, writing, and profile persistence for Test Mode."""

    def __init__(self, config_file: Path | str | None = None, profiles_file: Path | str | None = None) -> None:
        self.config_path = Path(config_file) if config_file else CONFIG_FILE
        self.profiles_path = Path(profiles_file) if profiles_file else PROFILES_FILE
        self._ensure_files()
        try:
            import sys, importlib
            for mod_name in list(sys.modules.keys()):
                if mod_name.endswith("site_api"):
                    importlib.reload(sys.modules[mod_name])
        except Exception:
            pass

    def _ensure_files(self) -> None:
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.config_path.exists():
                self.save_config(DEFAULT_CONFIG)
            if not self.profiles_path.exists():
                self.save_profiles(DEFAULT_PROFILES)
        except Exception as e:
            log.warning(f"Failed to initialize test config files: {e}")

    def load_config(self) -> dict[str, Any]:
        """Read active test configuration, merging with defaults if fields are missing."""
        try:
            if self.config_path.exists():
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                merged = copy.deepcopy(DEFAULT_CONFIG)
                for section, vals in data.items():
                    if isinstance(vals, dict) and section in merged and isinstance(merged[section], dict):
                        merged[section].update(vals)
                    else:
                        merged[section] = vals
                return merged
        except Exception as e:
            log.warning(f"Error reading test config, using defaults: {e}")
        return copy.deepcopy(DEFAULT_CONFIG)

    def save_config(self, cfg: dict[str, Any]) -> bool:
        """Persist active test configuration atomically."""
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.config_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            tmp.replace(self.config_path)
            return True
        except Exception as e:
            log.error(f"Failed to save test config: {e}")
            return False

    def load_profiles(self) -> dict[str, dict[str, Any]]:
        """Load all saved experiment profiles."""
        try:
            if self.profiles_path.exists():
                return json.loads(self.profiles_path.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning(f"Error reading test profiles: {e}")
        return copy.deepcopy(DEFAULT_PROFILES)

    def save_profiles(self, profiles: dict[str, dict[str, Any]]) -> bool:
        """Persist experiment profiles atomically."""
        try:
            self.profiles_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.profiles_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(profiles, indent=2), encoding="utf-8")
            tmp.replace(self.profiles_path)
            return True
        except Exception as e:
            log.error(f"Failed to save test profiles: {e}")
            return False

    def save_profile(self, name: str, cfg: dict[str, Any]) -> bool:
        """Save or overwrite a named profile with the provided config."""
        profiles = self.load_profiles()
        profiles[name] = copy.deepcopy(cfg)
        return self.save_profiles(profiles)

    def get_full_state(self) -> dict[str, Any]:
        """Bundle active config, available models, and profiles for UI consumption."""
        return {
            "active_config": self.load_config(),
            "available_models": discover_available_models(),
            "profiles": list(self.load_profiles().keys()),
            "resolutions": [416, 640, 960, 1280],
            "strides": [1, 2, 3],
        }

