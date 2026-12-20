"""The replay loop: merge the sources by schedule, wait, cap the rate, validate, send."""

from __future__ import annotations

import heapq
import itertools
import logging
import random
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from prometheus_client import REGISTRY, Gauge
from sentinel_common.contracts import validator
from sentinel_common.kafka.producer import JsonProducer

from replayer.clock import JitterBuffer, ReplayClock
from replayer.envelope import flow_message, iso_utc, log_message
from replayer.ratelimit import TokenBucket
from replayer.sources.flows import FlowRecord
from replayer.sources.logs import LogRecord, ReadStats

log = logging.getLogger(__name__)

FLOWS_TOPIC = "raw.flows"
LOGS_TOPIC = "raw.logs"
ALWAYS_VALIDATE = 100
LAG_WARN_S = 1.0
LAG_WARN_EVERY_S = 10.0

LAG = Gauge("replayer_schedule_lag_seconds", "How far sending is behind the replay schedule")

type Event = FlowRecord | LogRecord


@dataclass(frozen=True)
class Stream:
    """One time-ordered source and the dataset time that maps to the start of the replay."""

    window_start: datetime
    records: Iterable[Event]


@dataclass(frozen=True)
class ReplayOptions:
    run_id: str
    duration: timedelta  # of dataset time
    speed: float = 60.0
    jitter: float = 0.0
    max_delay: timedelta = timedelta(seconds=30)
    seed: int = 7
    validate_sample: float = 0.01


def _scheduled(records: Iterator[Event], clock: ReplayClock) -> Iterator[tuple[datetime, Event]]:
    for record in records:
        yield clock.scheduled(record.orig_ts), record


def _wait_until(moment: datetime) -> None:
    while (remaining := moment.timestamp() - time.time()) > 0:
        time.sleep(min(remaining, 0.2))  # short naps keep Ctrl+C responsive


def replay(
    streams: Sequence[Stream],
    options: ReplayOptions,
    *,
    producer: JsonProducer | None,
    bucket: TokenBucket | None = None,
    stats: ReadStats | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """Replay every stream and return the run summary. With no producer this is a dry run."""
    # Read the first record of each source before starting the clock: opening a large file must
    # not count as falling behind.
    primed: list[tuple[datetime, Iterator[Event]]] = []
    for stream in streams:
        iterator = iter(stream.records)
        first = next(iterator, None)
        if first is not None:
            primed.append((stream.window_start, itertools.chain([first], iterator)))

    replay_start = now()
    scheduled = heapq.merge(
        *(
            _scheduled(records, ReplayClock(window_start, replay_start, options.speed))
            for window_start, records in primed
        ),
        key=lambda pair: pair[0],
    )
    rng = random.Random(options.seed)  # noqa: S311
    sample_rng = random.Random(options.seed + 1)  # noqa: S311
    buffer: JitterBuffer[Event] = JitterBuffer(options.jitter, options.max_delay, rng)

    produced: Counter[str] = Counter({FLOWS_TOPIC: 0, LOGS_TOPIC: 0})
    per_second: Counter[int] = Counter()
    delayed = validated = 0
    max_lag = 0.0
    warned_at = float("-inf")
    interrupted = False
    started = time.monotonic()
    try:
        for release in buffer.run(scheduled):
            if producer:
                _wait_until(release.release_at)
                if bucket:
                    bucket.acquire()
                lag = max(0.0, time.time() - release.release_at.timestamp())
                LAG.set(lag)
                max_lag = max(max_lag, lag)
                if lag > LAG_WARN_S and time.monotonic() - warned_at >= LAG_WARN_EVERY_S:
                    warned_at = time.monotonic()
                    log.warning("%.1f s behind schedule (speed too high or eps cap binding)", lag)

            record = release.item
            if isinstance(record, FlowRecord):
                topic = FLOWS_TOPIC
                message = flow_message(record, options.run_id, release.scheduled)
                key = message["flow_id"]
            else:
                topic = LOGS_TOPIC
                message = log_message(record, options.run_id, release.scheduled)
                key = message["log_key"]

            if produced[topic] < ALWAYS_VALIDATE or sample_rng.random() < options.validate_sample:
                validator(topic).validate(message)  # a replayer bug must not reach Kafka
                validated += 1
            if producer:
                producer.send(topic, key, message)
            produced[topic] += 1
            delayed += release.delayed
            per_second[int(release.release_at.timestamp())] += 1
    except KeyboardInterrupt:
        interrupted = True
        log.warning("interrupted, flushing")

    elapsed = time.monotonic() - started
    undelivered = producer.flush(30.0) if producer else 0
    total = sum(produced.values())
    replay_length = options.duration / options.speed
    return {
        "run_id": options.run_id,
        "dry_run": producer is None,
        "interrupted": interrupted,
        "replay_start": iso_utc(replay_start),
        "replay_end": iso_utc(replay_start + replay_length),
        "speed": options.speed,
        "max_delay_s": options.max_delay.total_seconds(),
        "produced": dict(produced),
        "delayed": delayed,
        "truncated_lines": stats.truncated if stats else 0,
        "skipped_lines": stats.skipped if stats else 0,
        "undelivered": undelivered,
        "produce_errors": int(
            sum(
                REGISTRY.get_sample_value("produce_errors_total", {"topic": topic}) or 0
                for topic in produced
            )
        ),
        "max_schedule_lag_s": round(max_lag, 3),
        "expected_eps": round(total / replay_length.total_seconds(), 1),
        "peak_scheduled_eps": max(per_second.values(), default=0),
        "achieved_eps": None if producer is None else round(total / max(elapsed, 1e-9), 1),
        "validated": validated,
    }
