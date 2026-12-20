# ADR 0004: Raw topics are keyed by flow and line hashes, not by source IP

- Status: accepted
- Date: 2026-12-19

## Context

A Kafka key decides the partition, and one partition is read by one member of a consumer group.
The obvious key for security data is the source IP. A port scan or a NAT gateway can produce most
of the traffic from one address, which would put it all on one partition while five scorers idle.

## Decision

- `raw.flows` is keyed by `flow_id`: a 64-bit BLAKE2b hash of
  `src_ip|src_port|dst_ip|dst_port|protocol`.
- `raw.logs` is keyed by `log_key`: the same hash of `host|line`.
- Entity keying (`src_ip`, or `host`) starts at `alerts.scored`, where the correlator needs it.

`flow_id` is **directional**: A to B and B to A get different ids.

## Alternatives considered

- **Source IP.** Rejected: hot partitions, and scoring is stateless so it gains nothing.
- **No key (sticky or round-robin).** Spreads well, but a replayed message could land on another
  partition, and nothing would keep repeats of a flow or line together.
- **A direction-independent flow id.** Useful for sessionising both sides of a connection; the
  CIC records already describe both directions of a flow in one row, so it is not needed.

## Consequences

- Load spreads evenly (`tests/test_keys.py` checks 10,000 random 5-tuples over 6 partitions).
- Nothing may assume that one source's events arrive in order on the raw topics.
- Identical log lines from one host share a partition, which suits the log scorer's template cache.
