import json
from pathlib import Path
from typing import Any

import pytest
from confluent_kafka import TopicPartition
from sentinel_common.kafka import dlq
from sentinel_common.kafka.consumer import BaseConsumer, DlqError, Record

EXAMPLE = Path(__file__).parents[1] / "contracts" / "examples" / "raw.flows" / "valid-portscan.json"
VALID = json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _valid(port: int) -> bytes:
    return json.dumps({**VALID, "src_port": port}).encode()


class FakeMessage:
    def __init__(self, offset: int, value: bytes) -> None:
        self._offset, self._value = offset, value

    def error(self) -> None:
        return None

    def topic(self) -> str:
        return "raw.flows"

    def partition(self) -> int:
        return 0

    def offset(self) -> int:
        return self._offset

    def key(self) -> bytes:
        return f"k{self._offset}".encode()

    def value(self) -> bytes:
        return self._value

    def headers(self) -> None:
        return None


class Fakes:
    """A consumer and a producer that share one event log, to check ordering."""

    def __init__(self, values: list[bytes], flush_result: int = 0) -> None:
        self.batches = [[FakeMessage(i, v) for i, v in enumerate(values)]]
        self.events: list[str] = []
        self.commits: list[list[tuple[int, int]]] = []
        self.produced: list[dict[str, Any]] = []
        self.flush_result = flush_result

    def subscribe(self, topics: list[str], **callbacks: Any) -> None:
        self.events.append("subscribe")

    def consume(self, num_messages: int, timeout: float) -> list[FakeMessage]:
        return self.batches.pop(0) if self.batches else []

    def commit(self, *, offsets: list[TopicPartition], asynchronous: bool) -> None:
        self.events.append("commit")
        self.commits.append([(tp.partition, tp.offset) for tp in offsets])

    def close(self) -> None:
        self.events.append("close")

    def produce(self, topic: str, **kwargs: Any) -> None:
        self.events.append("dlq")
        self.produced.append({"topic": topic, **kwargs})

    def poll(self, timeout: float) -> int:
        return 0

    def flush(self, timeout: float) -> int:
        self.events.append("flush")
        return self.flush_result


class Handler:
    def __init__(self, failures: int = 0, poison_port: int | None = None) -> None:
        self.calls = 0
        self.failures = failures
        self.poison_port = poison_port
        self.handled: list[int] = []

    def __call__(self, records: list[Record]) -> None:
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("temporary")
        if any(r.value["src_port"] == self.poison_port for r in records):
            raise ValueError("é" * 2000)
        self.handled += [r.value["src_port"] for r in records]


def _run(fakes: Fakes, handler: Handler) -> BaseConsumer:
    consumer = BaseConsumer(
        topic="raw.flows",
        group_id="g",
        contract="raw.flows",
        handle_batch=handler,
        bootstrap="unused",
        backoff_base_s=0,
        consumer=fakes,
        producer=fakes,
    )
    consumer.run(until=lambda: not fakes.batches)
    return consumer


def _reason(message: dict[str, Any]) -> str:
    return str(dict(message["headers"])[dlq.REASON].decode())


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (b"not json", dlq.DECODE_ERROR),
        (b'{"a": NaN}', dlq.DECODE_ERROR),
        (b'{"source": "x"}', dlq.CONTRACT_VIOLATION),
    ],
)
def test_bad_messages_go_to_the_dlq_without_retry(value: bytes, reason: str) -> None:
    fakes, handler = Fakes([value]), Handler()
    _run(fakes, handler)
    assert handler.calls == 0
    [message] = fakes.produced
    assert (message["topic"], message["key"], message["value"]) == ("raw.flows.dlq", b"k0", value)
    assert _reason(message) == reason
    assert fakes.commits == [[(0, 1)]]


def test_a_temporary_failure_is_retried_and_committed() -> None:
    fakes, handler = Fakes([_valid(1), _valid(2)]), Handler(failures=2)
    _run(fakes, handler)
    assert handler.calls == 3
    assert handler.handled == [1, 2]
    assert fakes.produced == []
    assert fakes.commits == [[(0, 2)]]


def test_only_the_poison_record_is_dead_lettered_with_full_headers() -> None:
    fakes, handler = Fakes([_valid(1), _valid(2), _valid(3)]), Handler(poison_port=2)
    _run(fakes, handler)
    assert handler.handled == [1, 3]
    [message] = fakes.produced
    assert message["value"] == _valid(2)
    headers = dict(message["headers"])
    assert headers[dlq.REASON] == dlq.HANDLER_ERROR.encode()
    assert headers[dlq.ERROR_CLASS] == b"ValueError"
    assert headers[dlq.ORIGINAL_TOPIC] == b"raw.flows"
    assert headers[dlq.ORIGINAL_PARTITION] == b"0"
    assert headers[dlq.ORIGINAL_OFFSET] == b"1"
    assert headers[dlq.CONSUMER_GROUP] == b"g"
    assert headers[dlq.ATTEMPTS] == b"8"
    assert headers[dlq.FAILED_AT].endswith(b"Z")
    assert len(headers[dlq.ERROR_MESSAGE]) <= 1024
    headers[dlq.ERROR_MESSAGE].decode()  # truncated on a character boundary
    assert fakes.commits == [[(0, 3)]]


def test_commit_comes_after_the_dlq_flush() -> None:
    fakes = Fakes([b"bad"])
    _run(fakes, Handler())
    assert fakes.events.index("dlq") < fakes.events.index("flush") < fakes.events.index("commit")


def test_a_failed_dlq_flush_raises_and_does_not_commit() -> None:
    fakes = Fakes([_valid(1), b"bad"], flush_result=1)
    with pytest.raises(DlqError):
        _run(fakes, Handler())
    assert fakes.commits == []
    assert "close" in fakes.events


def test_stop_leads_to_a_final_commit_and_close() -> None:
    fakes = Fakes([_valid(1)])
    consumer = BaseConsumer(
        topic="raw.flows",
        group_id="g",
        contract=None,
        handle_batch=lambda _records: consumer.stop(),
        bootstrap="unused",
        consumer=fakes,
        producer=fakes,
    )
    consumer.run()
    assert fakes.events == ["subscribe", "commit", "close", "flush"]


def test_revoke_commits_and_lost_does_not() -> None:
    fakes = Fakes([])
    consumer = _run(fakes, Handler())
    consumer._pending = {("raw.flows", 0): 5, ("raw.flows", 1): 7}
    consumer._on_lost(None, [TopicPartition("raw.flows", 1)])
    consumer._on_revoke(None, [TopicPartition("raw.flows", 0)])
    assert fakes.commits == [[(0, 5)]]
    assert consumer._pending == {}


def test_rebalances_are_logged_with_the_partitions_that_move(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fakes = Fakes([])
    consumer = _run(fakes, Handler())
    with caplog.at_level("INFO"):
        consumer._on_assign(None, [TopicPartition("raw.flows", p) for p in (4, 1)])
        consumer._on_revoke(None, [TopicPartition("raw.flows", 4)])
        consumer._on_lost(None, [TopicPartition("raw.flows", 1)])
    rows = [r for r in caplog.records if r.getMessage().startswith("REBALANCE")]
    assert [(r.__dict__["change"], r.__dict__["partitions"]) for r in rows] == [
        ("assigned", [1, 4]),
        ("revoked", [4]),
        ("lost", [1]),
    ]
