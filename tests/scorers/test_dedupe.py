from __future__ import annotations

from typing import Any

import fakeredis
import redis
from prometheus_client import REGISTRY
from scorers.dedupe import AlertDeduper


class Counting:
    """A Redis client that counts pipeline round trips."""

    def __init__(self) -> None:
        self.inner = fakeredis.FakeRedis()
        self.trips = 0

    def pipeline(self, transaction: bool = False) -> Any:
        pipe = self.inner.pipeline(transaction=transaction)
        execute = pipe.execute

        def counted(*args: Any, **kwargs: Any) -> Any:
            self.trips += 1
            return execute(*args, **kwargs)

        pipe.execute = counted  # type: ignore[method-assign]
        return pipe


class Down:
    def pipeline(self, transaction: bool = False) -> Any:
        raise redis.ConnectionError("redis is down")


def test_the_second_sight_is_suppressed() -> None:
    deduper = AlertDeduper(Counting(), 60, "t1")
    assert deduper.filter_new(["a", "b"]) == [True, True]
    deduper.mark(["a", "b"])
    assert deduper.filter_new(["b", "c"]) == [False, True]


def test_a_repeat_inside_one_batch_is_suppressed() -> None:
    assert AlertDeduper(Counting(), 60, "t2").filter_new(["a", "a", "b"]) == [True, False, True]


def test_two_round_trips_for_a_batch_and_none_without_alerts() -> None:
    client = Counting()
    deduper = AlertDeduper(client, 60, "t3")
    fresh = deduper.filter_new(["a", "b", "c"])
    deduper.mark([i for i, new in zip("abc", fresh, strict=True) if new])
    assert client.trips == 2
    deduper.filter_new([])
    deduper.mark([])
    assert client.trips == 2


def test_keys_expire() -> None:
    client = Counting()
    AlertDeduper(client, 60, "t4").mark(["a"])
    assert 0 < client.inner.ttl("dedupe:alert:a") <= 60


def test_redis_down_publishes_everything_and_counts() -> None:
    deduper = AlertDeduper(Down(), 60, "t5")
    assert deduper.filter_new(["a", "b"]) == [True, True]
    deduper.mark(["a", "b"])  # must not raise
    unavailable = REGISTRY.get_sample_value("dedupe_unavailable_total", {"scorer": "t5"})
    assert unavailable == 2
