"""Export custom trained YOLO weights (.pt) to AnimeshaEdge ONNX + register & verify."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

_SRC_DIR = Path(__file__).resolve().parent.parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))


def export_and_register_model(
    weights_pt: Path,
    models_dir: Path = Path(r"C:\Animesha\models"),
    output_stem: str = "animesha_sacks_v1",
    classes: Optional[List[str]] = None,
    imgsz: int = 640,
) -> Dict[str, Any]:
    """Export YOLO .pt -> ONNX + .classes.json and verify via ModelRegistry."""
    weights_pt = Path(weights_pt)
    if not weights_pt.exists():
        raise FileNotFoundError(f"Trained weights not found: {weights_pt}")

    from ultralytics import YOLO
    import onnxruntime as ort

    model = YOLO(str(weights_pt))
    class_names = list(classes or list((getattr(model, "names", None) or {0: "sack"}).values()))

    exported = model.export(format="onnx", imgsz=int(imgsz), opset=12, simplify=True, dynamic=False)
    exported_path = Path(str(exported))

    models_dir = Path(models_dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    dest_onnx = models_dir / f"{output_stem}.onnx"
    dest_cls = models_dir / f"{output_stem}.classes.json"

    shutil.copy2(exported_path, dest_onnx)
    dest_cls.write_text(
        json.dumps({"classes": class_names, "input_size": int(imgsz)}, indent=2),
        encoding="utf-8",
    )

    sha256 = hashlib.sha256(dest_onnx.read_bytes()).hexdigest()
    sess = ort.InferenceSession(str(dest_onnx), providers=["CPUExecutionProvider"])
    in_shape = sess.get_inputs()[0].shape
    out_shape = sess.get_outputs()[0].shape

    from ai.model_registry import ModelRegistry

    reg = ModelRegistry()
    reg.set_models_dir(str(models_dir))
    reg.ensure_standard_registered()
    reg.discover_models_dir()
    listed = {m["file_name"]: m for m in reg.list_models(verified_only=False)}
    meta = listed.get(dest_onnx.name)
    if not meta or not meta.get("is_verified"):
        raise RuntimeError(f"Registered model failed verification: {meta}")

    return {
        "onnx_path": str(dest_onnx),
        "classes_json": str(dest_cls),
        "classes": class_names,
        "sha256": sha256,
        "size_mb": round(dest_onnx.stat().st_size / (1024 * 1024), 2),
        "input_shape": in_shape,
        "output_shape": out_shape,
        "registered_model_id": meta["model_id"],
        "is_verified": meta["is_verified"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Export custom YOLOv8 sack model to ONNX and verify registration.")
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--models-dir", type=Path, default=Path(r"C:\Animesha\models"))
    parser.add_argument("--name", default="animesha_sacks_v1")
    parser.add_argument("--imgsz", type=int, default=640)
    args = parser.parse_args()
    print(json.dumps(export_and_register_model(args.weights, args.models_dir, args.name, imgsz=args.imgsz), indent=2))


if __name__ == "__main__":
    main()
