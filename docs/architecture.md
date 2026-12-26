# Architecture

Status: the infrastructure (`core`, `ops`), the topics, the contracts, the shared library, the
replayer, ClickHouse ingestion, the training pipeline, the model registry, the flow and log
scorers, the correlator, the knowledge base and the investigator (the agent layer) exist. The scorers run **stand-in models** from a CPU dry run (the real
models need the Kaggle runs), so alert and incident counts are pipeline observations, not detection
results. The gateway and the console exist, and the scorers and the investigator also run on a local
Kubernetes cluster ([Kubernetes](#kubernetes)). This file is updated as each part of the system is added.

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
| Correlation checks | `eval/correlation/` | `make scenario`, `make check-correlation`, `make correlator-memory` ([memory report](../eval/correlation/memory.md)); the Correlator dashboard is generated from `eval/correlation/panels.py` |
| Knowledge base | `services/rag/`, `make rag-index`, `make rag-search` | A library over Qdrant; see [Knowledge base](#knowledge-base) |
| Retrieval evaluation | `eval/rag/` | `make eval-rag`, `make eval-rag-judge` |
| Investigator | `services/investigator/`, profile `agents` | LangGraph graph, admission control, SQL guard, injection defences, approval; see [Agent layer](#agent-layer) |
| Investigator checks | `eval/agents/` | `make check-agent-scenario`, `make check-trace`, `make burst`, `make check-burst` |
| RAM measurement | `eval/footprint/` | `make footprint PROFILE=...` |
| Kubernetes deployment | `deploy/`, `scripts/k8s.py`, `make k8s-up` | A Helm chart on kind, KEDA, and a bridge to the Compose containers; see [Kubernetes](#kubernetes) |
| Overview dashboard | `infra/grafana/dashboards/overview.json` | Throughput, how far the scorers are behind, inference time, dead letters, admission queue, estimated cost per incident |
| CI | `.github/workflows/` | Python lint and tests; Java format, unit and integration tests; Compose validation; all five image builds, published only for a tag or a manual run; the chart on kind with a smoke test ([ADR 0045](adr/0045-ci-images-and-kind-smoke-test.md)) |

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

The log scorer runs its network on at most 16 rows at a time, both when it checks a new bundle and
when it serves, so its memory does not grow with the number of messages. With a model of full size it
peaked at 887 MiB while two copies were loaded, as during a reload, and its limit is that plus 25%
(`make scorer-memory`, [memory report](../eval/scoring/memory.md); random weights, so it says nothing
about quality).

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
- **State** is in memory with changelog topics, so it survives a restart. It is bounded by time (2
  hours without an update) and by count: an incident with 2,000 alerts takes in no further incidents,
  and above 50,000 retained alerts the longest-idle incidents are dropped
  (`correlator_evicted_incidents_total`).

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

`raw_flows_queue` reads in blocks of at most 16,384 rows: a flow row is large, and the default block
of about a million rows did not fit in ClickHouse's memory once a backlog had built up
([ADR 0041](adr/0041-kafka-engine-block-size.md)).

## Knowledge base

`services/rag` (package `rag`) is a library with a command line, not a service: the agent layer
imports its `Retriever`. There is no new container or profile; it uses Qdrant v1.21.0 from
`core`. With both collections loaded, Qdrant idled at 181 MiB of its 384 MiB limit
(`make footprint PROFILE=core`, 2026-12-24).

```mermaid
flowchart LR
  A[ATT&CK STIX v20.2] & S[Sigma r2026-07-01] & K[CISA KEV] --> P[parsers]
  P --> C[one chunk per section<br/>at most 480 tokens]
  C --> E[dense bge-small<br/>sparse BM25]
  E --> Q[(Qdrant kb_structured)]
  QR[query + optional filter] --> D[dense top 50] & B[BM25 top 50]
  Q --> D & B
  D & B --> F[reciprocal-rank fusion] --> R[cross-encoder<br/>top 20] --> O[documents]
```

- **Sources** (`make rag-data`): pinned versions, checked by sha256, in `data/raw/rag/`. One
  document per live ATT&CK technique (overview, detection, mitigations), per Sigma rule and per KEV
  entry ([ADR 0022](adr/0022-knowledge-corpus-and-chunking.md)).
- **Collections** (`make rag-index`): `kb_structured` is the one that gets used; `kb_fixed` (fixed
  256-token windows) exists only for the comparison. What was built is recorded in
  `data/rag/index_manifest.json`.
- **Retrieval** ([ADR 0023](adr/0023-hybrid-retrieval.md)): the filter on `tactic`, `technique_id`
  or `source` applies inside both searches, and results are collapsed to one hit per document.
- **Evaluation** (`make eval-rag`, `make eval-rag-judge`): hit@5 and MRR on a 60-question gold set,
  and RAGAS with a Claude Code subagent as the judge. The numbers are in
  [eval/rag/report.md](../eval/rag/report.md)
  ([ADR 0024](adr/0024-reranker-choice.md), [ADR 0025](adr/0025-rag-evaluation-and-judge.md)).

## Agent layer

`services/investigator` consumes `incidents.open`, decides what to investigate and when, and works
each incident through a LangGraph graph ([ADR 0026](adr/0026-investigator-graph.md)).

```mermaid
flowchart LR
  K[(incidents.open)] --> A[admission<br/>priority queue, cap,<br/>budget, verdict cache]
  A --> T[triage]
  T -- degraded --> F[finalize]
  T --> E[enricher] & I[investigator<br/>text-to-SQL] & N[knowledge]
  E & I & N --> V[analyst] --> R[responder] --> G[action gate]
  G -- allowed --> H[approval<br/>interrupt] --> X[executor<br/>simulated] --> F
  G -- nothing allowed --> F
  X --> Q[(actions.requested)]
```

- **Admission** ([ADR 0028](adr/0028-admission-control.md)): a Redis sorted set ordered by arrival
  time minus a head start for severity; at most `AGENT_MAX_ACTIVE` (2) runs active; an hourly
  budget on estimated cost, after which runs are triage only; a 24-hour verdict cache by incident
  fingerprint.
- **Model calls** ([ADR 0027](adr/0027-model-tier-exchange.md)): a node that needs a model stores an
  API-shaped request and pauses. A Claude Code session answers in rounds: `make llm-round`, one
  subagent per batch file in `data/agents/exchange/`, `make llm-submit FILE=...`, and the service
  resumes the run. `make agents-status` shows what is waiting. Token and cost figures are estimates.
- **Queries** ([ADR 0029](adr/0029-text-to-sql-guardrails.md)): a read-only ClickHouse user with a
  restrictive settings profile (`make ch-migrate ch-agent-user`) behind a `sqlglot` guard that
  accepts one `SELECT` with listed functions only. The service reads the column names it offers the model as that user too, so it holds no ClickHouse
  admin password.
- **Injection** ([ADR 0030](adr/0030-injection-defence-and-action-gate.md)): log-firewall
  sanitising and quarantine on untrusted text, and a gate on every proposed action against the lab
  asset list (`infra/agents/assets.yaml`). A host that is not on the list may not be isolated, and
  a proposal that cites evidence the run never collected is blocked.
- **Approval** ([ADR 0031](adr/0031-human-approval-and-simulated-execution.md)):
  `make decide ARGS="--incident ... --proposal ... --decision approved --analyst you"`. Actions are
  only recorded: `actions.requested` with `simulated: true` and an audit row.
- **Tables** (schema `investigator`, `make pg-migrate`): `incidents`, `reports`, `steps`,
  `proposals`, `decisions`, `action_audit`, `admission_log`, `llm_exchange`; LangGraph's checkpoint
  tables are in `public`.
- **Database roles** ([ADR 0046](adr/0046-postgres-service-roles.md), `make pg-migrate pg-users`):
  the service connects as `investigator_service`, which reads decisions but cannot write them and
  cannot change audit rows; the gateway connects as `gateway_service`, which cannot write audit rows
  or create users. The host tools use the owner.
- **Metrics** on port 9105 (`inv_*`: queue depth and wait, active runs, estimated spend, cache hits,
  runs by outcome, model requests, gate blocks) and the Investigator Grafana dashboard.
- **Langfuse** (optional): with `LANGFUSE_*` keys in `.env`, one trace per incident revision, with a
  span per node and a generation per model call, and the four prompts versioned
  (`make agent-prompts-push`; the files in `services/investigator/prompts/` are the source). Without
  keys, tracing is off and the files are used. Trace data is stored by Langfuse Cloud. Tracing has
  not yet been checked against Langfuse Cloud (`make check-trace` has not been run).

## Gateway and console

```mermaid
flowchart LR
  B[browser] --> C[console<br/>Next.js :3100]
  C -- /api --> G[gateway<br/>FastAPI :8000]
  K[(alerts.scored<br/>incidents.open)] --> G
  P[(Postgres)] -- tables + inv_events --> G
  G -- decisions, follow-ups, requeues --> P
  P <--> I[agent-service]
  CH[(ClickHouse<br/>gateway_ro)] --> G
  G --> R[(Redis<br/>logins, logouts)]
```

- **Gateway** ([ADR 0032](adr/0032-gateway-design.md)): the only door for people. It reads what the
  investigator wrote, records decisions, follow-up questions and requeues, and streams alerts and
  changes over Server-Sent Events. It never runs a graph.
- **Sign-in** ([ADR 0033](adr/0033-authentication-and-roles.md)): a JWT in an `HttpOnly`,
  `SameSite=Strict` cookie, argon2id passwords, roles `analyst` and `admin`, a required header on
  every `POST`, a login limit with a fixed number of counters, and at most two password hashes at
  once. Each request reads the account again, so a disabled user is refused at once. The service
  refuses to start with a placeholder secret from `.env.example`. `make ch-gateway-user
  gateway-users` creates the users. The API documentation is off unless `GATEWAY_DOCS=true`.
- **Console** ([ADR 0034](adr/0034-console.md)): a live ticker, the incident list, and one page per
  incident (timeline, model features, ATT&CK techniques, report, agent steps, proposals, follow-up
  chat). The browser talks only to the console, which proxies the API routes under `/api` to the
  gateway, and nothing else.
- **Follow-ups** ([ADR 0036](adr/0036-follow-up-chat.md)): a second small graph in the
  investigator.
- **Demo and end-to-end test** ([ADR 0035](adr/0035-scripted-demo-backend.md)): `make demo` and
  `make e2e` switch the investigator to fixed scripted answers (no model), labelled in the console
  and in every report; `make agents-exchange` switches back. See [demo.md](demo.md).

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

## Evaluation

[eval/README.md](../eval/README.md) is the index: one table per area, each number copied from a
report that a script in `eval/` wrote (`make eval-readme-check` checks it).

Before they measure or send traffic, `make demo`, the load harnesses and the scale demo check that
each consumer group they rely on has a member. A group with no member can show a low lag while
nothing reads the topic (`eval/groups.py`).

- **Agent quality** ([ADR 0037](adr/0037-agent-quality-evaluation.md)): 30 labelled cases run
  in-process under two model setups and two prompt versions, through the same graph and exchange.
  Their reports, steps and proposals are marked with an `eval_run` column, which the service and
  the gateway skip.
- **Agent-tier capacity** ([ADR 0038](adr/0038-agent-tier-capacity-method.md)): incidents fed at
  fixed rates to the scripted backend with a simulated model delay and a notional cost.
- **Scorer load** ([ADR 0039](adr/0039-scorer-load-test-method.md)): `make load`. It needs the
  trained models.

## Kubernetes

The app services also run on a local [kind](https://kind.sigs.k8s.io/) cluster from a Helm chart
(`deploy/helm/sentinelstream`). Kafka and the data stores stay in Compose, because a second broker
does not fit in the Docker VM's 6 GB ([ADR 0042](adr/0042-kind-with-the-data-stores-in-compose.md)).

```mermaid
flowchart LR
  RP[replayer<br/>host process] --> K
  subgraph Compose
    K[(Kafka)]
    D[(Redis, Postgres, ClickHouse,<br/>Qdrant, MLflow)]
    P[Prometheus]
  end
  subgraph kind["kind node, on the Compose network"]
    B[Services + EndpointSlices<br/>kafka, redis, mlflow, ...]
    F["flow-scorer StatefulSet<br/>1 to 6 pods"]
    L["log-scorer StatefulSet<br/>1 to 6 pods"]
    A[agent-service<br/>1 pod]
    KE[KEDA]
  end
  F & L & A --> B
  B --> K & D
  KE -- group lag --> K
  KE -- inv_queue_depth --> P
  P -- node port --> A
  KE -. replicas .-> F & L
```

- **The bridge** gives each Compose container its usual name inside the cluster, so the services keep
  their settings. It has to be repeated after Compose restarts a container (`make k8s-bridge`).
- **The scorers scale on consumer lag**: one replica per 500 messages, at most one per partition
  ([ADR 0043](adr/0043-flow-scorer-scaling.md)). The pod name is the static member id, and the
  cooperative-sticky assignor moves only the partitions that have to move.
- **The investigator does not scale yet.** KEDA reads its queue depth, but it stays at one replica: a
  second one would repeat work in progress ([ADR 0044](adr/0044-investigator-scaling-signal.md)).
- The correlator, the gateway and the console have templates that are linted and rendered, but they
  were not run on the cluster.
- The Compose profiles `app` and `agents` must be down while the chart is installed, or both copies
  share the consumer groups.

**Measured** ([scale report](../eval/k8s/scale_report.md), one run with stand-in models): under load
the flow scorer went from 1 to 6 replicas, all ready 87 s after the high load began. The lag peaked at
186,111 messages and was gone 378 s after the load ended; 64 s later one replica was left. All
rebalances were cooperative. Six replicas drained 484 events/s together, limited by the one laptop
they share (ADR 0043).

**Memory:** the kind node used 1,918 MiB idle (control plane, KEDA, two scorers with stand-in models, the investigator),
and 3,309 MiB with `core,ml,ops` (`make footprint PROFILE=core,ml,ops` with the chart installed,
2026-12-25). During the scaling run all containers together reached at most 4,416 of the VM's
5,923 MiB.

## Compose profiles

Measured idle use, median of 5 `docker stats` samples after a 60 s settle. Details per container:
[eval/footprint/report.md](../eval/footprint/report.md).

| Profile | Services | Memory limits (sum) | Measured idle |
|---|---|---:|---|
| `core` | kafka, kafka-ui, redis, postgres, clickhouse, qdrant | 3,508 MB | 1,364 MiB, with the ClickHouse Kafka consumers and the knowledge base loaded (`make footprint PROFILE=core`, 2026-12-24; qdrant 181 of 384 MiB) |
| `ops` | prometheus, grafana | 768 MB | 340 MiB on top of core (`make footprint PROFILE=core,ops`, 2026-12-19) |
| `ml` | mlflow | 768 MB | 398 MiB (`make footprint PROFILE=ml`, 2026-12-20; registry with four dry-run models) |
| `app` | flow-scorer, log-scorer, correlator | 2,368 MB | 775 MiB for the three services, the scorers with stand-in models (correlator 488 of 704 MiB, holding the state of the day's runs, flow-scorer 178 of 512, log-scorer 108 of 1,152; `make footprint PROFILE=core,ml,app,agents,ui`, 2026-12-26). The correlator's limit comes from its peak under a long attack (`make correlator-memory`, [memory report](../eval/correlation/memory.md)) |
| `agents` | agent-service | 1,280 MB | 421 MiB idle; highest sample 772.5 MiB during the agent-tier load matrix (`make agent-load`, [load report](../eval/agents/load_report.md)), and the limit is 1.5 times that, rounded up; 2,388 MiB for `core,ops,ml,app,agents` together, with stand-in models in the scorers (`make footprint PROFILE=core,ml,app,agents,ops`, 2026-12-24) |
| `ui` | gateway, console | 512 MB | 192 MiB (gateway 84 of 256 MiB, console 109 of 256); 3,475 MiB for `core,ml,app,agents,ui` together, with stand-in models in the scorers (`make footprint PROFILE=core,ml,app,agents,ui`, 2026-12-26) |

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
| 9105 | agent-service `/healthz` and `/metrics` |
| 8000 | gateway (API, `/healthz`, `/metrics`; `/docs` with `GATEWAY_DOCS=true`) |
| 3100 | console |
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
