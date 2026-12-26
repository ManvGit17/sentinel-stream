"""The live stream: two Kafka readers, LISTEN inv_events, batching and fan-out (docs/adr/0032).

It shows what is happening now: the readers start at the latest offset and commit nothing, and a
client that reconnects is not sent what it missed.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import socket
import threading
from collections import Counter, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from confluent_kafka import Consumer
from psycopg import AsyncConnection
from sentinel_common.kafka.config import connection_config

from gateway import metrics

log = logging.getLogger("gateway.stream")

QUEUE_SIZE = 100
BATCH_S = 0.5
LATEST_ALERTS = 20
CHANNEL = "inv_events"
EVENT_TYPES = ("incident_status", "report", "proposal", "decision", "followup")
ALERT_FIELDS = ("event_id", "ts", "kind", "label", "score", "src_ip", "dst_ip", "host")


@dataclass(frozen=True)
class Event:
    id: int
    type: str
    data: dict[str, Any]


class Subscriber:
    """One client's bounded queue. When it is full the oldest event is dropped and counted."""

    def __init__(self, size: int) -> None:
        self._events: deque[Event] = deque()
        self._size = size
        self._dropped = 0
        self._wake = asyncio.Event()
        self._closed = False

    def put(self, event: Event) -> None:
        if len(self._events) >= self._size:
            self._events.popleft()
            self._dropped += 1
            metrics.EVENTS_DROPPED.inc()
        self._events.append(event)
        self._wake.set()

    def close(self) -> None:
        self._closed = True
        self._wake.set()

    async def next(self) -> Event | None:
        """The next event; a `lag` event first if some were dropped; None once closed."""
        while True:
            if self._dropped:
                dropped, self._dropped = self._dropped, 0
                return Event(self._events[0].id if self._events else 0, "lag", {"dropped": dropped})
            if self._events:
                return self._events.popleft()
            if self._closed:
                return None
            self._wake.clear()
            await self._wake.wait()


class Broadcaster:
    def __init__(self, size: int = QUEUE_SIZE) -> None:
        self._size = size
        self._clients: set[Subscriber] = set()
        self._ids = itertools.count(1)

    @contextlib.contextmanager
    def subscribe(self) -> Iterator[Subscriber]:
        client = Subscriber(self._size)
        self._clients.add(client)
        metrics.SSE_CLIENTS.set(len(self._clients))
        try:
            yield client
        finally:
            self._clients.discard(client)
            metrics.SSE_CLIENTS.set(len(self._clients))

    def publish(self, type_: str, data: dict[str, Any]) -> None:
        """Call on the event loop only."""
        event = Event(next(self._ids), type_, data)
        for client in self._clients:
            client.put(event)
            metrics.EVENTS_SENT.labels(type_).inc()

    def close(self) -> None:
        for client in self._clients:
            client.close()


class AlertBatcher:
    """Alerts arrive far faster than a browser should redraw: one summary per interval."""

    def __init__(self) -> None:
        self._count = 0
        self._labels: Counter[str] = Counter()
        self._latest: deque[dict[str, Any]] = deque(maxlen=LATEST_ALERTS)

    def add(self, alert: dict[str, Any]) -> None:
        self._count += 1
        self._labels[str(alert.get("label"))] += 1
        self._latest.append({name: alert.get(name) for name in ALERT_FIELDS})

    def take(self) -> dict[str, Any]:
        batch = {
            "count_since_last": self._count,
            "by_label": dict(sorted(self._labels.items())),
            "latest": list(reversed(self._latest)),  # newest first
        }
        self._count = 0
        self._labels.clear()
        self._latest.clear()
        return batch


def incident_summary(payload: dict[str, Any]) -> dict[str, Any]:
    key = payload.get("correlation_key", {})
    return {
        "incident_id": payload.get("incident_id"),
        "revision": payload.get("revision", 1),
        "severity": payload.get("severity"),
        "key_type": key.get("type"),
        "key_value": key.get("value"),
        "last_seen": payload.get("last_seen"),
        "alert_count": payload.get("alert_count"),
        "techniques": payload.get("techniques", []),
    }


class KafkaReader:
    """One topic in a background thread; every message is handed to the event loop."""

    def __init__(
        self, bootstrap: str, topic: str, handle: Callable[[dict[str, Any]], None]
    ) -> None:
        self.topic = topic
        self._bootstrap = bootstrap
        self._handle = handle
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        consumer = Consumer(
            {
                **connection_config(self._bootstrap),
                "group.id": f"gateway-{socket.gethostname()}",
                "auto.offset.reset": "latest",
                "enable.auto.commit": False,
                "allow.auto.create.topics": False,
            }
        )
        consumer.subscribe([self.topic])
        self._thread = threading.Thread(
            target=self._run, args=(consumer, loop), name=f"read-{self.topic}", daemon=True
        )
        self._thread.start()

    def _run(self, consumer: Consumer, loop: asyncio.AbstractEventLoop) -> None:
        try:
            while not self._stop.is_set():
                message = consumer.poll(0.2)
                if message is None:
                    continue
                if message.error():
                    log.warning("kafka %s: %s", self.topic, message.error())
                    continue
                try:
                    value = json.loads(message.value() or b"")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if isinstance(value, dict):
                    loop.call_soon_threadsafe(self._handle, value)
        except Exception:
            log.exception("reader of %s stopped", self.topic)
        finally:
            consumer.close()

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)


class Live:
    """Everything that feeds the broadcaster, started and stopped with the app."""

    def __init__(self, broadcaster: Broadcaster, bootstrap: str, postgres_dsn: str) -> None:
        self.broadcaster = broadcaster
        self._dsn = postgres_dsn
        self._batcher = AlertBatcher()
        self._readers = [
            KafkaReader(bootstrap, "alerts.scored", self._batcher.add),
            KafkaReader(bootstrap, "incidents.open", self._incident),
        ]
        self._tasks: list[asyncio.Task[None]] = []

    def _incident(self, payload: dict[str, Any]) -> None:
        self.broadcaster.publish("incident", incident_summary(payload))

    def notification(self, text: str) -> None:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return
        if isinstance(payload, dict) and payload.get("type") in EVENT_TYPES:
            self.broadcaster.publish(
                payload["type"], {k: v for k, v in payload.items() if k != "type"}
            )

    async def _batches(self) -> None:
        while True:
            await asyncio.sleep(BATCH_S)
            self.broadcaster.publish("alerts", self._batcher.take())

    async def _listen(self) -> None:
        while True:
            try:
                async with await AsyncConnection.connect(self._dsn, autocommit=True) as conn:
                    await conn.execute("LISTEN inv_events")
                    async for notify in conn.notifies():
                        self.notification(notify.payload)
            except Exception as error:
                log.warning("LISTEN failed, retrying: %s", type(error).__name__)
            await asyncio.sleep(2)

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        for reader in self._readers:
            reader.start(loop)
        self._tasks = [asyncio.create_task(self._batches()), asyncio.create_task(self._listen())]

    def alive(self) -> bool:
        return all(reader.alive() for reader in self._readers) and not any(
            task.done() for task in self._tasks
        )

    async def stop(self) -> None:
        self.broadcaster.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for reader in self._readers:
            await asyncio.to_thread(reader.stop)
