"""At-least-once batch consumer with retries, a dead-letter topic and graceful shutdown (ADR 0008).

Order for every batch: decode and validate, handle (retry, then isolate the poison record), flush
the dead-letter producer, and only then commit. A crash anywhere before the commit means the batch
is delivered again, so handlers must tolerate duplicates.
"""

from __future__ import annotations

import json
import logging
import os
import random
import signal
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Protocol, cast

from confluent_kafka import Consumer, KafkaException, TopicPartition
from prometheus_client import Counter, Histogram

from sentinel_common.contracts import validator
from sentinel_common.http import health
from sentinel_common.kafka import dlq
from sentinel_common.kafka.config import connection_config
from sentinel_common.kafka.producer import make_producer

log = logging.getLogger(__name__)

CONSUMED = Counter("consumed_total", "Messages read", ["topic"])
FAILED = Counter("failed_total", "Messages that could not be processed", ["topic", "reason"])
DEAD_LETTERED = Counter("dlq_total", "Messages written to a dead-letter topic", ["topic", "reason"])
RETRIES = Counter("retries_total", "Handler retries", ["topic"])
PROCESSING = Histogram("processing_seconds", "Time to process one batch", ["topic"])
BATCH_SIZE = Histogram(
    "batch_size", "Messages per batch", ["topic"], buckets=(1, 2, 4, 8, 16, 32, 64, 128, 256, 512)
)

DLQ_FLUSH_TIMEOUT_S = 30.0
DEFAULT_ASSIGNOR = "cooperative-sticky"


class MessageLike(Protocol):
    def error(self) -> Any: ...
    def topic(self) -> str | None: ...
    def partition(self) -> int | None: ...
    def offset(self) -> int | None: ...
    def key(self) -> Any: ...
    def value(self) -> Any: ...
    def headers(self) -> Any: ...


class ConsumerLike(Protocol):
    def subscribe(self, topics: list[str], **callbacks: Any) -> None: ...
    def consume(self, num_messages: int, timeout: float) -> Sequence[MessageLike]: ...
    def commit(self, *, offsets: list[TopicPartition], asynchronous: bool) -> Any: ...
    def close(self) -> None: ...


class ProducerLike(Protocol):
    def produce(self, topic: str, **kwargs: Any) -> None: ...
    def poll(self, timeout: float) -> int: ...
    def flush(self, timeout: float) -> int: ...


@dataclass(frozen=True)
class Record:
    topic: str
    partition: int
    offset: int
    key: bytes | None
    value: dict[str, Any]
    raw: bytes
    headers: tuple[tuple[str, bytes], ...]


class DlqError(RuntimeError):
    """A dead-letter write was not confirmed, so the batch must not be committed."""


def consumer_config(bootstrap: str, group_id: str) -> dict[str, Any]:
    config: dict[str, Any] = {
        **connection_config(bootstrap),
        "group.id": group_id,
        "client.id": group_id,
        "enable.auto.commit": False,
        "auto.offset.reset": "earliest",
        "partition.assignment.strategy": os.environ.get("KAFKA_ASSIGNOR") or DEFAULT_ASSIGNOR,
    }
    if instance_id := os.environ.get("KAFKA_GROUP_INSTANCE_ID"):
        # Static membership: a restart within session.timeout.ms (45 s, librdkafka's default)
        # keeps the member's partitions and causes no rebalance (docs/adr/0043).
        config["group.instance.id"] = instance_id
    return config


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


