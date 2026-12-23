# ADR 0018: Sessions and emission

- Status: accepted
- Date: 2026-12-21

## Context

An attack shows up as a burst of alerts from one source (a port scan, then a brute force) or at one
target. The correlator groups alerts into sessions: a session lasts while alerts keep arriving and
ends after a quiet gap. Three things in the plan are not what Kafka Streams' own session windows
give: a session must be bounded, it must be emitted early when it becomes dangerous, and it must
close even when the input stops.

## Decision

- **Processor API, not `SessionWindows`.** The DSL's session windows cannot cap a session's
  duration or alert count, cannot emit while a session is open, and close only on stream time. All
  three are requirements. (For comparison: tumbling windows are fixed, back-to-back intervals;
  hopping windows are fixed intervals that overlap; session windows have no fixed size and are
  closed by inactivity. Sessions fit attacks best, which is why the behaviour is kept and the
  mechanism rebuilt.)
- **Settings** (`correlator.*`, environment `CORRELATOR_*`): gap 5 min, grace 60 s, maximum
  duration 30 min, maximum 500 alerts (the contract's `alert_ids` limit), at least 3 alerts or
  medium severity to qualify, `idle-after` 30 s.
- **Grace is 60 s** because the replayer holds back records by up to 30 s (`--max-delay`, ADR 0006)
  and the scorers add their own batching delay; a late alert still joins an open session.
- **When an alert arrives**, for its key: a duplicate (`event_id` already in the session) is
  ignored and counted, because the scorers are at-least-once and their ids are deterministic
  (ADR 0013). An alert whose time is more than the gap after the session's last alert closes that
  session and starts a new one. A session older than the maximum duration is closed and a new one
  started. A session that reaches the maximum alert count is closed at once. An alert for a closed
  session that is older than gap + grace behind stream time is dropped and counted as late.
  Out-of-order alerts inside the session move `firstSeen` back.
- **Close-time rule**, checked by a wall-clock punctuator every 10 s. *Stream time* is the largest
  alert `ts` this instance has seen. While alerts are arriving (one in the last `idle-after`), the
  close time is stream time. Once the input has been quiet, it is the larger of stream time and the
  wall clock. A session closes when `lastSeen + gap + grace ≤ close time`.
  - Pure stream time never closes the last sessions when a partition goes quiet, for example at the
    end of a replay: stream time only moves when records arrive. That is a known trap, and
    `suppress(untilWindowCloses)` has it too.
  - Pure wall clock closes sessions too early while the correlator catches up on a backlog, because
    the alerts' `ts` is far behind the clock.
  - Mixing them is sound here because the replay's `ts` tracks wall time (ADR 0006). Limit: stream
    time is the maximum over all keys, so one alert with a `ts` far in the future would make every
    other session look late. The replay clock is trusted.
  - After a restart with no alerts yet, the wall clock closes restored sessions whose gap ran out
    while the instance was down. A backlog that is older than the downtime is therefore split.
- **Qualification on close**: a `src_ip` session needs medium severity or at least 3 alerts. A
  `dst_host` session needs the same and, in addition, at least 3 distinct sources or a log alert.
  This applies to early emits too: without it, the host side of a one-source scan would emit its
  own incident next to the source's. Dropped sessions are counted by reason (`below_threshold`,
  `single_source`).
- **Early emit.** When a session's severity reaches high and is above what it already sent, a
  candidate with `emit_reason=severity_threshold` goes out and the session stays open. The closing
  candidate follows when it ends; the merge stage suppresses it if nothing changed (ADR 0019).
- **Ids are deterministic**: the incident id is a UUIDv5 of the key type, the key value and the
  first alert's `event_id`; each emit's `event_id` is a UUIDv5 of the incident id and the revision.
  Replaying the same input gives the same ids.
- **Contract 1.1 adds `revision`** (optional, at least 1) to `incidents.open`: 1 on the first emit
  of an incident, plus 1 for each later emit with new content. `incidents.open` therefore behaves
  like a *table* (a KTable): the latest revision per `incident_id` is the current state, and
  ClickHouse keeps it with `ReplacingMergeTree(revision)`.

## Alternatives considered

- **Stream-time-only close with `suppress`**: never emits the last sessions of a quiet partition.
- **Wall-clock-only close**: breaks during a backlog or a replay run faster than real time.
- **Emit once at close**: an attack that takes five minutes to end would be invisible until then.
- **Emit every update**: one message per alert; the downstream would see 70 messages for the
  scenario instead of 2.

## Consequences

- Sessions are bounded by time and by count, so state and messages are bounded.
- Close time depends on arrival pattern; tests drive both clocks (`TopologyTestDriver` with a
  mutable clock) to pin each rule.
- Every consumer of `incidents.open` must keep the highest `revision` per incident.
