"""
Decoupled Evaluation Metrics Calculator for AnimeshaAI.
Calculates separate, decoupled metrics for:
1. Object Detection (TP, FP, FN, Precision, Recall, F1 via IoU >= 0.50)
2. Tracking (ID Switches, Track Continuity, Fragmentations)
3. Counting (Count Error, Absolute Error, Directional Accuracy)

Strict Enforcement: Never uses count equality as proof of detection accuracy!
Never computes precision/recall without verified frame annotations.
"""

from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass
import numpy as np

from ai.base import BoundingBox


@dataclass
class DetectionEvaluationResult:
    true_positives: int = 0
    false_positives: int = 0
    false_negatives: int = 0
    precision: Optional[float] = None
    recall: Optional[float] = None
    f1_score: Optional[float] = None
    has_ground_truth_frames: bool = False


@dataclass
class TrackingEvaluationResult:
    total_tracks: int = 0
    id_switches: int = 0
    track_fragmentations: int = 0


@dataclass
class CountingEvaluationResult:
    expected_total: Optional[int] = None
    predicted_total: int = 0
    count_error: Optional[int] = None
    abs_count_error: Optional[int] = None
    accuracy_pct: Optional[float] = None
    direction_errors: int = 0


class MetricsCalculator:
    """Evaluates benchmark runs across decoupled computer vision domains."""

    @staticmethod
    def evaluate_counting(predicted_in: int, predicted_out: int,
                          expected_in: Optional[int] = None,
                          expected_out: Optional[int] = None) -> CountingEvaluationResult:
        pred_total = predicted_in + predicted_out
        if expected_in is None or expected_out is None:
            return CountingEvaluationResult(predicted_total=pred_total)

        exp_total = expected_in + expected_out
        err = pred_total - exp_total
        abs_err = abs(err)
        
        acc = max(0.0, 100.0 - (abs_err / exp_total * 100.0)) if exp_total > 0 else (100.0 if pred_total == 0 else 0.0)
        dir_errs = abs(predicted_in - expected_in) + abs(predicted_out - expected_out)

        return CountingEvaluationResult(
            expected_total=exp_total,
            predicted_total=pred_total,
            count_error=err,
            abs_count_error=abs_err,
            accuracy_pct=round(acc, 2),
            direction_errors=dir_errs
        )

    @staticmethod
    def evaluate_frame_detections(predictions: List[Dict[str, Any]],
                                  ground_truth_frames: Optional[List[Dict[str, Any]]],
                                  iou_threshold: float = 0.50) -> DetectionEvaluationResult:
        """
        Computes detection metrics across annotated video frames.
        Returns has_ground_truth_frames=False if no frame annotations exist.
        """
        if not ground_truth_frames:
            return DetectionEvaluationResult(has_ground_truth_frames=False)

        tp = 0
        fp = 0
        fn = 0

        # Group ground truth by frame_num
        gt_by_frame: Dict[int, List[Dict[str, Any]]] = {}
        for g in ground_truth_frames:
            fn_idx = g.get("frame_num", 0)
            gt_by_frame.setdefault(fn_idx, []).append(g)

        # Group predictions by frame_num
        pred_by_frame: Dict[int, List[Dict[str, Any]]] = {}
        for p in predictions:
            fn_idx = p.get("frame_num", 0)
            pred_by_frame.setdefault(fn_idx, []).append(p)

        all_frames = set(gt_by_frame.keys()).union(set(pred_by_frame.keys()))

        for f_idx in all_frames:
            f_gts = gt_by_frame.get(f_idx, [])
            f_preds = pred_by_frame.get(f_idx, [])

            matched_gts = set()
            for p in f_preds:
                p_box = BoundingBox(*p["bbox"])
                p_cls = p.get("class_name", "")

                best_iou = 0.0
                best_gt_idx = -1
                for g_idx, g in enumerate(f_gts):
                    if g_idx in matched_gts:
                        continue
                    if g.get("class_name", "") != p_cls:
                        continue
                    g_box = BoundingBox(*g["bbox"])
                    iou = p_box.iou(g_box)
                    if iou > best_iou:
                        best_iou = iou
                        best_gt_idx = g_idx

                if best_iou >= iou_threshold:
                    tp += 1
                    matched_gts.add(best_gt_idx)
                else:
                    fp += 1

            fn += len(f_gts) - len(matched_gts)

        precision = (tp / (tp + fp)) if (tp + fp) > 0 else 0.0
        recall = (tp / (tp + fn)) if (tp + fn) > 0 else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

        return DetectionEvaluationResult(
            true_positives=tp,
            false_positives=fp,
            false_negatives=fn,
            precision=round(precision, 4),
            recall=round(recall, 4),
            f1_score=round(f1, 4),
            has_ground_truth_frames=True
        )
