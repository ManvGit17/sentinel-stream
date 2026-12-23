from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from scorers.service import FlowHandler, Publisher, PublishError

from tests.scorers.stubs import FakeProducer, load_flow, raw_flow, record
from tests.scorers.test_flows import Holder


class RecordingDeduper:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.marked: list[str] = []

    def filter_new(self, event_ids: Sequence[str]) -> list[bool]:
        self.events.append("filter")
        return [True] * len(event_ids)

    def mark(self, event_ids: Sequence[str]) -> None:
        self.events.append("mark")
        self.marked += list(event_ids)


def alerting() -> list[dict[str, object]]:
    return [raw_flow(features={"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0})]


def handler(
    flow_dirs: tuple[Path, Path], producer: FakeProducer, deduper: RecordingDeduper
) -> FlowHandler:
    publisher = Publisher(producer, deduper, "flow")
    return FlowHandler(Holder(load_flow(*flow_dirs)), publisher, 32)


def test_order_is_score_dedupe_send_flush_mark(flow_dirs: tuple[Path, Path]) -> None:
    events: list[str] = []
    producer, deduper = FakeProducer(events), RecordingDeduper(events)
    handler(flow_dirs, producer, deduper)([record(v) for v in alerting()])
    assert events == ["filter", "send", "flush", "mark"]
    assert deduper.marked == [producer.sent[0][2]["event_id"]]


def test_undelivered_alerts_raise_and_mark_nothing(flow_dirs: tuple[Path, Path]) -> None:
    events: list[str] = []
    producer, deduper = FakeProducer(events, undelivered=1), RecordingDeduper(events)
    with pytest.raises(PublishError):
        handler(flow_dirs, producer, deduper)([record(v) for v in alerting()])
    assert deduper.marked == [] and "mark" not in events


def test_a_batch_without_alerts_touches_neither_redis_nor_kafka(
    flow_dirs: tuple[Path, Path],
) -> None:
    events: list[str] = []
    producer, deduper = FakeProducer(events), RecordingDeduper(events)
    handler(flow_dirs, producer, deduper)([record(raw_flow())])
    assert events == []
