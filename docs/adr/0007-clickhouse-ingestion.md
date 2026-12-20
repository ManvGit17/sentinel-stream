# ADR 0007: ClickHouse consumes Kafka itself

- Status: accepted
- Date: 2026-12-19

## Context

Events and alerts must be queryable. The options were a Python sink service or ClickHouse's Kafka
table engine.

## Decision

- Per topic: a Kafka engine table (the consumer), a `ReplacingMergeTree` table (the storage) and a
  materialized view between them.
- `kafka_handle_error_mode='stream'`: a message that cannot be parsed goes to
  `sentinel.kafka_errors` through a second view, instead of blocking the partition.
- `auto_offset_reset=earliest` (`config.d/kafka.xml`): a new group would otherwise skip everything
  produced before it first subscribed.
- `alerts_scored` sorts by `coalesce(src_ip, host, '')`, because ClickHouse rejects a nullable
  sorting key.

## Consequences

- One service fewer to run and write.
- Delivery is at-least-once, and `ReplacingMergeTree` removes duplicates **only at merge time**.
  Exact counts use `uniqExact(event_id)` or `FINAL`.
- ClickHouse is its **own consumer group**. It sees the same poison messages as the Python
  consumers: a non-JSON message is in both `raw.flows.dlq` and `kafka_errors`. That is expected.
- ClickHouse does **not enforce the contracts**. A valid JSON message with missing fields (the
  contract-violating demo message) is stored with default values: zero UUID, 1970 `ts`. Queries
  should filter on `ts`; such a row also expires at once under the 7-day TTL when parts merge.
- Rows become visible some seconds after they are produced, because the engine flushes in blocks.
  `eval/ingest/report.md` records what one run saw.

## Alternatives considered

- **A Python sink on `BaseConsumer`:** validates the contract and reuses the DLQ, but adds a
  container, memory and a second place to get batching right.
- **Kafka Connect:** a JVM too many for a 6 GB VM.
