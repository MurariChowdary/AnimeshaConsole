# AnimeshaAI — Unified AI Vision, Tracking, Counting & Benchmark Platform

**AnimeshaAI** is an industrial-grade, modular computer vision platform engineered for real-time object detection, face analysis, multi-object tracking, and virtual-line directional counting.

This unified platform consolidates three previously independent builds (`FaceRecognition`, `SangamConveyorBelt / AnimeshaEdge`, and deployed `ROI-TestBuild`) into a single, cohesive, extensible architecture operating under a unified web console on **port 8800**.

---

## 1. Architectural Unification & Design Principles

```
                                      ┌─────────────────────────────────────────────────────────┐
                                      │              AnimeshaAI Web Console (Port 8800)         │
                                      │  - Production Deliveries & CCTV    - AI Benchmark Lab   │
                                      └────────────────────────────┬────────────────────────────┘
                                                                   │
                                ┌──────────────────────────────────┴──────────────────────────────────┐
                                │                                                                     │
                 ┌──────────────▼─────────────┐                                        ┌──────────────▼─────────────┐
                 │    Production Pipeline     │                                        │   Test & Benchmark Lab     │
                 │  - Live Conveyor CCTV      │                                        │  - Video Dataset Catalog   │
                 │  - Real-time Item Tagging  │                                        │  - Ground Truth Annotator  │
                 │  - Stock2Track Sync (:5000)│                                        │  - Benchmark Runner Queue  │
                 └──────────────┬─────────────┘                                        └──────────────┬─────────────┘
                                │                                                                     │
                 ┌──────────────▼─────────────┐                                        ┌──────────────▼─────────────┐
                 │    Production Databases    │                                        │     Benchmark Database     │
                 │  - belt_items.db           │                                        │  - test_benchmarks.db      │
                 │  - events.db               │                                        │  (100% Isolated Subsystem) │
                 └────────────────────────────┘                                        └────────────────────────────┘
```

### Core Architecture Principles:
1. **Decoupled AI Capabilities:** Distinct modular providers for Object Detection, Face Detection, Face Recognition, OCR, and Visual Feature Extraction. Zero cross-contamination between models (e.g. SFace is strictly a face recognizer, never a detector; YuNet is strictly a face detector with zero identity matching).
2. **Dual Model & Tracker Registries:** Dynamic `ModelRegistry` cataloging verified ONNX neural network graphs and `TrackerRegistry` cataloging verified multi-object tracking algorithms.
3. **Decoupled Evaluation Metrics:** Strict separation between Detection accuracy (IoU $\ge 0.50$ bounding-box matching), Tracking continuity (ID switches, lost tracks), and Directional Counting accuracy ($\Delta$ error, duplicate events). Total count equality is never treated as proof of accurate detection.
4. **Complete Database & Process Isolation:** Production databases (`belt_items.db`, `events.db`) and Stock2Track ERP sync are isolated from test benchmarks. All benchmark experiments, video metadata, and immutable execution snapshots are persisted exclusively in `data/test_benchmarks.db`.

---

## 2. Key Safeguards & Problem Resolutions

The platform incorporates four essential safeguards designed to eliminate real-world false detections and counting errors:

### Safeguard 1: Configurable Stationary Suppression
* **Problem Solved:** Hardcoded pixel displacement thresholds fail when camera angles, resolutions, or conveyor speeds vary. Inanimate objects or machine borders vibrating near the virtual line can cause false counts. Conversely, very slow-moving conveyor bags risk being incorrectly discarded.
* **Implementation:** The engine measures effective velocity $v_{\text{eff}} = \frac{\Delta s_{\text{displacement}}}{\Delta t}$ in normalized reference space over a sliding historical track window. Slow-moving objects with consistent displacement are preserved, while stationary objects lingering near the gate are suppressed.

### Safeguard 2: Track-Specific Crossing State Validation
* **Problem Solved:** Global debounces (e.g. an indiscriminate 0.8-second lock) prevent legitimate consecutive items from being counted when items pass in rapid succession.
* **Implementation:** Each `TrackedObject` maintains its own independent state (`is_counted`, `counted_direction`, `counted_timestamp`). Once a track is counted, that track cannot re-trigger an event. However, different physical objects passing 0.1s apart are counted immediately without mutual suppression.

