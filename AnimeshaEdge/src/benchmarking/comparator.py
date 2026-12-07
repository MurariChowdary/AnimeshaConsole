"""
Benchmark Run Comparator for AnimeshaAI.
Performs side-by-side analysis of multiple benchmark runs,
highlighting parameter diffs and performance curves.
"""

from typing import List, Dict, Any, Optional
from .db import BenchmarkDatabase


class BenchmarkComparator:
    """Compares multiple benchmark runs side by side."""

    def __init__(self, db: BenchmarkDatabase):
        self.db = db

    def compare_runs(self, run_ids: List[str]) -> Dict[str, Any]:
        """Generates side-by-side comparative report across runs."""
        runs_data = []
        for rid in run_ids:
            details = self.db.get_run_details(rid)
            if details:
                runs_data.append(details)

        if not runs_data:
            return {"error": "No valid runs found"}

        comparison = {
            "runs": [],
            "parameter_diffs": {},
            "metrics_comparison": {
                "count_error": {},
                "count_accuracy_pct": {},
                "fps": {},
                "latency_ms": {}
            }
        }

        keys_to_compare = [
            "model_id", "tracker_id", "confidence_threshold",
            "containment_filter_enabled", "class_masking_enabled",
            "stationary_suppression_enabled"
        ]

        for r in runs_data:
            rid = r["run_id"]
            cfg = r.get("config_snapshot", {})
            comparison["runs"].append({
                "run_id": rid,
                "video_id": r["video_id"],
                "model_id": r["model_id"],
                "tracker_id": r["tracker_id"],
                "status": r["status"],
                "predicted_count": r.get("predicted_count"),
                "expected_count": r.get("expected_count"),
                "count_error": r.get("count_error"),
                "count_accuracy_pct": r.get("count_accuracy_pct"),
                "fps": r.get("avg_fps"),
                "latency_ms": r.get("avg_inference_latency_ms")
            })

            comparison["metrics_comparison"]["count_error"][rid] = r.get("count_error")
            comparison["metrics_comparison"]["count_accuracy_pct"][rid] = r.get("count_accuracy_pct")
            comparison["metrics_comparison"]["fps"][rid] = r.get("avg_fps")
            comparison["metrics_comparison"]["latency_ms"][rid] = r.get("avg_inference_latency_ms")

            for k in keys_to_compare:
                val = cfg.get(k)
                comparison["parameter_diffs"].setdefault(k, {})[rid] = val

        return comparison
