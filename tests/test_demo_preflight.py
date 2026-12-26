"""`make demo` stops early, with a reason, when the stack is not ready for it (fakes only)."""

from __future__ import annotations

from typing import Any

import pytest
from clickhouse_connect.driver.exceptions import OperationalError

from scripts import demo

OK: dict[str, Any] = {"ok": True, "seconds": 1.0}
CAUGHT_UP: dict[str, Any] = {"timed_out": False, "waited_s": 0.0, "lag": {demo.RAW_GROUP: 0}}


def problems(
    *,
    slots: tuple[int, int] = (0, 2),
    approvals: list[tuple[str, int, list[str]]] | None = None,
    probe: dict[str, Any] = OK,
    drain: dict[str, Any] = CAUGHT_UP,
    members: list[str] | None = None,
) -> list[str]:
    return demo.readiness_problems(
        lambda: slots,
        lambda: approvals or [],
        lambda: probe,
        lambda: drain,
        lambda: members or [],
    )


def test_a_quiet_stack_is_ready() -> None:
    assert problems(slots=(1, 2)) == []


def test_both_run_slots_taken() -> None:
    (found,) = problems(slots=(2, 2))
    assert "all 2 investigator run slots are taken" in found


def test_leftover_approvals_are_listed_with_the_command_that_clears_them() -> None:
    (found,) = problems(approvals=[("inc-1", 2, ["p-1", "p-2"]), ("inc-2", 1, [])])
    assert "incident inc-1 revision 2" in found
    assert "incident inc-2 revision 1" in found
    assert "--incident inc-1 --proposal p-2 --decision rejected" in found


def test_clickhouse_not_ingesting() -> None:
    found = problems(
        probe={"ok": False, "reason": "not in ClickHouse after 30 s"},
        drain={"timed_out": True, "waited_s": 30.0, "lag": {demo.RAW_GROUP: 5000}},
    )
    assert "not in ClickHouse after 30 s" in found[0]
    assert "5000 messages behind on raw.flows" in found[1]


def test_a_group_with_no_member_is_named_and_its_lag_is_not_reported() -> None:
    found = problems(
        drain={
            "timed_out": True,
            "waited_s": 30.0,
            "lag": {demo.RAW_GROUP: 0},
            "not_consuming": ["clickhouse-raw-flows is empty"],
        },
        members=["consumer group `correlator` is not consuming"],
    )
    assert found == ["consumer group `correlator` is not consuming"]


def test_every_problem_is_reported_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(demo, "readiness_problems", lambda: ["one", "two"])
    with pytest.raises(demo.Failed, match=r"(?s)- one.*- two"):
        demo.require_ready()


def test_the_approval_rows_are_grouped_by_incident(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(demo, "psql", lambda _: "inc-1|2|p-1\ninc-1|2|p-2\ninc-2|1|\n")
    assert demo.awaiting_approval() == [("inc-1", 2, ["p-1", "p-2"]), ("inc-2", 1, [])]


def test_a_silent_clickhouse_is_a_reason_not_a_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(_: object) -> dict[str, Any]:
        raise OperationalError("read timed out")

    monkeypatch.setattr(demo, "ingestion_check", silent)
    (found,) = problems(probe=demo.probe_ingestion())
    assert "ClickHouse is not ingesting alerts.scored: it did not answer" in found
