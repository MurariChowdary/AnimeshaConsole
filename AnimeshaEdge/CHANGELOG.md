# Changelog

All notable changes to the AnimeshaEdge industrial conveyor detection, tracking, counting, and model training pipeline are documented in this file.

## [2026-12-07] — Phase 9: Controlled Production Deployment & Rollback Verification (`animesha-industrial-upgrade-rc1`)

### Deployed & Verified
- **Pre-Deploy Backup (`_backups/pre_industrial_deploy_20261207/`):** Created `C_Animesha_src_pre_deploy.zip` (`182` files, verified extractable to `182` files), SQLite `.backup()` copy `config_pre_deploy.db` (`2` cameras), `models_sha256.json` (`19` model files), and `prod_state_snapshot.json`.
- **Production Sync & Parity:** Synchronized `AnimeshaEdge/src/` to `C:\Animesha\src\` (`110` source files verified via SHA-256 with `0` missing and `0` mismatched). Confirmed `yolov8s_world_industrial` and `yolov8m_world_industrial` verified in `ModelRegistry`, while existing `_boxes.onnx` weights remained byte-for-byte unchanged.
- **Service Restart & HTTP Verification:** Triggered documented `POST /api/service/restart` (`Restart-Service` returned access denied in non-admin shell); verified `AnimeshaEdge` service Running and HTTP `200` on `/`, `/api/insights/overview`, `/api/summary`, `/api/services`, `/api/deliveries/presets`, `/api/ai/catalog`, and `/api/benchmark/models` (`/api/overview` is not an active route and returns `404`).
- **State Integrity & Browser Verification:** Post-restart DB diff confirmed `cameras` (`2`) and `s2t.*` settings (`10` keys) identical (`s2t_snapshots` `7->7`, `ai_presets` `6->7`, `events` `672->677` normal live activity). Live Chrome verification across Overview, Live view, Cameras, People, Items & tags (`Upload Conveyor Video` modal controls), Test Mode (`Config` tab), AI Benchmark Lab (`#/benchmark`), and Settings reported `0` JavaScript console or uncaught page errors (noting a pre-existing SPA transition race from `Cameras -> People` that renders cleanly on reload).

---

## [2026-12-07] — Phase 8: Multi-Video Consolidation & Edge-Case Acceptance Verification

### Added & Verified
- **Edge-Case & Regression Suite ([tests/test_phase8_acceptance.py](tests/test_phase8_acceptance.py)):** Verified Portrait (`480x854`) + Landscape (`854x480`) orientations, `<0.8s` rapid consecutive crossings, non-cancelling bidirectional `IN`/`OUT` + `net_count` summaries, `0` false positives on empty belts across Motion & Hybrid, Hybrid `"person"` worker-exclusion guards leaving valid sacks intact, and `VideoDeliveryProcessor` persistence across service restarts.
- **Consolidated 4-Strategy Benchmark Report ([phase8_acceptance_benchmarks.md](../docs/benchmarks/phase8_acceptance_benchmarks.md)):** Documented side-by-side empirical results across Legacy Fixed, Industrial YOLO-World v2, Upgraded Motion (`ConveyorMotionDetector`), Hybrid Experimental, and Custom Training readiness (`Pending reviewed annotations / GPU hardware`).

---

## [2026-12-07] — Phase 7: Video Upload, Test Mode & Benchmark Lab UI Diagnostics

### Added & Updated
- **API Catalog & Presets ([site_api.py](src/site_api.py), [test_config.py](src/test_config.py)):** Exposed verified `object_detection` models (including `yolov8s_world_industrial` and `yolov8m_world_industrial`) on `/api/deliveries/presets`, replaced legacy motion metadata on `/api/ai/catalog` with `conveyor_motion_assisted`, added `detection_method` + `class_masking_enabled` persistence to `TestConfigManager`, and recognized `Industrial Sacks` / `Custom Trained Sacks` in `discover_available_models()`.
- **Deliveries Upload Controls & Stage Funnel ([web/app.js](src/web/app.js)):** Added Detection Method (`auto`/`ai`/`motion`/`hybrid`), AI Model Override, Confidence Floor (`0.05–0.70`), Class Masking, Counting Direction (`both`/`in_only`/`out_only`), independent ROI toggle/readout (`lineEditor` `{ independentRoi: true }`), live Pipeline Stage Funnel (`Decoded -> Proc -> Raw -> Accepted -> Tracks -> Counted`), and actionable `diagnostic_message` banner.
- **Test Mode & Benchmark Lab Controls ([web/app.js](src/web/app.js)):** Added Detection Method selector, Class Masking toggle, and `5%` ultra-sensitive confidence floor in Test Mode; added Method selector (`ai`/`motion`/`hybrid`), `object_detection` + motion filtering, and Industrial/Motion/Hybrid Smart Presets in Benchmark Lab.

