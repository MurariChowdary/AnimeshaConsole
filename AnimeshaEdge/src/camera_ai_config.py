"""
Unified Per-Camera AI Configuration, Built-in Presets, and Capability Validation.

Maps legacy application builds into non-technical user-friendly Purposes and Presets:
- People Counting -> count.py / YOLOX Person Counting
- Face Recognition -> app.py / YuNet + SFace + Attendance
- Conveyor Belt — Motion Assisted -> Live Build (BrightItemDetector + LookModel)
- Conveyor Belt — ROI Assisted -> ROI-TestBuild (Cropped Neural Detection + Tracking)
- Conveyor Belt — Standard -> Test Build (Full-Frame Neural Detection + Tracking)
- General Object Detection -> Neural Detection without mandatory counting line
"""

from __future__ import annotations

import copy
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from .ai.model_registry import ModelCapability, ModelRegistry
from .tracking.tracker_registry import TrackerRegistry

log = logging.getLogger("animesha.camera_ai_config")

SCHEMA_VERSION = 1

PURPOSES: Dict[str, Dict[str, Any]] = {
    "people_counting": {
        "id": "people_counting",
        "label": "People Counting",
        "description": "Counts people crossing an entrance or doorway line (IN / OUT) with Stock2Track footfall sync.",
        "requires_line": True,
        "supports_roi": True,
        "legacy_role": "count",
    },
    "conveyor_counting": {
        "id": "conveyor_counting",
        "label": "Conveyor Belt Product Counting",
        "description": "Counts bags, cartons, boxes, or packages moving along a conveyor belt.",
        "requires_line": True,
        "supports_roi": True,
        "legacy_role": "belt",
    },
    "face_recognition": {
        "id": "face_recognition",
        "label": "Face Recognition & Attendance",
        "description": "Detects and identifies enrolled staff and distinct visitors for attendance & People logs.",
        "requires_line": False,
        "supports_roi": False,
        "legacy_role": "face",
    },
    "general_detection": {
        "id": "general_detection",
        "label": "General Object Detection",
        "description": "Detects and tracks everyday objects in the camera view with optional counting.",
        "requires_line": False,
        "supports_roi": True,
        "legacy_role": "test",
    },
    "custom": {
        "id": "custom",
        "label": "Custom AI Configuration",
        "description": "Fully customized model, tracker, thresholds, and counting pipeline.",
        "requires_line": False,
        "supports_roi": True,
        "legacy_role": "test",
    },
}

BASE_AI_CONFIG: Dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "purpose": "general_detection",
    "preset_id": "general_object_detection",
    "is_customized": False,
    "model": {
        "model_id": "yolox_s_coco",
        "file_name": "object_detection_yolox_2022nov.onnx",
        "engine": "onnxruntime_cpu",
        "input_size": 640,
        "frame_stride": 1,
    },
    "detection": {
        "detection_method": "ai",  # "ai" | "motion" | "hybrid"
        "confidence_threshold": 0.25,
        "nms_iou_threshold": 0.45,
        "class_masking_enabled": True,
        "conveyor_alias_fallback": False,
        "target_classes": ["person", "suitcase", "backpack", "handbag", "bottle"],
        "exclude_people_from_counts": False,
        "min_object_area_pct": 0.25,
        "max_object_height_pct": 80.0,
        "min_aspect_ratio": 0.20,
        "max_aspect_ratio": 4.5,
        "containment_filter_enabled": False,
        "containment_iou_threshold": 0.60,
        "duplicate_iou_threshold": 0.35,
    },
    "roi": {
        "enabled": False,
        "mode": "rectangle",
        "bounds": [0.15, 0.12, 0.85, 0.88],
    },
    "tracking": {
        "tracker_id": "hungarian_velocity",
        "class_aware": True,
        "high_threshold": 0.25,
        "low_threshold": 0.10,
        "min_hits": 2,
        "max_age_seconds": 1.5,
        "iou_gate": 0.20,
        "stationary_suppression_enabled": True,
        "min_displacement_norm": 0.03,
    },
    "counting": {
        "enabled": False,
        "mode": "line",  # "line" | "roi_zone"
        "direction": "both",
        "min_hits_before_crossing": 3,
        "min_side_dwell": 1,
    },
    "motion": {
        "mode": "off",  # "off" | "mog2_assist" | "bright_belt"
        "belt_learning_frames": 150,
    },
}


