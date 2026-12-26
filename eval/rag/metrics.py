"""Retrieval metrics on a ranked list of document ids, and bootstrap intervals."""

from __future__ import annotations

import random
import statistics
from collections.abc import Sequence
from collections.abc import Set as AbstractSet

RESAMPLES = 2000
SEED = 17


def hit_at_k(ranked: Sequence[str], relevant: AbstractSet[str], k: int = 5) -> float:
    return 1.0 if relevant & set(ranked[:k]) else 0.0


def mrr_at_k(ranked: Sequence[str], relevant: AbstractSet[str], k: int = 10) -> float:
    for rank, doc_id in enumerate(ranked[:k], 1):
        if doc_id in relevant:
            return 1.0 / rank
    return 0.0


def recall_at_k(ranked: Sequence[str], relevant: AbstractSet[str], k: int = 5) -> float:
    return len(relevant & set(ranked[:k])) / len(relevant)


def precision_at_k(ranked: Sequence[str], relevant: AbstractSet[str], k: int = 5) -> float:
    return len(relevant & set(ranked[:k])) / k


def all_metrics(ranked: Sequence[str], relevant: AbstractSet[str]) -> dict[str, float]:
    return {
        "hit@5": hit_at_k(ranked, relevant),
        "mrr@10": mrr_at_k(ranked, relevant),
        "recall@5": recall_at_k(ranked, relevant),
        "precision@5": precision_at_k(ranked, relevant),
    }


def bootstrap_ci(
    values: Sequence[float], *, resamples: int = RESAMPLES, seed: int = SEED
) -> tuple[float, float]:
    """95% percentile interval of the mean, resampling questions with replacement."""
    if not values:
        raise ValueError("no values")
    rng = random.Random(seed)  # noqa: S311 - statistics, not security
    n = len(values)
    means = sorted(statistics.fmean(rng.choices(values, k=n)) for _ in range(resamples))
    return means[round(0.025 * (resamples - 1))], means[round(0.975 * (resamples - 1))]


def summarise(values: Sequence[float]) -> dict[str, float]:
    low, high = bootstrap_ci(values)
    return {"mean": statistics.fmean(values), "low": low, "high": high}


def paired_difference(a: Sequence[float], b: Sequence[float]) -> dict[str, float]:
    """Mean and 95% interval of a - b, question by question."""
    return summarise([x - y for x, y in zip(a, b, strict=True)])
