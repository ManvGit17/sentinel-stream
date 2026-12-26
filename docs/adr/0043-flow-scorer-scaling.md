# ADR 0043: The flow scorer scales on lag as a StatefulSet with static membership

- Status: accepted
- Date: 2026-12-25

## Context

When flows arrive faster than one scorer handles them, more scorers should join the consumer group
and leave again later. Every change of members rebalances the group. An eager rebalance takes all
partitions from all members, so scaling up would first stop the work it is meant to speed up.

## Decision

- **KEDA's Kafka scaler** on the lag of the group `flow-scorer`: one replica for each 500 messages,
  from 1 to 6. **Six is the number of partitions of `raw.flows`**: a seventh member would have
  nothing to read. A test compares the chart with `infra/kafka/topics.json`.
- **Cooperative-sticky assignment**, the consumer's default already (`KAFKA_ASSIGNOR` can change
  it): only the partitions that move are taken from their owner, the rest carry on.
- **A StatefulSet, with the pod name as `group.instance.id`.** A static member that comes back with
  the same id within `session.timeout.ms` (45 s, librdkafka's default) gets its partitions back and
  causes no rebalance. A Deployment gives each new pod a new random name, so its ids would never
  come back. Scaling down removes the highest ordinals.
- **Pods start in parallel**: scorers do not depend on each other, and one larger rebalance is
  better than five.
- **Every rebalance is logged** (`REBALANCE assigned`, `revoked` or `lost`, with the partitions), so
  the demo can check from the logs that members kept their partitions.
- The log scorer is set up the same way on `raw.logs`, but its scaling was not measured.

## Alternatives considered

- **CPU-based scaling**: a scorer waiting for Kafka or Redis is behind without being busy. The lag
  is the thing we care about.
- **A Deployment with dynamic membership**: simpler, but every restart is two rebalances.
- **Scaling to zero**: a cold start includes loading the models, for a saving of one small pod.

## Consequences

- **A static member does not leave the group when it stops.** After a scale-down, the partitions of
  the removed pods are read by nobody until their session expires, up to 45 s. Here that costs
  little, because the scale-down comes after the lag is gone.
- Changing the partition count means changing `maxReplicas` as well; the test fails until it is done.
- KEDA's scaler speaks an old protocol version by default (1.0.0). The chart sets 2.8.0 because
  Kafka 4 dropped the oldest ones.
- KEDA's `cooldownPeriod` only matters when scaling to zero. What delays the scale-down here is the
  HPA's 60 s stabilisation window.

## Measured

[The scale report](../../eval/k8s/scale_report.md) (`make k8s-scale-demo`), one run with stand-in
models on a laptop:

- 1 to 6 replicas and back to 1; every rebalance was cooperative and no container restarted.
- **The first scale-up came during the low load.** At 100 events/s the single scorer was about 1,100
  messages behind, over the threshold of 500. The threshold reacts to a short backlog, not only to a
  scorer that cannot keep up.
- **More replicas did not show more throughput here.** Six drained 484 events/s together. One scorer
  in Compose processed 424.5 in the [load harness's smoke run](../../eval/load/smoke/report.md)
  (another run, under other conditions). All pods share one laptop, and the node used 14 of its 22
  logical CPUs on average. The [notes on the scorer's speed](../../eval/load/variance_notes.md) found
  threads that spin between batches, which would hurt more with six scorers; that was not tested here.
  Whether scaling out adds throughput needs a cluster with more than one machine.