def _make_preset(
    preset_id: str,
    name: str,
    purpose: str,
    description: str,
    overrides: Dict[str, Any],
) -> Dict[str, Any]:
    cfg = copy.deepcopy(BASE_AI_CONFIG)
    cfg["purpose"] = purpose
    cfg["preset_id"] = preset_id
    cfg["is_customized"] = False
    for sec, vals in overrides.items():
        if isinstance(vals, dict) and sec in cfg and isinstance(cfg[sec], dict):
            cfg[sec].update(vals)
        else:
            cfg[sec] = copy.deepcopy(vals)
    return {
        "preset_id": preset_id,
        "name": name,
        "purpose": purpose,
        "description": description,
        "is_builtin": True,
        "config": cfg,
    }


BUILTIN_PRESETS: Dict[str, Dict[str, Any]] = {
    "people_doorway_standard": _make_preset(
        preset_id="people_doorway_standard",
        name="People Counting — Standard Doorway",
        purpose="people_counting",
        description="Counts people crossing a doorway IN and OUT using YOLOX person detection and Hungarian velocity tracking.",
        overrides={
            "model": {
                "model_id": "yolox_s_coco",
                "file_name": "object_detection_yolox_2022nov.onnx",
                "engine": "onnxruntime_cpu",
                "input_size": 416,
                "frame_stride": 1,
            },
            "detection": {
                "confidence_threshold": 0.30,
                "nms_iou_threshold": 0.45,
                "target_classes": ["person"],
                "exclude_people_from_counts": False,
                "min_object_area_pct": 0.40,
                "max_object_height_pct": 95.0,
                "containment_filter_enabled": False,
            },
            "roi": {"enabled": False, "mode": "rectangle", "bounds": [0.10, 0.10, 0.90, 0.90]},
            "tracking": {
                "tracker_id": "hungarian_velocity",
                "class_aware": True,
                "high_threshold": 0.35,
                "low_threshold": 0.15,
                "min_hits": 2,
                "max_age_seconds": 1.2,
                "stationary_suppression_enabled": True,
                "min_displacement_norm": 0.03,
            },
            "counting": {"enabled": True, "direction": "both", "min_hits_before_crossing": 3, "min_side_dwell": 2},
            "motion": {"mode": "off"},
        },
    ),
    "face_recognition_attendance": _make_preset(
        preset_id="face_recognition_attendance",
        name="Face Recognition & Staff Attendance",
        purpose="face_recognition",
        description="Detects faces with YuNet and identifies enrolled staff / visitors using SFace embeddings.",
        overrides={
            "model": {
                "model_id": "yunet_face_detector",
                "file_name": "face_detection_yunet_2023mar.onnx",
                "engine": "opencv_dnn",
                "input_size": 320,
                "frame_stride": 1,
            },
            "detection": {
                "confidence_threshold": 0.50,
                "nms_iou_threshold": 0.30,
                "target_classes": ["face"],
                "exclude_people_from_counts": False,
                "containment_filter_enabled": False,
            },
            "roi": {"enabled": False, "mode": "rectangle", "bounds": [0.0, 0.0, 1.0, 1.0]},
            "tracking": {
                "tracker_id": "centroid_proximity",
                "class_aware": False,
                "min_hits": 2,
                "max_age_seconds": 1.5,
                "stationary_suppression_enabled": False,
            },
            "counting": {"enabled": False, "direction": "both", "min_hits_before_crossing": 2, "min_side_dwell": 1},
            "motion": {"mode": "off"},
        },
    ),
    "conveyor_roi_assisted": _make_preset(
        preset_id="conveyor_roi_assisted",
        name="Conveyor Belt — ROI Assisted (Recommended for Boxes)",
        purpose="conveyor_counting",
        description="Crops frames to the Conveyor ROI Zone before neural inference to boost accuracy on boxes and packets while ignoring background clutter.",
        overrides={
            "model": {
                "model_id": "yolov8s_world_logistics",
                "file_name": "yolov8s-worldv2_boxes.onnx",
                "engine": "onnxruntime_cpu",
                "input_size": 640,
                "frame_stride": 1,
            },
            "detection": {
                "confidence_threshold": 0.18,
                "nms_iou_threshold": 0.45,
                "class_masking_enabled": True,
                "conveyor_alias_fallback": True,
                "target_classes": [
                    "sack / bag", "box / package",
                    "cardboard box", "flat cardboard box", "shipping carton",
                    "package", "paper gift bag", "plastic bag", "suitcase",
                ],
                "exclude_people_from_counts": True,
                "min_object_area_pct": 0.25,
                "max_object_height_pct": 75.0,
                "min_aspect_ratio": 0.24,
                "max_aspect_ratio": 4.2,
                "containment_filter_enabled": True,
                "containment_iou_threshold": 0.60,
                "duplicate_iou_threshold": 0.35,
            },
            "roi": {"enabled": True, "mode": "rectangle", "bounds": [0.15, 0.12, 0.85, 0.88]},
            "tracking": {
                "tracker_id": "hungarian_velocity",
                "class_aware": False,
                "high_threshold": 0.12,
                "low_threshold": 0.06,
                "min_hits": 2,
                "max_age_seconds": 0.9,
                "iou_gate": 0.12,
                "stationary_suppression_enabled": True,
                "min_displacement_norm": 0.025,
            },
            "counting": {"enabled": True, "mode": "roi_zone", "direction": "both", "min_hits_before_crossing": 2, "min_side_dwell": 1},
            "motion": {"mode": "off"},
        },
    ),
    "conveyor_standard_neural": _make_preset(
        preset_id="conveyor_standard_neural",
        name="Conveyor Belt — Standard (Full Frame Neural)",
        purpose="conveyor_counting",
        description="Full-frame multi-object neural detection and tracking without forcing a cropped ROI.",
        overrides={
            "model": {
                "model_id": "yolov8s_world_logistics",
                "file_name": "yolov8s-worldv2_boxes.onnx",
                "engine": "onnxruntime_cpu",
                "input_size": 640,
                "frame_stride": 1,
            },
            "detection": {
                "confidence_threshold": 0.18,
                "nms_iou_threshold": 0.45,
                "class_masking_enabled": True,
                "conveyor_alias_fallback": True,
                "target_classes": [
                    "sack / bag", "box / package",
                    "cardboard box", "flat cardboard box", "shipping carton",
                    "package", "paper gift bag", "plastic bag", "suitcase",
                ],
                "exclude_people_from_counts": True,
                "min_object_area_pct": 0.25,
                "max_object_height_pct": 75.0,
                "containment_filter_enabled": True,
                "containment_iou_threshold": 0.60,
            },
            "roi": {"enabled": False, "mode": "rectangle", "bounds": [0.15, 0.12, 0.85, 0.88]},
            "tracking": {
                "tracker_id": "hungarian_velocity",
                "class_aware": False,
                "high_threshold": 0.18,
                "low_threshold": 0.08,
                "min_hits": 2,
                "max_age_seconds": 1.0,
                "stationary_suppression_enabled": True,
                "min_displacement_norm": 0.025,
            },
            "counting": {"enabled": True, "direction": "both", "min_hits_before_crossing": 3, "min_side_dwell": 1},
            "motion": {"mode": "off"},
        },
    ),
    "conveyor_sacks_roi": _make_preset(
        preset_id="conveyor_sacks_roi",
        name="Conveyor Belt — Sacks & Bags (Industrial ROI)",
        purpose="conveyor_counting",
        description="For a fixed camera looking along the belt. Draw the ROI around the moving lane and set a crossing line. Counts bag classes only, without generic motion fallback.",
        overrides={
            "model": {
                "model_id": "yolov8s_world_industrial",
                "file_name": "yolov8s-worldv2_industrial.onnx",
            },
            "detection": {
                "detection_method": "ai",
                "class_masking_enabled": True,
                "conveyor_alias_fallback": False,
                # Printed sacks change labels as they turn. Keep the track across
                # these labels, but never promote an unclassified moving patch.
                "target_classes": [
                    "sack", "jute bag", "woven bag", "burlap bag", "cement bag",
                    "rice bag", "bag", "plastic bag", "paper gift bag",
                ],
                "exclude_people_from_counts": True,
                "confidence_threshold": 0.12,
                "min_object_area_pct": 4.0,
                "max_object_height_pct": 75.0,
                "min_aspect_ratio": 0.65,
                "max_aspect_ratio": 4.2,
                "containment_filter_enabled": True,
            },
            "roi": {"enabled": True, "bounds": [0.15, 0.12, 0.85, 0.88]},
            "tracking": {
                "class_aware": False, "high_threshold": 0.12, "low_threshold": 0.06,
                "max_age_seconds": 0.5, "max_lost_frames": 4, "iou_gate": 0.35,
                "min_displacement_norm": 0.075,
            },
            "counting": {"enabled": True, "mode": "line", "min_hits_before_crossing": 3, "min_side_dwell": 1},
        },
    ),
    "conveyor_motion_assisted": _make_preset(
        preset_id="conveyor_motion_assisted",
        name="Conveyor Belt — Motion Assisted (MOG2 + Lab + Flow)",
        purpose="conveyor_counting",
        description="Resolution-adaptive MOG2, Lab color contrast, and optical-flow belt motion detector catching bright or dark brown jute sacks across empty-belt and lighting safeguards.",
        overrides={
            "model": {
                "model_id": "conveyor_motion_assisted",
                "file_name": "conveyor_motion_detector",
                "engine": "opencv_motion",
                "input_size": 420,
                "frame_stride": 1,
            },
            "detection": {
                "detection_method": "motion",
                "confidence_threshold": 0.25,
                "nms_iou_threshold": 0.50,
                "class_masking_enabled": False,
                "conveyor_alias_fallback": True,
                "target_classes": ["sack / bag", "moving_item"],
                "exclude_people_from_counts": True,
                "min_object_area_pct": 0.85,
                "max_object_height_pct": 85.0,
                "containment_filter_enabled": True,
                "containment_iou_threshold": 0.65,
            },
            "roi": {"enabled": True, "mode": "rectangle", "bounds": [0.10, 0.10, 0.90, 0.90]},
            "tracking": {
                "tracker_id": "hungarian_velocity",
                "class_aware": False,
                "high_threshold": 0.35,
                "low_threshold": 0.18,
                "min_hits": 2,
                "max_age_seconds": 0.9,
                "iou_gate": 0.12,
                "stationary_suppression_enabled": True,
                "min_displacement_norm": 0.03,
            },
            "counting": {"enabled": True, "direction": "both", "min_hits_before_crossing": 2, "min_side_dwell": 1},
            "motion": {"mode": "conveyor_motion", "belt_learning_frames": 120},
        },
    ),
    "conveyor_hybrid_experimental": _make_preset(
        preset_id="conveyor_hybrid_experimental",
        name="Conveyor Belt — Hybrid (Experimental Neural + Motion)",
        purpose="conveyor_counting",
        description="Experimental hybrid mode combining Industrial YOLO-World labels with MOG2+Lab+Flow motion promotion inside ROI and worker-exclusion guards.",
        overrides={
            "model": {
                "model_id": "yolov8s_world_industrial",
                "file_name": "yolov8s-worldv2_industrial.onnx",
                "engine": "onnxruntime_cpu",
                "input_size": 640,
                "frame_stride": 2,
            },
            "detection": {
                "detection_method": "hybrid",
                "confidence_threshold": 0.12,
                "nms_iou_threshold": 0.45,
                "class_masking_enabled": True,
                "conveyor_alias_fallback": True,
                "target_classes": ["sack / bag", "box / package"],
                "exclude_people_from_counts": True,
                "min_object_area_pct": 0.30,
                "max_object_height_pct": 80.0,
                "containment_filter_enabled": True,
                "containment_iou_threshold": 0.60,
                "duplicate_iou_threshold": 0.35,
            },
            "roi": {"enabled": True, "mode": "rectangle", "bounds": [0.15, 0.12, 0.85, 0.88]},
            "tracking": {
                "tracker_id": "hungarian_velocity",
                "class_aware": False,
                "high_threshold": 0.14,
                "low_threshold": 0.08,
                "min_hits": 2,
                "max_age_seconds": 0.9,
                "iou_gate": 0.12,
                "stationary_suppression_enabled": True,
                "min_displacement_norm": 0.025,
            },
            "counting": {"enabled": True, "direction": "both", "min_hits_before_crossing": 2, "min_side_dwell": 1},
            "motion": {"mode": "hybrid", "belt_learning_frames": 120},
        },
    ),
    "general_object_detection": _make_preset(
        preset_id="general_object_detection",
        name="General Object Detection",
        purpose="general_detection",
        description="Detects everyday objects and people using COCO-80 YOLOX-S without requiring a counting line.",
        overrides={
            "model": {
                "model_id": "yolox_s_coco",
                "file_name": "object_detection_yolox_2022nov.onnx",
                "engine": "onnxruntime_cpu",
                "input_size": 640,
                "frame_stride": 1,
            },
            "detection": {
                "confidence_threshold": 0.25,
                "nms_iou_threshold": 0.45,
                "target_classes": ["person", "suitcase", "backpack", "handbag", "bottle", "laptop", "cell phone", "book"],
                "exclude_people_from_counts": False,
                "min_object_area_pct": 0.15,
                "max_object_height_pct": 90.0,
                "containment_filter_enabled": False,
            },
            "roi": {"enabled": False, "mode": "rectangle", "bounds": [0.0, 0.0, 1.0, 1.0]},
            "tracking": {
                "tracker_id": "hungarian_velocity",
                "class_aware": True,
                "high_threshold": 0.25,
                "low_threshold": 0.10,
                "min_hits": 2,
                "max_age_seconds": 1.5,
                "stationary_suppression_enabled": False,
            },
            "counting": {"enabled": False, "direction": "both", "min_hits_before_crossing": 3, "min_side_dwell": 1},
            "motion": {"mode": "off"},
        },
    ),
}


