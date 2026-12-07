"""Phase 4 regression tests for industrial YOLO-World models & synonym expansion."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ai.model_registry import ModelRegistry
from ai.object_detector import expand_allowed_classes, is_class_allowed


def test_industrial_synonyms_and_registry():
    allowed_base = expand_allowed_classes(["sack / bag", "box / package"], conveyor_alias_fallback=False)
    for cls_name in ("sack", "jute bag", "woven bag", "burlap bag", "cement bag", "rice bag", "parcel"):
        assert is_class_allowed(cls_name, allowed_base, conveyor_alias_fallback=False), f"Missing base synonym {cls_name}"
    assert not is_class_allowed("pillow", allowed_base, conveyor_alias_fallback=False)
    assert not is_class_allowed("person", allowed_base, conveyor_alias_fallback=False)

    allowed_conv = expand_allowed_classes(["sack / bag"], conveyor_alias_fallback=True)
    assert is_class_allowed("pillow", allowed_conv, conveyor_alias_fallback=True)

    models_dir = Path(r"C:\Animesha\models")
    if models_dir.exists() and (models_dir / "yolov8s-worldv2_industrial.onnx").exists():
        reg = ModelRegistry()
        reg.set_models_dir(str(models_dir))
        reg.ensure_standard_registered()
        reg.discover_models_dir()
        m_map = {m["model_id"]: m for m in reg.list_models(verified_only=False)}
        for mid in ("yolov8s_world_logistics", "yolov8s_world_industrial", "yolov8m_world_industrial"):
            assert mid in m_map and m_map[mid]["is_verified"], f"Expected verified model {mid}: {m_map.get(mid)}"
            assert len(m_map["yolov8s_world_industrial"]["classes"]) == 16


if __name__ == "__main__":
    test_industrial_synonyms_and_registry()
    print("ALL PHASE 4 INDUSTRIAL MODEL TESTS PASSED!")
