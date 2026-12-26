# ADR 0031: Human approval and simulated execution

- Status: accepted
- Date: 2026-12-24

## Context

A model proposes response actions. Nothing may happen on its word alone, and this project must
never act on a real system.

## Decision

- Proposals that pass the gate pause the run with `interrupt()`. A paused run does not count
  toward the concurrency cap, so a slow decision does not block the queue.
- A decision is a row in `investigator.decisions` (`make decide`; the gateway writes the same
  rows). The service resumes the run when every allowed proposal has one.
- The **executor** writes an `actions.requested` message, which the contract requires to carry
  `simulated: true`, and a row in `investigator.action_audit`. Rejections are recorded too. It does
  nothing else.
- The message's `event_id` is derived from the proposal, and the audit table has one row per
  proposal, so a repeated step changes nothing (Kafka delivery is at least once).
- The audit table is append-only by convention: the code only inserts.

**No executor in this repository may ever change a firewall, a host or a network.**

## Alternatives considered

- **Automatic execution above a confidence**: a confidence written by a model that reads
  attacker-written text is not a safe switch.
- **Approval outside the graph** (a status column and a second job): the checkpoint already holds
  the run's state at exactly the point to continue from.

## Consequences

- A proposal nobody decides stays open, and its incident's verdict is not cached until it is
  decided.
- The audit trail is only as protected as the database: nothing stops an administrator changing it.

## Update 2026-12-26: the database enforces who may write what

Each service now has a Postgres role of its own (ADR 0046). The investigator reads decisions and
cannot write them, so a steered run cannot approve its own proposal. It can add audit rows but not
change or delete them, and the gateway cannot write them at all. The database owner still can, so
the audit trail is protected from the services, not from an administrator.
