"""Alert dedupe in Redis, in batches, failing open (ADR 0015).

Raw events are not deduplicated here (the sink is idempotent). One pipelined round trip checks a
whole batch and one marks it. If Redis is slow or down, everything is published: a duplicate alert
is harmless (same event_id), a lost one is not.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from typing import Any

from scorers import metrics

log = logging.getLogger(__name__)

PREFIX = "dedupe:alert:"
WARN_EVERY_S = 60.0


class AlertDeduper:
    def __init__(self, client: Any, ttl_s: int, scorer: str) -> None:
        self._client = client
        self._ttl = ttl_s
        self._scorer = scorer
        self._last_warning = float("-inf")

    def _failed(self, exc: Exception) -> None:
        metrics.DEDUPE_UNAVAILABLE.labels(self._scorer).inc()
        now = time.monotonic()
        if now - self._last_warning >= WARN_EVERY_S:
            self._last_warning = now
            log.warning("redis unavailable, publishing without dedupe: %s", exc)

    def filter_new(self, event_ids: Sequence[str]) -> list[bool]:
        """For each id: True if it should be published (not seen before)."""
        unique = list(dict.fromkeys(event_ids))
        if not unique:
            return []
        try:
            pipe = self._client.pipeline(transaction=False)
            for event_id in unique:
                pipe.exists(PREFIX + event_id)
            seen = dict(zip(unique, pipe.execute(), strict=True))
        except Exception as exc:  # redis.RedisError, OSError, TimeoutError: all mean "fail open"
            self._failed(exc)
            seen = {}
        # The first sight of an id in this batch passes, later ones in the same batch do not.
        fresh: list[bool] = []
        emitted: set[str] = set()
        for event_id in event_ids:
            new = not seen.get(event_id) and event_id not in emitted
            emitted.add(event_id)
            fresh.append(new)
        suppressed = fresh.count(False)
        if suppressed:
            metrics.DEDUPE_SUPPRESSED.labels(self._scorer).inc(suppressed)
        return fresh

    def mark(self, event_ids: Sequence[str]) -> None:
        if not event_ids:
            return
        try:
            pipe = self._client.pipeline(transaction=False)
            for event_id in event_ids:
                pipe.set(PREFIX + event_id, 1, ex=self._ttl)
            pipe.execute()
        except Exception as exc:
            self._failed(exc)


class NoDedupe:
    """Used when dedupe is turned off (the benchmark)."""

    def filter_new(self, event_ids: Sequence[str]) -> list[bool]:
        return [True] * len(event_ids)

    def mark(self, event_ids: Sequence[str]) -> None:
        return None
