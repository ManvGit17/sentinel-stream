"""The objective scores of a report against its case, and bootstrap intervals over the cases."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import numpy as np
from numpy.typing import NDArray

SEVERITIES = ("low", "medium", "high", "critical")
RESAMPLES = 2000
SEED = 17


def technique_counts(expected: Sequence[str], found: Sequence[str]) -> tuple[int, int, int]:
    """True positives, false positives, false negatives."""
    want, got = set(expected), set(found)
    return len(want & got), len(got - want), len(want - got)


def prf(tp: int, fp: int, fn: int) -> dict[str, float]:
    """Nothing expected and nothing found is a perfect answer."""
    if tp + fp + fn == 0:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0, "jaccard": 1.0}
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "precision": precision,
        "recall": recall,
        "f1": 2 * tp / (2 * tp + fp + fn),
        "jaccard": tp / (tp + fp + fn),
    }


def case_scores(case: Mapping[str, Any], output: Mapping[str, Any]) -> dict[str, Any]:
    expected = case["expected"]
    tp, fp, fn = technique_counts(expected["techniques"], output["techniques"])
    distance = abs(SEVERITIES.index(output["severity"]) - SEVERITIES.index(expected["severity"]))
    calls = output["llm_calls"]
    return {
        "verdict_match": float(output["verdict"] == expected["verdict"]),
        "severity_exact": float(distance == 0),
        "severity_within_one": float(distance <= 1),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        **prf(tp, fp, fn),
        "unsupported_claims": float(bool(output["unsupported_claims"])),
        "analyst_retries": max(sum(c["node"] == "analyst" for c in calls) - 1, 0),
        "gate_blocks": sum(not p["allowed"] for p in output["proposals"]),
        "llm_requests": len(calls),
        "tokens": sum(c["input_tokens"] + c["output_tokens"] for c in calls),
        "cost_usd": sum(c["cost_usd"] for c in calls),
        "blocking_on_non_malicious": float(
            expected["verdict"] != "malicious"
            and any(p["action_type"] != "open_ticket" for p in output["proposals"] if p["allowed"])
        ),
    }


def resample(n: int, resamples: int = RESAMPLES, seed: int = SEED) -> NDArray[np.int64]:
    """Which cases each bootstrap sample holds. The same matrix for every run pairs them."""
    return np.random.default_rng(seed).integers(0, n, size=(resamples, n))


def mean_of(key: str) -> Callable[[Sequence[Mapping[str, Any]]], float]:
    return lambda rows: float(sum(r[key] for r in rows) / len(rows))


def micro_of(key: str) -> Callable[[Sequence[Mapping[str, Any]]], float]:
    """A technique score over all cases' counts together."""

    def value(rows: Sequence[Mapping[str, Any]]) -> float:
        totals = (sum(r[k] for r in rows) for k in ("tp", "fp", "fn"))
        return prf(*totals)[key]

    return value


METRICS: dict[str, Callable[[Sequence[Mapping[str, Any]]], float]] = {
    "verdict_match": mean_of("verdict_match"),
    "severity_exact": mean_of("severity_exact"),
    "severity_within_one": mean_of("severity_within_one"),
    "technique_precision": micro_of("precision"),
    "technique_recall": micro_of("recall"),
    "technique_f1": micro_of("f1"),
    "technique_jaccard": micro_of("jaccard"),
}


def interval(values: Sequence[float]) -> tuple[float, float]:
    low, high = np.percentile(np.asarray(values), [2.5, 97.5])
    return float(low), float(high)


def estimate(
    rows: Sequence[Mapping[str, Any]],
    statistic: Callable[[Sequence[Mapping[str, Any]]], float],
) -> dict[str, float]:
    draws = [statistic([rows[i] for i in sample]) for sample in resample(len(rows))]
    low, high = interval(draws)
    return {"value": statistic(rows), "low": low, "high": high}


def difference(
    first: Sequence[Mapping[str, Any]],
    second: Sequence[Mapping[str, Any]],
    statistic: Callable[[Sequence[Mapping[str, Any]]], float],
) -> dict[str, float]:
    """second - first, on the same cases in the same order, with a paired interval."""
    if len(first) != len(second):
        raise ValueError("paired runs need the same cases")
    draws = [
        statistic([second[i] for i in sample]) - statistic([first[i] for i in sample])
        for sample in resample(len(first))
    ]
    low, high = interval(draws)
    return {"value": statistic(second) - statistic(first), "low": low, "high": high}
