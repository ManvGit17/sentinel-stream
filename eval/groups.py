"""State, members and lag of the Kafka consumer groups.

A group with no member shows lag 0 when nothing is waiting, so lag alone cannot say that a service
is consuming: on a starved host ClickHouse's consumers and the correlator have stopped while their
containers stayed healthy. "Caught up" here means Stable, at least one member, and the lag at or
under the threshold.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from scripts.topics import BOOTSTRAP, KAFKA_BIN, kafka_exec

# The containers that hold each group's consumers.
SERVICE_OF = {
    "flow-scorer": "flow-scorer",
    "log-scorer": "log-scorer",
    "correlator": "correlator",
    "agent-service": "agent-service",
    "clickhouse-raw-flows": "clickhouse",
    "clickhouse-raw-logs": "clickhouse",
    "clickhouse-alerts-scored": "clickhouse",
    "clickhouse-incidents-open": "clickhouse",
}
CLICKHOUSE_GROUPS = tuple(g for g, service in SERVICE_OF.items() if service == "clickhouse")
_MARK = "---- lag ----"


@dataclass(frozen=True)
class Group:
    state: str  # as Kafka says it: Stable, Empty, Dead, PreparingRebalance, ...; or Missing
    members: int
    lag: int

    @property
    def consuming(self) -> bool:
        return self.state == "Stable" and self.members >= 1

    def caught_up(self, threshold: int) -> bool:
        return self.consuming and self.lag <= threshold


MISSING = Group("Missing", 0, 0)


def parse_state(text: str) -> dict[str, tuple[str, int]]:
    """(state, members) per group from `--describe --all-groups --state`."""
    found = {}
    for line in text.splitlines():
        parts = line.split()
        # GROUP COORDINATOR (ID) ASSIGNMENT-STRATEGY STATE #MEMBERS; the header ends in a word.
        if len(parts) >= 5 and parts[-1].isdigit():
            found[parts[0]] = (parts[-2], int(parts[-1]))
    return found


def parse_lag(text: str) -> dict[str, int]:
    """Total lag per group from `--describe --all-groups`."""
    totals: dict[str, int] = {}
    column = None
    for line in text.splitlines():
        parts = line.split()
        if parts[:1] == ["GROUP"]:
            column = parts.index("LAG")
        elif column is not None and len(parts) > column and parts[column].isdigit():
            totals[parts[0]] = totals.get(parts[0], 0) + int(parts[column])
    return totals


def read_groups(run: Callable[[str], str] = kafka_exec) -> dict[str, Group]:
    describe = (
        f"{KAFKA_BIN}/kafka-consumer-groups.sh --bootstrap-server {BOOTSTRAP} "
        "--describe --all-groups"
    )
    text = run(f"{describe} --state && echo '{_MARK}' && {describe}")
    states, _, offsets = text.partition(_MARK)
    lags = parse_lag(offsets)
    return {
        name: Group(state, members, lags.get(name, 0))
        for name, (state, members) in parse_state(states).items()
    }


def recovery(group: str) -> str:
    service = SERVICE_OF.get(group, group)
    steps = f"Restart it: `docker compose restart {service}`."
    if service == "correlator":
        steps = (
            "Look for a hanging transaction (`kafka-transactions.sh find-hanging --broker-id 1` "
            "in the kafka container), `abort` it by topic, partition and start offset, then "
            "restart it: `docker compose restart correlator`."
        )
    elif service == "clickhouse":
        steps += (
            " If it stays empty, look for a hanging transaction "
            "(`kafka-transactions.sh find-hanging --broker-id 1` in the kafka container)."
        )
    return steps


def not_consuming(found: Mapping[str, Group], required: Sequence[str]) -> list[str]:
    """One message per required group that has no member or is not Stable."""
    problems = []
    for name in required:
        group = found.get(name, MISSING)
        if not group.consuming:
            problems.append(
                f"consumer group `{name}` is not consuming (state {group.state}, "
                f"{group.members} members); a lag of 0 would not mean caught up. {recovery(name)}"
            )
    return problems
