# ADR 0020: Exactly-once v2

- Status: accepted
- Date: 2026-12-21

## Context

A correlator that restarts must not emit an incident twice, lose one, or forget a session. Kafka
Streams offers `processing.guarantee=exactly_once_v2`. It is easy to over-read what that means.

## Decision

`processing.guarantee=exactly_once_v2`.

**What it covers.** For each batch of input, the consumed offsets, the writes to the changelog
topics, the repartition topics and the output topic `incidents.open` (and the dead-letter topic) are
one Kafka transaction: all of it commits, or none of it. The producer is idempotent and
transactional, and one producer serves a whole thread (that is the "v2"). After a crash, a new
instance resumes from the committed offsets with state restored from committed changelog records,
and the aborted attempt's messages are never visible to a `read_committed` reader.

**What it costs.**
- A commit interval of 100 ms (the default under EOS) instead of 30 s: transactions are small and
  frequent, so every commit is a few more round trips to the broker.
- Output is visible to downstream consumers only after the commit, so latency has a floor of
  the commit interval.
- Transaction markers are written to every partition touched, and offsets have gaps on topics
  that are written transactionally (`incidents.open`, the internal topics).

**Where it ends.**
- It covers Kafka to Kafka only. The scorers upstream are at-least-once (ADR 0008, ADR 0013), so
  `alerts.scored` can hold the same alert twice. The sessions dedupe by alert `event_id`, and the
  alert ids are deterministic. EOS does not remove those duplicates.
- Every consumer of `incidents.open` must read committed data (`isolation.level=read_committed`).
  librdkafka's default is `read_committed`, which covers the Python consumers and ClickHouse's
  Kafka engine (migration 005 says so); the check script sets it explicitly. A reader with
  `read_uncommitted` would see messages from aborted transactions.
- Anything outside Kafka (a webhook, a database write) is not covered. ClickHouse is fed from the
  topic, so duplicates there are removed by `ReplacingMergeTree(revision)`.
- **Replication factor 1** (a single broker) means a broker loss loses data, whatever the
  guarantee says. A real cluster needs RF 3, `min.insync.replicas=2` and
  `transaction.state.log.replication.factor=3`. The local stack sets all of them to 1.

## Alternatives considered

- **At-least-once** with the dedupe we already have: fewer round trips, but an input replayed after
  a crash could emit an incident revision twice with the same content; the suppression would hide
  it, but a changed hash after a partial update could not be undone.
- **`exactly_once` (v1)**: one producer per task, so many more producers and transactions for the
  same guarantee; deprecated in favour of v2.

## Consequences

- A restart loses no state and emits nothing twice (shown by the integration test and the restart
  run in `eval/correlation/report.md`).
- A reader with the wrong isolation level is a bug the broker cannot prevent. The contract tests
  and the check script read with `read_committed`.
