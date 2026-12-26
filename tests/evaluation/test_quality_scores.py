"""The objective scores and their bootstrap intervals."""

from __future__ import annotations

from typing import Any

import pytest

from eval.agents import scores


def output(verdict: str, severity: str, techniques: list[str]) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "severity": severity,
        "techniques": techniques,
        "llm_calls": [
            {"node": "analyst", "input_tokens": 10, "output_tokens": 5, "cost_usd": 0.5},
            {"node": "analyst", "input_tokens": 10, "output_tokens": 5, "cost_usd": 0.5},
        ],
        "proposals": [{"action_type": "block_ip", "allowed": True}],
        "unsupported_claims": [],
    }


def case(verdict: str, severity: str, techniques: list[str]) -> dict[str, Any]:
    return {"expected": {"verdict": verdict, "severity": severity, "techniques": techniques}}


def test_a_case_is_scored_against_its_expectation() -> None:
    row = scores.case_scores(
        case("suspicious", "medium", ["T1046", "T1078"]),
        output("malicious", "high", ["T1046", "T1190"]),
    )
    assert row["verdict_match"] == 0 and row["severity_exact"] == 0
    assert row["severity_within_one"] == 1
    assert (row["tp"], row["fp"], row["fn"]) == (1, 1, 1)
    assert row["precision"] == 0.5 and row["recall"] == 0.5 and row["f1"] == 0.5
    assert row["jaccard"] == pytest.approx(1 / 3)
    assert row["analyst_retries"] == 1 and row["tokens"] == 30 and row["cost_usd"] == 1.0
    assert row["blocking_on_non_malicious"] == 1


def test_nothing_expected_and_nothing_found_is_right() -> None:
    assert scores.prf(0, 0, 0)["f1"] == 1.0
    assert scores.prf(0, 2, 0) == {"precision": 0, "recall": 0, "f1": 0, "jaccard": 0}


def test_micro_scores_add_the_counts_before_dividing() -> None:
    rows = [{"tp": 3, "fp": 0, "fn": 0}, {"tp": 0, "fp": 1, "fn": 0}]
    assert scores.micro_of("precision")(rows) == 0.75


def test_intervals_are_the_same_every_time_and_differences_are_paired() -> None:
    first = [{"verdict_match": float(i % 2)} for i in range(30)]
    second = [{"verdict_match": 1.0} for _ in first]
    metric = scores.METRICS["verdict_match"]
    assert scores.estimate(first, metric) == scores.estimate(first, metric)
    same = scores.difference(first, first, metric)
    assert same == {"value": 0.0, "low": 0.0, "high": 0.0}
    better = scores.difference(first, second, metric)
    assert better["value"] == 0.5 and 0 < better["low"] <= 0.5 <= better["high"]
    with pytest.raises(ValueError, match="same cases"):
        scores.difference(first, second[:-1], metric)
