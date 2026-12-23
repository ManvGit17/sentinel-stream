# Architecture

Status: the infrastructure (`core`, `ops`), the topics, the contracts, the shared library, the
replayer, ClickHouse ingestion, the training pipeline, the model registry, the flow and log
scorers and the correlator exist. The scorers run **stand-in models** from a CPU dry run (the real
models need the Kaggle runs), so alert and incident counts are pipeline observations, not detection
results. There are no agents yet. This file is updated as each part of the system is added.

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
| Prometheus scrape config, Grafana datasource and dashboard | `infra/prometheus/`, `infra/grafana/` | The Scorers and Correlator dashboards are generated from `eval/scoring/panels.py` and `eval/correlation/panels.py` |
| Model training and tooling | `ml/`, `make ml-prepare`, `make ml-dryrun` | Data prep, training, ONNX export, parity, bundles, registry client ([ADR 0009](adr/0009-flow-data-split.md), [ADR 0010](adr/0010-flow-model-design.md), [ADR 0011](adr/0011-log-model.md)) |
| Kaggle notebooks | `ml/notebooks/`, `make kaggle-bundle` | [Runbook](kaggle.md) |
| Model registry | `mlflow`, profile `ml` | [ADR 0012](adr/0012-training-and-artifact-pipeline.md) |
| Detection evaluation | `eval/detection/` | Recomputes every metric from the ONNX files |
| Scoring services | `services/scorers/`, profile `app` | `flow-scorer` and `log-scorer`: one image, two entry points ([ADR 0013](adr/0013-scoring-service-design.md), [0014](adr/0014-model-loading-and-hot-reload.md), [0015](adr/0015-template-cache-and-alert-dedupe.md), [0016](adr/0016-shap-on-alerts.md)). Built; running with stand-in models |
| Scoring checks | `eval/scoring/` | `make check-scoring`, `make reload-demo`, `make bench-scoring` |
| Correlator | `services/correlator/`, profile `app` | Java 25, Spring Boot, Kafka Streams with exactly-once v2 ([ADR 0017](adr/0017-correlator-design.md), [0018](adr/0018-sessions-and-emission.md), [0019](adr/0019-second-correlation-key-and-merging.md), [0020](adr/0020-exactly-once-v2.md), [0021](adr/0021-attack-map-and-severity.md)) |
| Correlation checks | `eval/correlation/` | `make scenario`, `make check-correlation`; the Correlator dashboard is generated from `eval/correlation/panels.py` |
| RAM measurement | `eval/footprint/` | `make footprint PROFILE=...` |
| CI | `.github/workflows/` | Python lint and tests; Java format, unit and integration tests; Compose validation and the app image builds; with path filters |

## Data flow today

```mermaid
flowchart LR
  F[CIC-IDS2017 CSVs] --> R[replayer<br/>host process]
  L[Loghub BGL, OpenSSH] --> R
  R --> K1[(raw.flows)] & K2[(raw.logs)]
  K1 & K2 -->|Kafka engine| CH[(ClickHouse)]
  K1 --> S1[flow-scorer] --> K3[(alerts.scored)]
  K2 --> S2[log-scorer] --> K3
  K3 -->|Kafka engine| CH
  K3 --> C[correlator] --> K4[(incidents.open)]
  K4 -->|Kafka engine| CH
  M[(MLflow alias production)] -. poll, verify, swap .-> S1 & S2
  S1 & S2 <-. alert dedupe .-> RD[(Redis)]
```

### The scoring path

A scorer reads `raw.flows` (or `raw.logs`) through `BaseConsumer`, in micro-batches of at most 64
messages or 50 ms. The batch handler scores the batch with ONNX Runtime and builds an alert for
every event a model flagged; events that were not flagged are counted but not published. The
alerts are checked against Redis (one pipelined round trip for the whole batch), sent to
`alerts.scored` keyed by source IP (or host), flushed, and only then marked in Redis. The consumer
commits after the handler returns, so delivery is at least once and a redelivered event produces
the same alert id. ClickHouse consumes `alerts.scored` itself.

