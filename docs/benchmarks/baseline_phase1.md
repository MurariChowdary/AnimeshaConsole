# Phase 1 Baseline Diagnostic & Benchmark Record

**Recorded:** 2026-12-07  
**Branch:** `feature/industrial-conveyor-detection`  
**Baseline Commit / Tag:** `281b844` / `animesha-pre-industrial-upgrade` (prior `main`: `2919dfd`)  
**Host Environment:** Windows, 1 CPU package, 16,069 MB RAM, CPU-only (`nvidia-smi` not present), Python 3.12 (`C:\Animesha\.venv` ONNX Runtime `1.32.0`, SciPy `1.18.1`), isolated export env (`ultralytics 8.4.215`, `torch 2.15.0+cpu`, `onnx 1.23.2`).

---

## 1. Installed Model Inventory (`C:\Animesha\models\`)

| Model File | Sidecar / Meta | Bytes | SHA-256 (16-hex prefix) | Input Res | Role |
| :--- | :--- | ---: | :--- | :---: | :--- |
| `yolov8s-worldv2_boxes.onnx` | `.classes.json` (18 cls) | 50,145,303 | `ff86d1629866ae21` | 640x640 | Logistics object detection (Small) |
| `yolov8m-worldv2_boxes.onnx` | `.classes.json` (17 cls) | 112,219,767 | `dfc376c674e0708c` | 640x640 | Logistics object detection (Medium) |
| `yolov8m-worldv2_512_boxes.onnx` | `.classes.json` (18 cls) | 112,164,436 | `a0967fdf3d173619` | 512x512 | Logistics object detection (Medium 512p) |
| `object_detection_yolox_2022nov.onnx` | COCO-80 | 35,858,002 | `c5c2d13e59ae883e` | 640x640 / 416x416 | COCO object detection |
| `face_detection_yunet_2023mar.onnx` | — | 232,589 | `8f2383e4dd3cfbb4` | 320x320 | Face detection |
| `face_recognition_sface_2021dec.onnx` | — | 38,696,353 | `0ba9fbfa01b5270c` | 112x112 | Face recognition embedding |
| `ediffiqa_tiny_jun2024.onnx` | — | 7,272,678 | `9426c899cc0f0166` | 112x112 | Face quality filter |
| `image_classification_mobilenetv2_2022apr.onnx` | — | 13,964,571 | `c0c3f76d93fa3fd6` | 224x224 | Look visual fingerprinting |
| `person_reid_youtu_2021nov.onnx` | — | 106,878,407 | `0579683334d4b944` | — | Person Re-ID |
| `text_detection_en_ppocrv3_2023may.onnx` | — | 2,423,490 | `03f550c6b406fda8` | — | OCR text detection |
| `text_recognition_CRNN_EN_2021sep.onnx` | — | 33,823,087 | `a84b1f6e11a65c2d` | — | OCR text recognition |

---

## 2. Initial Baseline Diagnostic Results (Pre-Fix)

