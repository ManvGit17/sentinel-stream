"""What the agent-tier load test measures, from incident rows (pure functions)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

FINAL = ("done", "degraded", "cached", "failed")
# A run has finished investigating once it stops holding a slot.
INVESTIGATED = ("awaiting_approval", "done", "degraded", "cached")


def percentile(values: Sequence[float], q: float) -> float | None:
    """Linear interpolation between the two nearest ranks; None without values."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def measures(
    rows: Sequence[Mapping[str, Any]],
    *,
    began: datetime,
    window: tuple[float, float],
    feed_s: float,
) -> dict[str, Any]:
    """`rows` are this run's incidents: status, enqueued_at, started_at, released_at."""
    finished = [r for r in rows if r["status"] in INVESTIGATED and r["released_at"]]
    low, high = window
    inside = [r for r in finished if low <= (r["released_at"] - began).total_seconds() < high]
    waits = [(r["started_at"] - r["enqueued_at"]).total_seconds() for r in rows if r["started_at"]]
    cached = sum(r["status"] == "cached" for r in finished)
    degraded = sum(bool(r["degraded"]) for r in finished)
    total = len(finished)
    last = max((r["released_at"] for r in finished), default=None)
    return {
        "published": len(rows),
        "investigated": total,
        "full": total - cached - degraded,
        "cached": cached,
        "degraded": degraded,
        "failed": sum(r["status"] == "failed" for r in rows),
        "backlog_at_end": sum(r["status"] in ("queued", "running", "waiting_llm") for r in rows),
        "investigated_per_min_steady": round(len(inside) * 60 / (high - low), 2),
        "queue_wait_p50_s": _rounded(percentile(waits, 50)),
        "queue_wait_p95_s": _rounded(percentile(waits, 95)),
        "cache_hit_rate": round(cached / total, 3) if total else None,
        "degraded_share": round(degraded / total, 3) if total else None,
        "drain_after_feed_s": (
            None if last is None else round((last - began).total_seconds() - feed_s, 1)
        ),
    }


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 2)
