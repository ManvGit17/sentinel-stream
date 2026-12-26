"""The committed evaluation cases are complete and well formed."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

from eval.agents import cases


def test_thirty_cases_pass_the_validator() -> None:
    loaded = cases.load_cases()
    assert cases.check_cases(loaded) == []
    assert Counter(c["category"] for c in loaded) == {
        "malicious": 12,
        "suspicious": 10,
        "benign": 8,
    }
    assert len(loaded) == 30


def test_every_case_builds_a_valid_incident() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    built = [cases.build(c, start) for c in cases.load_cases()]
    assert len({b.incident["incident_id"] for b in built}) == 30
    assert all(b.alerts and len(b.alerts) == b.incident["alert_count"] for b in built)


def test_verifying_a_case_does_not_change_the_cases_digest(monkeypatch: Any) -> None:
    before = cases.cases_sha256()
    marked = [{**c, "verified": True} for c in cases.load_cases()]
    monkeypatch.setattr(cases, "load_cases", lambda: marked)
    assert cases.cases_sha256() == before
