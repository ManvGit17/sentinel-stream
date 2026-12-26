# ADR 0019: Second correlation key and merging

- Status: accepted
- Date: 2026-12-21

## Context

Grouping by source finds one attacker with many targets (a scan). It misses many attackers with one
target (a distributed brute force): each source alone looks weak. Grouping by destination finds
that. But then the same alert sits in two sessions, and the analyst must see one incident, not two.

## Decision

- **Two keys**: `src_ip`, and `dst_host`. The destination is `dst_ip` for a flow alert and the BGL
  node for a log alert (a log alert describes something that happened *to* that host, so log alerts
  take only the destination path).
- **Thresholds keep the two apart**: a `dst_host` session needs at least 3 distinct sources or a
  log alert. A port scan from one source therefore produces one `src_ip` incident; its host-side
  session has one source and is dropped. A distributed brute force produces one `dst_host`
  incident; each source's own session may qualify too, and merges into it. A scan followed by a
  brute force from one source on one host is one `src_ip` incident holding both alert types.
- **Merge by shared alerts**, in one partition. Sessions forward *candidates*; `MergeProcessor`
  keeps three stores: `incidents` (id → working state), `alert-index` (alert `event_id` → incident)
  and `redirects` (merged-away id → survivor). For each candidate it follows redirects, looks up
  every alert in the index, and merges all incidents that share an alert.
- **Survivor rule**: the incident with the most alerts; ties go to the earliest start, then
  `dst_host` before `src_ip`, then the smaller id. The alerts are the union by `event_id`.
  `merged_from` lists the others and their own `merged_from`; redirects are written for all of
  them so a later candidate of a merged-away id folds into the survivor.
- **The contract caps `alert_ids` at 500.** The message keeps the earliest 500 by `ts`, while
  `alert_count` and `counts_by_label` cover the true union.
- **Merge hold (30 s).** An incident that arrives with a closing reason waits 30 s before its first
  emit, so overlapping candidates arrive and merge first. Without it the distributed scenario would
  emit six `src_ip` incidents and then a seventh that swallows them. An early emit
  (`severity_threshold`) goes out at once. The hold is longer than the spread of the sessions'
  closing times for one attack, which the scenario's interleaving keeps under about 25 s.
- **Duplicate suppression**: the merge stage hashes the content (sorted ids, count, label counts,
  severity, tactics, techniques, `merged_from`, key). An emit whose hash equals the last one is
  dropped and counted (`correlator_suppressed_total`).
- **Expiry**: incidents, their index entries and redirects that have not been updated for 2 hours
  are deleted by a punctuator, so every store is bounded by time.

## Alternatives considered

- **One key only**: misses the distributed attack.
- **Merge by overlapping time windows**: unrelated attacks at the same moment would merge.
- **Merge later, in ClickHouse or the console**: every consumer would repeat the logic, and the
  agent layer would see duplicates.
- **A partitioned merge stage**: needs a key that keeps overlapping incidents together; none exists
  before the overlap is known.

## Consequences

- The merge stage is a single point of throughput (not of failure: its state is in changelogs). It
  sees candidates, not alerts, so it has headroom of several orders of magnitude.
- An incident that was already emitted and later merged away stays in `incidents.open` as a stale
  revision; the survivor lists it in `merged_from`, and consumers should treat merged-away ids as
  superseded.
- The hold adds up to 30 s (plus the 5 s punctuation) to the latency of a closing emit.

## Update 2026-12-26: the merge state is bounded by count as well as time

Expiry after 2 hours bounds the stores only if incidents stop growing. Overlapping sessions chain:
each shares an alert with the one before, so a long attack kept merging into one incident whose
state, message and index entries grew for as long as it lasted.

- **An incident with 2,000 alerts takes in no further incidents** (`maxIncidentAlerts`). A candidate
  that would take it past that is kept as an incident of its own.
- **At most 50,000 alerts are kept in the index** (`maxRetainedAlerts`). Above that, the punctuator
  drops the incidents updated longest ago and counts them (`correlator.evicted.incidents`). An
  incident still waiting to be emitted is not dropped.

The 2,000 is a limit on taking in other incidents, not on the incident's size: the sessions it has
already taken in still add their later alerts to it, so it can pass 2,000 by at most 500 for each of
those sessions that is still open.

Consequences: a very long attack is reported as several incidents (one source alone already gives
one per 500 alerts), and an incident that was evicted and then receives a late update starts again
at revision 1.