### Safeguard 3: Configurable 60% Containment Filtering & Class Masking
* **Problem Solved:** In conveyor logistics, printed text/logos on bags (such as brand names or packaging certifications) are frequently misdetected by neural models as small spurious objects (e.g. "bottle" detected on sack print), creating split bounding boxes and false counts.
* **Implementation:** 
  - **Geometric Containment:** When enabled, any candidate detection whose bounding box is $> 60\%$ enclosed inside a larger recognized container (`sack` or `box`) is suppressed as a texture/label artifact.
  - **Duplicate Non-Maximum Suppression:** Candidate boxes sharing $\text{IoU} \ge 0.35$ on the same physical object are merged into the higher-confidence instance.
  - **Domain Class Masking:** Allows restricting active detection classes exclusively to relevant logistics objects (`sack`, `box`, `package`).
  - **Configurability:** Fully configurable and disableable via UI toggle for each video or experiment.

### Safeguard 4: Strict Tracker Registry Availability
* **Problem Solved:** UI dropdowns populated with unverified or placeholder tracking algorithms lead to runtime crashes or unreliable associations.
* **Implementation:** Only verified, tested tracker implementations (`HungarianVelocityTracker`, `CentroidProximityTracker`, `ByteTrackAdapter`) are exposed in the registry.

---

## 3. How to Configure and Use Features in the Web UI

Access the unified web console in your browser at:
**`http://localhost:8800`**

### A. Continuous Image Gallery Navigation in Deliveries (`#/items?tab=deliveries`)

When inspecting items in the **Item-by-Item Classification Log** or **Deliveries** tab:

1. Click any item snapshot thumbnail or sample image.
2. The viewer modal opens with continuous gallery navigation:
   - **Navigation Arrows:** Click the `<` (Previous) and `>` (Next) arrow buttons on the left and right sides to move between items without closing the modal.
   - **Keyboard Navigation:** Press <kbd>←</kbd> (Left Arrow) or <kbd>→</kbd> (Right Arrow) to switch photos instantly.
   - **Item Counter:** View your current position in the sequence (e.g. `5 / 8`).
   - **Thumbnail Filmstrip:** Click any thumbnail in the bottom carousel to jump directly to that snapshot.
   - **Close:** Press <kbd>Esc</kbd> or click the <kbd>✕</kbd> button in the top right.

### B. Video Upload & Direction Toggle (`#/items?tab=deliveries`)

When uploading a recorded conveyor video:
1. Click **"Upload Recorded Video"**.
2. Select your video file.
3. Choose an **AI Configuration / Preset** (or a saved Camera Configuration):
   - **Conveyor Belt — Standard:** Neural detection (`YOLOv8s-World`), Hungarian Velocity tracking, and directional line-crossing counter.
   - **Conveyor Belt — ROI Assisted:** Calibrated 2D ROI Zone Gate with multi-instance separation and exit trigger.
   - **Conveyor Belt — Motion Assisted:** Optical-flow bright/contrasting item counter paired with look fingerprinting.
   - **General Object Detection:** Multi-class neural monitoring without mandatory line geometry.
4. **Show Direction Overlay Checkbox:**
   - Check ☑ to include `IN [↓]` and `OUT [↑]` directional arrows on crossing snapshots.
   - Uncheck ☐ for clean, uncluttered snapshots without directional annotations.
5. Click **"Start Video Processing"**.

### C. Camera-Centric AI Configuration Hub (`#/cameras` & `#/test`)

1. **Independent Per-Camera Settings (`#/cameras`):** Every camera has its own `purpose`, `preset_id`, neural model, tracker, thresholds, target classes, ROI/counting line, schedule, and rollback checkpoint stored in `config.db`.
2. **Guided Client Workflow (AI Configuration tab, opens by default):** **Choose Purpose → Select Preset → Configure Region → Test → Save & Apply**. Expand **B. Advanced AI Settings** for inference resolution, stride, confidence/NMS thresholds, resolution-relative size filters (`min_object_area_pct`, `max_object_height_pct`, aspect ratios), duplicate suppression, and motion assist.
3. **Presets, Copy, Credential-Free Export/Import & Rollback:** Save custom presets, copy AI configs across cameras without overwriting RTSP credentials/IP/MAC, export/import credential-free JSON configs, and restore the last known working configuration.
4. **Test Mode (`#/test`) Source & Camera Sync:** Test either a live camera stream or an uploaded video file, inspect the 5-stage telemetry strip (`Raw`, `Accepted`, `Rejected + reasons`, `Active Tracks`, `Confirmed Crossings`), load any camera's config (`Load Camera Config`), and push verified settings back (`Apply to Camera`).

