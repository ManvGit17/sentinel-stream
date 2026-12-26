"""The wait for leftover backlog before a ladder step, with fake lag readings and a fake clock."""

from __future__ import annotations

from collections.abc import Iterator

from eval.groups import Group
from eval.load import load_math, run_load

GROUPS = ("flow-scorer", "clickhouse-raw-flows", "clickhouse-alerts-scored")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def wait(readings: Iterator[dict[str, int]]) -> dict[str, object]:
    clock = Clock()

    def read() -> dict[str, Group]:
        lags = next(readings)
        return {g: Group("Stable", 1, lags.get(g, 0)) for g in (*GROUPS, *lags)}

    return load_math.wait_for_drain(
        read,
        GROUPS,
        threshold=100,
        timeout=120,
        every=5,
        clock=clock.time,
        sleep=clock.sleep,
    )


def test_no_backlog_means_no_wait() -> None:
    found = wait(iter([{"flow-scorer": 100}]))
    assert found["waited_s"] == 0
    assert found["timed_out"] is False


def test_it_waits_until_every_group_is_caught_up() -> None:
    readings = [
        {"flow-scorer": 5000, "clickhouse-raw-flows": 900},
        {"flow-scorer": 0, "clickhouse-raw-flows": 900},
        {"flow-scorer": 0, "clickhouse-raw-flows": 0, "correlator": 9999},
    ]
    found = wait(iter(readings))
    assert found["waited_s"] == 10
    assert found["timed_out"] is False
    assert found["lag"] == dict.fromkeys(GROUPS, 0)


def test_a_backlog_that_stays_times_out_and_is_reported() -> None:
    found = wait(iter([{"clickhouse-alerts-scored": 101}] * 25))
    assert found["timed_out"] is True
    assert found["waited_s"] == 120
    lines = run_load.drain_notes({"steps": [{"offered_eps": 500, "drain": found}]})
    assert "leftover backlog" in lines[0]
    assert "`clickhouse-alerts-scored` 101" in lines[0]
