"""Calibration, thresholds and flow metrics. Used by training and by eval/detection.

Probabilities are [N, C] with BENIGN first. `truth` is an array of class names, which includes the
rare classes that no model was trained on.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
from sklearn.isotonic import IsotonicRegression

from sentinel_ml import metrics
from sentinel_ml.flows import labels

Array = np.ndarray[Any, Any]

TAU1_MAX_FPR = 0.001  # classifier: benign false-positive rate on val
TAU2_PERCENTILE = 99.5  # autoencoder: percentile of benign val reconstruction error


def p_attack(probabilities: Array) -> Array:
    return np.clip(1.0 - np.asarray(probabilities, dtype=np.float64)[:, 0], 0.0, 1.0)


def fit_calibration(score: Array, is_attack: Array) -> dict[str, list[float]]:
    model = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
    model.fit(score, is_attack.astype(np.float64))
    return {
        "x": [float(v) for v in model.X_thresholds_],
        "y": [float(v) for v in model.y_thresholds_],
    }


def calibrate(score: Array, knots: dict[str, list[float]]) -> Array:
    return np.asarray(np.interp(score, knots["x"], knots["y"]))


def choose_tau1(benign_scores: Array, max_fpr: float = TAU1_MAX_FPR) -> float:
    """Smallest threshold t with share(benign score > t) <= max_fpr."""
    ordered = np.sort(benign_scores)
    allowed = int(np.floor(max_fpr * len(ordered)))
    return float(ordered[len(ordered) - allowed - 1])


def choose_tau2(benign_errors: Array, percentile: float = TAU2_PERCENTILE) -> float:
    return float(np.percentile(benign_errors, percentile))


def classifier_metrics(
    truth: Array, probabilities: Array, classes: Sequence[str]
) -> dict[str, Any]:
    """Per class (one-vs-rest), macro and binary.

    Per-class and macro cover the rows of the model's classes. Binary (attack vs benign, argmax)
    covers every row, so rare classes count as attack.
    """
    names = np.asarray(classes)
    predicted = names[probabilities.argmax(axis=1)]
    known = np.isin(truth, names)
    per_class = {
        name: metrics.binary_scores(
            truth[known] == name, predicted[known] == name, probabilities[known, index]
        )
        for index, name in enumerate(classes)
    }
    present = [row for row in per_class.values() if row["support"]]
    macro = {
        key: float(np.mean([row[key] for row in present if row[key] is not None]))
        for key in ("precision", "recall", "f1", "pr_auc")
    }
    binary = metrics.binary_scores(
        truth != labels.BENIGN, predicted != labels.BENIGN, p_attack(probabilities)
    )
    return {"per_class": per_class, "macro": macro, "binary": binary}


def calibration_metrics(
    truth: Array, probabilities: Array, knots: dict[str, list[float]]
) -> dict[str, float]:
    attack = truth != labels.BENIGN
    raw = p_attack(probabilities)
    fitted = calibrate(raw, knots)
    return {
        "brier_before": metrics.brier(attack, raw),
        "brier_after": metrics.brier(attack, fitted),
        "ece_before": metrics.ece(attack, raw),
        "ece_after": metrics.ece(attack, fitted),
    }


def alert_rates(truth: Array, alerts: Array) -> dict[str, float]:
    """False-positive rate on benign rows and recall on attack rows of a boolean alert vector."""
    attack = truth != labels.BENIGN
    return {
        "fpr": float(alerts[~attack].mean()) if (~attack).any() else 0.0,
        "recall": float(alerts[attack].mean()) if attack.any() else 0.0,
    }


def operating_point(
    truth: Array, calibrated: Array, errors: Array, tau1: float, tau2: float
) -> dict[str, dict[str, float]]:
    by_classifier = calibrated > tau1
    by_autoencoder = errors > tau2
    return {
        "classifier": alert_rates(truth, by_classifier),
        "autoencoder": alert_rates(truth, by_autoencoder),
        "ensemble": alert_rates(truth, by_classifier | by_autoencoder),
    }


def held_out_recall(
    truth: Array, calibrated: Array, errors: Array, tau1: float, tau2: float
) -> dict[str, Any]:
    """Recall on the held-out family. `calibrated` must come from the holdout classifier."""
    mask = np.isin(truth, labels.HELD_OUT)
    by_classifier = calibrated[mask] > tau1
    by_autoencoder = errors[mask] > tau2
    rows = int(mask.sum())

    def share(hits: Array) -> float:
        return float(hits.mean()) if rows else 0.0

    return {
        "rows": rows,
        "classifier": share(by_classifier),
        "autoencoder": share(by_autoencoder),
        "ensemble": share(by_classifier | by_autoencoder),
    }
