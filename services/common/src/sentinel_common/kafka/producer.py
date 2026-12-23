"""Producer factory and a JSON producer. The settings are explained in ADR 0005."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from confluent_kafka import KafkaError, Message, Producer
from prometheus_client import Counter

from sentinel_common.kafka.config import connection_config

PRODUCED = Counter("produced_total", "Messages acknowledged by the broker", ["topic"])
PRODUCE_ERRORS = Counter("produce_errors_total", "Messages the broker did not accept", ["topic"])


def producer_config(bootstrap: str, client_id: str, **overrides: Any) -> dict[str, Any]:
    return {
        **connection_config(bootstrap),
        "client.id": client_id,
        "acks": "all",
        "enable.idempotence": True,
        "compression.type": "lz4",
        "linger.ms": 20,
        "batch.size": 262144,
        "queue.buffering.max.messages": 200000,
        # Java's default hash, so Python and Java producers agree on a key's partition.
        "partitioner": "murmur2_random",
        **overrides,
    }


def make_producer(bootstrap: str, client_id: str, **overrides: Any) -> Producer:
    return Producer(producer_config(bootstrap, client_id, **overrides))


def _on_delivery(error: KafkaError | None, message: Message) -> None:
    topic = message.topic() or ""
    (PRODUCE_ERRORS if error else PRODUCED).labels(topic).inc()


class JsonProducer:
    def __init__(self, producer: Producer) -> None:
        self._producer = producer
        self._errors: list[str] = []

    def _delivered(self, error: KafkaError | None, message: Message) -> None:
        _on_delivery(error, message)
        if error:
            self._errors.append(str(error))

    def take_errors(self) -> list[str]:
        """Delivery errors since the last call, so a caller can refuse to commit."""
        errors, self._errors = self._errors, []
        return errors

    def send(
        self,
        topic: str,
        key: str,
        value: dict[str, Any],
        headers: Sequence[tuple[str, bytes]] | None = None,
    ) -> None:
        payload = json.dumps(value, separators=(",", ":"), allow_nan=False).encode()
        while True:
            try:
                self._producer.produce(
                    topic,
                    value=payload,
                    key=key.encode(),
                    headers=list(headers or []),
                    on_delivery=self._delivered,
                )
                break
            except BufferError:  # local queue full: wait for deliveries (backpressure)
                self._producer.poll(0.1)
        self._producer.poll(0)

    def flush(self, timeout: float = 30.0) -> int:
        """Return the number of messages still undelivered."""
        return int(self._producer.flush(timeout))