### D. AI Benchmark Lab (`#/benchmark`)

The **AI Benchmark Lab** provides an isolated, scientific testing suite for evaluating neural detector models, tracking algorithms, and directional counting logic on recorded video datasets.

#### 1. Uploading a New Test Video:
You can directly upload any test video (from a phone, camera export, or office experiment) into the Benchmark Lab catalog:
1. Click the **"Upload New Video"** button (top right header or next to the video selector).
2. Choose your `.mp4`, `.avi`, `.mov`, or `.mkv` video file.
3. Enter the **Known Bags (Ground Truth)** count (how many physical items will cross the belt in this clip, e.g. `7`).
4. (Optional) Enter tags like `office_box_test, dim, daytime`.
5. Click **"Upload & Register Dataset"**.
6. The video will be uploaded with a progress indicator, its resolution/FPS/duration metadata and SHA-256 hash will be extracted, its ground truth will be stored, and it will be immediately selected for benchmarking.

#### 2. 1-Click Smart Configuration Presets:
To make model testing effortless for all operators without needing machine learning expertise, 5 one-click presets are available above the configuration form:

| Preset Name | Recommended Use Case | Model | Tracker | Confidence | Safeguards Enabled |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **🏭 Conveyor Sacks (Recommended)** | Standard conveyor belt sacks, cement bags, flour bags | `YOLOv8s-World v2 (Logistics)` | `Hungarian Velocity` | `0.18` | Containment: ON<br>Stationary: ON |
| **🌙 Low-Light / Night Shift** | Factory night shifts, dim illumination ($\gamma > 1.5$), shadows | `YOLOv8s-World v2 (Logistics)` | `Hungarian Velocity` | `0.15` | Containment: ON<br>Stationary: ON |
| **📦 Rigid Boxes & Cartons** | Cardboard boxes, parcels, uniform rectangular freight | `YOLOv8s-World v2 (Logistics)` | `Hungarian Velocity` | `0.25` | Containment: ON<br>Stationary: ON |
| **⚡ Fast Conveyor (ByteTrack)** | High-speed belts, severe motion blur, dense occlusions | `YOLOv8s-World v2 (Logistics)` | `ByteTrack (2-Stage)` | `0.18` | Containment: ON<br>Stationary: ON |
| **🔍 General COCO Objects** | General non-logistics environments (people, backpacks, suitcases) | `YOLOX-S (COCO 80)` | `Centroid Proximity` | `0.30` | Containment: OFF<br>Stationary: ON |

#### 3. How to Run a Benchmark Test in 3 Steps:
1. **Select a Preset:** Click any preset button (e.g. `🏭 Conveyor Sacks (Recommended)` or `🌙 Low-Light / Night Shift`). All model selections, tracker algorithms, confidence thresholds, and safeguard filters will be configured automatically.
2. **Select Test Video:** Choose a video from the **Test Video Dataset** dropdown (or click *Upload New Video* to add one). Ground-truth expected item counts and video properties (resolution, FPS, duration) are detected and loaded automatically.
3. **Choose Test Mode & Execute:**
   - **⚡ Quick Test (120f):** Fast verification processing ~30 seconds (120 frames) to evaluate model detection and early crossings in seconds.
   - **🎬 Full Video:** Complete end-to-end processing across all frames.
   - Click **"Run Benchmark Experiment"**.

#### 4. Inspecting Results & Historical Runs:
- **KPI Summary Cards:** View real-time Predicted Bags, Ground Truth Expected Bags, Count Error ($\Delta$), Accuracy %, Processing Speed (FPS), and Inference Latency (ms).
- **Interactive History Inspector:** Click any row in the **Benchmark Run History** table to immediately load its configuration snapshot, performance cards, and the complete itemized list of directional crossing events with timestamps and confidence scores.

---

## 4. REST API Endpoints Reference

The platform exposes dedicated REST API endpoints under `/api/benchmark/*`:

