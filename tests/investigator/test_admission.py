"""Queue order, revisions, cap, budget, fingerprint and cache."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import fakeredis
import pytest
from investigator.admission import Queue, Scheduler, fingerprint, intake, score

from tests.investigator import fakes

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)


def payload(number: int, severity: str = "low", **changes: Any) -> dict[str, Any]:
    return fakes.incident(
        incident_id=f"00000000-0000-4000-8000-{number:012d}", severity=severity, **changes
    )


def setup(**kwargs: Any) -> tuple[fakes.MemoryStore, Queue, Scheduler]:
    repo, queue = fakes.MemoryStore(), Queue(fakeredis.FakeRedis())
    options: dict[str, Any] = {"max_active": 2, "budget_usd_per_hour": 0.5} | kwargs
    return repo, queue, Scheduler(repo, queue, **options)


def take(repo: fakes.MemoryStore, scheduler: Scheduler, active: int = 0) -> str | None:
    start = scheduler.next(active, NOW)
    if start is None:
        return None
    repo.set_status(start.row.incident_id, start.row.revision, "running")
    return start.row.incident_id


def test_severity_gives_a_head_start_and_waiting_wins_in_the_end() -> None:
    assert score(NOW, "critical") < score(NOW - timedelta(minutes=59), "low")
    assert score(NOW - timedelta(minutes=61), "low") < score(NOW, "critical")


def test_the_lowest_score_runs_first() -> None:
    repo, queue, scheduler = setup(max_active=10)
    for number, severity in enumerate(["low", "critical", "medium", "high"], 1):
        intake(repo, queue, payload(number, severity), NOW)
    order = [take(repo, scheduler) for _ in range(4)]
    assert [o[-1] for o in order if o] == ["2", "4", "3", "1"]


def test_nothing_starts_at_the_cap() -> None:
    repo, queue, scheduler = setup()
    intake(repo, queue, payload(1), NOW)
    assert scheduler.next(2, NOW) is None
    assert take(repo, scheduler, active=1)


def test_a_queued_revision_is_replaced_and_keeps_its_place() -> None:
    repo, queue, _ = setup()
    assert intake(repo, queue, payload(1, revision=1), NOW) == "enqueued"
    later = NOW + timedelta(minutes=10)
    assert intake(repo, queue, payload(1, revision=2), later) == "replaced"
    [row] = repo.revisions(payload(1)["incident_id"])
    assert row.revision == 2 and row.enqueued_at == NOW and queue.depth() == 1
    assert intake(repo, queue, payload(1, revision=2), later) == "duplicate"
    assert intake(repo, queue, payload(1, revision=1), later) == "duplicate"


@pytest.mark.parametrize(
    ("changes", "outcome"),
    [
        ({}, "revision_ignored"),
        ({"severity": "critical"}, "enqueued"),
        ({"techniques": ["T1498"]}, "enqueued"),
    ],
)
def test_a_reported_incident_runs_again_only_if_it_changed(
    changes: dict[str, Any], outcome: str
) -> None:
    repo, queue, scheduler = setup()
    intake(repo, queue, payload(1, "high"), NOW)
    take(repo, scheduler)
    repo.save_report({"incident_id": payload(1)["incident_id"], "revision": 1})
    merged: dict[str, Any] = {"severity": "high", "revision": 2} | changes
    later = payload(1, **merged)
    assert intake(repo, queue, later, NOW) == outcome


def test_a_spent_budget_gives_degraded_runs_and_resets_with_the_hour() -> None:
    repo, queue, scheduler = setup()
    assert queue.add_spend(0.3, NOW) == pytest.approx(0.3)
    assert queue.add_spend(0.2, NOW) == pytest.approx(0.5)
    intake(repo, queue, payload(1), NOW)
    start = scheduler.next(0, NOW)
    assert start and start.mode == "degraded" and start.spent_usd == pytest.approx(0.5)
    assert queue.spent(NOW + timedelta(hours=1)) == 0.0


def test_a_cache_hit_wins_over_the_budget() -> None:
    repo, queue, scheduler = setup()
    intake(repo, queue, payload(1), NOW)
    queue.add_spend(1.0, NOW)
    queue.cache_set(fingerprint(payload(1)), "abc:1")
    start = scheduler.next(0, NOW)
    assert start and start.mode == "cached" and start.cached_from == "abc:1"


def test_the_fingerprint_ignores_order_and_changes_with_each_input() -> None:
    base = payload(1)
    reordered = payload(
        2,
        counts_by_label=dict(reversed(list(base["counts_by_label"].items()))),
        techniques=list(reversed(base["techniques"])),
    )
    assert fingerprint(base) == fingerprint(reordered)
    changes: list[dict[str, Any]] = [
        {"counts_by_label": {"DDoS": 3}},
        {"techniques": ["T1498"]},
        {"severity": "critical"},
        {"correlation_key": {"type": "dst_host", "value": fakes.SOURCE}},
        {"correlation_key": {"type": "src_ip", "value": "8.8.8.8"}},
        {"correlation_key": {"type": "src_ip", "value": "web-01"}},
    ]
    assert len({fingerprint(base | c) for c in changes} | {fingerprint(base)}) == len(changes) + 1


@pytest.mark.parametrize("verdict_cache", [True, False])
def test_the_scripted_backend_neither_reads_nor_writes_the_verdict_cache(
    verdict_cache: bool,
) -> None:
    redis = fakeredis.FakeRedis()
    Queue(redis).cache_set("written-by-a-model", "i:1")
    queue = Queue(redis, verdict_cache=verdict_cache)
    queue.cache_set("written-now", "i:2")
    assert queue.cache_get("written-by-a-model") == ("i:1" if verdict_cache else None)
    assert Queue(redis).cache_get("written-now") == ("i:2" if verdict_cache else None)
