"""JsonProducer remembers delivery errors so a handler can refuse to commit."""

from __future__ import annotations

from typing import Any

from sentinel_common.kafka.producer import JsonProducer


class FakeMessage:
    def topic(self) -> str:
        return "alerts.scored"


class FakeProducer:
    def __init__(self, fail: bool) -> None:
        self.fail = fail

    def produce(self, topic: str, **kwargs: Any) -> None:
        kwargs["on_delivery"]("broker said no" if self.fail else None, FakeMessage())

    def poll(self, timeout: float) -> int:
        return 0

    def flush(self, timeout: float) -> int:
        return 0


def test_delivery_errors_are_reported_once() -> None:
    producer = JsonProducer(FakeProducer(fail=True))  # type: ignore[arg-type]
    producer.send("alerts.scored", "10.0.0.1", {"a": 1})
    assert producer.take_errors() == ["broker said no"]
    assert producer.take_errors() == []


def test_a_clean_delivery_reports_nothing() -> None:
    producer = JsonProducer(FakeProducer(fail=False))  # type: ignore[arg-type]
    producer.send("alerts.scored", "10.0.0.1", {"a": 1})
    assert producer.take_errors() == []