| Endpoint | Method | Description |
| :--- | :--- | :--- |
| `/api/benchmark/models` | `GET` | Lists all verified models in `ModelRegistry` with metadata and input shapes. |
| `/api/benchmark/trackers` | `GET` | Lists all verified tracking algorithms in `TrackerRegistry`. |
| `/api/benchmark/videos` | `GET` | Retrieves the catalog of indexed benchmark videos with SHA-256 hashes. |
| `/api/benchmark/videos/scan` | `POST` | Scans `data/uploads/videos/` and indexes newly added video files. |
| `/api/benchmark/ground_truth` | `GET` | Retrieves expected item counts and annotations for a specific `video_id`. |
| `/api/benchmark/ground_truth` | `POST` | Saves or updates ground truth expected counts for a `video_id`. |
| `/api/benchmark/run` | `POST` | Queues and starts a sequential benchmark run on a video with snapshot configuration. |
| `/api/benchmark/run/status` | `GET` | Returns status (`QUEUED`, `RUNNING`, `COMPLETED`), metrics, and crossing events for a `run_id`. |
| `/api/benchmark/runs` | `GET` | Returns history of recent benchmark runs with performance summaries. |
| `/api/benchmark/compare` | `POST` | Provides side-by-side comparative analysis across multiple run IDs. |
| `/api/ai/catalog` | `GET` | Lists purposes, verified models (with compiled classes & capability warnings), trackers, and presets. |
| `/api/ai/presets/save` & `/delete` | `POST` | Creates or removes user-defined AI presets in `config.db`. |
| `/api/cameras/ai-config` | `GET` | Returns a camera's unified AI config, validation status, runtime state, and rollback snapshot. |
| `/api/cameras/ai-config/validate` & `/save` | `POST` | Validates capabilities strictly (no silent fallbacks) and saves/applies per-camera config. |
| `/api/cameras/ai-config/restore` & `/copy` | `POST` | Restores last working AI config or copies AI settings safely across cameras. |
| `/api/cameras/ai-config/export` & `/import` | `GET` / `POST` | Exports or imports credential-free AI JSON configurations. |
| `/api/deliveries/presets` | `GET` | Lists AI presets and camera configs for video delivery processing. |
| `/api/test/load-camera-config` & `/apply-to-camera` | `POST` | Syncs AI configs safely between isolated Test Mode and a target camera. |

---

## 5. Safe Checkpoints & Baseline Backup Reference

