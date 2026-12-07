# Changelog

All notable changes to the AnimeshaEdge industrial conveyor detection, tracking, counting, and model training pipeline are documented in this file.

## [2026-12-07] — Phase 1: Baseline Checkpoint & Conveyor Diagnostic Audit

### Baseline & Branching
- **Branch:** `feature/industrial-conveyor-detection`
- **Pre-Upgrade Tag:** `animesha-pre-industrial-upgrade` (commit `281b844`)
- Verified 100% SHA-256 parity between `AnimeshaEdge/src/` and production `C:\Animesha\src\` before edits.
- Updated `.gitignore` to exclude temporary artifacts (`scratch/`, `_backups/`, `checkpoints/`, `test_screenshots/`, `weights/`, `datasets/`, `runs/`, `training_runs/`, `*.onnx`, `*.pt`, `*.mp4`, etc.).

### Confirmed Findings Recorded
- Recorded hardware environment (`CPU-only`, `16,069 MB RAM`), 11 installed ONNX models with SHA-256 prefixes, and baseline multi-video evaluation in [docs/benchmarks/baseline_phase1.md](../docs/benchmarks/baseline_phase1.md).
- Confirmed root causes spanning both **domain/vocabulary gaps** (`_boxes` missing jute/gunny/woven industrial sack prompts) and **9 concrete application defects** (ROI/line coupling, class-masking synonym mismatch, `sum(c.net)` zeroing `1-in/1-out`, `_process_test_build` ignoring ROI crop, global `0.8s` debounce, `_load_jobs()` telemetry drop, Test Mode video stream routing & wall-clock timing).
