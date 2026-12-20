from datetime import UTC, datetime

from replayer.envelope import event_id, iso_utc


def test_event_ids_are_stable_per_run_and_differ_between_runs() -> None:
    assert event_id("run-a", "BGL", 1) == event_id("run-a", "BGL", 1)
    assert event_id("run-a", "BGL", 1) != event_id("run-b", "BGL", 1)
    assert event_id("run-a", "BGL", 1) != event_id("run-a", "BGL", 2)


def test_ts_has_milliseconds_and_ends_in_z() -> None:
    moment = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)
    assert iso_utc(moment) == "2026-01-02T03:04:05.678Z"