Evaluated directly against `C:\Animesha\data\uploads\videos\` without modifications:

| Video | WxH / Orient | Decode Check | `yw_s640` Full@0.08 (8f, No Mask) | Unified Std Slice (`conf=0.18`, Masked) | `BrightItemDetector` / MOG2 | Prior Delivery Count (`video_jobs.json`) | Primary Root Cause |
| :--- | :---: | :---: | :--- | :--- | :--- | :---: | :--- |
| `WhatsApp_Video_2026-11-13_at_12.26.14_PM_(1).mp4` | `480x860` Portrait | 1387/1387 OK | `person:14, sofa:5, paper gift bag:3, bottle:3, handbag:1` (`@0.25`: `paper gift bag:1` only) | `raw=578, rej_cls=576, acc=1 -> trk=0 -> in=0` | Belt `ready=True` (0.66), `Bright=828`, `MOG2=2009` | `7` (`roi_test`, `conf=0.08`) | Succeeded only in `roi_test` (`conf=0.08` + `handbag->sack/bag` alias). Fails Unified Std at `conf=0.18` & missing `handbag`. |
| `Smart_Factory_AI_Using_YOLO_Detection___AI-Powered_Conveyor_Belt_Monitoring_1080p.mp4` | `1080x1920` Portrait | 546/546 OK | `person:5, picture frame:4` (**0 sacks/bags/boxes**; `yw_m640@0.10`: `handbag:1` only) | `raw=225, rej_cls=225, acc=0 -> trk=0 -> in=0` | Belt `ready=True` (0.12), `Bright=137`, `MOG2=1081` | `0` (`roi_test`) | Domain/vocabulary gap (`_boxes` lacks jute/gunny/woven sack prompts); dark jute also missed by bright-V thresholding. |
| `videoplayback_(1).mp4` | `360x640` Portrait | 324/324 OK | `person:31, handbag:6, cardboard box:2, picture frame:1` | `raw=1858, rej_cls=1855, acc=1 -> trk=0 -> in=0` | Belt `ready=True` (0.07), `Bright=77`, `MOG2=1558` | `0` (`test`) | Woven rice sacks weak & rejected (`handbag` blocked); static stacked sack walls & worker distractors. |
| `Product_counting_on_a_high_speed_conveyor_line_1080p.mp4` | `1920x1080` Landscape | 693/693 OK | `cardboard box:36, person:26, chair:8, flat cardboard box:4` | `raw=2172, rej_cls=1825, acc=135 -> trk=12 -> in=0 out=0` | Belt `ready=True` (0.09), `Bright=244`, `MOG2=507` | `in=1, out=1 -> total=0` (`test`) | Objects tracked (`12` tracks), but 2D ROI forced horizontal exit line parallel to belt + `sum(c.net)` cancelled `1-1=0`. |
| `videoplayback.mp4` | `638x360` Landscape | 360/360 OK | `cardboard box:18, picture frame:3` | `raw=258, rej_cls=36, acc=48 -> trk=6 -> in=0 out=0` | Belt `ready=True` (0.18), `Bright=49`, `MOG2=6` | — | Boxes detected cleanly; counting depends on independent line orientation vs horizontal belt travel. |
| `Office_Test_Conveyor_Clip.mp4` | `480x860` Portrait | 30/30 OK | `person:11, flat cardboard box:4, paper gift bag:3` | — | — | — | Short clip (`1.0s`); works better full-frame (`18/8f` vs ROI `3/8f`). |
| `test_conveyor_clip.mp4` | `640x360` Landscape | 60/60 OK | `0/8f` (synthetic solid blue `BOX` strip) | — | — | — | Synthetic non-photographic clip; only motion detectors apply. |

---

## 3. Confirmed Pre-Phase-2 Application Defects

1. **`YOLOv8WorldObjectDetector` class masking misses synonym groups** (`AnimeshaEdge/src/ai/object_detector.py:458`).
2. **2D ROI rectangle overwrites counting line orientation** (`AnimeshaEdge/src/video_delivery_processor.py:392-399`, `872-878`, `1178-1185`).
3. **`job.total_count` overwrites total crossings with `sum(c.net)`**, turning bi-directional crossings (`in=1, out=1`) into `0` (`video_delivery_processor.py:576`).
4. **`_process_test_build` ignores 2D ROI crop during inference** (`video_delivery_processor.py:938`).
5. **Global `0.8s` multi-track debounce in `_process_roi_test_build`** suppresses closely spaced sacks (`video_delivery_processor.py:1265`).
6. **`_load_jobs()` loses preset, loaded model, and detection diagnostics** (`video_delivery_processor.py:130-154`).
7. **Test Mode video playback routes to live camera stream & snapshot** (`web/app.js:7211, 7431`), and `unified_worker.py` uses wall-clock `time.time()` instead of video timestamps for file sources (`unified_worker.py:691`).
