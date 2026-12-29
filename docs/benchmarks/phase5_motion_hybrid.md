# Phase 5 — Upgraded Motion-Assisted (Mode B) & Experimental Hybrid (Mode C) Benchmarks

**Date:** 2026-12-07  
**Branch:** `feature/industrial-conveyor-detection`  
**Execution Environment:** CPU-only host, `HungarianVelocityTracker` (`class_aware=False`, `iou_gate=0.10`, `min_hits_to_confirm=2`) & `DirectionalCountingEngine` (`stationary_suppression_enabled=True`).

> **Ground Truth Integrity Note:** Only `WhatsApp_Video` (`GT=7`) and `EMPTY_BELT_STATIC` (`GT=0`) have manually verified ground truth; all remaining clips carry `(Unverified)` totals reported strictly as empirical behavioral telemetry.

---

## 1. Mode B (`ConveyorMotionDetector`) vs Legacy `BrightItemDetector`

`ConveyorMotionDetector` (`src/ai/motion_detector.py`) fuses shadow-suppressed MOG2 (`history=240, varThreshold=28`), illumination-tolerant Lab chroma/luminance delta (`lab_delta_threshold=18.0`), Farneback optical-flow belt activity gating, 5-frame warmup, lighting-jump suppression, temporal persistence (`>= 2` frames), and distance-transform split heuristic at bounded `<= 420px` max side.

| Clip (GT Status) | Legacy `BrightItemDetector` (Total) | Upgraded `ConveyorMotionDetector` (Total) | IN / OUT | Raw / Accepted | Avg Latency (ms) | Empirical Behavior |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `Smart_Factory_AI` (Unverified — brown jute sacks) | 0 | **10** | 6 / 4 | 1093 / 714 | 84.4 ms | Now detects dark/matte brown jute sacks missed by bright-pixel threshold |
| `videoplayback_(1)` (Unverified — printed rice sacks + 3 workers) | 0 | **7** | 3 / 4 | 432 / 238 | 33.4 ms | Tracks moving rice sacks smoothly (~30 fps equivalent compute) |
| `WhatsApp_Video` (`GT=7` — 7 sacks + worker loading) | 0 | 16 | 4 / 12 | 2003 / 1154 | 50.9 ms | Overcounts because non-neural motion also tracks worker arms/torso loading bags |
| `Product_counting` (Unverified — chip pouches) | 0 | **7** | 1 / 6 | 1333 / 567 | 43.1 ms | Resolves fast white/orange pouches cleanly |
| `videoplayback` (Unverified — boxes & poly-mailers) | 0 | **8** | 1 / 7 | 1819 / 1658 | 16.0 ms | Captures conveyor boxes & packets smoothly |
| `EMPTY_BELT_STATIC` (`GT=0` — empty belt) | 0 | **0** | 0 / 0 | 0 / 0 | 35.5 ms | **Zero false detections / zero false counts** |

---

## 2. Mode C (`HybridConveyorDetector`, Experimental)

`HybridConveyorDetector` (`src/ai/hybrid_detector.py`) runs `yolov8s_world_industrial` + `ConveyorMotionDetector`:
- Keeps neural non-person product labels with semantic classes.
- Extracts neural `"person"` detections (`>= 0.18` conf) exclusively as **worker exclusion guards** inside the motion stage.
- Deduplicates overlapping neural & motion boxes (`IoU >= 0.25` or `containment >= 0.50`).
- Promotes persistent unlabelled moving objects (`moving_item`) missed by zero-shot YOLO.

| Clip (GT Status) | AI Accepted | Motion Promoted | Person Guards | Final Total | IN / OUT | Avg Latency (ms) | Crossing Classes |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `WhatsApp_Video` (`GT=7`) | 183 | 854 | 5 | 18 | 4 / 14 | 845.9 ms | `moving_item: 15`, `bag: 2`, `pillow: 1` |
| `Smart_Factory_AI` (Unverified) | 0 | 422 | **18** | **9** | 6 / 3 | 982.0 ms | `moving_item: 9` |
| `videoplayback_(1)` (Unverified) | 0 | 72 | **58** | **3** | 2 / 1 | 1098.3 ms | `moving_item: 3` |
| `Product_counting` (Unverified) | 273 | 517 | **85** | **23** | 16 / 7 | 457.6 ms | `moving_item: 23` |
| `videoplayback` (Unverified) | 246 | 688 | 0 | **9** | 0 / 9 | 586.2 ms | `moving_item: 9` |
| `EMPTY_BELT_STATIC` (`GT=0`) | 45 | 0 | 0 | **0** | 0 / 0 | 747.4 ms | `{}` |

---

## 3. Mode Selection Guidance

1. **AI Only (`detection_method="ai"`):** Best precision and semantic class fidelity on trained/well-matched products (`WhatsApp_Video` exact `7/7` at `0.10–0.12` confidence; `0` empty-belt FP). Zero counts when zero-shot YOLO doesn't recognize novel jute/rice textures (`Smart_Factory_AI`, `videoplayback_(1)`).
2. **Motion Assisted (`detection_method="motion"`):** Best real-time CPU throughput (`16–84 ms/frame`) for unlabeled moving belts with distinct dark/bright sacks when workers stay outside the belt ROI.
3. **Hybrid Experimental (`detection_method="hybrid"`):** Recovers missed brown jute / glossy rice sacks (`9` / `3`), bridges AI drop-outs on fast boxes (`9`), and guards against workers (`18–85` person exclusions), while risking overcounts (`18` vs `7` on `WhatsApp_Video`) when unmasked hands/arms move closely near sacks — hence labeled Experimental until a custom fine-tuned model (Phase 6) is trained.
