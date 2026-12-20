import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from replayer.cli import parse_duration
from replayer.publish import ReplayOptions, Stream, replay
from replayer.ratelimit import TokenBucket
from replayer.sources.flows import read_flows
from replayer.sources.logs import LogRecord

START = datetime(2017, 7, 4, 12, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "fixtures" / "cic_sample.csv"


class FakeProducer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, Any]]] = []

    def send(self, topic: str, key: str, value: dict[str, Any]) -> None:
        self.sent.append((topic, key, value))

    def flush(self, timeout: float) -> int:
        return 0


def _streams(log_line: str = "a line") -> list[Stream]:
    log_start = datetime(2005, 6, 14, tzinfo=UTC)
    logs = [LogRecord(log_start + timedelta(seconds=15), "h", log_line, None, "BGL", 0)]
    return [
        Stream(START, read_flows([FIXTURE], START, START + timedelta(hours=1))),
        Stream(log_start, logs),
    ]


OPTIONS = ReplayOptions(run_id="r", duration=timedelta(hours=1), speed=100_000)


def test_sources_are_merged_by_scheduled_time_and_keyed() -> None:
    producer = FakeProducer()
    summary = replay(_streams(), OPTIONS, producer=producer, bucket=TokenBucket(1000, 100))  # type: ignore[arg-type]
    assert summary["produced"] == {"raw.flows": 4, "raw.logs": 1}
    assert [topic for topic, _, _ in producer.sent] == [
        "raw.flows",  # +5 s
        "raw.flows",  # +10.5 s
        "raw.logs",  # +15 s on its own window
        "raw.flows",
        "raw.flows",
    ]
    assert all(key == v.get("flow_id", v.get("log_key")) for _, key, v in producer.sent)
    assert summary["validated"] == 5


def test_dry_run_sends_nothing() -> None:
    summary = replay(_streams(), OPTIONS, producer=None)
    assert summary["dry_run"] is True
    assert summary["achieved_eps"] is None
    assert summary["produced"] == {"raw.flows": 4, "raw.logs": 1}


def test_an_invalid_message_stops_the_run() -> None:
    with pytest.raises(Exception, match=r"non-empty|too short"):
        replay(_streams(log_line=""), OPTIONS, producer=None)


def test_parse_duration() -> None:
    assert parse_duration("1h") == timedelta(hours=1)
    assert parse_duration("30s") == timedelta(seconds=30)
    with pytest.raises(argparse.ArgumentTypeError):
        parse_duration("soon")