class BaseConsumer:
    def __init__(
        self,
        *,
        topic: str,
        group_id: str,
        contract: str | None,
        handle_batch: Callable[[list[Record]], None],
        bootstrap: str,
        max_batch: int = 64,
        max_wait_s: float = 0.05,
        max_retries: int = 3,
        backoff_base_s: float = 0.5,
        backoff_max_s: float = 10.0,
        dlq_topic: str | None = None,
        consumer: ConsumerLike | None = None,
        producer: ProducerLike | None = None,
    ) -> None:
        self.topic = topic
        self.group_id = group_id
        self.dlq_topic = dlq_topic or f"{topic}.dlq"
        self._validator = validator(contract) if contract else None
        self._handle_batch = handle_batch
        self._max_batch = max_batch
        self._max_wait_s = max_wait_s
        self._max_retries = max_retries
        self._backoff_base_s = backoff_base_s
        self._backoff_max_s = backoff_max_s
        self._consumer = consumer or cast(
            "ConsumerLike", Consumer(consumer_config(bootstrap, group_id))
        )
        self._producer = producer or cast(
            "ProducerLike", make_producer(bootstrap, f"{group_id}-dlq")
        )
        self._stop = threading.Event()
        # Offsets of fully processed messages that are not committed yet: next offset to read.
        self._pending: dict[tuple[str, int], int] = {}
        self.committed: dict[tuple[str, int], int] = {}
        self._dlq_errors: list[str] = []

    def stop(self) -> None:
        self._stop.set()

    def run(self, until: Callable[[], bool] | None = None) -> None:
        """Consume until stop() is called, or until `until()` is true between batches."""
        previous = self._install_signal_handlers()
        health.ok = True
        try:
            self._consumer.subscribe(
                [self.topic],
                on_assign=self._on_assign,
                on_revoke=self._on_revoke,
                on_lost=self._on_lost,
            )
            while not self._stop.is_set() and not (until and until()):
                messages = self._consumer.consume(self._max_batch, self._max_wait_s)
                if messages:
                    self._process(messages)
                    self._commit()
            self._commit()
        finally:
            health.ok = False
            try:
                self._consumer.close()
                self._producer.flush(DLQ_FLUSH_TIMEOUT_S)
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)

    def _install_signal_handlers(self) -> dict[int, Any]:
        if threading.current_thread() is not threading.main_thread():
            return {}
        return {
            signum: signal.signal(signum, lambda *_: self.stop())
            for signum in (signal.SIGINT, signal.SIGTERM)
        }

    def _process(self, messages: Sequence[MessageLike]) -> None:
        started = time.perf_counter()
        records: list[Record] = []
        offsets: dict[tuple[str, int], int] = {}
        dead: list[str] = []  # reasons, counted once delivery is confirmed
        for message in messages:
            if error := message.error():
                if error.fatal():
                    raise KafkaException(error)
                log.warning("consumer error: %s", error)
                continue
            topic = message.topic() or self.topic
            partition, offset = message.partition() or 0, message.offset() or 0
            offsets[topic, partition] = offset + 1
            CONSUMED.labels(topic).inc()
            record = self._decode(message, topic, partition, offset, dead)
            if record:
                records.append(record)

        for record, exc in self._handle(records):
            event_id = record.value.get("event_id")
            log.error("handler failed, sending to DLQ: %s", exc, extra={"event_id": event_id})
            self._dead_letter(
                record.key,
                record.raw,
                list(record.headers),
                dlq.dlq_headers(
                    reason=dlq.HANDLER_ERROR,
                    error_class=type(exc).__name__,
                    error_message=str(exc),
                    topic=record.topic,
                    partition=record.partition,
                    offset=record.offset,
                    group_id=self.group_id,
                    # Once as part of the batch and once alone, each with its retries.
                    attempts=2 * (self._max_retries + 1),
                ),
            )
            dead.append(dlq.HANDLER_ERROR)

        if dead:
            self._flush_dlq()
            for reason in dead:
                FAILED.labels(self.topic, reason).inc()
                DEAD_LETTERED.labels(self.topic, reason).inc()
        # Only now may these offsets be committed.
        self._pending.update(offsets)
        BATCH_SIZE.labels(self.topic).observe(len(messages))
        PROCESSING.labels(self.topic).observe(time.perf_counter() - started)

    def _decode(
        self, message: MessageLike, topic: str, partition: int, offset: int, dead: list[str]
    ) -> Record | None:
        """Parse and validate. A failure is permanent, so it goes to the DLQ without a retry."""
        raw: bytes = message.value() or b""
        headers: list[tuple[str, bytes]] = list(message.headers() or [])
        reason = dlq.DECODE_ERROR
        try:
            value = json.loads(raw, parse_constant=_reject_constant)
            reason = dlq.CONTRACT_VIOLATION
            if self._validator:
                self._validator.validate(value)
            if not isinstance(value, dict):
                raise ValueError("message is not a JSON object")
        except Exception as exc:  # anything raised here would be raised again on redelivery
            log.warning("%s at %s[%d]@%d, sending to DLQ", reason, topic, partition, offset)
            self._dead_letter(
                message.key(),
                raw,
                headers,
                dlq.dlq_headers(
                    reason=reason,
                    error_class=type(exc).__name__,
                    error_message=str(exc),
                    topic=topic,
                    partition=partition,
                    offset=offset,
                    group_id=self.group_id,
                    attempts=1,
                ),
            )
            dead.append(reason)
            return None
        return Record(topic, partition, offset, message.key(), value, raw, tuple(headers))

    def _handle(self, records: list[Record]) -> list[tuple[Record, Exception]]:
        """Run the handler. Return the records that still fail when handled on their own."""
        if not records or self._attempt(records) is None:
            return []
        log.warning("batch of %d still failing, handling records one by one", len(records))
        failed = []
        for record in records:
            if exc := self._attempt([record]):
                failed.append((record, exc))
        return failed

    def _attempt(self, records: list[Record]) -> Exception | None:
        """Call the handler with retries. Return the last exception if every try failed."""
        attempt = 0
        while True:
            try:
                self._handle_batch(records)
                return None
            except Exception as exc:
                if attempt >= self._max_retries:
                    return exc
                attempt += 1
                RETRIES.labels(self.topic).inc()
                # Full jitter: consumers that failed together do not retry together.
                ceiling = min(self._backoff_max_s, self._backoff_base_s * 2**attempt)
                time.sleep(random.uniform(0, ceiling))  # noqa: S311

    def _dead_letter(
        self,
        key: bytes | None,
        value: bytes,
        headers: list[tuple[str, bytes]],
        extra: list[tuple[str, bytes]],
    ) -> None:
        def on_delivery(error: Any, _message: Any) -> None:
            if error:
                self._dlq_errors.append(str(error))

        while True:
            try:
                self._producer.produce(
                    self.dlq_topic,
                    key=key,
                    value=value,
                    headers=headers + extra,
                    on_delivery=on_delivery,
                )
                return
            except BufferError:
                self._producer.poll(0.1)

    def _flush_dlq(self) -> None:
        remaining = self._producer.flush(DLQ_FLUSH_TIMEOUT_S)
        if remaining or self._dlq_errors:
            errors, self._dlq_errors = self._dlq_errors, []
            raise DlqError(
                f"{self.dlq_topic}: {remaining} undelivered, errors: {errors[:3]}; not committing"
            )

    def _commit(self, only: set[tuple[str, int]] | None = None) -> None:
        offsets = [
            TopicPartition(topic, partition, offset)
            for (topic, partition), offset in self._pending.items()
            if only is None or (topic, partition) in only
        ]
        if not offsets:
            return
        try:
            self._consumer.commit(offsets=offsets, asynchronous=False)
        except KafkaException as exc:
            # For example mid-rebalance. Kept pending; at worst the messages are read again.
            log.warning("commit failed: %s", exc)
            return
        for tp in offsets:
            self.committed[tp.topic, tp.partition] = tp.offset
            del self._pending[tp.topic, tp.partition]

    def _log_rebalance(self, change: str, partitions: list[TopicPartition]) -> None:
        """With a cooperative assignor these are only the partitions that move."""
        moved = sorted(tp.partition for tp in partitions)
        log.info(
            "REBALANCE %s",
            change,
            extra={"topic": self.topic, "change": change, "partitions": moved},
        )

    def _on_assign(self, _consumer: Any, partitions: list[TopicPartition]) -> None:
        # Not calling (incremental_)assign here leaves that to the client, as without a callback.
        self._log_rebalance("assigned", partitions)

    def _on_revoke(self, _consumer: Any, partitions: list[TopicPartition]) -> None:
        self._log_rebalance("revoked", partitions)
        revoked = {(tp.topic, tp.partition) for tp in partitions}
        self._commit(only=revoked)
        for key in revoked:
            with suppress(KeyError):
                del self._pending[key]

    def _on_lost(self, _consumer: Any, partitions: list[TopicPartition]) -> None:
        """Another member already owns these; committing would overwrite its progress."""
        self._log_rebalance("lost", partitions)
        for tp in partitions:
            self._pending.pop((tp.topic, tp.partition), None)
