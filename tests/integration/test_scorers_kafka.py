"""Against `make up PROFILE=core`: the flow handler reads raw.flows and writes alerts.scored.

Stub models (tests/scorers/conftest.py), MODEL_SOURCE=dir, real Kafka and real Redis. Every event
id is new, so reruns do not collide, and the consumer group starts at the end of the topic.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
import redis
from scorers import flows
from scorers.dedupe import AlertDeduper
from scorers.registry import DirSource
from scorers.reloader import ModelHolder
from scorers.service import FlowHandler, Publisher
from sentinel_common.contracts import validator
from sentinel_common.kafka import offsets
from sentinel_common.kafka.consumer import BaseConsumer
from sentinel_common.kafka.producer import JsonProducer, make_producer

from tests.scorers.stubs import make_ae, make_clf, raw_flow

pytestmark = pytest.mark.integration

BOOTSTRAP = "localhost:9094"
ATTACK = {"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0}


def test_alerts_are_published_once_and_keyed_by_source_ip(tmp_path: Path) -> None:
    marker = f"it-{uuid.uuid4().hex[:12]}"
    clf, ae = make_clf(tmp_path / "clf"), make_ae(tmp_path / "ae")
    holder = ModelHolder(
        ["flow-clf", "flow-ae"],
        DirSource({"flow-clf": clf, "flow-ae": ae}),
        "production",
        lambda members: flows.load_models(members, "flow-clf", "flow-ae", 1),
        tmp_path / "cache",
        30.0,
        persist=False,
    )
    holder.start()
    client = redis.Redis(host="localhost", port=6379, socket_timeout=2)
    producer = JsonProducer(make_producer(BOOTSTRAP, f"{marker}-alerts", **{"linger.ms": 5}))
    handler = FlowHandler(holder, Publisher(producer, AlertDeduper(client, 120, "it"), "flow"), 32)

    first = raw_flow(source=marker, features=ATTACK, src_ip="10.9.0.1")
    second = raw_flow(source=marker, features=ATTACK, src_ip="10.9.0.2")
    messages = [first, second, first]  # the third is a redelivery of the first
    alerts_start = offsets.end_offsets(BOOTSTRAP, "alerts.scored")
    initial = offsets.start_group_at_end(BOOTSTRAP, marker, "raw.flows")
    raw_producer = make_producer(BOOTSTRAP, f"{marker}-raw")
    for message in messages:
        raw_producer.produce("raw.flows", key=marker.encode(), value=json.dumps(message).encode())
    assert raw_producer.flush(30) == 0
    targets = offsets.end_offsets(BOOTSTRAP, "raw.flows")

    consumer = BaseConsumer(
        topic="raw.flows",
        group_id=marker,
        contract="raw.flows",
        handle_batch=handler,
        bootstrap=BOOTSTRAP,
    )
    deadline = time.monotonic() + 60
    consumer.run(
        until=lambda: (
            time.monotonic() > deadline
            or all(
                consumer.committed.get(("raw.flows", p), initial[p]) >= end
                for p, end in targets.items()
            )
        )
    )

    mine: list[Any] = []
    for received in offsets.read_range(BOOTSTRAP, "alerts.scored", alerts_start):
        body = json.loads(received.value() or b"{}")
        # A running `app` profile scores these events too, with its own models; keep ours only.
        ours = body.get("model_version") == "flow-clf@v1"
        if ours and body.get("source_event_id") in {first["event_id"], second["event_id"]}:
            mine.append((received.key(), body))
    assert len(mine) == 2, "the redelivered event must not produce a second alert"
    assert {key for key, _ in mine} == {b"10.9.0.1", b"10.9.0.2"}
    for _, body in mine:
        validator("alerts.scored").validate(body)
        assert body["label"] == "PortScan"
