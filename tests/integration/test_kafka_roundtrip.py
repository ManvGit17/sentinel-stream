"""Against the running `core` stack: good messages reach the handler, bad ones reach the DLQ."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sentinel_common.kafka import dlq, offsets
from sentinel_common.kafka.consumer import BaseConsumer, Record
from sentinel_common.kafka.producer import make_producer

pytestmark = pytest.mark.integration

BOOTSTRAP = "localhost:9094"
TOPIC = "raw.flows"
EXAMPLES = Path(__file__).parents[2] / "contracts" / "examples" / "raw.flows"


def test_roundtrip_with_poison_messages() -> None:
    marker = f"it-{uuid.uuid4().hex[:12]}"
    example: dict[str, Any] = json.loads(
        (EXAMPLES / "valid-portscan.json").read_text(encoding="utf-8")
    )
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    valid = [
        json.dumps({**example, "source": marker, "ts": now, "event_id": str(uuid.uuid4())}).encode()
        for _ in range(3)
    ]
    not_json = f"not json {marker}".encode()
    violating = json.dumps({"source": marker}).encode()

    initial = offsets.start_group_at_end(BOOTSTRAP, marker, TOPIC)
    dlq_start = offsets.end_offsets(BOOTSTRAP, f"{TOPIC}.dlq")
    producer = make_producer(BOOTSTRAP, "integration-test")
    for value in [*valid, not_json, violating]:
        producer.produce(TOPIC, key=marker.encode(), value=value)
    assert producer.flush(30) == 0
    targets = offsets.end_offsets(BOOTSTRAP, TOPIC)

    handled: list[Record] = []
    consumer = BaseConsumer(
        topic=TOPIC,
        group_id=marker,
        contract=TOPIC,
        handle_batch=handled.extend,
        bootstrap=BOOTSTRAP,
    )
    deadline = time.monotonic() + 60

    def caught_up() -> bool:
        done = all(
            consumer.committed.get((TOPIC, p), initial[p]) >= end for p, end in targets.items()
        )
        return done or time.monotonic() > deadline

    consumer.run(until=caught_up)
    offsets.delete_group(BOOTSTRAP, marker)

    assert sorted(r.raw for r in handled if r.value["source"] == marker) == sorted(valid)
    dead = {
        message.value(): dict(message.headers() or [])[dlq.REASON]
        for message in offsets.read_range(BOOTSTRAP, f"{TOPIC}.dlq", dlq_start)
        if message.key() == marker.encode()
    }
    assert dead == {not_json: b"decode_error", violating: b"contract_violation"}
