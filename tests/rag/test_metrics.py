from __future__ import annotations

import pytest

from eval.rag import metrics

RANKED = ["a", "b", "c", "d", "e", "f", "g"]


def test_hand_computed_cases() -> None:
    relevant = {"c", "f"}
    assert metrics.hit_at_k(RANKED, relevant) == 1.0
    assert metrics.mrr_at_k(RANKED, relevant) == pytest.approx(1 / 3)
    assert metrics.recall_at_k(RANKED, relevant) == 0.5
    assert metrics.precision_at_k(RANKED, relevant) == 0.2


def test_outside_the_cutoffs() -> None:
    ranked = [f"x{i}" for i in range(10)] + ["y"]
    assert metrics.hit_at_k(ranked, {"y"}) == 0.0
    assert metrics.mrr_at_k(ranked, {"y"}) == 0.0
    assert metrics.hit_at_k(["a", "b", "c", "d", "e", "y"], {"y"}) == 0.0
    assert metrics.mrr_at_k(["a", "b", "c", "d", "e", "y"], {"y"}) == pytest.approx(1 / 6)
    assert metrics.all_metrics([], {"y"}) == {
        "hit@5": 0.0,
        "mrr@10": 0.0,
        "recall@5": 0.0,
        "precision@5": 0.0,
    }


def test_bootstrap_is_deterministic_and_brackets_the_mean() -> None:
    values = [1.0, 0.0, 1.0, 1.0, 0.0, 1.0, 1.0, 0.0]
    first = metrics.bootstrap_ci(values)
    assert first == metrics.bootstrap_ci(values)
    assert first != metrics.bootstrap_ci(values, seed=1, resamples=101)
    summary = metrics.summarise(values)
    assert summary["mean"] == 0.625
    assert summary["low"] < 0.625 < summary["high"]
    assert metrics.bootstrap_ci([1.0] * 5) == (1.0, 1.0)
    with pytest.raises(ValueError, match="no values"):
        metrics.bootstrap_ci([])


def test_paired_difference() -> None:
    result = metrics.paired_difference([1.0, 1.0, 0.0], [0.0, 1.0, 0.0])
    assert result["mean"] == pytest.approx(1 / 3)
    assert result["low"] == 0.0
    with pytest.raises(ValueError, match=r"zip\(\)"):
        metrics.paired_difference([1.0], [1.0, 0.0])
