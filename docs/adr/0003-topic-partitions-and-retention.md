# ADR 0003: Topic partition counts and retention

- Status: accepted
- Date: 2026-12-19

## Context

A partition is the unit of parallelism in Kafka: a consumer group can have at most one active
member per partition, so the partition count is the ceiling on scorer replicas. Changing it later
is expensive. Kafka can only increase partitions, and increasing them changes `hash(key) %
partitions`, so keys move to other partitions and per-key ordering breaks during the change. Disk
is also limited: replay at 5,000 events per second of about 1 KB JSON is roughly 5 MB/s, which
would fill a laptop disk in a day with time-based retention alone.

## Decision

Topics live in `infra/kafka/topics.json`, broker auto-create is off, and `make topics` creates
them. `make topics` never alters a topic; a mismatch with the spec is reported as an error.

| Topic | Partitions | Retention | Why |
|---|---:|---|---|
| `raw.flows`, `raw.logs` | 6 | 24 h and 256 MB per partition | 6 = the most scorer replicas the local kind cluster can run on this laptop, and KEDA's `maxReplicaCount`. The size cap bounds disk use at about 1.5 GB per topic. ClickHouse keeps history. |
| `alerts.scored` | 6 | 7 d | Same parallelism for the correlator's stream tasks. Far lower volume than the raw topics. |
| `incidents.open` | 3 | 30 d | Tens per minute at most; three partitions are enough for agent workers. |
| `actions.requested` | 1 | 30 d | A single partition gives one total order, which is what an audit log needs. |
| `*.dlq` (4 topics) | 1 | 7 d | Rare traffic, kept for inspection and replay. |

Replication factor is 1 because the dev cluster has a single broker; this is the main thing that
would change in production (RF 3, `min.insync.replicas=2`).

## Alternatives considered

- **12 or more partitions "to be safe".** Cheap on a real cluster, but every partition is open
  files, memory and a stream task in the correlator. It would also hide the lesson that
  partitions cap consumers.
- **Per-topic counts matched to observed throughput.** There is no throughput data yet. Load testing
  measures it; a change after that needs a new ADR.
- **Time-only retention.** Simple, but disk use would scale with the replay rate.

## Consequences

- At most 6 scorer pods per raw topic. KEDA's `maxReplicaCount` must be 6 or less.
- If load testing shows 6 partitions are the bottleneck, the fix is a new topic version with more
  partitions and a migration, not an in-place change.
- `tests/test_topics.py` pins these invariants: every contract has a topic, every consumed topic
  has a DLQ, the scorer topics have 6 partitions, and `actions.requested` has 1.