Before the camera-centric restructuring, a recoverable backup checkpoint was saved in:
`c:\src\Working now!\SangamConveyorBelt\_backups\camera_centric_pre_impl\` (`config_pre_restructure.db`, `AnimeshaEdge_src_pre_restructure.zip`, `C_Animesha_src_pre_restructure.zip`, `test_config.json`, `test_profiles.json`, `service.json`, `manifest.json`).

Before unification changes were made, complete verified archives were created in:
`c:\src\Working now!\SangamConveyorBelt\_backups\pre_unification_stage1_baseline\`

- `AnimeshaEdge_pre_unification.zip` (SHA-256: `1deddbd557d7eeee20803b131e7c77848b353d36e4fa81dbb44f7e768f957c2d`)
- `C_Animesha_src_pre_unification.zip` (SHA-256: `7db6b583d002e96990c8f8a2b70e8816d0adfda49f8a8db863c2c3099500104e`)
- `FaceRecognition_src_pre_unification.zip` (SHA-256: `265771bf2d86d5a78ad9c29e1a658a4fc922ae377c961bafe1a47a24db149c96`)
- `baseline_sha256_manifest.json`: Full SHA-256 manifest of 185 source files and 14 neural network models.
- **Integrity Test:** All archives verified with zero corruption. Original builds remain intact.

---

## 6. Industrial Conveyor Upgrade — Implementation Progress & Roadmap

See [CHANGELOG.md](CHANGELOG.md) for chronological updates and [docs/benchmarks/baseline_phase1.md](../docs/benchmarks/baseline_phase1.md) for empirical benchmark logs.

| Phase | Feature / Scope | Status | Affected Components | Validation | Known Limitations | Git Ref |
| :---: | :--- | :---: | :--- | :--- | :--- | :--- |
| **1** | Baseline checkpoint, diagnostics & docs | **Completed** | `.gitignore`, `README.md`, `CHANGELOG.md`, `docs/benchmarks/` | Verified SHA-256 parity with `C:\Animesha\src\` & video decode/stage funnel | CPU-only host (`nvidia-smi` unavailable) | `animesha-pre-industrial-upgrade` (`281b844`) |
| **2** | Pipeline fixes (ROI/line, synonyms, counting, timing, Test Mode stream, persistence) | **Completed** | `video_pipeline_utils.py`, `ai/object_detector.py`, `camera_ai_config.py`, `video_delivery_processor.py`, `unified_worker.py`, `site_api.py`, `web/app.js` | `tests/test_phase2_pipeline.py` (5/5 passed), 7-bag regression (`7/7` exact) | CPU-only throughput (`1.7-2.5 fps`) | `81450b0` |
| **3** | Benchmark corrected existing pipeline | **Completed** | [phase3_corrected_baseline.md](../docs/benchmarks/phase3_corrected_baseline.md) | Evaluated 4 ONNX models + `bright_belt_motion` across 7 clips (`0` empty-belt FP) | Jute & woven sacks still `0` crossings due to `_boxes` class vocabulary | `575adff` |
| **4** | Industrial YOLO-World v2 models (`_industrial.onnx`) | **Completed** | `C:\Animesha\models\`, `ai/model_registry.py`, `ai/object_detector.py`, `benchmark_api.py`, [phase4_industrial_models.md](../docs/benchmarks/phase4_industrial_models.md) | `test_phase4_industrial.py` passed; `yolov8s_world_industrial` exact `7/7` on `WhatsApp_Video` (`conf=0.10, s=4`, `312 ms`), `0` empty-belt FP | Zero-shot CLIP still sparse (`2-12` hits) on unfamiliar brown jute/woven rice sacks (`Smart_Factory_AI`, `videoplayback_(1)`) | Phase 4 commit on `feature/industrial-conveyor-detection` |
| **5** | Selectable AI, Motion Assisted & Hybrid (Experimental) detection | **Completed** | `ai/motion_detector.py`, `ai/hybrid_detector.py`, `camera_ai_config.py`, `video_delivery_processor.py`, `unified_worker.py`, `benchmarking/runner.py`, [phase5_motion_hybrid.md](../docs/benchmarks/phase5_motion_hybrid.md) | `test_phase5_detectors.py` passed, brown jute `10` / rice sacks `7` vs `0` legacy, `0` empty-belt FP | Pure/hybrid motion can overcount unmasked worker hands inside belt ROI (`16–18` vs `7` on `WhatsApp_Video`); Hybrid labeled Experimental | Phase 5A (`4772e9a`) + Phase 5B (`8d09f90`) |
| **6** | Custom sack training workflow (extract, annotate, train, export, register) | **Completed** | `extract_dataset.py`, `training/{prepare_dataset,auto_annotate,train_sack_model,evaluate_sack_model,export_and_register}.py`, `tests/test_phase6_training.py` | `test_phase6_training.py` passed (leak-free splits, pre-labeler, evaluator, ONNX verification) | Custom weights (`animesha_sacks_v1.onnx`) **Pending reviewed annotations / GPU hardware** (CPU-only host) | `00822dd` |
| **7** | Video Upload, Test Mode & Benchmark Lab UI diagnostics | **Completed** | `web/app.js`, `site_api.py`, `test_config.py`, `tests/test_phase7_ui_api.py` | `node --check`, `py_compile`, and `test_phase7_ui_api.py` | Live browser visual verification runs in Phase 9 after deployment | `47c490b` |
| **8** | Comprehensive multi-video & edge-case benchmarks | **Completed** | `tests/test_phase8_acceptance.py`, [phase8_acceptance_benchmarks.md](../docs/benchmarks/phase8_acceptance_benchmarks.md) | 4-strategy benchmark comparison + `test_phase8_acceptance.py` (portrait/landscape, `<0.8s` crossings, bidirectional, empty belt, worker guard, restart persistence) | CPU host limits large ONNX real-time throughput (`~312–845 ms/f`); GPU recommended for fine-tuning | `af2f8d9` |
| **9** | Controlled production sync (`C:\Animesha\`) & rollback verification | **Completed** | `C:\Animesha\src\`, `AnimeshaEdge` service, `_backups/pre_industrial_deploy_20261207/` | `110/110` SHA-256 parity (`0` mismatch), service Running, HTTP `200` across endpoints, DB state identical, browser UI `0` console errors | Pre-existing SPA route transition race switching `Cameras -> People` (clears on direct reload); `Restart-Service` requires admin (`POST /api/service/restart` used) | `animesha-industrial-upgrade-rc1` |

---

## 7. Supported Models & Discovery Reference

Models are discovered dynamically from `C:\Animesha\models\` via `ModelRegistry.discover_models_dir()` using companion `.classes.json` sidecar files.

| Model Identifier / File | Architecture | Input Size | Classes | Status | Primary Use |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `yolov8s_world_logistics` (`yolov8s-worldv2_boxes.onnx`) | YOLO-World v2 Small | 640x640 | 18 logistics/COCO classes | Verified (`ff86d1629866ae21`) | Boxes, cartons, printed bags |
| `yolov8m_world_logistics` (`yolov8m-worldv2_boxes.onnx`) | YOLO-World v2 Medium | 640x640 | 17 logistics/COCO classes | Verified (`dfc376c674e0708c`) | Higher-accuracy box/carton benchmark |
| `yolov8m-worldv2_512_boxes.onnx` | YOLO-World v2 Medium | 512x512 | 18 logistics/COCO classes | Verified (`a0967fdf3d173619`) | Faster medium variant |
| `yolov8s_world_industrial` (`yolov8s-worldv2_industrial.onnx`) | YOLO-World v2 Small | 640x640 | 16 industrial sack/carton classes | Verified (`f45f04d35e4e8aad`) | Jute bags, woven bags, boxes, parcels (`47.81 MB`) |
| `yolov8m_world_industrial` (`yolov8m-worldv2_industrial.onnx`) | YOLO-World v2 Medium | 640x640 | 16 industrial sack/carton classes | Verified (`1cf29d8a05b94a02`) | Higher-capacity industrial open-vocab (`107.02 MB`) |
| `yolox_s_coco` (`object_detection_yolox_2022nov.onnx`) | YOLOX-S | 640x640 | 80 COCO classes | Verified (`c5c2d13e59ae883e`) | People & COCO general objects |
| `bright_belt_motion` | Optical Flow + Foreground | 480w | Moving belt objects | Built-in | Non-neural motion fallback |

*(See [docs/benchmarks/phase4_industrial_models.md](../docs/benchmarks/phase4_industrial_models.md) for industrial ONNX export commands and full SHA-256 checksums. Custom fine-tuned ONNX models will be documented in Phase 6.)*

---

## 8. Deployment & Rollback Procedure

- **Development Workspace:** `c:\src\Working now!\SangamConveyorBelt\AnimeshaEdge\`
- **Production Installation:** `C:\Animesha\` (`src\`, `models\`, `data\`, `.venv\`)
- **Service Control:** Windows Service `AnimeshaEdge` (`C:\Animesha\service\AnimeshaService.exe`, console on `http://127.0.0.1:8800`)

