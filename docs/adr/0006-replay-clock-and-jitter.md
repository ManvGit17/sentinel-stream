# ADR 0006: Replay clock, jitter and event ids

- Status: accepted
- Date: 2026-12-19

## Context

The data is from 2005 and 2017. With the original timestamps, windows would never close, a 7-day
TTL would delete rows on arrival and every latency figure would be meaningless. Real pipelines
also receive late and out-of-order events, which a sorted file does not produce.

## Decision

- **Restamp.** `ts = replay_start + (orig_ts - window_start) / speed`. `orig_ts` is kept.
- Each dataset has its **own window start**, all mapped to the same `replay_start`: flows
  (`--flow-start`), BGL (`--log-start`) and OpenSSH (`--ssh-start`, defaulting to `--log-start`).
  The datasets do not overlap in time, so one shared log window would send no OpenSSH lines.
- **Jitter** holds a share of events back for `U(0, max_delay)`. A delayed event **keeps its
  scheduled `ts`**, so it really is late and out of order.
- `event_id = uuid5(namespace, run_id:dataset:row)`. Sending a run again with the same `--run-id`
  repeats the ids. The `ts` differs, though, and ClickHouse's sorting key includes `ts`, so those
  rows are **not** collapsed; only redelivery of the same message is.
- `--eps-cap` is a ceiling, not a target.

## Speed for the one-hour preset

Speed 30. The dry run (`eval/ingest/dry_run_summary.json`) expects 833 events/s on average, well
under the 2,000 cap, with single seconds above it. In the recorded runs the cap bound briefly and
the schedule fell about 2 s behind at most.

## Alternatives considered

- **Keep original timestamps** and drive windows from event time only: TTLs and latency
  measurements would still be wrong.
- **Shuffle the input** to get disorder: the lateness would be unbounded and unrealistic.

## Consequences

- Latency measured as `now - ts` includes any deliberate delay.
- OpenSSH lines have no year; every line gets `--ssh-year`, so a window must not cross New Year.
- The BGL label is the first field of each line. The replayer removes it from `line`, so a scorer
  cannot read the answer. The flow feature `attempted_category` also comes from labelling and must
  be excluded from model inputs during training.
