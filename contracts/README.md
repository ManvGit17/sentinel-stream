# Message contracts

One JSON Schema (draft 2020-12) per Kafka topic. Every message embeds the envelope:

| Field | Meaning |
|---|---|
| `event_id` | UUID of this message. Consumers dedupe on it, because delivery is at-least-once. |
| `ts` | When the event happened on the **replay clock**, in UTC. Windowing and latency use this. |
| `source` | The producer, e.g. `replayer.flows`, `flow-scorer`, `correlator`. |
| `schema_version` | `MAJOR.MINOR`. Minor bumps only add optional fields; a major bump means a new topic version. |

| Topic | Schema | Kafka key |
|---|---|---|
| `raw.flows` | [raw.flows.schema.json](raw.flows.schema.json) | `flow_id` (hash of the 5-tuple) |
| `raw.logs` | [raw.logs.schema.json](raw.logs.schema.json) | `log_key` = hash(host, line) |
| `alerts.scored` | [alerts.scored.schema.json](alerts.scored.schema.json) | `src_ip`, or `host` when there is no IP |
| `incidents.open` | [incidents.open.schema.json](incidents.open.schema.json) | `incident_id` |
| `actions.requested` | [actions.requested.schema.json](actions.requested.schema.json) | `incident_id` |

Rules worth knowing:

- `unevaluatedProperties: false` rejects unknown fields, so a typo (`severty`) fails at the producer
  instead of being silently ignored downstream.
- `gt_label` (dataset ground truth) travels with raw events for evaluation only. Scorers must never
  read it.
- `incidents.open` 1.1 adds an optional `revision` (1 on the first emit of an incident, +1 for each later emit with new content). Consumers keep the highest revision per `incident_id`.
- `actions.requested` requires `"simulated": true`. Response actions are never executed.
- `examples/<topic>/valid-*.json` must validate and `invalid-*.json` must fail; `make test` checks both.

Why JSON Schema files in the repo instead of a Schema Registry: [ADR 0002](../docs/adr/0002-json-schema-contracts.md).