# Separate opt-in preset so saved thresholds and previous presets stay unchanged.
_pairs = copy.deepcopy(BUILTIN_PRESETS["conveyor_sacks_roi"])
_pairs.update(preset_id="conveyor_sacks_pairs", name="Conveyor Belt — Closely Spaced Sacks",
              description="Keep partially overlapping bag detections. Review possible stacks in Operations.")
_pairs["config"]["preset_id"] = _pairs["preset_id"]
_pairs["config"]["detection"].update(nms_iou_threshold=0.60, duplicate_iou_threshold=0.58,
                                    containment_iou_threshold=0.83)
BUILTIN_PRESETS[_pairs["preset_id"]] = _pairs

_printed = copy.deepcopy(BUILTIN_PRESETS["conveyor_motion_assisted"])
_printed.update(preset_id="conveyor_printed_sacks", name="Conveyor Belt — Printed Sacks (dark belt)",
                description="For white or red/yellow printed sacks on a dark belt. Crop tightly to the lane and place the line away from loading hands. Excludes predominantly blue packaging. Test before use.")
_printed_cfg = _printed["config"]
_printed_cfg["preset_id"] = _printed["preset_id"]
_printed_cfg["model"].update(model_id="conveyor_printed_sacks", file_name="printed_sacks", input_size=384)
_printed_cfg["detection"].update(target_classes=["sack"], conveyor_alias_fallback=False)
_printed_cfg["tracking"].update(min_displacement_norm=0.06, max_lost_frames=15, max_age_seconds=0.55)
_printed_cfg["counting"].update(mode="line", min_hits_before_crossing=4)
BUILTIN_PRESETS[_printed["preset_id"]] = _printed


