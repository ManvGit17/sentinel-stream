"""Log model metrics: count-weighted over unique messages, so they equal per-line metrics."""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl
from sentinel_common.log_model import BATCH_ROWS as BATCH_ROWS  # training, import and eval use it

from sentinel_ml import config, metrics

Array = np.ndarray[Any, Any]

DRY_MESSAGES = 200


def dry_rows(frame: pl.DataFrame, rows: int) -> pl.DataFrame:
    """A small sample that keeps both classes."""
    if frame.height <= rows:
        return frame
    anomalies = frame.filter(pl.col("label") == 1)
    anomalies = anomalies.sample(min(rows // 4, anomalies.height), seed=config.SEED)
    normal = frame.filter(pl.col("label") == 0)
    normal = normal.sample(min(rows - anomalies.height, normal.height), seed=config.SEED)
    return pl.concat([anomalies, normal])


def dry_test(test: pl.DataFrame, unseen: Array) -> tuple[pl.DataFrame, Array]:
    """The test rows a dry run scores, with their unseen flags."""
    marked = test.with_columns(pl.Series("unseen", unseen))
    sampled = dry_rows(marked, DRY_MESSAGES)
    return sampled.drop("unseen"), sampled["unseen"].to_numpy()


def anomaly_probability(logits: Array) -> Array:
    shifted = logits - logits.max(axis=1, keepdims=True)
    exp = np.exp(shifted.astype(np.float64))
    return np.asarray(exp[:, 1] / exp.sum(axis=1))


def unseen_mask(train: pl.DataFrame, test: pl.DataFrame) -> Array:
    """Test rows whose message never appears in train."""
    return np.asarray(~test["message"].is_in(train["message"].unique().implode()).to_numpy())


def evaluate(test: pl.DataFrame, score: Array, predicted: Array, unseen: Array) -> dict[str, Any]:
    label = test["label"].to_numpy()
    count = test["count"].to_numpy()
    return {
        "all_lines": metrics.binary_scores(label, predicted, score, count),
        "unseen_messages": metrics.binary_scores(
            label[unseen], predicted[unseen], score[unseen], count[unseen]
        ),
    }