---

## [2026-12-07] — Phase 6: Custom Sack Dataset, Training & ONNX Export Workflow

### Added
- **Deduplicated Frame Extractor ([extract_dataset.py](src/extract_dataset.py)):** Supports `--interval-sec`, `--interval-frames`, frame-difference deduplication (`--dedup-thresh`), negative empty-belt sampling (`--include-empty-ratio`), orientation metadata (`portrait`/`landscape`), `dataset_manifest.json`, and starter `data.yaml`.
- **Training Pipeline ([src/training/](src/training/)):**
  - [auto_annotate.py](src/training/auto_annotate.py): Pre-labels frames with `yolov8s-worldv2_industrial.onnx` (excluding `person`) and writes `ANNOTATION_REVIEW_REQUIRED.md`.
  - [prepare_dataset.py](src/training/prepare_dataset.py): Validates YOLO annotations and constructs leak-free `train/val/test` splits grouped by `source_video` (or contiguous temporal chunks).
  - [train_sack_model.py](src/training/train_sack_model.py): Ultralytics YOLOv8 fine-tuning with industrial augmentations and explicit CPU/GPU hardware detection (`--allow-cpu-training` guard).
  - [evaluate_sack_model.py](src/training/evaluate_sack_model.py): Computes precision, recall, F1, empty-belt false positives, and CPU ms/frame on ONNX models.
  - [export_and_register.py](src/training/export_and_register.py): Exports `animesha_sacks_v1.onnx` + `.classes.json`, checks ONNX Runtime shapes/SHA-256, and verifies `ModelRegistry` discovery.
- **Verification ([tests/test_phase6_training.py](tests/test_phase6_training.py)):** Verified deduplicated extraction, leak-free split integrity, ONNX pre-labeler + mandatory review guide, evaluator, and hardware guard. *(Actual custom weights remain **Pending reviewed annotations / GPU hardware** on this CPU-only machine.)*

---

## [2026-12-07] — Phase 5B: Experimental Hybrid Conveyor Detection (Mode C)

### Added & Integrated
- **`HybridConveyorDetector` ([ai/hybrid_detector.py](src/ai/hybrid_detector.py)):** Combines `yolov8s_world_industrial` semantic boxes with `ConveyorMotionDetector` inside ROI: retains neural product classes, routes neural `"person"` detections as spatial worker-exclusion guards, deduplicates overlapping AI + motion boxes, and promotes persistent unlabelled moving objects (`moving_item`).
- **Unified Routing & Presets ([camera_ai_config.py](src/camera_ai_config.py), [video_delivery_processor.py](src/video_delivery_processor.py), [unified_worker.py](src/unified_worker.py), [benchmarking/runner.py](src/benchmarking/runner.py), [site_api.py](src/site_api.py)):** Added `conveyor_hybrid_experimental` preset, `detection_method="hybrid"` execution, and worker-exclusion / deduplication integration tests ([tests/test_phase5_detectors.py](tests/test_phase5_detectors.py)).
- **Benchmarks ([phase5_motion_hybrid.md](../docs/benchmarks/phase5_motion_hybrid.md)):** Recorded full Mode B vs Mode C results across 6 clips (`Smart_Factory_AI`: `9`, `videoplayback_(1)`: `3` with `58` worker guards, `Product_counting`: `23`, `videoplayback`: `9`, `EMPTY_BELT_STATIC`: `0` FP).

---

## [2026-12-07] — Phase 5A: Upgraded Motion-Assisted Conveyor Detection (Mode B)