### Rollback Procedure
1. **Git Rollback (safe, non-destructive):**
   - Inspect baseline tag: `git checkout animesha-pre-industrial-upgrade` (detached inspection or recovery branch).
   - Revert individual commits in reverse dependency order (newest first) without rewriting history:
     `git revert af2f8d9 47c490b 00822dd 8d09f90 4772e9a 42367b3 575adff d791ab2 81450b0`
2. **Production File Restoration:**
   - Extract the pre-deploy archive back into `C:\Animesha\src\` (or copy the reverted `AnimeshaEdge\src\`):
     ```powershell
     Expand-Archive -Path "_backups\pre_industrial_deploy_20261207\C_Animesha_src_pre_deploy.zip" -DestinationPath "C:\Animesha\src" -Force
     ```
   - Restore `_backups\pre_industrial_deploy_20261207\config_pre_deploy.db` to `C:\Animesha\data\config.db` **only if needed** (cameras and `s2t.*` settings were not altered by the upgrade).
   - Remove added `_industrial.onnx` files only if reverting model inventory (existing `_boxes.onnx` files remain unmodified).
   - Restart `AnimeshaEdge` service (`Restart-Service AnimeshaEdge` in elevated PowerShell, or `POST http://127.0.0.1:8800/api/service/restart`) and verify `http://127.0.0.1:8800/api/insights/overview` + live camera workers.

