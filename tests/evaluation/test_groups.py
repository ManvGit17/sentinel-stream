"""Consumer group state, members and lag, from fake `kafka-consumer-groups.sh` output."""

from __future__ import annotations

from typing import Any

from eval import groups, probe
from eval.load import load_math

HEADER = "GROUP  COORDINATOR (ID)  ASSIGNMENT-STRATEGY  STATE  #MEMBERS"
OFFSETS = """
GROUP  TOPIC  PARTITION  CURRENT-OFFSET  LOG-END-OFFSET  LAG  CONSUMER-ID  HOST  CLIENT-ID
{rows}
"""


def output(states: list[tuple[str, str, str, int]], lags: dict[str, list[int]]) -> str:
    """What `read_groups` gets back: the --state blocks, the marker, then the offset tables."""
    state_text = "".join(
        f"\n{HEADER}\n{name} kafka:9092  (1)  {strategy}  {state}  {members}\n"
        for name, strategy, state, members in states
    )
    rows = "\n".join(
        f"{name} raw.flows {i} 100 {100 + lag} {lag} consumer-{i} /10.0.0.1 client"
        for name, values in lags.items()
        for i, lag in enumerate(values)
    )
    warning = "\nConsumer group 'gone' has no active members.\n"
    return f"{warning}{state_text}{groups._MARK}\n{OFFSETS.format(rows=rows)}"


def read(states: list[tuple[str, str, str, int]], lags: dict[str, list[int]]) -> Any:
    return groups.read_groups(lambda _: output(states, lags))


def test_a_stable_group_with_members_and_its_total_lag() -> None:
    found = read([("correlator", "stream", "Stable", 1)], {"correlator": [3, 0, 4]})
    assert found["correlator"] == groups.Group("Stable", 1, 7)
    assert found["correlator"].caught_up(100)
    assert not found["correlator"].caught_up(5)
    assert groups.not_consuming(found, ("correlator",)) == []


def test_an_empty_group_with_no_lag_is_not_caught_up() -> None:
    found = read([("clickhouse-raw-logs", "-", "Empty", 0)], {"clickhouse-raw-logs": [0, 0]})
    group = found["clickhouse-raw-logs"]
    assert (group.state, group.members, group.lag) == ("Empty", 0, 0)
    assert not group.caught_up(100)
    (message,) = groups.not_consuming(found, ("clickhouse-raw-logs",))
    assert "clickhouse-raw-logs" in message
    assert "docker compose restart clickhouse" in message
    assert "find-hanging" in message


def test_a_dead_group_and_a_rebalancing_group_are_not_consuming() -> None:
    found = read(
        [("correlator", "-", "Dead", 0), ("flow-scorer", "range", "PreparingRebalance", 2)], {}
    )
    dead, rebalancing = groups.not_consuming(found, ("correlator", "flow-scorer"))
    assert "state Dead" in dead and "kafka-transactions.sh find-hanging" in dead
    assert "state PreparingRebalance, 2 members" in rebalancing


def test_a_group_kafka_does_not_list_is_missing() -> None:
    (message,) = groups.not_consuming(read([], {}), ("agent-service",))
    assert "state Missing, 0 members" in message


def test_the_drain_waits_for_a_member_not_only_for_low_lag() -> None:
    readings = [
        {"flow-scorer": groups.Group("Empty", 0, 0)},
        {"flow-scorer": groups.Group("Stable", 1, 0)},
    ]
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    found = load_math.wait_for_drain(
        lambda: readings.pop(0), ("flow-scorer",), clock=lambda: now[0], sleep=sleep, every=5
    )
    assert (found["waited_s"], found["timed_out"], found["not_consuming"]) == (5, False, [])


def test_a_drain_that_never_gets_a_member_says_so() -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    found = load_math.wait_for_drain(
        lambda: {}, ("correlator",), timeout=10, every=5, clock=lambda: now[0], sleep=sleep
    )
    assert found["timed_out"] is True
    assert "`correlator` is not consuming" in found["not_consuming"][0]


def test_the_ingestion_check_refuses_before_publishing_when_a_clickhouse_group_is_empty() -> None:
    present = {name: groups.Group("Stable", 1, 0) for name in groups.CLICKHOUSE_GROUPS}
    present["clickhouse-raw-logs"] = groups.Group("Empty", 0, 0)
    # cfg is not touched: nothing is published and ClickHouse is not asked.
    result = probe.ingestion_check(None, lambda: present)  # type: ignore[arg-type]
    assert result["ok"] is False
    assert "`clickhouse-raw-logs` is not consuming" in result["reason"]
