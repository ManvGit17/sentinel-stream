# ADR 0008: Consumer error handling

- Status: accepted
- Date: 2026-12-19

## Context

One bad message must neither stop a partition nor be lost, and a brief outage of a downstream
system must not fill the dead-letter topic.

## Decision

`sentinel_common.kafka.consumer.BaseConsumer`:

1. **Commit after processing** (at-least-once). Offsets are committed explicitly, only for
   finished batches.
2. **Not retryable:** bad JSON or a contract violation will fail every time. Straight to
   `<topic>.dlq`.
3. **Retryable:** a handler exception. The batch is retried up to 3 times with exponential backoff
   and full jitter.
4. **Batch, then isolate:** if the batch still fails, records are handled one by one, so only the
   poison record is dead-lettered.
5. **Flush before commit:** if the DLQ write is not confirmed, raise and do not commit; the group
   redelivers.
6. DLQ messages keep the key and value bytes and add `dlq.reason`, `dlq.error.class`,
   `dlq.error.message` (1,024 bytes at most), `dlq.original.topic/partition/offset`,
   `dlq.consumer.group`, `dlq.attempts` (handler calls that included the record) and
   `dlq.failed_at`.
7. **Cooperative-sticky** assignment, so a rebalance pauses only the partitions that move, and
   optional static membership through `KAFKA_GROUP_INSTANCE_ID` (used by the Kubernetes/KEDA deployment).

## Alternatives considered

- **Auto-commit:** can commit messages that were never processed.
- **Retry topics:** keep the partition moving during long retries, at the cost of ordering and
  more topics. Retries here are seconds long.
- **Exactly-once:** needs transactions and only covers Kafka-to-Kafka.

## Consequences

- Handlers must be idempotent: after a crash a batch is processed again.
- A downstream outage longer than the retries sends good messages to the DLQ. Services that can
  detect an outage should stop consuming instead.
- A handler that half-succeeds on a batch will see some records twice during isolation.