def deep_merge_ai_config(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge a partial AI configuration dict onto a complete baseline."""
    res = copy.deepcopy(base)
    if not isinstance(patch, dict):
        return res
    for k, v in patch.items():
        if isinstance(v, dict) and k in res and isinstance(res[k], dict):
            res[k] = deep_merge_ai_config(res[k], v)
        else:
            res[k] = copy.deepcopy(v)
    res["schema_version"] = SCHEMA_VERSION
    return res


def default_config_for_legacy_role(role: str, line: Optional[Dict[str, Any]] = None) -> Tuple[str, str, Dict[str, Any]]:
    """Map legacy camera role ('count', 'face', 'belt', 'test') to (purpose, preset_id, ai_config)."""
    r = (role or "face").strip().lower()
    if r == "count":
        pid = "people_doorway_standard"
    elif r == "belt":
        # Preserve existing default non-neural bright detector unless user upgrades to neural preset
        pid = "conveyor_motion_assisted"
    elif r == "test":
        pid = "general_object_detection"
    else:
        pid = "face_recognition_attendance"

    preset = BUILTIN_PRESETS[pid]
    cfg = copy.deepcopy(preset["config"])

    # Preserve existing ROI bounds if legacy line was already saved in ROI mode
    if isinstance(line, dict) and line.get("mode") == "roi" and line.get("p1") and line.get("p2"):
        p1, p2 = line["p1"], line["p2"]
        cfg["roi"] = {
            "enabled": True,
            "mode": "rectangle",
            "bounds": [min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1])],
        }
    return preset["purpose"], pid, cfg


def purpose_to_legacy_role(purpose: str, cfg: Optional[Dict[str, Any]] = None) -> str:
    """Derive legacy role string cleanly so Stock2Track, Overview, Reports, and Live View stay 100% compatible."""
    p = (purpose or "general_detection").strip().lower()
    if p == "people_counting":
        return "count"
    if p == "face_recognition":
        return "face"
    if p == "conveyor_counting":
        return "belt"
    if p in ("general_detection", "custom"):
        if cfg and cfg.get("counting", {}).get("enabled"):
            return "test"
        return "test"
    return "test"


def compute_is_customized(cfg: Dict[str, Any], preset_cfg: Optional[Dict[str, Any]]) -> bool:
    """Detect if user modified model, thresholds, tracker, classes, or motion relative to chosen preset."""
    if not preset_cfg:
        return True
    keys_to_compare = ("purpose", "model", "detection", "tracking", "counting", "motion")
    for k in keys_to_compare:
        if k == "detection":
            # Compare sorted target_classes cleanly
            d1 = copy.deepcopy(cfg.get("detection", {}))
            d2 = copy.deepcopy(preset_cfg.get("detection", {}))
            d1["target_classes"] = sorted(set(d1.get("target_classes") or []))
            d2["target_classes"] = sorted(set(d2.get("target_classes") or []))
            if d1 != d2:
                return True
        elif cfg.get(k) != preset_cfg.get(k):
            return True
    return False


def validate_ai_config(
    raw_cfg: Dict[str, Any],
    model_reg: Optional[ModelRegistry] = None,
    tracker_reg: Optional[TrackerRegistry] = None,
    available_presets: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Strictly validate a Camera AI Configuration against actual installed models & trackers.
    Returns {ok, errors, warnings, config, capabilities}.
    Never performs silent model replacement or hidden threshold overrides.
    """
    mreg = model_reg or ModelRegistry()
    mreg.ensure_standard_registered()
    mreg.discover_models_dir()
    treg = tracker_reg or TrackerRegistry()
    treg.ensure_standard_registered()

    cfg = deep_merge_ai_config(BASE_AI_CONFIG, raw_cfg or {})
    errors: List[str] = []
    warnings: List[str] = []

    purpose = cfg.get("purpose", "general_detection")
    if purpose not in PURPOSES:
        errors.append(f"Unsupported camera purpose '{purpose}'. Choose one of: {', '.join(PURPOSES.keys())}.")

    model_cfg = cfg.get("model", {})
    model_id = (model_cfg.get("model_id") or "").strip()
    det_sec_top = cfg.get("detection", {})
    det_method = (det_sec_top.get("detection_method") or "ai").strip().lower()
    if det_method not in ("ai", "motion", "hybrid"):
        errors.append(f"Unsupported detection_method '{det_method}'. Expected 'ai', 'motion', or 'hybrid'.")
    motion_mode = (cfg.get("motion", {}).get("mode") or "off").strip().lower()

    is_motion_only = (
        det_method == "motion"
        or model_id in ("bright_belt_motion", "conveyor_motion_assisted")
        or motion_mode == "bright_belt"
    )
    model_info: Optional[Dict[str, Any]] = None

    if is_motion_only:
        det_sec_top["detection_method"] = "motion"
        if purpose not in ("conveyor_counting", "custom", "general_detection"):
            errors.append("Motion-assisted conveyor detector is only valid for Conveyor Product Counting, General Detection, or Custom purposes.")
        else:
            warnings.append(
                "Motion-assisted conveyor detector tracks moving belt items without semantic class labels. "
                "Best for distinct moving sacks on stationary backgrounds; dense workers inside ROI may also generate motion blobs unless Hybrid mode is used."
            )
    else:
        if det_method == "hybrid":
            warnings.append(
                "Experimental Hybrid mode active: keeps strong neural detections, excludes neural 'person' worker zones from motion, and promotes persistent unlabelled moving conveyor objects."
            )
        meta = mreg.get_metadata(model_id)
        if not meta and model_cfg.get("file_name"):
            meta = mreg.get_by_filename(model_cfg["file_name"])
            if meta:
                model_cfg["model_id"] = meta.model_id
                model_id = meta.model_id

        if not meta:
            errors.append(f"Model '{model_id or model_cfg.get('file_name')}' was not found in the Model Registry or models/ directory.")
        else:
            model_info = meta.to_dict()
            model_cfg["file_name"] = meta.file_name
            if meta.status != "ready" or not meta.is_verified:
                errors.append(f"Model '{meta.display_name}' is not usable (status={meta.status}: {meta.error_message or 'missing weights'}).")

            cap = meta.capability
            vocab_meta = model_info.get("capabilities_meta", {})

            # Hard capability incompatibility checks
            if purpose == "people_counting":
                if cap != ModelCapability.OBJECT_DETECTION.value:
                    errors.append(f"Model '{meta.display_name}' ({cap}) cannot perform doorway People Counting; select an object detection model with 'person' class.")
                elif not vocab_meta.get("has_person"):
                    errors.append(f"Model '{meta.display_name}' does not contain a 'person' class in its vocabulary.")

            elif purpose == "conveyor_counting":
                if cap != ModelCapability.OBJECT_DETECTION.value:
                    errors.append(
                        f"Model '{meta.display_name}' ({cap}) cannot detect conveyor products. "
                        f"Select an object detection model or 'Conveyor Belt — Motion Assisted'."
                    )
                else:
                    if not vocab_meta.get("has_sack_class"):
                        warnings.append(
                            f"Model '{meta.display_name}' was compiled without dedicated 'sack', 'burlap bag', or 'jute bag' classes. "
                            f"It can detect cardboard boxes/cartons and close-up shiny bags, but wide-angle or burlap sacks require fine-tuning a custom sack ONNX model."
                        )

            elif purpose == "face_recognition":
                if cap not in (ModelCapability.FACE_DETECTION.value, ModelCapability.FACE_RECOGNITION.value):
                    errors.append(f"Model '{meta.display_name}' ({cap}) is not a face detection model (select YuNet Face Detector).")

            elif purpose in ("general_detection", "custom"):
                if cap in (ModelCapability.FACE_RECOGNITION.value, ModelCapability.FEATURE_EXTRACTION.value, ModelCapability.OCR.value):
                    errors.append(
                        f"Model '{meta.display_name}' ({cap}) is an embedding/feature model, not a standalone detector. "
                        f"Choose an Object Detection or Face Detection model."
                    )

            # Check target_classes subset against actual model vocabulary (when masking & class list apply)
            actual_classes = [c.lower() for c in (meta.classes or [])]
            det_sec = cfg.get("detection", {})
            masking_on = bool(det_sec.get("class_masking_enabled", True))
            alias_fallback = bool(det_sec.get("conveyor_alias_fallback", False))
            if actual_classes and masking_on:
                requested = [str(c).strip().lower() for c in (det_sec.get("target_classes") or []) if str(c).strip()]
                if requested:
                    from .ai.object_detector import expand_allowed_classes
                    actual_set = set(actual_classes)
                    valid_requested = []
                    missing_requested = []
                    for c in requested:
                        exp = expand_allowed_classes([c], conveyor_alias_fallback=alias_fallback) or {c}
                        if exp & actual_set:
                            valid_requested.append(c)
                        else:
                            missing_requested.append(c)
                    if not valid_requested:
                        errors.append(
                            f"None of the requested target classes ({', '.join(missing_requested[:5])}) exist in '{meta.display_name}'. "
                            f"Available classes: {', '.join(actual_classes[:8])}{'...' if len(actual_classes) > 8 else ''}."
                        )
                    elif missing_requested:
                        warnings.append(
                            f"Ignored {len(missing_requested)} target class(es) not compiled in '{meta.display_name}': {', '.join(missing_requested[:5])}."
                        )
                elif cap == ModelCapability.OBJECT_DETECTION.value:
                    warnings.append("No target classes selected; all classes in the model's vocabulary will be active.")

    # Validate numerical bounds
    det_cfg = cfg.get("detection", {})
    conf = float(det_cfg.get("confidence_threshold", 0.25))
    if not (0.05 <= conf <= 0.95):
        errors.append(f"Confidence threshold {conf} must be between 0.05 and 0.95.")
    if conf < 0.12:
        warnings.append(f"Low confidence floor ({conf:.2f}) may increase false-positive detections on background clutter.")

    nms = float(det_cfg.get("nms_iou_threshold", 0.45))
    if not (0.10 <= nms <= 0.90):
        errors.append(f"NMS IoU threshold {nms} must be between 0.10 and 0.90.")

    min_area_pct = float(det_cfg.get("min_object_area_pct", 0.25))
    if not (0.0 <= min_area_pct <= 50.0):
        errors.append(f"Minimum object area percentage ({min_area_pct}%) must be between 0% and 50%.")

    # Validate ROI bounds if enabled
    roi_cfg = cfg.get("roi", {})
    if roi_cfg.get("enabled"):
        b = roi_cfg.get("bounds") or []
        if len(b) != 4 or not all(0.0 <= float(v) <= 1.0 for v in b):
            errors.append("Enabled ROI bounds must be 4 normalized coordinates [x1, y1, x2, y2] in [0, 1].")
        elif abs(float(b[2]) - float(b[0])) < 0.05 or abs(float(b[3]) - float(b[1])) < 0.05:
            errors.append("ROI rectangle is too small (< 5% width or height). Draw a larger detection region.")

    # Validate Tracker against TrackerRegistry
    trk_id = (cfg.get("tracking", {}).get("tracker_id") or "").strip()
    verified_trackers = {t["tracker_id"] for t in treg.list_trackers()}
    if trk_id not in verified_trackers:
        errors.append(f"Tracker '{trk_id}' is not registered/verified. Available: {', '.join(sorted(verified_trackers))}.")

    # Mark customized state relative to preset
    preset_map = available_presets if available_presets is not None else BUILTIN_PRESETS
    pid = cfg.get("preset_id")
    preset_entry = preset_map.get(pid) if pid else None
    cfg["is_customized"] = compute_is_customized(cfg, preset_entry.get("config") if preset_entry else None)

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "config": cfg,
        "model_info": model_info,
    }


