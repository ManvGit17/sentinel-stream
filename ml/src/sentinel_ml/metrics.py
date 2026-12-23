"""Metric definitions shared by training (native models) and eval/detection (ONNX files)."""

from __future__ import annotations

from typing import Any

import numpy as np
from numpy.typing import ArrayLike
from sklearn.metrics import average_precision_score


def binary_scores(
    truth: ArrayLike, predicted: ArrayLike, score: ArrayLike, weight: ArrayLike | None = None
) -> dict[str, Any]:
    """Precision, recall, F1 and PR-AUC of the positive class; rows may carry a count."""
    y = np.asarray(truth, dtype=bool)
    p = np.asarray(predicted, dtype=bool)
    w = np.ones(len(y)) if weight is None else np.asarray(weight, dtype=np.float64)
    tp = float(w[y & p].sum())
    fp = float(w[~y & p].sum())
    fn = float(w[y & ~p].sum())
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * tp / (2 * tp + fp + fn) if tp else 0.0
    both = bool(y.any()) and not bool(y.all())
    pr_auc = float(average_precision_score(y, np.asarray(score), sample_weight=w)) if both else None
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "pr_auc": pr_auc,
        "support": int(w[y].sum()),
    }


def brier(truth: ArrayLike, probability: ArrayLike) -> float:
    y = np.asarray(truth, dtype=np.float64)
    return float(np.mean((np.asarray(probability, dtype=np.float64) - y) ** 2))


def ece(truth: ArrayLike, probability: ArrayLike, bins: int = 15) -> float:
    """Expected calibration error over equal-width probability bins."""
    y = np.asarray(truth, dtype=np.float64)
    p = np.asarray(probability, dtype=np.float64)
    index = np.minimum((p * bins).astype(int), bins - 1)
    gaps = np.bincount(index, weights=p - y, minlength=bins)
    return float(np.abs(gaps).sum() / len(y))
