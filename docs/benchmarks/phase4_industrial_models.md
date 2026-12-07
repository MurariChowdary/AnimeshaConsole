# Phase 4 — Industrial Sack YOLO-World v2 Model Export & Validation Benchmark

**Date:** 2026-12-07  
**Branch:** `feature/industrial-conveyor-detection`  
**Execution Environment:** CPU-only host (16,069 MB RAM, ONNX Runtime via `C:\Animesha\.venv\Scripts\python.exe`)  

## 1. Exported Model Inventory & Reproducibility

Existing production models (`yolov8s-worldv2_boxes.onnx`, `yolov8m-worldv2_boxes.onnx`, `yolov8m-worldv2_512_boxes.onnx`, `object_detection_yolox_2022nov.onnx`) were preserved untouched.

| Model ID | File Name | Size (MB) | Input / Output Tensor Shape | SHA-256 | Retrieval / Export Command |
| :--- | :--- | :---: | :---: | :--- | :--- |
| `yolov8s_world_industrial` | `yolov8s-worldv2_industrial.onnx` + `.classes.json` | 47.81 MB | `[1, 3, 640, 640]` / `[1, 20, 8400]` | `f45f04d35e4e8aad896553a853a356c5808405b3bb396ab91f7185a47ca862f4` | `YOLOWorld("yolov8s-worldv2.pt").set_classes(INDUSTRIAL_16); model.export(format="onnx", imgsz=640, opset=12, simplify=True)` |
| `yolov8m_world_industrial` | `yolov8m-worldv2_industrial.onnx` + `.classes.json` | 107.02 MB | `[1, 3, 640, 640]` / `[1, 20, 8400]` | `1cf29d8a05b94a02a9db254d2c799800ae39c2730fc52d5d43150a3fc3da2b38` | `YOLOWorld("yolov8m-worldv2.pt").set_classes(INDUSTRIAL_16); model.export(format="onnx", imgsz=640, opset=12, simplify=True)` |

### Selected Prompt Set (`industrial_16`, 16 classes)
`["sack", "jute bag", "woven bag", "burlap bag", "cement bag", "rice bag", "bag", "box", "cardboard box", "package", "parcel", "plastic bag", "paper gift bag", "backpack", "pillow", "person"]`

- Evaluated PyTorch prompt sets (`full_15`, `focused_9`, `compact_7`, `industrial_12`, `industrial_16`) plus exploratory `YOLOE-11s-seg` before export.
- Visual inspection of `YOLOE-11s-seg` on `Smart_Factory_AI` showed the higher `burlap bag` score bounding the giant background stockpile rather than individual conveyor sacks, so YOLO-World v2 was selected cleanly for export compatibility (`[1, 20, 8400]`).
- Class masking & synonym tables (`ai/object_detector.py`) were expanded with `jute bag`, `woven bag`, `burlap bag`, `burlap sack`, `parcel` (base) and `pillow` (conveyor-only alias).

---

## 2. Validated ONNX Runtime Multi-Video Results

All checks executed via `C:\Animesha\.venv\Scripts\python.exe` with `HungarianVelocityTracker` (`class_aware=False`, `iou_gate=0.10`, `min_hits_to_confirm=2`) and `DirectionalCountingEngine` (`stationary_suppression_enabled=True`). Note only `WhatsApp_Video` (`GT=7`) and `EMPTY_BELT_STATIC` (`GT=0`) have manually verified ground truth; all other clip totals are marked `(Unverified)`.

| Model ID | Clip (GT Status) | Conf | Stride | Raw | Accepted | IN | OUT | Total | Avg Latency (ms) | Crossing Classes |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `yolov8s_world_industrial` | `WhatsApp_Video` (GT=7) | 0.10 | 4 | 1618 | 264 | 0 | 7 | **7** | 312.4 ms | `paper gift bag: 3`, `pillow: 2`, `bag: 2` |
| `yolov8s_world_industrial` | `Smart_Factory_AI` (Unverified) | 0.05 | 4 | 1035 | 4 | 0 | 0 | 0 | 310.6 ms | `{}` |
| `yolov8s_world_industrial` | `videoplayback_(1)` (Unverified) | 0.06 | 4 | 825 | 2 | 0 | 0 | 0 | 301.3 ms | `{}` |
| `yolov8s_world_industrial` | `Product_counting` (Unverified) | 0.15 | 4 | 6247 | 299 | 0 | 0 | 0 | 345.9 ms | `{}` |
| `yolov8s_world_industrial` | `videoplayback` (Unverified) | 0.12 | 2 | 944 | 226 | 0 | 0 | 0 | 314.5 ms | `{}` |
| `yolov8s_world_industrial` | `EMPTY_BELT_STATIC` (GT=0) | 0.08 | 2 | 224 | 45 | 0 | 0 | **0** | 299.4 ms | `{}` |
| `yolov8m_world_industrial` | `WhatsApp_Video` (GT=7) | 0.10 | 8 | 793 | 114 | 1 | 0 | 1 | 788.7 ms | `bag: 1` |
| `yolov8m_world_industrial` | `Smart_Factory_AI` (Unverified) | 0.05 | 6 | 571 | 2 | 0 | 0 | 0 | 845.8 ms | `{}` |
| `yolov8m_world_industrial` | `videoplayback_(1)` (Unverified) | 0.06 | 6 | 605 | 12 | 0 | 0 | 0 | 852.9 ms | `{}` |
| `yolov8m_world_industrial` | `Product_counting` (Unverified) | 0.15 | 6 | 4414 | 239 | 0 | 0 | 0 | 831.1 ms | `{}` |
| `yolov8m_world_industrial` | `videoplayback` (Unverified) | 0.12 | 6 | 401 | 81 | 0 | 2 | 2 | 744.5 ms | `cardboard box: 2` |
| `yolov8m_world_industrial` | `EMPTY_BELT_STATIC` (GT=0) | 0.08 | 2 | 0 | 0 | 0 | 0 | **0** | 766.0 ms | `{}` |

---

## 3. Empirical Conclusions

1. **Speed & Accuracy Gain on Known Sack Types:** `yolov8s_world_industrial` achieved exact **`7/7` count** on `WhatsApp_Video` at **`conf=0.10, stride=4`** (`312.4 ms/frame`, vs `490 ms/frame` needing `conf=0.08, stride=1` on `_boxes` in Phase 3) and **`0` false counts** on `EMPTY_BELT_STATIC`.
2. **CPU Stride Constraint:** On CPU, running `yolov8m_world_industrial` at `stride=8` (~`1.5` inferred fps) breaks inter-frame bag association on `WhatsApp_Video` (`tot=1/7`), whereas `stride=4` on `yolov8s_world_industrial` tracks smoothly. Note also that `bench_phase4_onnx.py` used `high_threshold=max(0.15, conf)` which prevented boxes scored `0.12-0.14` in `videoplayback` (`acc=226`) from birthing tracks when `conf < 0.15`.
3. **Hard Zero-Shot Domain Boundary:** Even with explicit industrial sack prompts (`sack`, `jute bag`, `woven bag`, `burlap bag`, `cement bag`, `rice bag`), open-vocabulary YOLO-World v2 produces only sporadic detections (`acc=2–12`) on `Smart_Factory_AI` (brown jute sacks with burned-in video overlays + background stacks) and `videoplayback_(1)` (glossy printed woven rice sacks). This empirically validates Phases 5 (Upgraded Motion Assisted + Hybrid detection) and Phase 6 (custom domain-specific model training).
