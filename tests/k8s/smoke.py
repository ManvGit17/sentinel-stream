"""The CI smoke test's own steps: stub models in, a few flows through, alerts out.

  uv run python -m tests.k8s.smoke bundles   # data/models/stub, mounted into the kind node
  uv run python -m tests.k8s.smoke run       # after installing the chart with values-ci.yaml

The stub models are the unit tests' (tests/scorers/stubs.py): no downloads and no MLflow.
"""

from __future__ import annotations

import json
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from confluent_kafka import Consumer
from sentinel_common.kafka.producer import JsonProducer, make_producer

from tests.scorers.stubs import make_ae, make_clf, raw_flow

ROOT = Path(__file__).resolve().parents[2]
STUB = ROOT / "data" / "models" / "stub"
BOOTSTRAP = "localhost:9094"
FLOWS = 5
TIMEOUT_S = 30.0


def bundles() -> int:
    make_clf(STUB / "flow-clf")
    make_ae(STUB / "flow-ae")
    print(f"stub models in {STUB.relative_to(ROOT).as_posix()}")
    return 0


def run() -> int:
    """Send flows the stub classifier flags, and wait for their alerts."""
    consumer = Consumer(
        {
            "bootstrap.servers": BOOTSTRAP,
            "broker.address.family": "v4",
            "group.id": f"k8s-smoke-{uuid.uuid4()}",
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    consumer.subscribe(["alerts.scored"])
    producer = JsonProducer(make_producer(BOOTSTRAP, "k8s-smoke"))
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    features = {"f_a": 5.0, "f_b": 0.0, "f_c": 0.1, "f_d": 0.1}
    flows = [raw_flow(ts=now, src_port=40000 + i, features=features) for i in range(FLOWS)]
    waiting = {flow["event_id"] for flow in flows}
    for flow in flows:
        producer.send("raw.flows", flow["flow_id"], flow)
    if producer.flush(15) or producer.take_errors():
        print("the flows did not reach Kafka")
        return 1
    end = time.monotonic() + TIMEOUT_S
    try:
        while waiting and time.monotonic() < end:
            message = consumer.poll(0.5)
            value = message.value() if message and not message.error() else None
            if value:
                waiting.discard(json.loads(value).get("source_event_id"))
    finally:
        consumer.close()
    print(f"{FLOWS - len(waiting)} of {FLOWS} flows came back as alerts")
    return 1 if waiting else 0


if __name__ == "__main__":
    actions = {"bundles": bundles, "run": run}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        raise SystemExit(__doc__)
    sys.exit(actions[sys.argv[1]]())
