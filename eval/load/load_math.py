"""Lag slope, the sustained rule and latency percentiles of the load test (pure functions)."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from eval.agents.load_math import percentile
from eval.groups import MISSING, Group, not_consuming

SUSTAINED_PROCESSED = 0.98  # processed rate at least this share of the offered rate
SUSTAINED_SLOPE = 0.01  # lag growth per second at most this share of the offered rate
DRAINED_LAG = 100  # messages; at or under this a consumer group counts as caught up
DRAIN_TIMEOUT_S = 120.0
DRAIN_POLL_S = 3.0


def lag_slope(samples: Sequence[tuple[float, float]]) -> float:
    """Least-squares slope of (seconds, messages of lag), in messages per second."""
    if len(samples) < 2:
        return 0.0
    mean_t = sum(t for t, _ in samples) / len(samples)
    mean_v = sum(v for _, v in samples) / len(samples)
    spread = sum((t - mean_t) ** 2 for t, _ in samples)
    if spread == 0:
        return 0.0
    return sum((t - mean_t) * (v - mean_v) for t, v in samples) / spread


def sustained(offered: float, processed: float, slope: float) -> bool:
    return processed >= SUSTAINED_PROCESSED * offered and slope <= SUSTAINED_SLOPE * offered


def rate(first: tuple[float, float], last: tuple[float, float]) -> float:
    """Events a second between two (seconds, counter) readings."""
    seconds = last[0] - first[0]
    return (last[1] - first[1]) / seconds if seconds > 0 else 0.0


def wait_for_drain(
    read_groups: Callable[[], Mapping[str, Group]],
    groups: Sequence[str],
    *,
    threshold: int = DRAINED_LAG,
    timeout: float = DRAIN_TIMEOUT_S,
    every: float = DRAIN_POLL_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait until every group has caught up (see eval/groups.py), or until `timeout` seconds.

    Returns how long it waited, whether it gave up, the last lag of each group, and one message
    for each group that has no member or is not Stable.
    """
    began = clock()
    while True:
        found = read_groups()
        state = {name: found.get(name, MISSING) for name in groups}
        waited = clock() - began
        behind = not all(group.caught_up(threshold) for group in state.values())
        if not behind or waited >= timeout:
            return {
                "waited_s": round(waited, 1),
                "timed_out": behind,
                "lag": {name: group.lag for name, group in state.items()},
                "not_consuming": not_consuming(found, groups),
                "threshold": threshold,
            }
        sleep(every)


def latencies(
    alerts: Mapping[str, float], sent: Mapping[str, float], window: tuple[float, float]
) -> list[float]:
    """Seconds from a raw event's send time to when its alert arrived.

    `alerts`: source event id -> arrival time; `sent`: event id -> send time. Only events sent
    inside the window count; an alert whose raw event is not found is left out.
    """
    low, high = window
    return [
        arrived - sent[event]
        for event, arrived in alerts.items()
        if event in sent and low <= sent[event] < high
    ]


def summary(values: Sequence[float]) -> dict[str, Any]:
    result: dict[str, Any] = {"count": len(values)}
    for q in (50, 95, 99):
        value = percentile(values, q)
        result[f"p{q}_s"] = None if value is None else round(value, 3)
    return result


def metric_total(text: str, name: str, **labels: str) -> float:
    """The sum of a counter's series in a Prometheus text page that carry these labels."""
    total = 0.0
    for line in text.splitlines():
        if not line.startswith(name + "{") and not line.startswith(name + " "):
            continue
        if all(f'{k}="{v}"' in line for k, v in labels.items()):
            total += float(line.rsplit(" ", 1)[1])
    return total
