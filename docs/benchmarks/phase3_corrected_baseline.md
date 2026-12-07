# Phase 3 Corrected Existing Pipeline Benchmark Report

**Evaluated:** 2026-12-07  
**Branch:** `feature/industrial-conveyor-detection`  
**Pipeline Version:** Post-Phase 2 Fixes (`81450b0` + `look_model` fix in `_process_roi_test_build`)

This report measures the **corrected** application pipeline (independent ROI/line geometry, unified synonym expansion, monotonic video timestamps, non-cancelling crossing counts) using the **existing untouched ONNX models** in `C:\Animesha\models\` plus `BrightItemDetector` (`bright_belt_motion`).

---

## 1. Summary Findings by Video (Full-Frame AI Sweep & Bright Belt Motion)

*Note: Ground truth counts for non-reference customer/public clips without manual per-frame annotations are explicitly marked `Unverified`; counting precision/recall is computed only where verified ground truth is established.*

| Video | Verified GT | Fixed Evaluation Line | Best Existing Neural Result (Full-Frame Fixed Line) | `bright_belt_motion` (`ItemStage`) | Primary Failing Stage (Where Zero/Missed Occurs) |
| :--- | :---: | :---: | :--- | :--- | :--- |
| **`WhatsApp_Video_2026-11-13...` (7-bag ref)** | **`7`** | `0.10,0.55,0.90,0.55` | **`roi_test` (with ROI `[0.15,0.12,0.85,0.88]`, conf `0.08`, stride 1): `total=7 (IN=7, OUT=0, tracks=13, raw=1011, acc=870, 1.7 fps)` — 100% exact.** Full-frame `@0.08` (s6): `p_cls=137, trk=18, tot=3` (`@0.25`: `tot=0`) | `belt=True (0.66)`, `in=8, out=3, tot=11, net=5` (`71.2 fps`) | Without ROI zoom/crop, full-frame neural confidence drops below `0.15` (`487.9 ms/f`). Spatial-overlap crossing guard preserves exact `7/7` count. |
| **`Smart_Factory_AI...` (Brown jute)** | Unverified | `0.10,0.55,0.90,0.55` | **`0` / `0` across ALL 4 models & `0.10–0.25`!** (`yolov8s@0.10` mask=1: `pass_conf=120 -> pass_cls=0 -> trk=0 -> tot=0`; `mask=0`: only `picture frame/person`, `tot=0`) | `belt=True (0.12)`, `in=0, out=0, tot=0` (`47.3 fps`) | **Stage: Raw/Class AI Detection (`0` sacks)** — `_boxes` models never detect brown jute/gunny sacks; dark matte jute also missed by bright-V thresholding. |
| **`videoplayback_(1).mp4` (Woven rice sacks)** | Unverified | `0.15,0.55,0.85,0.55` | `yolov8s@0.10` (s4): `pass_conf=305 -> pass_cls=12 -> trk=1 -> tot=0`; `yolox_s@0.15` (s4): `pass_cls=39 -> trk=8 -> tot=0` | `belt=True (0.07)`, `in=0, out=0, tot=0` (`175.8 fps`) | **Stage: Raw/Class AI Detection + Background Distractors** — 96% of raw neural hits are nearby workers/background; woven rice sacks drop out before tracking. |
| **`Product_counting...` (Chip pouches)** | Unverified | `0.50,0.05,0.50,0.95` | `yolov8m_world_logistics@0.15` (s12): `p_cls=214, trk=16, in=3, out=6, tot=9` (`1214.9 ms/f`); `yolov8s@0.10` (s4): `p_cls=619, trk=34, in=4, out=0, tot=4` | `belt=True (0.09)`, `in=0, out=0, tot=0` (`60.3 fps`) | **Line Geometry & Tracking Continuity** — Fixing the vertical line unlocked `tot=4..9` vs old `0`, though fast small pouches at stride 4–12 miss track association (`iou_gate=0.12`). |
| **`videoplayback.mp4` (Cartons)** | Unverified | `0.50,0.05,0.50,0.95` | `yolov8s@0.15_mask=0` (s4): `p_cls=98, trk=16, tot=2`; `yolov8m@0.15` (s12): `p_cls=22, trk=3, out=1, tot=1` | `belt=True (0.18)`, `in=0, out=0, tot=0` (`215.4 fps`) | **Stride/Track Gap on Fast Small Cartons** — `yolov8s` detects cartons cleanly (`118` at `0.10`, `71` at `0.15`), but `stride=4/12` reduces track span across vertical line. |
| **`Office_Test_Conveyor_Clip.mp4`** | Unverified | `0.10,0.55,0.90,0.55` | `yolov8s@0.10` (s2): `p_cls=11, trk=2, tot=0` | `belt=False`, `in=1, tot=1` (`75.9 fps`) | Clip is only `30 frames` (`1.0s`); partial transit inside recording window. |
| **`EMPTY_BELT_STATIC`** | **`0`** | `0.10,0.55,0.90,0.55` | All models/confs: **`in=0, out=0, tot=0`** (`0` false counts!) | `belt=False`, **`tot=0`** (`91.0 fps`) | **Zero false counts** across AI and Motion (`stationary_suppression` blocks static `yolov8s@0.10` noise). |

---

## 2. Threshold & Class Masking Sweep Highlights (`yolov8s_world_logistics`)

| Video | `@0.10 (mask=1)` `p_cls / trk / tot` | `@0.15 (mask=1)` `p_cls / trk / tot` | `@0.20 (mask=1)` `p_cls / trk / tot` | `@0.25 (mask=1)` `p_cls / trk / tot` | `@0.15 (mask=0, no person)` `p_cls / trk / tot` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `WhatsApp_Video` (s6) | `109 / 16 / 2` | `68 / 9 / 0` | `44 / 6 / 0` | `16 / 1 / 0` | `113 / 15 / 0` |
| `Smart_Factory_AI` (s4) | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `47 / 1 / 0` (`picture frame`) |
| `videoplayback_(1)` (s4) | `12 / 1 / 0` | `10 / 1 / 0` | `8 / 1 / 0` | `7 / 1 / 0` | `37 / 6 / 0` |
| `Product_counting` (s4) | `619 / 34 / 4` | `360 / 30 / 3` | `218 / 20 / 0` | `124 / 11 / 0` | `467 / 40 / 5` |
| `videoplayback` (s4) | `118 / 16 / 0` | `71 / 12 / 0` | `48 / 8 / 0` | `34 / 7 / 0` | `98 / 16 / 2` |
| `Office_Test` (s2) | `11 / 2 / 0` | `7 / 1 / 0` | `5 / 1 / 0` | `4 / 1 / 0` | `8 / 1 / 0` |
| `EMPTY_BELT_STATIC` (s2) | `45 / 1 / 0` | `44 / 1 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `44 / 1 / 0` |

