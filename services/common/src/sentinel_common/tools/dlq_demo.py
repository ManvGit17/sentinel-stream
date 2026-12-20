"""Show that a poison message ends up in raw.flows.dlq.

  make dlq-demo

Produces one non-JSON message and one contract-violating message to raw.flows, consumes them with a
BaseConsumer in a fresh group, then reads raw.flows.dlq and prints both with their headers. The
group starts at the current end of the topic, so earlier replay data is not re-read.
"""

from __future__ import annotations

import json
import sys
import time
import uuid

from sentinel_common.kafka import dlq, offsets
from sentinel_common.kafka.consumer import BaseConsumer, Record
from sentinel_common.kafka.producer import make_producer
from sentinel_common.logging import configure_logging
from sentinel_common.settings import Settings

TOPIC = "raw.flows"


def main() -> int:
    settings = Settings.from_env()
    configure_logging("dlq-demo", settings.log_level)
    bootstrap = settings.kafka_bootstrap
    marker = f"dlq-demo-{uuid.uuid4().hex[:12]}"
    group = marker

    initial = offsets.start_group_at_end(bootstrap, group, TOPIC)
    dlq_start = offsets.end_offsets(bootstrap, f"{TOPIC}.dlq")

    producer = make_producer(bootstrap, "dlq-demo")
    poison = {
        dlq.DECODE_ERROR: f"this is not JSON ({marker})".encode(),
        dlq.CONTRACT_VIOLATION: json.dumps({"source": marker, "note": "no envelope"}).encode(),
    }
    for value in poison.values():
        producer.produce(TOPIC, key=marker.encode(), value=value)
    if producer.flush(30):
        print("could not produce the poison messages")
        return 1
    targets = offsets.end_offsets(bootstrap, TOPIC)

    handled: list[Record] = []
    consumer = BaseConsumer(
        topic=TOPIC,
        group_id=group,
        contract=TOPIC,
        handle_batch=handled.extend,
        bootstrap=bootstrap,
    )
    deadline = time.monotonic() + 60

    def done() -> bool:
        caught_up = all(
            consumer.committed.get((TOPIC, p), initial.get(p, 0)) >= end
            for p, end in targets.items()
        )
        return caught_up or time.monotonic() > deadline

    consumer.run(until=done)
    offsets.delete_group(bootstrap, group)

    found: dict[str, list[tuple[str, bytes]]] = {}
    for message in offsets.read_range(bootstrap, f"{TOPIC}.dlq", dlq_start):
        if message.key() != marker.encode():
            continue
        headers = [
            (str(name), value)
            for name, value in dict(message.headers() or []).items()
            if isinstance(value, bytes)
        ]
        reason = dict(headers).get(dlq.REASON, b"").decode()
        if message.value() == poison.get(reason):
            found[reason] = headers
        print(f"\n{TOPIC}.dlq offset {message.offset()}: {message.value()!r}")
        for name, header in headers:
            print(f"  {name}: {header.decode(errors='replace')[:200]}")

    missing = set(poison) - set(found)
    print(f"\nmarker={marker} handled_by_handler={len(handled)}")
    print("PASS" if not missing else f"FAIL: not in the DLQ with the right reason: {missing}")
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
