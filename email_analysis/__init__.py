"""Heuristic EML batch-analysis package."""

from .application import EmailAnalyzer, EmailParser, analyze_dataset, run_demo
from .metrics import evaluate_segmentation, mask_iou, roc_auc_report, safe_auc

__all__ = [
    "EmailAnalyzer",
    "EmailParser",
    "analyze_dataset",
    "run_demo",
    "roc_auc_report",
    "safe_auc",
    "evaluate_segmentation",
    "mask_iou",
]
