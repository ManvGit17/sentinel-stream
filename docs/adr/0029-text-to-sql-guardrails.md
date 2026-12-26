# ADR 0029: Text-to-SQL guardrails

- Status: accepted
- Date: 2026-12-24

## Context

The investigator node runs SQL that a model wrote from a prompt containing attacker-writable
text. The query must not be able to write, to reach outside the four event tables, or to scan
without bound.

## Decision

Layers, each of which works on its own:

| Layer | Stops |
|---|---|
| ClickHouse user `agent_ro` with `SELECT` on `raw_flows`, `raw_logs`, `alerts_scored`, `incidents_open` only | writes, DDL, other tables and `system.users`, whatever the parser thinks |
| Settings profile: `readonly = 1`, 5 s execution, 5,000,000 rows and 500 MB read, 1,000 result rows, 256 MB memory | unbounded scans and results; changing those settings |
| `sqlglot` parse (ClickHouse dialect): exactly one `SELECT` | several statements, DDL, DML, set operations, `SETTINGS`, `FORMAT`, `INTO OUTFILE` |
| Table and column allowlist, read from `system.columns` at start | other tables and databases, table functions (`url`, `file`, `remote`, `s3` and so on), dictionary lookups, invented columns |
| `LIMIT`: added when missing, lowered to 200 | large result sets reaching a prompt |
| 6 s client timeout, 50 rows and 200 characters per cell shown to a model | a slow or huge answer |

The statement that runs is the parsed tree rendered again, not the model's text.

`clickhouse-connect` reads all of `system.settings` (more than 1,800 rows) when it connects, which
the 1,000-row result limit refuses. The read-only client therefore reads that table in pages, and
the limit stays as above. This overrides a private method of the pinned version 1.14.0, so an
upgrade must check it.

## Alternatives considered

- **Parser checks alone**: a parser can differ from the server about what a statement does. The
  grants do not.
- **Fixed query templates only**: safe, but the investigator could then not follow a hypothesis.
- **A higher `max_result_rows`** so the client can connect unchanged: would weaken the limit for
  a library's sake.

## Consequences

- Queries that are allowed can still be expensive within the limits, and can still be wrong or
  steered by injected text to select particular rows of the allowed tables. Those tables hold
  event data the analyst may read anyway.
- A new table or a new column type the model should see means updating the grants, the allowlist
  and possibly the guard.

## Update 2026-12-25: no admin password in the agent service

The service read the guard's column allowlist as the ClickHouse admin user, so the process that
handles attacker-written text held the admin password. It now reads `system.columns` as `agent_ro`:
ClickHouse shows that user only the tables it may select from, which is exactly the four allowed
ones. No new grant was needed. Compose and the chart no longer give the service `CLICKHOUSE_USER` or
`CLICKHOUSE_PASSWORD`.

## Update 2026-12-26: functions are an allow-list

The guard refused a list of dangerous functions, so every function it had not heard of passed. It
now refuses every function that is not listed: the counting and statistics aggregates (with or
without `If`), date, string, conditional, type conversion, array and address functions. It also
refuses `LIMIT ... WITH TIES` and `PERCENT` at any level, which can return more rows than the limit
says. The other layers are unchanged.

Consequence: a harmless function that is not listed, `concat` or a window function for example, is
refused, and the investigator has to do without it until the name is added.
