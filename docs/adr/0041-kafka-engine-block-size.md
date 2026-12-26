# ADR 0041: Small blocks for the raw.flows consumer in ClickHouse

- Status: accepted
- Date: 2026-12-25

## Context

The `clickhouse-raw-flows` consumer (ADR 0007) stopped making progress once a backlog had built
up: every poll failed with code 241 (memory limit) while inserting into `raw_flows`, and a restart
did not help. A Kafka engine table builds blocks of up to `max_insert_block_size` rows, about a
million by default. A flow row carries about 80 features in a map, so a block built from a backlog
did not fit under the server's 900 MB cap. While it retried, it also held memory that other
inserts and queries needed.

## Decision

- `raw_flows_queue` sets `kafka_max_block_size = 16384` and `kafka_poll_max_batch_size = 4096`.
  The memory limits stay as they are.
- The Kafka engine does not support `ALTER ... MODIFY SETTING`, so migration 008 drops the table
  and its two views and creates them again. The consumer group keeps its offsets in Kafka.
- Dropping has no `IF NOT EXISTS` form. A migration may now carry one `-- only-if:` query, and
  `make ch-migrate` runs the file only while it returns more than zero.

## Alternatives considered

- **Raise the memory limits**: the block still grows with the backlog, and the Docker VM has 6 GB.
- **A shorter flush interval** (`stream_flush_interval_ms`): bounds a block by time, not by size.
- **A server or profile setting for `max_insert_block_size`**: would change every insert.
- **A table under a new name**: `001` would create the old one again on each `make ch-migrate`.

## Consequences

- A backlog drains as many small inserts, so there are more parts for ClickHouse to merge.
- A later change to these settings needs a new guarded migration.
- The other three queues keep the default. Their rows are much smaller and no stall was seen on
  them; a very large backlog on `raw.logs` has not been tried.
