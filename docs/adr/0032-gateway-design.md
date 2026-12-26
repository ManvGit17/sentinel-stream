# ADR 0032: Gateway design

- Status: accepted
- Date: 2026-12-24

## Context

An analyst needs to see incidents as they happen, read what the investigator found and decide on
its proposals. The investigator must stay the only thing that runs graphs.

## Decision

- **FastAPI** (`services/gateway`, profile `ui`, 127.0.0.1:8000), one process.
- **Postgres is the meeting point.** The gateway reads the `investigator` tables, inserts
  decisions, follow-up questions and requeue requests, and hears about changes through
  `pg_notify('inv_events', …)`. It never imports the investigator or calls a graph.
- **Decisions are checked in SQL**, in one transaction: the proposal belongs to the incident's
  latest revision, the gate allowed it, it has no decision, and the run awaits approval. A failed
  check is 409 with the reason. `make decide` applies the same rules, and a test compares the two.
- **ClickHouse** is read by a user of its own, `gateway_ro`: `SELECT` on `alerts_scored` and
  `incidents_open`, `readonly = 1`, a time and a memory limit. It has no `max_result_rows`,
  because the client library reads all of `system.settings` when it connects; instead every query
  is fixed, parameterised and has its own `LIMIT`.
- **Live stream** (`GET /stream`, FastAPI's built-in Server-Sent Events): two Kafka readers
  (`alerts.scored`, `incidents.open`) that start at the latest offset and commit nothing, plus
  `LISTEN`. Alerts are summarised every 500 ms (count, counts by label, latest 20). Each client has
  a queue of 100 events; when it is full the oldest are dropped and a `lag` event says how many.
  Nothing is replayed after a reconnect: the console refetches.
- **The session is re-checked while a stream is open**: logout or expiry ends it.
- **The OpenAPI schema is committed** (`services/gateway/openapi.json`) and a test compares it.

## Alternatives considered

- **WebSockets**: the traffic is one way, and `EventSource` reconnects by itself.
- **The gateway resuming the graph**: two processes would drive one checkpoint.
- **Sending every alert**: a browser cannot draw thousands of rows a second, and nobody reads them.
- **Replaying missed events** (`Last-Event-ID`): needs a stored event log for a view that is
  refetched anyway.

## Consequences

- The gateway depends on the investigator's table layout; a change there must change both.
- A second gateway replica would need its own Kafka group per host name, which it gets, and every
  replica would read every alert.
- The dashboard shows only what happened since the page opened, apart from the incident list.

## Update 2026-12-26: only the API is reachable through the console

- The console forwards one rewrite per API route instead of everything under `/api`, so
  `/healthz`, `/metrics` and the API documentation are not reachable through it. A test compares the
  gateway's routes with the rewrites: a new route has to be added to both.
- `/docs` and `/openapi.json` are off unless `GATEWAY_DOCS=true`; `make gateway-dev` turns them on.
- `/metrics` stays open on the gateway's own port, which is bound to loopback and the Compose
  network, because Prometheus reads it there.
