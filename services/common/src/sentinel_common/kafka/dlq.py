"""Dead-letter headers: why a message was set aside and where it came from."""

from __future__ import annotations

from datetime import UTC, datetime

REASON = "dlq.reason"
ERROR_CLASS = "dlq.error.class"
ERROR_MESSAGE = "dlq.error.message"
ORIGINAL_TOPIC = "dlq.original.topic"
ORIGINAL_PARTITION = "dlq.original.partition"
ORIGINAL_OFFSET = "dlq.original.offset"
CONSUMER_GROUP = "dlq.consumer.group"
ATTEMPTS = "dlq.attempts"
FAILED_AT = "dlq.failed_at"

DECODE_ERROR = "decode_error"
CONTRACT_VIOLATION = "contract_violation"
HANDLER_ERROR = "handler_error"

MAX_MESSAGE_BYTES = 1024


def truncate_utf8(text: str, limit: int) -> bytes:
    """At most `limit` bytes of UTF-8, never cutting a character in half."""
    encoded = text.encode("utf-8", "replace")[:limit]
    return encoded.decode("utf-8", "ignore").encode("utf-8")


def dlq_headers(
    *,
    reason: str,
    error_class: str,
    error_message: str,
    topic: str,
    partition: int,
    offset: int,
    group_id: str,
    attempts: int,
) -> list[tuple[str, bytes]]:
    failed_at = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return [
        (REASON, reason.encode()),
        (ERROR_CLASS, error_class.encode()),
        (ERROR_MESSAGE, truncate_utf8(error_message, MAX_MESSAGE_BYTES)),
        (ORIGINAL_TOPIC, topic.encode()),
        (ORIGINAL_PARTITION, str(partition).encode()),
        (ORIGINAL_OFFSET, str(offset).encode()),
        (CONSUMER_GROUP, group_id.encode()),
        (ATTEMPTS, str(attempts).encode()),
        (FAILED_AT, failed_at.encode()),
    ]