### Added & Updated
- **`ConveyorMotionDetector` ([ai/motion_detector.py](src/ai/motion_detector.py)):** Built resolution-adaptive (`<=420px` max side) shadow-suppressed MOG2 + illumination-tolerant Lab chroma/luminance delta + Farneback optical-flow belt-zone detector (`ObjectDetectorProvider`). Supports both bright printed rice/pouch bags and matte dark/brown jute sacks (`Smart_Factory_AI`: `10` crossings vs `0` in `BrightItemDetector`; `videoplayback_(1)`: `7` crossings at `33.4 ms/frame` vs `0`; `EMPTY_BELT_STATIC`: `0` false counts).
- **Safeguards & Unified Wiring ([camera_ai_config.py](src/camera_ai_config.py), [video_delivery_processor.py](src/video_delivery_processor.py), [unified_worker.py](src/unified_worker.py), [benchmarking/runner.py](src/benchmarking/runner.py), [benchmark_api.py](src/benchmark_api.py)):** Added 5-frame warmup, lighting-jump suppression (`>40` mean abs pixel diff or `>60%` foreground ratio), temporal persistence (`>=2` frames), distance-transform multi-item splitting, optional worker-box occlusion suppression, and `detection_method="motion"` routing across the unified ROI/tracker/counting engine.

---

## [2026-12-07] — Phase 4: Industrial Sack YOLO-World v2 ONNX Export & Validation

### Added & Updated
- **Exported Industrial YOLO-World Models ([phase4_industrial_models.md](../docs/benchmarks/phase4_industrial_models.md)):** Exported `yolov8s-worldv2_industrial.onnx` (47.81 MB, SHA-256 `f45f04d35e4e...`) and `yolov8m-worldv2_industrial.onnx` (107.02 MB, SHA-256 `1cf29d8a05b9...`) with companion `.classes.json` (`16` industrial sack, jute/woven/burlap/cement/rice bag, carton, parcel, and `person` classes, `[1, 20, 8400]` ONNX output) without modifying existing `_boxes.onnx` models.
- **Model Registry & Synonym Alignment ([ai/model_registry.py](src/ai/model_registry.py), [ai/object_detector.py](src/ai/object_detector.py), [benchmark_api.py](src/benchmark_api.py)):** Registered `yolov8s_world_industrial` and `yolov8m_world_industrial` alongside auto-discovery in Benchmark Lab and expanded logistics synonyms (`jute bag`, `woven bag`, `burlap bag`, `burlap sack`, `parcel`, and conveyor-only `pillow`).
- **Validation ([tests/test_phase4_industrial.py](tests/test_phase4_industrial.py)):** Verified registry loading, ROI mapping, class-agnostic NMS/duplicate suppression (`IoU < 0.45`), exact **`7 / 7`** on `WhatsApp_Video` (`conf=0.10, stride=4`, `312.4 ms/frame`), `0` false counts on `EMPTY_BELT_STATIC`, and quantified zero-shot limits on brown jute / printed rice sacks (`acc=2–12`).

---

## [2026-12-07] — Phase 3: Corrected Existing-Pipeline Benchmark & Spatial Crossing Guard

### Fixed & Verified
- **Spatial-Overlap Duplicate Crossing Guard ([video_delivery_processor.py](src/video_delivery_processor.py)):** Replaced the retired-track window vulnerability in `_process_roi_test_build` with `smooth_centroid`, `class_aware=False` homogeneous packaging association, and an IoU/proximity spatial-overlap check on recent crossings (`<=1.0s`). Verified full 1,387-frame 7-bag regression (`WhatsApp_Video`): **`7 / 7` exact** (`in=7, out=0, tracks=13, raw=1011, acc=870`).
- **Corrected Pipeline Multi-Model Benchmark ([phase3_corrected_baseline.md](../docs/benchmarks/phase3_corrected_baseline.md)):** Evaluated `yolov8s_world_logistics`, `yolov8m_world_logistics`, `yolov8m_world_512`, `yolox_s_coco`, and `bright_belt_motion` across `0.08–0.25` confidence and class masking ON/OFF. Confirmed `Product_counting` recovered `4–9` crossings (fixed vertical line), `EMPTY_BELT_STATIC` yielded `0` false counts, and brown jute / woven rice sacks (`Smart_Factory_AI`, `videoplayback_(1)`) remain undetected (`0` crossings) with existing `_boxes` vocabulary.