---

## 3. CPU Inference Latency Profile

- **`yolov8s_world_logistics` (640p, ORT 4 threads):** ~`482–514 ms/frame` (~`1.8–2.0 fps`)
- **`yolox_s_coco` (640p, ORT 4 threads):** ~`387–428 ms/frame` (~`2.1–2.5 fps`)
- **`yolov8m_world_512` (512p, ORT 4 threads):** ~`761–802 ms/frame` (~`1.1–1.3 fps`)
- **`yolov8m_world_logistics` (640p, ORT 4 threads):** ~`1189–1250 ms/frame` (~`0.7–0.8 fps`)
- **`bright_belt_motion` (OpenCV HSV/flow):** ~`47–215 fps` (real-time+)

---

## 4. Phase 3 Conclusion & Next Actions

1. **Bug fixes verified effective where detections exist:** Separating counting lines from ROI restored real crossings on horizontal/diagonal belts (`Product_counting`: `0 -> 9` crossings; `videoplayback`: `0 -> 2`), and `EMPTY_BELT_STATIC` yielded `0` false counts across all tested thresholds.
2. **Existing `_boxes` models cannot detect brown jute sacks or woven rice sacks reliably (`Smart_Factory_AI = 0`, `videoplayback_(1) = 0`),** proving Phase 4 (Industrial YOLO-World prompts/models), Phase 5 (dark/jute-capable Motion + Hybrid detection), and Phase 6 (custom sack training workflow) are strictly necessary.
