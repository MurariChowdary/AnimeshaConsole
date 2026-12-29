# Phase 8 — Multi-Video Consolidated Benchmark & Edge-Case Acceptance Report

**Date:** 2026-12-07  
**Branch:** `feature/industrial-conveyor-detection`  
**Host Hardware:** CPU-only edge host (`16,069 MB RAM`, `nvidia-smi` absent)

> **Ground Truth Integrity Note:** Manual verified ground truth exists strictly for `WhatsApp_Video` (`GT = 7` sacks) and `EMPTY_BELT_STATIC` (`GT = 0`). All other real conveyor test clips are marked `(Unverified)` and reported strictly as empirical behavioral telemetry rather than precision/recall accuracy percentages.

---

## 1. Consolidated 4-Strategy Comparison Across Conveyor Videos

The table below compares all four detection & counting strategies using the unified Phase 2–7 pipeline (independent ROI/line geometry, unified class masking, monotonic timestamps, and non-cancelling `IN`/`OUT`/`net` counting):

| Video Clip (Verified GT / Type) | Strategy 1: Legacy `_boxes` + Fixed Pipeline (Phase 3) | Strategy 2: Industrial YOLO-World v2 (`yolov8s_world_industrial`, Phase 4) | Strategy 3: Upgraded Motion (`ConveyorMotionDetector`, Phase 5A) | Strategy 4: Experimental Hybrid (`HybridConveyorDetector`, Phase 5B) | Custom Fine-Tuned Model (`animesha_sacks_v1`, Phase 6) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`WhatsApp_Video` (`GT = 7`, white sacks + worker)** | **`7 / 7`** (`roi_test`, `conf=0.08`, stride `1`, `488 ms/f`); Full-frame `@0.25`: `0` | **`7 / 7`** (`conf=0.10`, stride `4`, `312.4 ms/f`, `IN=0, OUT=7`) | `16` (`4/12`, `50.9 ms/f` — includes unmasked worker arm loading inside ROI) | `18` (`4/14`, `845.9 ms/f`, `5` worker guards — overcounts near-hand motion) | Pending reviewed annotations / GPU hardware |
| **`Smart_Factory_AI` (`Unverified`, matte brown jute + overlay)** | `0` across all 4 legacy ONNX models & `BrightItemDetector` (`0`) | `0` crossing (`acc=4` sparse at `conf=0.05`, `310.6 ms/f`) | **`10`** (`IN=6, OUT=4`, `84.4 ms/f` vs `0` legacy motion) | **`9`** (`IN=6, OUT=3`, `982.0 ms/f`, `18` worker guards) | Pending reviewed annotations / GPU hardware |
| **`videoplayback_(1)` (`Unverified`, glossy woven rice sacks + 3 workers)** | `0` across all 4 legacy ONNX models & `BrightItemDetector` (`0`) | `0` crossing (`acc=2–12` sparse at `conf=0.06`, `301.3 ms/f`) | **`7`** (`IN=3, OUT=4`, `33.4 ms/f` vs `0` legacy motion) | **`3`** (`IN=2, OUT=1`, `1098.3 ms/f`, `58` worker guards) | Pending reviewed annotations / GPU hardware |
| **`Product_counting` (`Unverified`, fast pouch ramp)** | `9` (`yolov8m@0.15`, `1215 ms/f`); `4` (`yolov8s@0.10`); `BrightItem=0` | `0` at `high_threshold>=0.15` (`acc=299` at `345.9 ms/f`) | **`7`** (`IN=1, OUT=6`, `43.1 ms/f`) | `23` (`IN=16, OUT=7`, `457.6 ms/f`, `85` worker guards) | Pending reviewed annotations / GPU hardware |
| **`videoplayback` (`Unverified`, boxes & poly-mailers)** | `2` (`yolov8s@0.15 mask=0`, `514 ms/f`); `BrightItem=0` | `2` (`yolov8m_industrial`, `744.5 ms/f`; `s_industrial acc=226`) | **`8`** (`IN=1, OUT=7`, `16.0 ms/f`) | **`9`** (`IN=0, OUT=9`, `586.2 ms/f`) | Pending reviewed annotations / GPU hardware |
| **`EMPTY_BELT_STATIC` (`GT = 0`, idle textured belt)** | **`0` / `0`** (`0` FP across all models & thresholds) | **`0` / `0`** (`299.4 ms/f`, `0` FP) | **`0` / `0`** (`35.5 ms/f`, `0` FP) | **`0` / `0`** (`747.4 ms/f`, `0` FP) | **Mandatory `0` FP gate built into `evaluate_sack_model.py`** |

---

## 2. Edge-Case & Acceptance Test Verification (`tests/test_phase8_acceptance.py`)

| Acceptance Requirement | Verified Behavior | Status |
| :--- | :--- | :---: |
| **Portrait (`480x854`) & Landscape (`854x480`) orientations** | `resolve_roi_and_line()` preserves independent horizontal/vertical lines inside ROI; `ConveyorMotionDetector` + `HungarianVelocityTracker` + `DirectionalCountingEngine` counts exact `1/1` in both orientations. | Passed |
| **Consecutive rapid crossings (`< 0.8s` apart)** | 3 sacks crossing within `0.24s–0.60s` form 3 distinct track IDs and 3 crossings with zero debounce loss. | Passed |
| **Bidirectional (`IN` + `OUT`) without cancellation** | `3 IN + 1 OUT` reports `forward_count=3`, `reverse_count=1`, `total_crossings=4`, and `net_count=2` independently via `compute_counting_summary()`. | Passed |
| **Empty belt (`0` false detections/crossings)** | Verified `0` FP on synthetic idle noisy conveyor frames (`ConveyorMotionDetector`, `HybridConveyorDetector`); real `EMPTY_BELT_STATIC` (`GT=0`) verified in Phases 3–5 benchmarks. | Passed |
| **Worker distraction suppression** | Hybrid person-guard masks suppress moving worker regions (`all(class_name != "person")`) while unaffected sack crosses and counts accurately (`1/1`). | Passed |
| **Job diagnostic persistence across restart** | `VideoDeliveryProcessor` restores `detection_method`, `roi`, `roi_enabled`, `forward_count`, `reverse_count`, `total_crossings`, `net_count`, and `diagnostic_message` across singleton re-instantiation. | Passed |

---

## 3. Recommended Production Defaults & Known Tradeoffs

1. **Matched Sack / Carton Environments (`AI` Mode):** Use `yolov8s_world_industrial` (`conf=0.10–0.12`, class masking ON, independent belt ROI when background clutter exists). Exact `7/7` on verified sacks and `~312 ms/f` on CPU.
2. **Unfamiliar Matte Brown Jute / Glossy Rice Sacks (`Motion Assisted` Mode):** Use `conveyor_motion_assisted` (`MOG2 + Lab + Optical Flow`, `16–84 ms/f` CPU) with ROI drawn strictly over the moving belt surface away from standing operators.
3. **Experimental Hybrid (`Hybrid` Mode):** Useful for bridging neural misses when workers enter near the belt (`18–85` person exclusions), though low-threshold motion promotion (`0.40`) can still catch rapid close-range loading hands (`18` vs `7`).
4. **Long-Term Fix for Arbitrary Customer Belts:** Collect 200+ frames across each new site's belt lighting/angle, run `extract_dataset.py` -> `auto_annotate.py` -> human CVAT/Roboflow review -> `train_sack_model.py` on GPU -> `export_and_register.py` (`animesha_sacks_v1.onnx`).
