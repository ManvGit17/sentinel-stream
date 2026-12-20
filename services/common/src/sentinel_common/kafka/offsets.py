"""Offset helpers for the DLQ demo and the integration test."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from confluent_kafka import Consumer, Message, TopicPartition
from confluent_kafka.admin import AdminClient

from sentinel_common.kafka.config import connection_config


def _client(bootstrap: str, group_id: str) -> Consumer:
    return Consumer(
        {**connection_config(bootstrap), "group.id": group_id, "enable.auto.commit": False}
    )


def end_offsets(bootstrap: str, topic: str) -> dict[int, int]:
    """Partition -> high watermark (the offset the next message will get)."""
    client = _client(bootstrap, "offset-reader")
    try:
        metadata = client.list_topics(topic, timeout=10)
        return {
            p: client.get_watermark_offsets(TopicPartition(topic, p), timeout=10)[1]
            for p in metadata.topics[topic].partitions
        }
    finally:
        client.close()


def start_group_at_end(bootstrap: str, group_id: str, topic: str) -> dict[int, int]:
    """Commit the current end offsets for a new group, so it reads only what comes next."""
    ends = end_offsets(bootstrap, topic)
    client = _client(bootstrap, group_id)
    try:
        client.commit(
            offsets=[TopicPartition(topic, p, o) for p, o in ends.items()], asynchronous=False
        )
    finally:
        client.close()
    return ends


def read_range(
    bootstrap: str, topic: str, start: dict[int, int], timeout_s: float = 20.0
) -> list[Message]:
    """Every message from `start` up to the end offsets at call time."""
    ends = end_offsets(bootstrap, topic)
    wanted: Any = {p: o for p, o in ends.items() if o > start.get(p, 0)}
    if not wanted:
        return []
    client = _client(bootstrap, "offset-reader")
    messages: list[Message] = []
    try:
        client.assign([TopicPartition(topic, p, start.get(p, 0)) for p in wanted])
        remaining = dict(wanted)
        idle = 0.0
        while remaining and idle < timeout_s:
            message = client.poll(0.5)
            if message is None or message.error():
                idle += 0.5
                continue
            messages.append(message)
            partition, offset = message.partition(), message.offset()
            if partition is not None and offset is not None and offset + 1 >= ends[partition]:
                remaining.pop(partition, None)
    finally:
        client.close()
    return messages


def offsets_for_time(bootstrap: str, topic: str, since: datetime) -> dict[int, int]:
    """Partition -> first offset written at or after `since` (the end offset if there is none)."""
    ends = end_offsets(bootstrap, topic)
    client = _client(bootstrap, "offset-reader")
    try:
        millis = int(since.timestamp() * 1000)
        found = client.offsets_for_times(
            [TopicPartition(topic, p, millis) for p in ends], timeout=10
        )
        return {tp.partition: tp.offset if tp.offset >= 0 else ends[tp.partition] for tp in found}
    finally:
        client.close()


def delete_group(bootstrap: str, group_id: str) -> None:
    """Remove a throwaway group, so it does not sit in Kafka UI with ever-growing lag."""
    admin = AdminClient({**connection_config(bootstrap)})
    admin.delete_consumer_groups([group_id], request_timeout=10)[group_id].result()
