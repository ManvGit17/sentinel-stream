"""What the KEDA demo's samples say (pure functions, tests/k8s/test_scale_math.py)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from eval.load.load_math import DRAINED_LAG

Sample = Mapping[str, Any]  # t, replicas, ready, desired, lag


def first_time(samples: Sequence[Sample], start: float, key: str, value: int) -> float | None:
    """Seconds after `start` until `key` first equals `value`."""
    for s in samples:
        if s["t"] >= start and s[key] == value:
            return round(float(s["t"]) - start, 1)
    return None


def timeline(
    samples: Sequence[Sample], load_start: float, load_end: float, minimum: int = 1
) -> dict[str, Any]:
    """The story of one run. Times are seconds; None means it did not happen in the samples.

    `first_scale_up_s` is negative when the scale-up came before the high load began.
    """
    loaded = [s for s in samples if s["t"] >= load_start]
    if not loaded:
        raise ValueError("no samples after the load began")
    peak = max(s["replicas"] for s in loaded)
    up = next((s["t"] for s in samples if s["replicas"] > minimum), None)
    peak_ready = max(s["ready"] for s in loaded)
    lags = [s for s in loaded if s["lag"] is not None]
    peak_lag = max((s["lag"] for s in lags), default=0)
    peak_lag_at = next((s["t"] for s in lags if s["lag"] == peak_lag), load_start)
    drained = next(
        (s["t"] for s in lags if s["t"] >= max(load_end, peak_lag_at) and s["lag"] <= DRAINED_LAG),
        None,
    )
    peak_at = next(s["t"] for s in loaded if s["replicas"] == peak)
    back = None
    if up is not None:
        back = next((s["t"] for s in loaded if s["t"] > peak_at and s["replicas"] <= minimum), None)

    at_end = next((s for s in lags if s["t"] >= load_end), None)
    rate = None
    if drained is not None and at_end is not None and drained > at_end["t"]:
        left = next(s["lag"] for s in lags if s["t"] == drained)
        rate = round((at_end["lag"] - left) / (drained - at_end["t"]), 1)

    def after(moment: float | None, start: float) -> float | None:
        return None if moment is None else round(moment - start, 1)

    return {
        "first_scale_up_s": after(up, load_start),
        "peak_replicas": peak,
        "peak_ready": peak_ready,
        "peak_replicas_s": after(peak_at, load_start),
        "all_ready_s": first_time(loaded, load_start, "ready", peak),
        "peak_lag": peak_lag,
        "drained_after_load_s": after(drained, load_end),
        "drain_rate_eps": rate,
        "back_to_min_after_load_s": after(back, load_end),
        "back_to_min_after_drain_s": None if drained is None else after(back, drained),
    }


def changes(samples: Sequence[Sample]) -> list[Sample]:
    """The samples where the replica count changed, with the first and the last."""
    kept: list[Sample] = []
    for s in samples:
        if not kept or (s["replicas"], s["ready"]) != (kept[-1]["replicas"], kept[-1]["ready"]):
            kept.append(s)
    if samples and kept[-1] is not samples[-1]:
        kept.append(samples[-1])
    return kept


def rebalance_events(log: str) -> list[dict[str, Any]]:
    """The REBALANCE lines of one pod's JSON log, in order."""
    events = []
    for line in log.splitlines():
        if "REBALANCE" not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        events.append(
            {"ts": row["ts"], "change": row["change"], "partitions": list(row["partitions"])}
        )
    return events


def rebalances(
    by_pod: Mapping[str, Sequence[Mapping[str, Any]]], since: str = ""
) -> dict[str, Any]:
    """Whether members kept partitions when others joined or left.

    An eager rebalance takes every partition from every member. A cooperative one takes only those
    that move. So: of the revocations from a member that carried on (it has a later event), how
    many left it something. The last event of a pod that then stops is its own shutdown.
    Events before `since` (a UTC timestamp as logged) only say what a pod held when the run began.
    """
    counts = {"assigned": 0, "revoked": 0, "lost": 0}
    kept = emptied = shutdowns = 0
    for events in by_pod.values():
        held: set[int] = set()
        for index, event in enumerate(events):
            moved = set(event["partitions"])
            if event["ts"] < since:
                held = held | moved if event["change"] == "assigned" else held - moved
                continue
            counts[event["change"]] += 1
            if event["change"] == "assigned":
                held |= moved
                continue
            before = len(held)
            held -= moved
            if not moved or not before:
                continue
            if held:
                kept += 1
            elif index == len(events) - 1:
                shutdowns += 1
            else:
                emptied += 1
    return {
        "events": counts,
        "revocations_keeping_partitions": kept,
        "revocations_taking_everything": emptied,
        "revocations_at_shutdown": shutdowns,
        "cooperative": emptied == 0 and counts["lost"] == 0 and kept > 0,
    }
