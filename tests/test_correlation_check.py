"""The scenario check's pass/fail logic, on hand-made incident messages (no Kafka needed)."""

from __future__ import annotations

from typing import Any

from eval.correlation import check_correlation as cc

S1_IDS = [f"s1-{i}" for i in range(70)]
S2_IDS = [f"s2-{i}" for i in range(24)]
RUN: dict[str, Any] = {
    "addresses": {"s1_source": "198.18.1.7", "s2_host": "198.19.1.20"},
    "alerts": {"s1": S1_IDS, "s2": S2_IDS},
    "s2_sources_by_alert": {i: f"198.18.1.{n % 6 + 11}" for n, i in enumerate(S2_IDS)},
}


def s1_message(revision: int, reason: str, count: int) -> dict[str, Any]:
    return {
        "incident_id": "inc-1",
        "revision": revision,
        "emit_reason": reason,
        "correlation_key": {"type": "src_ip", "value": "198.18.1.7"},
        "alert_count": count,
        "alert_ids": S1_IDS[:count],
        "counts_by_label": {"PortScan": 40, "SSH-Patator": count - 40},
        "severity": "high",
        "tactics": ["TA0006", "TA0007"],
        "techniques": ["T1046", "T1110.001"],
    }


def test_s1_passes_with_one_incident_and_two_revisions() -> None:
    result = cc.evaluate_s1(
        [s1_message(1, "severity_threshold", 41), s1_message(2, "window_closed", 70)], RUN
    )
    assert all(c["ok"] for c in result["checks"]), result["checks"]


def test_s1_fails_when_the_alerts_are_split_over_two_incidents() -> None:
    split = s1_message(1, "window_closed", 41) | {"incident_id": "inc-2", "alert_ids": S1_IDS[:41]}
    other = s1_message(1, "window_closed", 70) | {"alert_ids": S1_IDS[41:]}
    result = cc.evaluate_s1([split, other], RUN)
    assert not result["checks"][0]["ok"]


def test_s1_fails_when_a_duplicate_was_counted() -> None:
    bad = s1_message(2, "window_closed", 70) | {"alert_count": 75}
    result = cc.evaluate_s1([s1_message(1, "severity_threshold", 41), bad], RUN)
    assert not all(c["ok"] for c in result["checks"])


def test_s2_needs_one_destination_incident_with_all_alerts() -> None:
    message = {
        "incident_id": "inc-9",
        "revision": 1,
        "emit_reason": "window_closed",
        "correlation_key": {"type": "dst_host", "value": "198.19.1.20"},
        "alert_count": 24,
        "alert_ids": S2_IDS,
        "merged_from": ["a", "b"],
    }
    result = cc.evaluate_s2([message], RUN)
    assert all(c["ok"] for c in result["checks"]), result["checks"]
    assert result["summary"]["merged_from"] == 2 and result["summary"]["sources"] == 6


def test_s2_fails_when_a_source_incident_also_carries_its_alerts() -> None:
    main = {
        "incident_id": "inc-9",
        "revision": 1,
        "emit_reason": "window_closed",
        "correlation_key": {"type": "dst_host", "value": "198.19.1.20"},
        "alert_count": 24,
        "alert_ids": S2_IDS,
    }
    stray = main | {"incident_id": "inc-10", "alert_ids": S2_IDS[:4]}
    assert not cc.evaluate_s2([main, stray], RUN)["checks"][0]["ok"]
