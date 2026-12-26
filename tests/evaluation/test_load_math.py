"""The arithmetic of both load tests, on small fixtures."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from eval import groups, stats
from eval.agents import load_feed, load_math
from eval.load import load_math as scorer_math


def test_percentiles_interpolate() -> None:
    assert load_math.percentile([], 50) is None
    assert load_math.percentile([3.0], 95) == 3.0
    assert load_math.percentile([0, 10], 50) == 5


def test_lag_slope_and_the_sustained_rule() -> None:
    assert scorer_math.lag_slope([(0, 0), (5, 50), (10, 100)]) == 10
    assert scorer_math.lag_slope([(0, 7)]) == 0
    assert scorer_math.sustained(1000, 980, 10)
    assert not scorer_math.sustained(1000, 979, 0)
    assert not scorer_math.sustained(1000, 1000, 10.1)
    assert scorer_math.rate((0, 100), (10, 1100)) == 100


def test_latency_joins_only_events_sent_in_the_window() -> None:
    sent = {"a": 10.0, "b": 20.0, "c": 99.0}
    arrived = {"a": 10.5, "b": 22.0, "c": 100.0, "unknown": 1.0}
    found = scorer_math.latencies(arrived, sent, (0, 50))
    assert sorted(found) == [0.5, 2.0]
    assert scorer_math.summary(found)["count"] == 2
    assert scorer_math.summary([])["p99_s"] is None


def test_lag_and_counters_are_read_from_their_text() -> None:
    table = (
        "GROUP  TOPIC  PARTITION  CURRENT-OFFSET  LOG-END-OFFSET  LAG\n"
        "flow-scorer raw.flows 0 5 8 3\n"
        "flow-scorer raw.flows 1 5 9 4\n"
        "correlator alerts.scored 0 - 2 -\n"
    )
    assert groups.parse_lag(table) == {"flow-scorer": 7}
    page = 'produced_total{topic="raw.flows"} 12.0\nproduced_total{topic="raw.logs"} 3.0\n'
    assert scorer_math.metric_total(page, "produced_total", topic="raw.flows") == 12


def test_the_feed_is_the_same_every_time() -> None:
    assert load_feed.shapes() == load_feed.shapes()
    assert len(load_feed.shapes()) == load_feed.SHAPES
    chosen = load_feed.zipf_choices(500)
    assert chosen == load_feed.zipf_choices(500)
    assert chosen.count(0) > chosen.count(load_feed.SHAPES - 1)


def test_run_measures() -> None:
    began = datetime(2026, 1, 1, tzinfo=UTC)

    def row(status: str, released: int | None, *, degraded: bool = False) -> dict[str, object]:
        return {
            "status": status,
            "degraded": degraded,
            "enqueued_at": began,
            "started_at": began + timedelta(seconds=2),
            "released_at": None if released is None else began + timedelta(seconds=released),
        }

    rows = [row("done", 30), row("cached", 90), row("degraded", 200, degraded=True)]
    rows.append(row("queued", None))
    found = load_math.measures(rows, began=began, window=(60, 120), feed_s=180)
    assert (found["investigated"], found["full"], found["cached"], found["degraded"]) == (
        3,
        1,
        1,
        1,
    )
    assert found["backlog_at_end"] == 1 and found["investigated_per_min_steady"] == 1
    assert found["queue_wait_p95_s"] == 2 and found["drain_after_feed_s"] == 20


def test_docker_memory_units() -> None:
    assert stats.to_mib("1GiB") == 1024
    assert stats.to_mib("512MiB") == 512


def test_other_projects_containers_are_not_named() -> None:
    rows = [{"name": n, "cpu_percent": 1.0, "mem_mib": 2.0}
            for n in ("zeta-db-1", "sentinelstream-redis-1", "alpha-web-1")]  # fmt: skip
    names = [r["name"] for r in stats.anonymise(rows)]
    assert names == ["other-project-2", "sentinelstream-redis-1", "other-project-1"]
