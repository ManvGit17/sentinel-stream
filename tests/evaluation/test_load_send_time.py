"""The load test takes an event's send time from its Kafka record, not from its `ts`."""

from __future__ import annotations

import json
from typing import Any

import pytest
from confluent_kafka import (
    TIMESTAMP_CREATE_TIME,
    TIMESTAMP_LOG_APPEND_TIME,
    TopicPartition,
)

from eval.load import run_load


class Record:
    def __init__(self, partition: int, offset: int, event: str, stamp_ms: int, kind: int) -> None:
        self._partition, self._offset, self._stamp, self._kind = partition, offset, stamp_ms, kind
        # A replay clock far behind the send time, as when the rate cap binds.
        self._value = json.dumps({"event_id": event, "ts": "1970-01-01T00:00:00.000Z"}).encode()

    def error(self) -> None:
        return None

    def partition(self) -> int:
        return self._partition

    def offset(self) -> int:
        return self._offset

    def timestamp(self) -> tuple[int, int]:
        return self._kind, self._stamp

    def value(self) -> bytes:
        return self._value


class Topic:
    """The few consumer calls `send_times` makes, over in-memory partitions."""

    def __init__(self, partitions: list[list[tuple[str, int]]], kind: int = TIMESTAMP_CREATE_TIME):
        self.records = [
            [Record(p, offset, event, stamp, kind) for offset, (event, stamp) in enumerate(rows)]
            for p, rows in enumerate(partitions)
        ]
        self.queue: list[Record] = []

    def offsets_for_times(self, wanted: list[Any], timeout: float) -> list[Any]:
        found = []
        for asked in wanted:
            rows = self.records[asked.partition]
            first = next((r.offset() for r in rows if r.timestamp()[1] >= asked.offset), -1)
            found.append(TopicPartition(asked.topic, asked.partition, first))
        return found

    def get_watermark_offsets(self, asked: Any, timeout: float) -> tuple[int, int]:
        return 0, len(self.records[asked.partition])

    def assign(self, starts: list[Any]) -> None:
        self.queue = [r for s in starts for r in self.records[s.partition][s.offset :]]

    def consume(self, count: int, timeout: float) -> list[Record]:
        batch, self.queue = self.queue[:count], self.queue[count:]
        return batch


def test_send_time_is_the_record_timestamp_of_events_sent_in_the_window() -> None:
    topic = Topic(
        [
            [("early", 9_000), ("a", 10_500), ("other", 11_000), ("late", 60_000)],
            [("b", 12_000)],
            [("old", 1_000)],  # nothing since the window opened
        ]
    )
    wanted = {"early", "a", "b", "late", "old"}
    found = run_load.send_times(topic, "raw.flows", 3, wanted, (10.0, 20.0))
    assert found == {"a": 10.5, "b": 12.0}


def test_broker_time_is_not_accepted_as_send_time() -> None:
    topic = Topic([[("a", 10_500)]], kind=TIMESTAMP_LOG_APPEND_TIME)
    with pytest.raises(RuntimeError, match="CreateTime"):
        run_load.send_times(topic, "raw.flows", 1, {"a"}, (10.0, 20.0))