The flow scorer flags an event when the calibrated classifier probability is above tau1 or the
autoencoder's reconstruction error is above tau2, and explains classifier alerts with SHAP values
from the native LightGBM booster. The log scorer normalises each BGL line exactly as in training,
looks its hash up in an in-process LRU cache, and sends only unseen templates to the model. Each
scorer polls the registry alias and swaps in a new model version, after checking its hashes,
signature and parity sample, without a restart.

Metrics (Prometheus, per scorer port): `scorer_events_total`, `scorer_alerts_total`,
`scorer_inference_seconds`, `scorer_batch_seconds`, `scorer_event_lag_seconds`,
`log_cache_hits_total`, `log_cache_misses_total`, `shap_seconds`, `dedupe_suppressed_total`,
`model_info`, `model_reload_failures_total`, plus the consumer metrics. The Grafana dashboard
"Scorers" (`sentinelstream-scorers`) shows throughput, alerts, inference p50/p95, event lag, the
cache hit rate, dead letters, model versions and reload failures.

### The correlation path

The correlator is one Kafka Streams application that turns alerts into incidents. Every step from
reading `alerts.scored` to writing `incidents.open` is one Kafka transaction
([ADR 0020](adr/0020-exactly-once-v2.md)).

```mermaid
flowchart LR
  A[(alerts.scored<br/>6 partitions)] --> S[sessions by src_ip<br/>store src-sessions]
  A -->|re-key by destination| D[(by-dst<br/>6 partitions)] --> T[sessions by dst_host<br/>store dst-sessions]
  S & T --> C[(candidates<br/>1 partition)] --> M[merge and suppress<br/>stores incidents, alert-index, redirects]
  M --> I[(incidents.open<br/>3 partitions)]
  A -. rejected by the contract .-> Q[(alerts.scored.dlq)]
```

- **Sessions** ([ADR 0018](adr/0018-sessions-and-emission.md)) end after a 5 minute gap (plus 60 s
  grace), after 30 minutes, or at 500 alerts. A session that reaches high severity is also sent
  early and stays open. Alerts are deduplicated by `event_id`.
- **Two keys** ([ADR 0019](adr/0019-second-correlation-key-and-merging.md)): the source IP, and the
  destination host (which needs 3 distinct sources, or a log alert). Candidates that share an alert
  are merged into one incident.
- **ATT&CK and severity** ([ADR 0021](adr/0021-attack-map-and-severity.md)) come from a
  label-to-technique map; it is a guess from the label, not a finding.
- **Revisions**: each emit with new content adds 1 to `revision`. Consumers keep the highest
  revision per `incident_id`.
- **State** is in memory with changelog topics, so it survives a restart.

Metrics (port 9104): `correlator_alerts_total`, `correlator_open_sessions`,
`correlator_sessions_closed_total`, `correlator_sessions_dropped_total`,
`correlator_incidents_emitted_total`, `correlator_merges_total`, `correlator_suppressed_total`,
`correlator_duplicate_alerts_total`, `correlator_late_alerts_total`,
`correlator_rejected_alerts_total`, `correlator_unmapped_labels_total` and the Kafka Streams client
metrics. The Grafana dashboard is "Correlator" (`sentinelstream-correlator`).

### ClickHouse tables (database `sentinel`)

| Table | Fed from | Sorting key |
|---|---|---|
| `raw_flows` | `raw.flows` | `(src_ip, ts, event_id)` |
| `raw_logs` | `raw.logs` | `(host, ts, event_id)` |
| `alerts_scored` | `alerts.scored` | `(coalesce(src_ip, host, ''), ts, event_id)` |
| `incidents_open` | `incidents.open` | `incident_id` (keeps the highest `revision`; query with `FINAL`) |
| `kafka_errors` | unparseable messages from all four | `(topic, received_at)` |

