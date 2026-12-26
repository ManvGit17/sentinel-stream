"""Batching, the bounded client queues and the event stream itself."""

from __future__ import annotations

import asyncio
import threading
import time

from gateway.stream import AlertBatcher, Broadcaster, Live, Subscriber

from tests.gateway import fakes


def alert(i: int, label: str = "PortScan") -> dict[str, object]:
    return {"event_id": str(i), "label": label, "score": 0.9, "secret": "not forwarded"}


def test_a_batch_counts_by_label_and_keeps_the_newest_twenty() -> None:
    batcher = AlertBatcher()
    for i in range(25):
        batcher.add(alert(i, "PortScan" if i % 5 else "SSH-Patator"))
    batch = batcher.take()
    assert batch["count_since_last"] == 25
    assert batch["by_label"] == {"PortScan": 20, "SSH-Patator": 5}
    assert [a["event_id"] for a in batch["latest"]][:2] == ["24", "23"]
    assert len(batch["latest"]) == 20 and "secret" not in batch["latest"][0]
    assert batcher.take() == {"count_since_last": 0, "by_label": {}, "latest": []}


def test_a_full_queue_drops_the_oldest_and_says_how_many() -> None:
    async def run() -> None:
        broadcaster = Broadcaster(size=3)
        with broadcaster.subscribe() as client:
            for i in range(5):
                broadcaster.publish("incident", {"n": i})
            first = await client.next()
            assert first and first.type == "lag" and first.data == {"dropped": 2}
            rest = [await client.next() for _ in range(3)]
            assert [e.data["n"] for e in rest if e] == [2, 3, 4]
            client.close()
            assert await client.next() is None

    asyncio.run(run())


def test_a_subscriber_waits_until_something_arrives() -> None:
    async def run() -> None:
        client = Subscriber(3)
        waiting = asyncio.create_task(client.next())
        await asyncio.sleep(0)
        assert not waiting.done()
        client.close()
        assert await waiting is None

    asyncio.run(run())


def test_notifications_of_known_types_are_published_without_the_type() -> None:
    async def run() -> None:
        broadcaster = Broadcaster()
        live = Live(broadcaster, "localhost:1", "")
        with broadcaster.subscribe() as client:
            live.notification('{"type":"decision","incident_id":"x","revision":1}')
            live.notification('{"type":"something-else"}')
            live.notification("not json")
            client.close()
            event = await client.next()
            assert event and event.type == "decision" and "type" not in event.data
            assert await client.next() is None

    asyncio.run(run())


def test_the_stream_sends_named_numbered_events() -> None:
    app = fakes.build()
    with app.client:  # one event loop for the whole test
        app.login()

        def produce() -> None:
            while not app.broadcaster._clients:
                time.sleep(0.01)
            assert app.client.portal
            app.client.portal.call(app.broadcaster.publish, "incident", {"incident_id": "a"})
            app.client.portal.call(app.broadcaster.publish, "report", {"incident_id": "a"})
            app.client.portal.call(app.broadcaster.close)

        thread = threading.Thread(target=produce)
        thread.start()
        response = app.client.get("/stream")
        thread.join(timeout=10)
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "event: incident\n" in response.text and "event: report\n" in response.text
    assert 'data: {"incident_id": "a"}' in response.text and "id: 1" in response.text
