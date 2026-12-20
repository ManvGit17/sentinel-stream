"""A token bucket: the events-per-second ceiling."""

from __future__ import annotations

import time
from collections.abc import Callable


class TokenBucket:
    def __init__(
        self,
        rate: float,
        burst: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate <= 0 or burst < 1:
            raise ValueError("rate must be positive and burst at least 1")
        self.rate = rate
        self.burst = burst
        self._clock = clock
        self._sleep = sleep
        self._tokens = float(burst)
        self._updated = clock()

    def acquire(self) -> None:
        """Take one token, blocking until one is available."""
        while True:
            now = self._clock()
            self._tokens = min(self.burst, self._tokens + (now - self._updated) * self.rate)
            self._updated = now
            # The tolerance stops float error from asking for another near-zero sleep.
            if self._tokens >= 1 - 1e-9:
                self._tokens -= 1
                return
            self._sleep((1 - self._tokens) / self.rate)
