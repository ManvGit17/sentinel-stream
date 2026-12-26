# ADR 0044: The investigator scales on queue depth, and stays at one replica for now

- Status: accepted
- Date: 2026-12-25

## Context

The investigator's intake reads `incidents.open` at once and puts each incident in the admission
queue (ADR 0028). So its Kafka lag is always about zero, however much work waits. The plan was a
scaler on the queue depth with at most two replicas, for availability: the cap of two active runs is
counted in Postgres, for all replicas together, so a second one could not add throughput.

Reading the code before writing the chart showed that a second replica is not safe:

- **Taking an incident is not atomic.** `Scheduler.next` counts the active runs, reads the head of
  the queue and then removes it, as separate steps. Two replicas can count one free slot at the same
  time and both start, even with the same incident.
- **A starting replica takes over work that is not abandoned.** `Runner.recover` resumes every run
  marked `running`. That is right after a crash with one replica. With two, it repeats what the
  other is doing, and a scale-up on queue depth comes exactly when runs are active.
- **Both would resume a paused run** when its model answers or its decision arrive: the set that
  prevents this lives in one process.

## Decision

- **The signal is `max(inv_queue_depth)`, through KEDA's Prometheus scaler.** The queue is a Redis
  sorted set, and KEDA's Redis scaler only reads the length of lists. The Compose Prometheus scrapes
  the pod through a node port, and KEDA asks that Prometheus over the bridge.
- **`maxReplicas` is 1**, and a test keeps it there. The scaler is installed and reads the real
  queue depth, but it cannot start a second replica.
- **The Deployment uses `Recreate`**, so an update does not run two pods either.

## Alternatives considered

- **`maxReplicas: 2` as planned**: duplicate investigations, duplicate model cost and a cap that does
  not hold.
- **Fixing the investigator in the same change**: it needs a claim step (for example
  `SELECT ... FOR UPDATE SKIP LOCKED` on the incident row, with an owner and a lease that recovery
  respects). That is a change to the agent layer with its own tests, not part of a deployment.
- **Leaving the scaler out**: the signal would then be untested.

## Consequences

- The investigator does not scale and is not highly available. After a crash, Kubernetes restarts
  it, and it recovers its runs as before.
- To allow two replicas: make the claim atomic, give each run an owner, then raise `maxReplicas` to 2.
  With a global cap of 2, that adds availability, not throughput.
- If Prometheus is down, KEDA has no value and keeps the replica count.
