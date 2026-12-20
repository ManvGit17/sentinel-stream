import random
from datetime import UTC, datetime, timedelta

from replayer.clock import JitterBuffer, Release, ReplayClock

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def test_gaps_are_preserved_and_divided_by_speed() -> None:
    window = datetime(2017, 7, 4, 12, tzinfo=UTC)
    clock = ReplayClock(window, T0, speed=30)
    assert clock.scheduled(window) == T0
    assert clock.scheduled(window + timedelta(seconds=90)) == T0 + timedelta(seconds=3)


def _run(fraction: float) -> list[Release[int]]:
    buffer: JitterBuffer[int] = JitterBuffer(fraction, timedelta(seconds=30), random.Random(7))  # noqa: S311
    return list(buffer.run((T0 + timedelta(milliseconds=i), i) for i in range(10_000)))


def test_jitter_delays_a_share_of_events_out_of_order() -> None:
    releases = _run(0.05)
    delayed = [r for r in releases if r.delayed]
    assert sorted(r.item for r in releases) == list(range(10_000))
    assert 400 <= len(delayed) <= 600
    latest_sent = -1
    for release in releases:
        if release.delayed:
            assert latest_sent > release.item  # a later-scheduled event went first
            assert release.release_at - release.scheduled <= timedelta(seconds=30)
            assert release.scheduled == T0 + timedelta(milliseconds=release.item)
        latest_sent = max(latest_sent, release.item)
    assert [r.release_at for r in releases] == sorted(r.release_at for r in releases)


def test_no_jitter_keeps_the_order() -> None:
    assert [r.item for r in _run(0.0)] == list(range(10_000))