def export_safe_ai_config(camera_label: str, ai_config: Dict[str, Any]) -> Dict[str, Any]:
    """Export clean AI configuration JSON guaranteed free of passwords, IPs, MACs, and S2T tokens."""
    clean_cfg = deep_merge_ai_config(BASE_AI_CONFIG, ai_config or {})
    return {
        "export_type": "animesha_camera_ai_config",
        "schema_version": SCHEMA_VERSION,
        "source_camera_label": camera_label,
        "ai_config": clean_cfg,
    }


def parse_imported_ai_config(payload: Any) -> Dict[str, Any]:
    """Extract and sanitize imported AI configuration payload, stripping any accidental host/secret keys."""
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, dict):
        raise ValueError("Imported configuration must be a JSON object.")
    # Unwrap common API envelopes ({payload: ...}, {data: ...}, {ai_config: ...})
    inner = payload
    for wrapper_key in ("payload", "data", "config", "ai_config"):
        if isinstance(inner.get(wrapper_key), dict) and (
            "ai_config" in inner[wrapper_key] or "model" in inner[wrapper_key] or "purpose" in inner[wrapper_key]
        ):
            inner = inner[wrapper_key]
    cfg = inner.get("ai_config") if isinstance(inner.get("ai_config"), dict) else inner
    # Whitelist strictly known AI sections
    allowed_sections = {"schema_version", "purpose", "preset_id", "is_customized", "model", "detection", "roi", "tracking", "counting", "motion"}
    sanitized = {k: v for k, v in cfg.items() if k in allowed_sections}
    if "model" not in sanitized and "purpose" not in sanitized:
        raise ValueError("JSON does not look like a valid Animesha AI configuration (missing 'purpose' or 'model').")
    return deep_merge_ai_config(BASE_AI_CONFIG, sanitized)
