# Architecture

Status: the infrastructure (`core`, `ops`), the topics, the contracts, the shared library, the
replayer and ClickHouse ingestion exist. No models or agents yet. This file is updated as each
part of the system is added.

## Target system

```mermaid
flowchart LR
  subgraph Ingest
    R1[Flow replayer<br/>CIC-IDS2017] --> K1[(Kafka: raw.flows)]
    R2[Log replayer<br/>Loghub BGL/OpenSSH] --> K2[(Kafka: raw.logs)]
    R3[pcap / syslog adapters<br/>optional] --> K1
  end
  subgraph Score["Scoring services (Python, ONNX Runtime)"]
    K1 --> S1[flow-scorer<br/>LightGBM + Autoencoder]
    K2 --> S2[log-scorer<br/>template cache + fine-tuned DistilBERT]
    S1 --> K3[(Kafka: alerts.scored)]
    S2 --> K3
  end
  K3 --> C[correlator<br/>Java Kafka Streams<br/>windowed grouping]
  C --> K4[(Kafka: incidents.open)]
  K3 --> CH[(ClickHouse<br/>events + alerts)]
  K4 --> ADM[admission control<br/>priority, budget, verdict cache] --> AG[agent-service<br/>LangGraph multi-agent]
  AG <--> Q[(Qdrant<br/>ATT&CK / Sigma / KEV)]
  AG <--> CH
  AG <--> PG[(Postgres<br/>incidents + checkpoints)]
  AG --> LF[Langfuse]
  AG --> API[FastAPI gateway<br/>SSE]
  API --> UI[Next.js analyst console]
  UI -- approve/reject --> API
  subgraph Ops
    PR[Prometheus] --> GR[Grafana]
  end
  S1 & S2 & C & AG -. metrics .-> PR
  K1 & K2 & K3 & K4 -. dead letters .-> DLQ[(Kafka: *.dlq)]
```

## What exists now

| Piece | Where | Notes |
|---|---|---|
| Compose stack, profiles `core` and `ops` | `docker-compose.yml` | Every service has a healthcheck, a memory limit and `127.0.0.1` ports ([ADR 0001](adr/0001-compose-profiles-and-memory-budget.md)) |
| Kafka topics | `infra/kafka/topics.json`, `make topics` | Auto-create is off ([ADR 0003](adr/0003-topic-partitions-and-retention.md)) |
| Message contracts | `contracts/` | JSON Schema 2020-12 plus examples ([ADR 0002](adr/0002-json-schema-contracts.md)) |
| ClickHouse low-memory config, metrics endpoint, Kafka offset reset | `infra/clickhouse/config.d/` | |
| `sentinel_common` | `services/common/` | Contract validators, settings, JSON logs, `/healthz` + `/metrics`, producer, `BaseConsumer` with DLQ ([ADR 0005](adr/0005-producer-settings.md), [ADR 0008](adr/0008-consumer-error-handling.md)) |
| `replayer` | `services/replayer/`, `make replay` | Runs on the host, so it costs no Docker VM memory ([ADR 0004](adr/0004-raw-topic-keys.md), [ADR 0006](adr/0006-replay-clock-and-jitter.md)) |
| ClickHouse ingestion | `infra/clickhouse/migrations/`, `make ch-migrate` | Kafka engine plus materialized views ([ADR 0007](adr/0007-clickhouse-ingestion.md)) |
| Datasets | `scripts/fetch_data.py`, `make data` | Into `data/` (git-ignored) |
| Prometheus scrape config, Grafana datasource | `infra/prometheus/`, `infra/grafana/provisioning/` | Dashboards arrive with the scorers |
| RAM measurement | `eval/footprint/` | `make footprint PROFILE=...` |
| CI | `.github/workflows/` | Python lint and tests, Compose validation, both with path filters |

## Data flow today

```mermaid
flowchart LR
  F[CIC-IDS2017 CSVs] --> R[replayer<br/>host process]
  L[Loghub BGL, OpenSSH] --> R
  R --> K1[(raw.flows)] & K2[(raw.logs)]
  K1 & K2 -->|Kafka engine| CH[(ClickHouse)]
```

### ClickHouse tables (database `sentinel`)

| Table | Fed from | Sorting key |
|---|---|---|
| `raw_flows` | `raw.flows` | `(src_ip, ts, event_id)` |
| `raw_logs` | `raw.logs` | `(host, ts, event_id)` |
| `alerts_scored` | `alerts.scored` (empty until the scorers exist) | `(coalesce(src_ip, host, ''), ts, event_id)` |
| `kafka_errors` | unparseable messages from all three | `(topic, received_at)` |

Each has a 7-day TTL; the first three are `ReplacingMergeTree` with a `*_queue` Kafka engine table.

## Compose profiles

Measured idle use, median of 5 `docker stats` samples after a 60 s settle. Details per container:
[eval/footprint/report.md](../eval/footprint/report.md).

| Profile | Services | Memory limits (sum) | Measured idle |
|---|---|---:|---|
| `core` | kafka, kafka-ui, redis, postgres, clickhouse, qdrant | 3,508 MB | 1,237 MiB, with the ClickHouse Kafka consumers (`make footprint PROFILE=core`, 2026-12-19; 994 MiB before the ClickHouse ingestion was added) |
| `ops` | prometheus, grafana | 768 MB | 340 MiB on top of core (`make footprint PROFILE=core,ops`, 2026-12-19) |
| `ml` (planned) | mlflow | — | — |
| `app` (planned) | scorers, correlator | — | — |
| `agents` (planned) | agent-service, gateway | — | — |
| `ui` (planned) | console | — | — |

## Ports (host side, all bound to 127.0.0.1)

| Port | Service |
|---|---|
| 9094 | Kafka (EXTERNAL listener; containers use `kafka:9092`) |
| 8080 | Kafka UI |
| 6379 | Redis |
| 5432 | Postgres |
| 8123 / 9000 | ClickHouse HTTP / native |
| 6333 / 6334 | Qdrant HTTP / gRPC |
| 9090 | Prometheus |
| 3000 | Grafana |
| 9101 | Replayer metrics (host process, only while replaying; listens on all interfaces so Prometheus can reach it) |

## Topics

| Topic | Partitions | Key | Contract |
|---|---:|---|---|
| `raw.flows` | 6 | `flow_id` (hash of the 5-tuple) | [raw.flows](../contracts/raw.flows.schema.json) |
| `raw.logs` | 6 | hash(host, line) | [raw.logs](../contracts/raw.logs.schema.json) |
| `alerts.scored` | 6 | `src_ip`, or `host` | [alerts.scored](../contracts/alerts.scored.schema.json) |
| `incidents.open` | 3 | `incident_id` | [incidents.open](../contracts/incidents.open.schema.json) |
| `actions.requested` | 1 | `incident_id` | [actions.requested](../contracts/actions.requested.schema.json) |
| `raw.flows.dlq`, `raw.logs.dlq`, `alerts.scored.dlq`, `incidents.open.dlq` | 1 each | original key | none: original bytes plus `dlq.*` headers |