---

## [2026-12-07] — Phase 2: Pipeline, Geometry, Timing, Class Masking & Test Mode Fixes

### Fixed
- **Independent ROI vs Counting Line Geometry ([video_pipeline_utils.py](src/video_pipeline_utils.py), [video_delivery_processor.py](src/video_delivery_processor.py)):** Separated rectangular ROI cropping from virtual counting line orientation (`resolve_roi_and_line`). Vertical, horizontal, and diagonal lines are now preserved instead of being overwritten by 2D ROI boxes. Fixed `_process_test_build` to crop to ROI when ROI is enabled.
- **Class Masking & Synonym Expansion ([ai/object_detector.py](src/ai/object_detector.py), [camera_ai_config.py](src/camera_ai_config.py)):** Extracted shared `expand_allowed_classes` and `is_class_allowed` helpers used across both `YOLOXObjectDetector` and `YOLOv8WorldObjectDetector`, plus `validate_ai_config()`. Retail aliases (`handbag`, `backpack`, `suitcase`) are now strictly opt-in (`conveyor_alias_fallback=True` on conveyor presets only), never global.
- **Counting Semantics & Debounce Removal ([video_delivery_processor.py](src/video_delivery_processor.py)):** Stopped overwriting `total_count` with `sum(c.net for c in counts)` (`1 IN - 1 OUT` no longer collapses to `0`). Maintained independent `forward_count`, `reverse_count`, `total_crossings`, `net_count`, `unique_products`, and `production_count`. Removed the global 0.8s multi-track debounce in `_process_roi_test_build`.
- **Video Timing & Stream Routing ([unified_worker.py](src/unified_worker.py), [site_api.py](src/site_api.py), [web/app.js](src/web/app.js)):** Added `VideoTimestampClock` preferring monotonic decoder PTS (`CAP_PROP_POS_MSEC`) with FPS fallback and clean tracker reset on video loop wrap. Fixed Test Mode video view and line editor to route via `statusRes.stream_slot` (`__test_video__`) and `/api/deliveries/video_frame`.
- **Job Diagnostic Persistence ([video_delivery_processor.py](src/video_delivery_processor.py)):** Persisted and reloaded cumulative funnel counts, model metadata, ROI/line config, latencies, and actionable zero-count diagnostic explanations cleanly in `video_jobs.json`.

### Verified
- Added [tests/test_phase2_pipeline.py](tests/test_phase2_pipeline.py): 5/5 tests passed (`resolve_roi_and_line`, class masking & synonyms, `<0.8s` consecutive crossings + net/total split, monotonic PTS/loop clock, `VideoJob` persistence + legacy compatibility), plus `py_compile` and `node --check`.

---

## [2026-12-07] — Phase 1: Baseline Checkpoint & Conveyor Diagnostic Audit

### Baseline & Branching
- **Branch:** `feature/industrial-conveyor-detection`
- **Pre-Upgrade Tag:** `animesha-pre-industrial-upgrade` (commit `281b844`)
- Verified 100% SHA-256 parity between `AnimeshaEdge/src/` and production `C:\Animesha\src\` before edits.
- Updated `.gitignore` to exclude temporary artifacts (`scratch/`, `_backups/`, `checkpoints/`, `test_screenshots/`, `weights/`, `datasets/`, `runs/`, `training_runs/`, `*.onnx`, `*.pt`, `*.mp4`, etc.).

### Confirmed Findings Recorded
- Recorded hardware environment (`CPU-only`, `16,069 MB RAM`), 11 installed ONNX models with SHA-256 prefixes, and baseline multi-video evaluation in [docs/benchmarks/baseline_phase1.md](../docs/benchmarks/baseline_phase1.md).
- Confirmed root causes spanning both **domain/vocabulary gaps** (`_boxes` missing jute/gunny/woven industrial sack prompts) and **9 concrete application defects** (ROI/line coupling, class-masking synonym mismatch, `sum(c.net)` zeroing `1-in/1-out`, `_process_test_build` ignoring ROI crop, global `0.8s` debounce, `_load_jobs()` telemetry drop, Test Mode video stream routing & wall-clock timing).
