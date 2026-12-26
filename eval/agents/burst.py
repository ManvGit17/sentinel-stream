"""Publish a burst of 50 synthetic incidents to incidents.open (`make burst`).

Six shapes (labels, techniques, severity), each repeated, shuffled with a fixed seed. The
incidents are made up: the correlator is tested on its own, and the models that would label real
traffic are not trained yet. The hourly budget in force and why it was chosen are written to the
run file before anything is published.

  make burst ARGS="--suggest-budget"    # three full runs, from the scenario's estimated cost
  make burst
"""

from __future__ import annotations

import argparse
import math
import random
import sys
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import redis
from investigator.admission import fingerprint
from sentinel_common.contracts import validator
from sentinel_common.kafka.producer import JsonProducer, make_producer

from eval.agents import common

RUN = common.HERE / "burst_run.json"
SEED = 7
TOTAL = 50
FULL_RUNS = 3
# (labels with alert counts, techniques, tactics, severity, key type, private address?)
SHAPES: list[tuple[dict[str, int], list[str], list[str], str, str, bool]] = [
    ({"DDoS": 40}, ["T1498"], ["TA0040"], "critical", "dst_host", True),
    ({"Bot": 12}, ["T1071.001"], ["TA0011"], "high", "src_ip", True),
    ({"FTP-Patator": 20}, ["T1110.001"], ["TA0006"], "high", "src_ip", False),
    ({"Web Attack": 8}, ["T1190"], ["TA0001"], "medium", "dst_host", True),
    ({"PortScan": 25}, ["T1046"], ["TA0007"], "medium", "src_ip", False),
    ({"DoS Hulk": 30}, ["T1499"], ["TA0040"], "low", "dst_host", False),
]


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def address(rng: random.Random, private: bool) -> str:
    """Made-up addresses: 10.0.0.0/8 for private ones, documentation-like public ranges."""
    if private:
        return f"10.{rng.randint(1, 250)}.{rng.randint(1, 250)}.{rng.randint(1, 250)}"
    return f"93.184.{rng.randint(1, 250)}.{rng.randint(1, 250)}"


def incidents(now: datetime, seed: int = SEED) -> list[dict[str, Any]]:
    rng = random.Random(seed)  # noqa: S311 (test data, not secrets)
    order = [i % len(SHAPES) for i in range(TOTAL)]
    rng.shuffle(order)
    out = []
    for shape in order:
        labels, techniques, tactics, severity, key_type, private = SHAPES[shape]
        count = sum(labels.values())
        out.append(
            {
                "event_id": str(uuid.uuid4()),
                "ts": stamp(now),
                "source": "eval.burst",
                "schema_version": "1.1",
                "incident_id": str(uuid.uuid4()),
                "correlation_key": {"type": key_type, "value": address(rng, private)},
                "first_seen": stamp(now - timedelta(minutes=2)),
                "last_seen": stamp(now - timedelta(minutes=1)),
                "alert_count": count,
                "alert_ids": [str(uuid.uuid4()) for _ in range(count)],
                "counts_by_label": labels,
                "severity": severity,
                "tactics": tactics,
                "techniques": techniques,
                "emit_reason": "window_closed",
                "revision": 1,
            }
        )
    return out


def full_run_cost() -> tuple[float, str]:
    scenario = common.read_json(common.HERE / "scenario_result.json")
    if not scenario or not scenario.get("report"):
        raise SystemExit("run `make check-agent-scenario` first: the budget comes from its cost")
    return float(scenario["report"]["estimated_cost_usd"]), scenario["incident_id"]


def suggested_budget(cost: float) -> float:
    return math.ceil(cost * FULL_RUNS * 100) / 100


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--suggest-budget", action="store_true")
    args = parser.parse_args(argv)
    cfg = common.config()
    cost, scenario = full_run_cost()
    suggestion = suggested_budget(cost)
    if args.suggest_budget:
        print(f"AGENT_BUDGET_USD_PER_HOUR={suggestion:.2f}  (3 x ${cost:.6f}, scenario {scenario})")
        return 0
    if not math.isclose(cfg.budget_usd_per_hour, suggestion):
        raise SystemExit(
            f".env has a budget of {cfg.budget_usd_per_hour}; set {suggestion:.2f} "
            "(--suggest-budget) and recreate agent-service first"
        )

    store = redis.Redis.from_url(cfg.redis_url)
    cleared = [*store.scan_iter("inv:cache:*"), *store.scan_iter("inv:budget:*")]
    if cleared:
        store.delete(*cleared)

    now = datetime.now(UTC)
    messages = incidents(now)
    check = validator("incidents.open")
    for message in messages:
        check.validate(message)
    run = {
        "published_at": stamp(now),
        "seed": SEED,
        "budget_usd_per_hour": cfg.budget_usd_per_hour,
        "budget_reason": (
            f"room for about {FULL_RUNS} full runs: {FULL_RUNS} x ${cost:.6f}, the estimated cost "
            f"of the scenario run {scenario}, rounded up to a cent"
        ),
        "cache_and_spend_cleared_first": True,
        "incidents": {m["incident_id"]: fingerprint(m) for m in messages},
        "shapes": len({fingerprint(m) for m in messages}),
    }
    common.write_json(RUN, run)  # written before publishing

    producer = JsonProducer(make_producer(cfg.kafka_bootstrap, "agent-burst"))
    for message in messages:
        producer.send("incidents.open", message["incident_id"], message)
    if producer.flush(30) or producer.take_errors():
        raise SystemExit("not every incident was delivered")
    print(f"published {len(messages)} incidents in {run['shapes']} shapes; wrote {RUN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