The message tables are `ReplacingMergeTree`, each fed by a `*_queue` Kafka engine table. They have
a 7-day TTL, except `incidents_open` with 30 days.

## Models

```mermaid
flowchart LR
  P[make ml-prepare<br/>local] --> K[Kaggle notebooks<br/>CPU and T4]
  K --> B[bundle: ONNX, metrics,<br/>manifest, parity sample]
  B --> I[make ml-import<br/>verify + local parity]
  I --> M[(MLflow<br/>alias candidate)]
  M --> PR[make ml-promote<br/>alias production]
```

ONNX signatures, the contract for the scorers (`F` = 82 flow features in `feature_list.json`
order, `C` = classes in `classes.json` order):

| Model | Inputs | Outputs |
|---|---|---|
| `flow-clf` | `features` float32 [N, F], NaN allowed | `label` int64 [N]; `probabilities` float32 [N, C] |
| `flow-ae` | `features` float32 [N, F] | `recon_error` float32 [N] |
| `log-clf` | `input_ids`, `attention_mask` int64 [N, L] | `logits` float32 [N, 2] |

## Compose profiles

Measured idle use, median of 5 `docker stats` samples after a 60 s settle. Details per container:
[eval/footprint/report.md](../eval/footprint/report.md).

| Profile | Services | Memory limits (sum) | Measured idle |
|---|---|---:|---|
| `core` | kafka, kafka-ui, redis, postgres, clickhouse, qdrant | 3,508 MB | 1,237 MiB, with the ClickHouse Kafka consumers (`make footprint PROFILE=core`, 2026-12-19; 994 MiB before the ClickHouse ingestion was added) |
| `ops` | prometheus, grafana | 768 MB | 340 MiB on top of core (`make footprint PROFILE=core,ops`, 2026-12-19) |
| `ml` | mlflow | 768 MB | 398 MiB (`make footprint PROFILE=ml`, 2026-12-20; registry with four dry-run models) |
| `app` | flow-scorer, log-scorer, correlator | 2,048 MB | 747 MiB for the three services (correlator 367 of 768 MiB, flow-scorer 161 of 512, log-scorer 219 of 768); 3,144 MiB for `core,ops,ml,app` together (`make footprint PROFILE=core,ops,ml,app`, 2026-12-22) |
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
| 5000 | MLflow (`MLFLOW_PORT` changes the host port) |
| 9090 | Prometheus |
| 3000 | Grafana |
| 9102 / 9103 | flow-scorer / log-scorer `/healthz` and `/metrics` |
| 9104 | correlator `/healthz` and `/metrics` |
| 9101 | Replayer metrics (host process, only while replaying; listens on all interfaces so Prometheus can reach it) |

## Topics

| Topic | Partitions | Key | Contract |
|---|---:|---|---|
| `raw.flows` | 6 | `flow_id` (hash of the 5-tuple) | [raw.flows](../contracts/raw.flows.schema.json) |
| `raw.logs` | 6 | hash(host, line) | [raw.logs](../contracts/raw.logs.schema.json) |
| `alerts.scored` | 6 | `src_ip`, or `host` | [alerts.scored](../contracts/alerts.scored.schema.json) |
| `incidents.open` | 3 | `incident_id` | [incidents.open](../contracts/incidents.open.schema.json) |
| `actions.requested` | 1 | `incident_id` | [actions.requested](../contracts/actions.requested.schema.json) |
| `raw.flows.dlq`, `raw.logs.dlq`, `alerts.scored.dlq`, `incidents.open.dlq` | 1 each | original key | none: original bytes plus `dlq.*` headers (`alerts.scored.dlq`, written by the correlator, has Kafka Streams' `__streams.errors.*` headers) |

The correlator also creates its own internal topics, all prefixed `correlator-`: the `by-dst` (6
partitions) and `candidates` (1) repartition topics and one changelog per state store. These are the
exception to `make topics` ([ADR 0017](adr/0017-correlator-design.md)).
