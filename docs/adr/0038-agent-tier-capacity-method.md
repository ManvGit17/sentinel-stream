# ADR 0038: How agent-tier capacity is measured

- Status: accepted
- Date: 2026-12-25

## Context

The investigator sits behind admission control (ADR 0028). We want to know what the tier does
when incidents arrive faster than it can investigate them. Real model calls go through the
exchange (ADR 0027), where an answer takes as long as someone takes to write it, so they cannot
drive a load test.

## Decision

- Use the scripted backend (ADR 0035) with two added parameters: a **simulated delay** per model
  call (`AGENT_SCRIPTED_DELAY_S`, swept over 0, 2, 5 and 10 s) and a **notional cost**
  (`AGENT_SCRIPTED_COST=notional`: estimated tokens at the role's price), so the budget and
  degraded mode work.
- 12 runs: 10, 50 and 200 incidents a minute, each at the four delays. 3 minutes of feed, then
  up to 5 minutes to drain. `AGENT_MAX_ACTIVE=2`.
- The feed has 20 fingerprints picked with a Zipf distribution (s = 1.1, seed 23). Alerts are
  stored in ClickHouse before their incident is published, and the correlator never sees them.
- The verdict cache is on for these runs, under its own `scripted:` prefix.
- Scripted runs end waiting for approval, and a verdict is cached only when a run is done. The
  harness therefore **rejects every allowed proposal** as soon as it appears, under the name
  `agent-load`. No action is carried out.
- The hourly budget is fixed **before the first run**, from the notional cost of one full run,
  and written to the result file with its reasoning.
- Between runs the Redis queue, cache and budget keys are cleared.

## Alternatives considered

- **Real model calls**: no paid key, and the exchange's latency is a person's, not a model's.
- **A mock with a fixed measured latency**: there is no latency we measured to use.
- **Not rejecting the proposals**: nothing would ever be cached, so the cache would not be tested.

## Consequences

- The numbers describe **the tier around the model**: queueing, the cap, the cache, the budget,
  retrieval and SQL on one laptop. They say nothing about any model's speed, quality or price.
- Every report states that latency was simulated and cost is notional.
- An analyst who never decides would leave the cache cold. That is a property of the design, and
  the result must be read with it.

## Results

All 12 runs finished on 2026-12-25 (`eval/agents/load_report.md`), with **simulated** model latency.
The highest offered rate that drained within the window was 200 a minute at 0 and 2 s a call, 50 at
5 s and 10 at 10 s. At high rates most incidents were answered from the cache or degraded, so this
is what admission control sustains, not a rate of full investigations: with 20 fingerprints only
12 to 16 runs in each row were full ones.
