# ADR 0005: Producer settings

- Status: accepted
- Date: 2026-12-19

## Context

Every Python service produces to Kafka through `sentinel_common.kafka.producer`. The defaults
should lose nothing, not duplicate on retry, and place a key on the same partition as the Java
correlator would.

## Decision

`acks=all`, `enable.idempotence=true`, `compression.type=lz4`, `linger.ms=20`,
`batch.size=262144`, `queue.buffering.max.messages=200000`, `partitioner=murmur2_random`,
`client.id=<service>`.

- **Idempotence with `acks=all`:** producer retries do not create duplicates, and an acknowledged
  message survives a leader change. With one broker there is one replica, so `acks=all` behaves
  exactly like `acks=1` here; the setting is for correctness on a real cluster.
- **`murmur2_random`:** librdkafka's default partitioner (`consistent_random`, CRC32) places keys
  differently from the Java client. With murmur2 everywhere, co-partitioning holds whether Python
  or Java produced the message.
- **lz4 and `linger.ms=20`:** repetitive JSON compresses well at low CPU cost, and a short wait
  builds larger batches.

A full local queue raises `BufferError`; `JsonProducer` polls and retries, which is backpressure.

On a `localhost` bootstrap, clients also set `broker.address.family=v4`: Compose binds ports to
`127.0.0.1`, and librdkafka otherwise tries `::1` first and stalls or times out.

## Alternatives considered

- **Transactions (exactly-once).** Needed for consume-transform-produce atomicity, which the
  replayer does not do. Revisit for the correlator.
- **zstd.** Smaller, more CPU. lz4 is enough on one laptop.

## Consequences

- Duplicates can still happen if the replayer restarts; stable event ids handle that (ADR 0006).
- `linger.ms` adds up to 20 ms of latency per message.
