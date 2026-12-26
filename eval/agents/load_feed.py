"""The incident feed of the agent-tier load test (docs/adr/0038).

20 fingerprints (label set, technique set, severity, key type), picked with a Zipf distribution,
so some repeat often and some rarely. Each incident has its own address, its alerts are inserted
into ClickHouse before it is published, and the correlator never sees them.
"""

from __future__ import annotations

import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from investigator.admission import fingerprint
from sentinel_common.contracts import validator

from eval.agents import cases

SHAPES = 20
ZIPF_S = 1.1
SEED = 23
ALERTS_PER_INCIDENT = (4, 12)


@dataclass(frozen=True)
class Shape:
    labels: tuple[str, ...]
    severity: str
    key_type: str
    private: bool
    alerts: int


def shapes(seed: int = SEED) -> list[Shape]:
    """20 shapes whose fingerprints all differ, the same every time."""
    rng = random.Random(seed)  # noqa: S311 (test data, not secrets)
    labels = sorted(k.split(":", 1)[1] for k in cases.attack_map() if k.startswith("flow:"))
    found: list[Shape] = []
    seen: set[str] = set()
    while len(found) < SHAPES:
        chosen = tuple(sorted(rng.sample(labels, rng.choice((1, 1, 2)))))
        key_type = rng.choice(("src_ip", "dst_host"))
        shape = Shape(
            chosen,
            rng.choice(cases.SEVERITIES),
            key_type,
            rng.random() < 0.5,
            rng.randint(*ALERTS_PER_INCIDENT),
        )
        key = fingerprint(payload(shape, "probe", 0, datetime(2026, 1, 1, tzinfo=UTC))[0])
        if key not in seen:
            seen.add(key)
            found.append(shape)
    return found


def zipf_choices(count: int, seed: int = SEED, size: int = SHAPES, s: float = ZIPF_S) -> list[int]:
    """Which shape each incident of a run takes."""
    rng = random.Random(seed)  # noqa: S311
    weights = [1 / (rank**s) for rank in range(1, size + 1)]
    return rng.choices(range(size), weights=weights, k=count)


def address(number: int, private: bool) -> str:
    high, low = divmod(number % 62_500, 250)
    return f"{'10.200' if private else '93.185'}.{high}.{low + 1}"


def payload(
    shape: Shape, tag: str, number: int, now: datetime
) -> tuple[dict[str, Any], list[list[Any]]]:
    """One incidents.open message and the alerts_scored rows behind it."""

    def ident(what: str) -> str:
        return str(uuid.uuid5(cases.NAMESPACE, f"load:{tag}:{number}:{what}"))

    entries = [cases.attack_map()[f"flow:{label}"] for label in shape.labels]
    value = address(number, shape.private)
    other = address(number + 31_000, True)
    src, dst = (value, other) if shape.key_type == "src_ip" else (other, value)
    rows: list[list[Any]] = []
    counts: dict[str, int] = {}
    for i in range(shape.alerts):
        label = shape.labels[i % len(shape.labels)]
        counts[label] = counts.get(label, 0) + 1
        ts = now - timedelta(seconds=30 - i)
        rows.append(
            [
                ident(f"alert:{i}"), ts, "scorer", "1.0", ident(f"source:{i}"), "flow", src, dst,
                None, 0.9, None, label, "flow-clf@1", "[]",
            ]
        )  # fmt: skip
    message = {
        "event_id": ident("event"),
        "ts": cases.stamp(now),
        "source": "correlator",
        "schema_version": "1.1",
        "incident_id": ident("incident"),
        "correlation_key": {"type": shape.key_type, "value": value},
        "first_seen": cases.stamp(now - timedelta(seconds=30)),
        "last_seen": cases.stamp(max(r[1] for r in rows)),
        "alert_count": len(rows),
        "alert_ids": [r[0] for r in rows],
        "counts_by_label": counts,
        "severity": shape.severity,
        "tactics": sorted({t for e in entries for t in e["tactics"]}),
        "techniques": sorted({t for e in entries for t in e["techniques"]}),
        "emit_reason": "window_closed",
        "revision": 1,
    }
    validator("incidents.open").validate(message)
    return message, rows


def feed(
    rate_per_min: float,
    seconds: float,
    tag: str,
    insert: Callable[[list[list[Any]]], None],
    publish: Callable[[dict[str, Any]], None],
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Publish at a fixed rate; rows are stored before their incident is published."""
    interval = 60.0 / rate_per_min
    total = int(seconds / interval)
    all_shapes, chosen = shapes(), zipf_choices(total)
    began = clock()
    sent: list[dict[str, Any]] = []
    for number, shape in enumerate(chosen):
        wait = began + number * interval - clock()
        if wait > 0:
            sleep(wait)
        message, rows = payload(all_shapes[shape], tag, number, datetime.now(UTC))
        insert(rows)
        publish(message)
        sent.append(
            {"incident_id": message["incident_id"], "shape": shape, "at_s": clock() - began}
        )
    return sent
