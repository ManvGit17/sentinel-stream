"""Admission control (docs/adr/0028): what runs next, how many at once, and on what budget.

The queue is a Redis sorted set; a member's score is its arrival time minus a head start for its
severity, and the lowest score runs first. So a critical incident passes an hour of older low
ones, and whatever waits long enough wins in the end.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from investigator.assets import address_class

HEAD_START_S = {"critical": 3600, "high": 1200, "medium": 300, "low": 0}
SEVERITY_ORDER = ("low", "medium", "high", "critical")
QUEUE_KEY = "inv:queue"
BUDGET_KEY = "inv:budget:{hour}"
BUDGET_TTL_S = 7200
CACHE_TTL_S = 86400
LOGGED_MEMBERS = 3


def score(enqueued_at: datetime, severity: str) -> float:
    return enqueued_at.timestamp() - HEAD_START_S[severity]


def fingerprint(payload: dict[str, Any]) -> str:
    """Incidents with the same fingerprint get the same report (within the cache's life)."""
    key = payload["correlation_key"]
    shape = {
        "labels": sorted(payload["counts_by_label"]),
        "techniques": sorted(payload.get("techniques", [])),
        "key_type": key["type"],
        "severity": payload["severity"],
        "entity_class": address_class(key["value"]),
    }
    text = json.dumps(shape, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


class Queue:
    """The Redis side of admission: queue, hourly spend and verdict cache."""

    def __init__(self, redis: Any, *, verdict_cache: bool = True, cache_prefix: str = "") -> None:
        self._redis = redis
        # Off for the scripted backend unless asked: its text must never be served as a model's
        # (ADR 0035). With it on, the entries live under their own prefix.
        self._verdict_cache = verdict_cache
        self._cache_key = f"inv:cache:{cache_prefix}{{fingerprint}}"

    def put(self, incident_id: str, enqueued_at: datetime, severity: str) -> None:
        self._redis.zadd(QUEUE_KEY, {incident_id: score(enqueued_at, severity)})

    def top(self, count: int = LOGGED_MEMBERS) -> list[tuple[str, float]]:
        members = self._redis.zrange(QUEUE_KEY, 0, count - 1, withscores=True)
        return [(m.decode() if isinstance(m, bytes) else str(m), float(s)) for m, s in members]

    def remove(self, incident_id: str) -> None:
        self._redis.zrem(QUEUE_KEY, incident_id)

    def depth(self) -> int:
        return int(self._redis.zcard(QUEUE_KEY))

    @staticmethod
    def _hour(now: datetime) -> str:
        return BUDGET_KEY.format(hour=now.astimezone(UTC).strftime("%Y%m%d%H"))

    def add_spend(self, usd: float, now: datetime) -> float:
        key = self._hour(now)
        total = float(self._redis.incrbyfloat(key, usd))
        self._redis.expire(key, BUDGET_TTL_S)
        return total

    def spent(self, now: datetime) -> float:
        return float(self._redis.get(self._hour(now)) or 0.0)

    def cache_get(self, key: str) -> str | None:
        if not self._verdict_cache:
            return None
        value = self._redis.get(self._cache_key.format(fingerprint=key))
        if value is None:
            return None
        return value.decode() if isinstance(value, bytes) else str(value)

    def cache_set(self, key: str, report_ref: str) -> None:
        if not self._verdict_cache:
            return
        self._redis.set(self._cache_key.format(fingerprint=key), report_ref, ex=CACHE_TTL_S)


@dataclass(frozen=True)
class IncidentRow:
    incident_id: str
    revision: int
    status: str
    payload: dict[str, Any]
    fingerprint: str
    enqueued_at: datetime
    has_report: bool = False


class IncidentRepo(Protocol):
    def revisions(self, incident_id: str) -> list[IncidentRow]: ...
    def insert_queued(self, row: IncidentRow) -> None: ...
    def replace_queued(self, old_revision: int, row: IncidentRow) -> None: ...


def worth_rerunning(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """A later revision of a reported incident is worked again only if it got worse or different."""
    rank = SEVERITY_ORDER.index
    return rank(new["severity"]) > rank(old["severity"]) or set(new.get("techniques", [])) != set(
        old.get("techniques", [])
    )


def intake(repo: IncidentRepo, queue: Queue, payload: dict[str, Any], now: datetime) -> str:
    """Record one incidents.open message. Safe to repeat.

    Returns enqueued, replaced, duplicate or revision_ignored.
    """
    incident_id = payload["incident_id"]
    revision = int(payload.get("revision", 1))
    rows = sorted(repo.revisions(incident_id), key=lambda r: r.revision)
    latest = rows[-1] if rows else None
    if latest and revision <= latest.revision:
        if revision == latest.revision and latest.status == "queued":
            queue.put(incident_id, latest.enqueued_at, latest.payload["severity"])
        return "duplicate"
    row = IncidentRow(incident_id, revision, "queued", payload, fingerprint(payload), now)
    if latest and latest.status == "queued":
        row = IncidentRow(
            incident_id, revision, "queued", payload, row.fingerprint, latest.enqueued_at
        )
        repo.replace_queued(latest.revision, row)
        queue.put(incident_id, row.enqueued_at, payload["severity"])
        return "replaced"
    reported = [r for r in rows if r.has_report]
    if reported and not worth_rerunning(reported[-1].payload, payload):
        return "revision_ignored"
    repo.insert_queued(row)
    queue.put(incident_id, now, payload["severity"])
    return "enqueued"


@dataclass(frozen=True)
class Start:
    row: IncidentRow
    mode: str  # full, degraded, cached
    cached_from: str | None
    top: list[tuple[str, float]]
    queued: int
    active_before: int
    spent_usd: float = field(default=0.0)


class Scheduler:
    def __init__(
        self, repo: IncidentRepo, queue: Queue, *, max_active: int, budget_usd_per_hour: float
    ) -> None:
        self._repo = repo
        self._queue = queue
        self.max_active = max_active
        self.budget = budget_usd_per_hour

    def next(self, active: int, now: datetime) -> Start | None:
        """Take the next incident off the queue, or None if the cap is reached or it is empty."""
        while active < self.max_active:
            top = self._queue.top()
            if not top:
                return None
            incident_id = top[0][0]
            queued = self._queue.depth()
            rows = [r for r in self._repo.revisions(incident_id) if r.status == "queued"]
            self._queue.remove(incident_id)
            if not rows:
                continue  # an entry without a queued row: already taken
            row = max(rows, key=lambda r: r.revision)
            spent = self._queue.spent(now)
            # A cached verdict costs nothing, so the cache is consulted before the budget.
            cached = self._queue.cache_get(row.fingerprint)
            over = "degraded" if spent >= self.budget else "full"
            mode = "cached" if cached else over
            return Start(row, mode, cached, top, queued, active, spent)
        return None