### Phase 9 Deployment Record
- **Backup & Verification (`_backups/pre_industrial_deploy_20261207/`):** Verified `C_Animesha_src_pre_deploy.zip` (`182` files, `Expand-Archive` extracted `182` files cleanly), `config_pre_deploy.db` (`2` cameras via SQLite `.backup()`), `models_sha256.json` (`19` files in `C:\Animesha\models\`), and `prod_state_snapshot.json`.
- **Parity Check:** `110` files synchronized to `C:\Animesha\src\` with `0` missing and `0` SHA-256 mismatches; `yolov8s_world_industrial` and `yolov8m_world_industrial` verified in `ModelRegistry`; all three `_boxes.onnx` files matched pre-deploy SHA-256 checksums.
- **Service Restart & HTTP Verification:** `Restart-Service AnimeshaEdge` returned access denied in non-admin context; documented `POST http://127.0.0.1:8800/api/service/restart` restarted the service cleanly (`AnimeshaEdge` status: `Running`). Verified HTTP `200` on `/`, `/api/insights/overview`, `/api/summary`, `/api/services`, `/api/deliveries/presets`, `/api/ai/catalog`, and `/api/benchmark/models` (`/api/overview` is not an active route and returns `404`).
- **Database Snapshot Diff:** Post-restart `cameras` (`2`) and `s2t.*` settings (`10` keys) matched pre-deploy snapshot byte-for-byte; `s2t_snapshots` remained `7 -> 7`; `ai_presets` updated `6 -> 7` (built-in preset seeded); `events` updated `672 -> 677` from normal live camera activity (`crossings` remained `68 -> 68`).
- **Live Browser Verification:** Visited Overview, Live view, Cameras, People, Items & tags (`Upload Conveyor Video` modal controls), Test Mode (`Config` tab), AI Benchmark Lab (`#/benchmark`), and Settings in Chrome with `0` JS console or uncaught page errors (note a pre-existing SPA transition race navigating `Cameras -> People` renders cleanly on reload).
- **Release Tag:** `animesha-industrial-upgrade-rc1` (on `feature/industrial-conveyor-detection`; not merged into `main`).

---

## 9. Custom Industrial Sack Model Training Workflow

> **Current Hardware & Model Status:** **Pending reviewed annotations / GPU hardware.** This edge workstation runs CPU-only execution (`16 GB` RAM, no NVIDIA CUDA GPU), so `train_sack_model.py` enforces an explicit GPU guard unless `--allow-cpu-training` is passed for tiny pilot checks. The full pipeline below is implemented, tested, and ready to produce `C:\Animesha\models\animesha_sacks_v1.onnx`.

Keep `C:\Animesha\.venv` clean (ONNX Runtime / OpenCV / SciPy only). Run dataset prep, fine-tuning, and ONNX export from an isolated training environment (e.g., `scratch\export_venv`):

1. **Extract deduplicated frames (`extract_dataset.py`):**
   - Captures portrait & landscape frames (`--interval-sec`, `--interval-frames`, `--dedup-thresh`) and keeps empty-belt negative samples (`--include-empty-ratio`), writing `dataset_manifest.json` + starter `data.yaml`.
2. **Pre-annotate starter labels (`src/training/auto_annotate.py`):**
   - Runs `yolov8s-worldv2_industrial.onnx` at low confidence (`--conf 0.12`), excludes `person`, writes starter YOLO `.txt` labels, and generates `ANNOTATION_REVIEW_REQUIRED.md`.
3. **Mandatory Human Review:**
   - Open `images/`, `labels/`, and `data.yaml` in CVAT, Label Studio, or Roboflow. Fix missing matte brown jute sacks, remove worker/reflection false positives, and keep empty-belt `.txt` files empty.
4. **Build leak-free train/val/test splits (`src/training/prepare_dataset.py`):**
   - Splits by `source_video` session (or contiguous temporal blocks for single-video datasets) so adjacent video frames never leak into `val` or `test`, and sanitizes label coordinates.
5. **Train custom detector (`src/training/train_sack_model.py`):**
   - Fine-tunes `yolov8s.pt` with conveyor-safe augmentations (`hsv`, `degrees=10`, `scale=0.35`, `mosaic=0.70`, `flipud=0.0`). Outputs weights outside Git in `training_runs/` (gitignored).
6. **Evaluate on held-out test split (`src/training/evaluate_sack_model.py`):**
   - Reports precision, recall, F1, empty-belt false-positive image rate, and CPU latency (ms/frame) on the exported ONNX model.
7. **Export & register into `C:\Animesha\models\` (`src/training/export_and_register.py`):**
   - Exports `animesha_sacks_v1.onnx` (`opset=12`, static `640x640`), writes `animesha_sacks_v1.classes.json`, verifies CPU ONNX Runtime shapes, computes SHA-256, and registers via `ModelRegistry.discover_models_dir()`.

