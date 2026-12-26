"""The scale demo's timeline and rebalance counts, from made-up samples and logs."""

from __future__ import annotations

import json
from typing import Any

import pytest

from eval.k8s.scale_math import changes, rebalance_events, rebalances, timeline


def _samples(rows: list[tuple[float, int, int, int]]) -> list[dict[str, Any]]:
    return [{"t": t, "replicas": n, "ready": r, "desired": n, "lag": lag} for t, n, r, lag in rows]


RUN = _samples(
    [
        (0, 1, 1, 0), (60, 1, 1, 20), (70, 1, 1, 9000), (90, 5, 1, 30000), (100, 6, 5, 40000),
        (110, 6, 6, 45000), (240, 6, 6, 50000), (300, 6, 6, 10000), (330, 6, 6, 60),
        (400, 2, 2, 0), (420, 1, 1, 0),
    ]
)  # fmt: skip


def test_timeline_of_a_full_cycle() -> None:
    found = timeline(RUN, load_start=60, load_end=240)
    assert found == {
        "first_scale_up_s": 30,
        "peak_replicas": 6,
        "peak_ready": 6,
        "peak_replicas_s": 40,
        "all_ready_s": 50,
        "peak_lag": 50000,
        "drained_after_load_s": 90,
        "drain_rate_eps": 554.9,
        "back_to_min_after_load_s": 180,
        "back_to_min_after_drain_s": 90,
    }


def test_a_run_that_never_scales_says_so() -> None:
    flat = _samples([(0, 1, 1, 0), (10, 1, 1, 700), (20, 1, 1, 900)])
    found = timeline(flat, load_start=5, load_end=15)
    assert found["peak_replicas"] == 1
    assert found["first_scale_up_s"] is None
    assert found["drained_after_load_s"] is None
    assert found["back_to_min_after_load_s"] is None


def test_a_scale_up_during_the_low_load_is_negative() -> None:
    assert timeline(RUN, load_start=95, load_end=240)["first_scale_up_s"] == -5


def test_an_unread_lag_is_not_a_drained_lag() -> None:
    samples = _samples([(0, 1, 1, 9000), (10, 2, 2, 9000)])
    samples.append({"t": 20, "replicas": 2, "ready": 2, "desired": 2, "lag": None})
    assert timeline(samples, 0, 10)["drained_after_load_s"] is None


def test_no_samples_after_the_load_began_is_an_error() -> None:
    with pytest.raises(ValueError, match="no samples"):
        timeline(RUN, load_start=1000, load_end=1100)


def test_changes_keep_the_first_the_last_and_every_step() -> None:
    assert [s["t"] for s in changes(RUN)] == [0, 90, 100, 110, 400, 420]


def _line(change: str, partitions: list[int]) -> str:
    return json.dumps(
        {"ts": "T", "msg": f"REBALANCE {change}", "change": change, "partitions": partitions}
    )


def test_cooperative_members_keep_what_does_not_move() -> None:
    first = "\n".join(
        ["not json REBALANCE", _line("assigned", [0, 1, 2]), _line("revoked", [2]), "{}"]
    )
    second = "\n".join([_line("assigned", []), _line("assigned", [2]), _line("revoked", [2])])
    found = rebalances({"a": rebalance_events(first), "b": rebalance_events(second)})
    assert found["events"] == {"assigned": 3, "revoked": 2, "lost": 0}
    assert found["revocations_keeping_partitions"] == 1
    assert found["revocations_at_shutdown"] == 1
    assert found["cooperative"] is True


def test_an_eager_rebalance_is_recognised() -> None:
    log = "\n".join([_line("assigned", [0, 1]), _line("revoked", [0, 1]), _line("assigned", [0])])
    found = rebalances({"a": rebalance_events(log)})
    assert found["revocations_taking_everything"] == 1
    assert found["cooperative"] is False


def test_events_before_the_run_only_set_what_a_pod_held() -> None:
    def event(ts: str, change: str, partitions: list[int]) -> dict[str, Any]:
        return {"ts": ts, "change": change, "partitions": partitions}

    events = [
        event("2026-01-01T00:00:01.000Z", "assigned", [0, 1]),
        event("2026-01-01T00:00:02.000Z", "lost", [0, 1]),
        event("2026-01-01T00:00:03.000Z", "assigned", [0, 1]),
        event("2026-01-01T00:01:00.000Z", "revoked", [1]),
    ]
    found = rebalances({"a": events}, "2026-01-01T00:00:30.000Z")
    assert found["events"] == {"assigned": 0, "revoked": 1, "lost": 0}
    assert found["revocations_keeping_partitions"] == 1
    assert found["cooperative"] is True
