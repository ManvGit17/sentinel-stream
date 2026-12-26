# ADR 0017: Correlator design

- Status: accepted
- Date: 2026-12-21

## Context

The scorers publish one alert per flagged event to `alerts.scored`, keyed by `src_ip` (ADR 0013).
Something has to turn many alerts into a few incidents: group them by who is attacking and who is
being attacked, enrich them, and emit them once. This is a stateful, time-based stream job, and the
state must survive a restart.

## Decision

- **Java 25 (LTS), Spring Boot 4.2.1, Kafka Streams 4.4.0.** The plan named Java 21; 25 is the
  current LTS and is the JDK installed here, so there is no reason to build on the older one.
  Spring Boot's BOM manages every other version. Spring supplies the health endpoint, Prometheus
  metrics and configuration; the topology does not use it.
- **The topology has no Spring dependency** (`CorrelatorTopology`, `SessionProcessor`,
  `MergeProcessor`). It takes its settings, a metrics object and a clock as arguments, so
  `TopologyTestDriver` tests run in milliseconds without a context and drive time by hand.
- **Shape:**

  ```
  alerts.scored (6, key src_ip|host)
    ├─ src_ip path ─────────── SessionProcessor(src_ip) ─────────┐
    └─ dst key → by-dst (6) ── SessionProcessor(dst_host) ───────┴─ candidates (1) ─ MergeProcessor ─ incidents.open (3)
  ```

- **The `src_ip` path needs no repartition**: the scorers already key alerts by `src_ip`, so the
  input is co-partitioned with the session store. The `dst_host` path re-keys by `dst_ip` (flows) or
  `host` (logs) and uses the `by-dst` repartition topic with the same 6 partitions.
- **The `candidates` stage has one partition on purpose.** The merge stage must see every candidate
  to find shared alerts. Candidates are rare (a few per session, not one per alert), so one
  partition and one thread are enough. It is the scaling limit: past it, the merge would have to be
  partitioned by something that keeps overlapping incidents together (ADR 0019).
- **State stores are in-memory key-value stores with changelog topics.** The state is small and
  bounded (open sessions, incidents kept for two hours), in-memory stores avoid RocksDB's native
  memory, which is hard to cap inside a 6 GB VM, and the changelog still restores the state after a
  restart or a move to another instance. The integration test stops the client in the middle of a
  scenario and starts a new one: the open session comes back from its changelog.
- **Internal topics are created by Kafka Streams** (prefix `correlator-`: repartition and changelog
  topics). This is the one exception to "topics are created only by `make topics`": Streams has to
  size them from the topology. `scripts/topics.py verify` only checks the topics it manages, and a
  test keeps it that way. Broker auto-create stays off.
- **Dead-letter topic: KIP-1034.** `errors.dead.letter.queue.topic.name=alerts.scored.dlq` with the
  stock `LogAndContinueExceptionHandler`: an alert that is not JSON, or breaks the contract, is
  written to the dead-letter topic inside the same transaction and skipped. The contract is checked
  in `AlertDeserializer` against the JSON Schema from `contracts/` (copied into the jar at build
  time, never by hand). The headers are Kafka Streams' own (`__streams.errors.exception`,
  `.message`, `.stacktrace`, `.topic`, `.partition`, `.offset`). The Python consumers write `dlq.*`
  headers (ADR 0008). The two sets differ and were not renamed: each is the default of its
  library, and a reader of the topic knows which service wrote a record from its source topic.
  `TopologyTestDriver` 4.4.0 logs and skips such a record but does not surface the dead-letter
  record, so the unit test checks the skip and the counter, and the integration test checks the
  record and its headers on a real broker.
- **Restart speed.** Kafka Streams does not leave its consumer group on close, so a restarted
  instance waits for the old member's session to expire. The default is 45 s, longer than the
  5 minute session gap allows for comfortably; the consumer `session.timeout.ms` is 10 s, so a
  restart takes about ten seconds.
- **JUnit 6.1.3** is what Spring Boot 4.2.1 manages. It keeps the Jupiter API and annotations, so
  the project's "JUnit 5" convention is read as "JUnit (Jupiter)".
- **Build:** Gradle 9.9.4 (wrapper with a pinned checksum, validated in CI), Spotless with
  google-java-format, a separate `integrationTest` task for Testcontainers.

## Alternatives considered

- **Kafka Streams DSL session windows**: cannot cap a session's duration or alert count, cannot
  emit while a session is open, and close only on stream time (ADR 0018).
- **RocksDB stores** (the default): disk-backed, but native memory is hard to bound in a container
  limit and the state here is tiny.
- **A custom dead-letter handler**: not needed; the stock handler works on a real broker.
- **Flink, or a Python correlator**: a second stream engine for one job. Kafka Streams gives
  exactly-once between Kafka topics with no cluster to run (ADR 0020).
- **Java 21**: still supported, but no reason to start a new service on it.

## Consequences

- One image of 453 MB and a JVM in a 768 MB limit (367 MiB measured idle); details in the footprint
  report.
- The merge stage does not scale out. Sessions do: up to 6 instances, one per input partition.
- Streams creates seven internal topics. Their replication factor is 1 (single broker); on a real
  cluster it must be 3 (ADR 0020).
- A fatal error stops the Streams client (`SHUTDOWN_CLIENT`), `/healthz` turns DOWN and Compose
  shows the container unhealthy. The thread is never silently replaced.

## Update 2026-12-26: a fixed heap and a measured limit

The image set the heap to 70% of the container limit (`MaxRAMPercentage`), and the limit was an
estimate. A heap given as a share of the limit grows when the limit is raised, so it hides how much
the program needs: under a long attack the container's peak reached its 768 MiB limit while only
about 40 MiB had survived the last full collection.

- **The heap is fixed**: `-Xmx256m`, which is twice the measured live data rounded up to 64 MiB, with
  256 MiB as the least.
- **The limit is the measured peak plus 25%**, rounded up to 64 MiB: 704 MiB, for a peak of 535 MiB
  with the fixed heap. The chart requests 512 MiB, the peak after the scripted scenario.

Measured by `make correlator-memory` ([memory report](../../eval/correlation/memory.md)): a run of
60,000 alerts past the cap of retained alerts (ADR 0019), with the state of an earlier run restored
from the changelogs. A change to the merge stage's caps, the session limits or the Java version needs
a new run.
