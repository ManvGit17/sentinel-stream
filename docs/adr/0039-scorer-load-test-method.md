# ADR 0039: How the scorers are load tested

- Status: accepted (method; results come with the trained models)
- Date: 2026-12-25

## Context

We want the highest rate each scoring path keeps up with, and how long an alert takes to appear,
on a 16 GB laptop with a 6 GB Docker VM.

## Decision

- Two ladders, flows and logs, at 500, 1000, 2000 and 5000 offered events a second, one replayer
  process per step with a fixed cap and no jitter. 60 s warm-up, then 180 s measured.
- Before each step the harness waits until the scorer's consumer group and ClickHouse's
  consumers of the raw topic and of `alerts.scored` are each at most 100 messages behind, for up
  to 120 s. The wait and whether it timed out are stored with the step. A step that starts with
  backlog left over still runs, and the report says so.
- A step is **sustained** when the processed rate is at least 98% of the offered rate and the
  scorer group's lag grows by no more than 1% of the offered rate per second (least squares).
  The report also says whether the replayer reached the offered rate.
- Latency in two views, both from the replayer's send time (never the 2017 dataset time): to the
  alert's Kafka record, and to its row in ClickHouse, which also includes the Kafka engine's
  flush interval.
- The send time is the raw Kafka record's CreateTime, which the replayer's producer sets as the
  rate cap releases the event. The harness reads it from the raw topic after the step, so reading
  costs the step nothing. The `ts` inside the message is the scheduled replay time (ADR 0006) and
  falls far behind the send time when the cap binds, so it is not used.
- Sampled every 5 s: replayer sent, scorer processed, lag per group, `docker stats` for every
  container. Conditions (CPU, VM memory, Docker version, scorer settings, model versions, git
  commit) are stored with the results.
- A ladder refuses stand-in models. `--smoke` runs one short step with them only to show the
  harness works; its output is headed as not a result and is quoted nowhere.

## Alternatives considered

- **The in-process bench** (`make bench-scoring`): no Kafka, Redis or ClickHouse.
- **Refuse to start a step while ClickHouse is behind**: one slow drain between steps would
  end a whole ladder.
- **Resetting consumer offsets between steps**: it needs the consumers stopped, and drops events
  other parts of the system have not seen.
- **A separate load generator**: the replayer already produces the real message shapes.
- **The raw row's `ts` in ClickHouse**: it is the scheduled time, so every event fell outside
  the measurement window.
- **The Kafka timestamp as a new ClickHouse column**: needs a schema change for a value only the
  load test reads.
- **Latency from one view**: the ClickHouse view alone mixes the flush interval into the
  pipeline's time.

## Consequences

- When a step is not sustained, only alerts that arrived before the step closed are counted, so
  its percentiles are lower than the true ones. Read them together with the lag.
- The send time comes from the host's clock and the other two times from the containers', so a
  clock difference between Windows and the Docker VM shows up in the latency.
- Other containers and the Windows host add noise. Each report records what else was running.
- The maximum is for this machine, these models and six partitions, not a general figure.
