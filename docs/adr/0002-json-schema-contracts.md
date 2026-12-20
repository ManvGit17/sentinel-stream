# ADR 0002: JSON Schema contracts in the repo, no Schema Registry (for now)

- Status: accepted
- Date: 2026-12-19

## Context

Five topics carry messages between Python producers and consumers, a Java Kafka Streams service
and ClickHouse's Kafka engine. Each message needs an agreed shape and an envelope (`event_id`, `ts`,
`source`, `schema_version`) so consumers can dedupe and window on it. The usual production answer
is Avro or Protobuf with a Schema Registry that enforces compatibility on every produce.

## Decision

- Contracts are **JSON Schema 2020-12 files in `contracts/`**, one per topic, sharing
  `envelope.schema.json` and `common.schema.json` by `$ref` (ids are `urn:sentinelstream:contracts:*`,
  so resolution never touches the network).
- Messages are **JSON** on the wire.
- `unevaluatedProperties: false` rejects unknown fields, so typos fail at the producer.
- **Evolution rule:** a minor `schema_version` bump may only add optional fields. Anything else
  is a major bump, which means a new topic version.
- Valid and invalid example messages live beside the schemas, and `make test` checks both kinds.
- Producers validate before sending (the replayer does). Consumers send messages that fail validation to
  the topic's `.dlq` instead of crashing.

## Alternatives considered

- **Avro + Confluent Schema Registry.** Smaller messages, enforced compatibility, the industry
  default. It costs another JVM container (about 300–500 MB) inside a 6 GB budget, and ClickHouse,
  the Java correlator and every Python service would all need registry-aware serdes. Worth it at
  scale, but not for one developer and five topics.
- **Protobuf.** Strong typing and code generation in Java and Python, but adds a build step to
  every service and is harder to read in Kafka UI while learning.
- **No schemas, just conventions.** Fastest to start, but drift between Python and Java would only
  show up at runtime.

## Consequences

- Messages are larger than Avro. The raw topics use lz4 producer compression (ADR 0005), which
  wins back much of the difference on repetitive JSON.
- Compatibility is enforced by tests and review, not by a broker-side check. A bad deploy could
  still produce non-conforming messages; the DLQ catches them.
- Moving to a registry later stays possible: the schemas already carry `$id` and versions, and
  JSON Schema is one of the formats Schema Registry supports.
