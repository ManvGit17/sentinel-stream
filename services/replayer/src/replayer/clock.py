"""The replay clock and the jitter buffer (ADR 0006)."""

from __future__ import annotations

import heapq
import random
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class ReplayClock:
    """Maps dataset time to replay time: gaps are kept, divided by `speed`."""

    window_start: datetime
    replay_start: datetime
    speed: float

    def scheduled(self, orig_ts: datetime) -> datetime:
        return self.replay_start + (orig_ts - self.window_start) / self.speed


@dataclass(frozen=True)
class Release[T]:
    release_at: datetime  # when to send
    scheduled: datetime  # the message's ts, even when it is sent late
    item: T
    delayed: bool


class JitterBuffer[T]:
    """Hold a chosen share of events back for U(0, max_delay), so they arrive late."""

    def __init__(self, fraction: float, max_delay: timedelta, rng: random.Random) -> None:
        self.fraction = fraction
        self.max_delay = max_delay
        self._rng = rng
        self._held: list[tuple[datetime, int, Release[T]]] = []
        self._sequence = 0

    def run(self, events: Iterable[tuple[datetime, T]]) -> Iterator[Release[T]]:
        """Take (scheduled, item) pairs in schedule order; yield them in send order."""
        for scheduled, item in events:
            yield from self._due(scheduled)
            if self.fraction > 0 and self._rng.random() < self.fraction:
                release_at = scheduled + self.max_delay * self._rng.random()
                held = Release(release_at, scheduled, item, delayed=True)
                heapq.heappush(self._held, (release_at, self._sequence, held))
                self._sequence += 1
            else:
                yield Release(scheduled, scheduled, item, delayed=False)
        yield from self._due(None)

    def _due(self, now: datetime | None) -> Iterator[Release[T]]:
        while self._held and (now is None or self._held[0][0] <= now):
            yield heapq.heappop(self._held)[2]
