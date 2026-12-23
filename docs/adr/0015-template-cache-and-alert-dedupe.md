# ADR 0015: Template cache and alert dedupe

- Status: accepted
- Date: 2026-12-21

## Context

BGL lines repeat a small number of templates millions of times, so most lines do not need the
model. Delivery is at least once (ADR 0008), so a redelivered batch must not turn into duplicate
alerts that downstream components count twice.

## Decision

**Template cache.**
- The line is normalised with `sentinel_common.logmask.normalize`, the function training used,
  hashed with blake2b (16 bytes), and looked up in an in-process LRU (50,000 entries). The value is
  the model's `p_anomaly`.
- Only the unique misses of a micro-batch are tokenized and sent to ONNX, in one call.
- The cache belongs to one model version: a new model starts with an empty one.
- `LOG_CACHE=off` disables it (benchmark, debugging); lines are still deduplicated within a batch.
- **Not a shared Redis cache.** It would cost a network round trip per batch. Logs are keyed by
  `hash(host, line)`, so each replica sees its share of the templates: the per-replica hit rate
  falls as replicas are added. A shared cache is the next step if that hurts.

**Alert dedupe.**
- Redis keys `dedupe:alert:<alert event_id>` with a TTL (default 3600 s). Exactly two pipelined
  round trips per micro-batch that has alerts (check, then mark), none for a batch without alerts,
  never one call per event and never for raw events.
- **Check before publish, mark after the flush.** A crash between the flush and the mark
  republishes the same alert ids after redelivery, which is harmless. The reverse order (mark, then
  publish) could lose an alert if the process died after marking.
- **Fail open.** If Redis is unreachable (socket timeout 0.5 s), everything is published,
  `dedupe_unavailable_total` is incremented and a warning is logged at most once a minute.
- Raw events are made idempotent at the sink instead: ClickHouse `ReplacingMergeTree` on `event_id`.

## Alternatives considered

- **Exactly-once Kafka transactions:** cover Kafka to Kafka only, and add latency.
- **A Redis call per event:** one round trip per event is the cost this design avoids.
- **Fail closed when Redis is down:** a Redis outage would stop alerting; duplicates are cheaper
  than silence.
- **Cache keyed by the raw line:** the lines differ in timestamps and node ids, so almost nothing hits.

## Consequences

- Duplicate alerts can still occur (a Redis outage, or a crash between flush and mark); they carry
  the same `event_id`, so ClickHouse collapses them on merge.
- Cache effectiveness is a measurement, not a promise: `eval/scoring/report.md` and `bench.md`
  record the hit rate and the speed-up with the cache on and off.
