# ADR 0009: Flow data split

- Status: accepted
- Date: 2026-12-20

## Context

Every attack class in the corrected CIC-IDS2017 occurs on exactly one capture day. Flows from one
attack session are nearly identical to their neighbours, and 263,361 of 2,099,976 rows are exact
duplicates over (features + class) ([data report](../../eval/detection/data_report.md)).

## Decision

- Fold `X - Attempted` into `X`. Both port-scan labels become `PortScan`; the three web attacks
  become `WebAttack`.
- `Heartbleed` (11 rows) and `Infiltration` (81) are too few to learn. They go to test only and
  count as "attack" in the binary metrics. Per-class and macro metrics cover the trained classes.
- Drop exact duplicates over (features as float32, which is what the models see, + class) across
  the whole dataset **before** splitting, keeping the first in time order.
- Split **per (day, class)** by timestamp: first 60% train, next 20% val, last 20% test.
- Also train once on a stratified random split of the same rows; its macro-F1 minus the temporal
  one is the reported leakage gap.
- Pre-registered held-out family: **DoS Slowloris + DoS Slowhttptest**. A second classifier never
  sees them in train or val.

## Alternatives considered

- **Split by day** (train on some days, test on others): the test days would contain only classes
  the classifier never saw.
- **Random split:** neighbouring flows of one session land in train and test, which inflates every
  metric. Kept only as the comparison.

## Consequences

Each split is a contiguous stretch of an attack session, so near-identical flows straddle train and
test only at two boundaries. The test still comes from the same sessions as training: it does not
show how the models do on new attacks, which is why the held-out family is reported separately.
These choices are fixed and are not tuned on test results.
