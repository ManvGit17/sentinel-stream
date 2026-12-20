import pytest
from replayer.ratelimit import TokenBucket


def test_rate_is_enforced_after_the_burst() -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    bucket = TokenBucket(50, 10, clock=lambda: now[0], sleep=sleep)
    for _ in range(100):
        bucket.acquire()
    assert now[0] == pytest.approx(1.8, abs=0.01)


def test_bad_settings_are_rejected() -> None:
    with pytest.raises(ValueError):
        TokenBucket(0, 1)
