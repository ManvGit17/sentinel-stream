"""The scenario's alerts are contract-valid, in the benchmarking range, and re-sends reuse ids."""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime

from sentinel_common.contracts import validator

from eval.correlation import scenario

RANGE = ipaddress.ip_network("198.18.0.0/15")
ADDR = scenario.addresses(42)


def _alerts(only: str = "all") -> list[tuple[scenario.Step, dict[str, object]]]:
    return [
        (step, scenario.make_alert(step, f"00000000-0000-4000-8000-{i:012d}", datetime.now(UTC)))
        for i, step in enumerate(scenario.plan(ADDR, only))
    ]


def test_every_address_is_in_the_benchmarking_range() -> None:
    steps = scenario.plan(ADDR)
    for ip in {s.src_ip for s in steps} | {s.dst_ip for s in steps}:
        assert ipaddress.ip_address(ip) in RANGE


def test_every_alert_is_contract_valid_except_the_poison_one() -> None:
    check = validator("alerts.scored")
    for step, alert in _alerts():
        valid = check.is_valid(alert)
        assert valid == (step.scenario != "poison"), step.name


def test_the_scenario_has_the_planned_shape() -> None:
    steps = scenario.plan(ADDR)
    by = {name: [s for s in steps if s.scenario == name] for name in ("s1", "s2", "poison")}
    scans = [s for s in by["s1"] if s.label == "PortScan" and not s.resend_of]
    brute = [s for s in by["s1"] if s.label == "SSH-Patator"]
    assert (len(scans), len(brute)) == (40, 30)
    assert len([s for s in by["s1"] if s.resend_of]) == 5
    assert len(by["s2"]) == 24 and len({s.src_ip for s in by["s2"]}) == 6
    assert len({s.dst_ip for s in by["s2"]}) == 1
    assert len(by["poison"]) == 1


def test_the_pause_is_shorter_than_the_session_gap() -> None:
    assert scenario.PAUSE_SECONDS < 5 * 60


def test_resends_point_at_existing_alerts() -> None:
    names = {s.name for s in scenario.plan(ADDR)}
    assert all(s.resend_of in names for s in scenario.plan(ADDR) if s.resend_of)


def test_only_s1_has_no_second_scenario_or_poison() -> None:
    assert {s.scenario for s in scenario.plan(ADDR, "s1")} == {"s1"}
