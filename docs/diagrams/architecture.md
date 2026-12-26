# Diagrams

Two views of the system: the whole pipeline, and the investigator's graph. The text that explains
them is in [architecture.md](../architecture.md).

## The pipeline

Solid arrows carry data, dotted arrows are lookups. The numbers 1 to 6 are the approval flow: a
proposal that passed the action gate waits in Postgres until the analyst decides, and only then
does the run continue.

```mermaid
flowchart TB
  subgraph ING["Ingest (host process)"]
    DS["Public datasets<br/>CIC-IDS2017 flows,<br/>BGL and OpenSSH logs"] --> RP["replayer<br/>replay clock, rate cap, jitter"]
  end

  RP --> RF[("raw.flows<br/>6 partitions")]
  RP --> RL[("raw.logs<br/>6 partitions")]

  subgraph SCO["Scoring (Python, ONNX Runtime)"]
    FS["flow-scorer<br/>LightGBM + autoencoder,<br/>SHAP on alerts"]
    LS["log-scorer<br/>template cache +<br/>DistilBERT"]
  end
  RF --> FS
  RL --> LS
  ML[("MLflow<br/>model registry")] -. "verified hot reload" .-> FS & LS
  FS & LS <-. "alert dedupe" .-> RD1[("Redis")]
  FS & LS --> AS[("alerts.scored<br/>6 partitions")]

  AS --> CO["correlator<br/>Java, Kafka Streams,<br/>exactly-once v2"]
  CO --> IO[("incidents.open<br/>3 partitions")]

  RF & RL & AS & IO --> CH[("ClickHouse<br/>events, alerts, incidents")]

  subgraph AGT["Investigator (agent-service)"]
    AD["admission control<br/>priority queue, cap of 2,<br/>hourly budget, verdict cache"]
    GR["LangGraph graph<br/>(next diagram)"]
    EX["executor<br/>records only"]
    AD --> GR
    GR -- "6. all decided" --> EX
  end
  IO --> AD
  GR <-. "text-to-SQL: parser guard,<br/>read-only user" .-> CH
  GR <-. "RAG: dense + BM25,<br/>fused, reranked" .-> QD[("Qdrant<br/>ATT&CK, Sigma, KEV")]
  GR -- "1. report and<br/>gated proposals" --> PG[("Postgres<br/>reports, proposals,<br/>decisions, checkpoints,<br/>audit")]
  EX -- "audit row" --> PG
  EX -- "simulated: true" --> AR[("actions.requested<br/>1 partition")]
  AR --> NO["nothing consumes it:<br/>no firewall, host or network<br/>is ever changed"]

  subgraph PPL["People"]
    GW["gateway (FastAPI)<br/>sign-in, REST, live stream"]
    UI["console (Next.js)"]
    AN(["analyst"])
    GW <--> UI
    UI <-- "3. approve or reject" --> AN
  end
  PG -- "2. shown to the analyst" --> GW
  GW -- "4. decision row" --> PG
  PG -- "5. resumes the run" --> GR
  AS & IO -. "live ticker" .-> GW
```

Left out to keep it readable:

- **Dead letters.** Messages that break their contract go to `raw.flows.dlq`, `raw.logs.dlq`,
  `alerts.scored.dlq` or `incidents.open.dlq`.
- **Model requests.** With the default backend, model requests and answers also pass through
  Postgres ([ADR 0027](../adr/0027-model-tier-exchange.md)).
- **Monitoring.** Prometheus scrapes every service and Grafana shows the dashboards.
- **The correlator's internal topics**; see
  [The correlation path](../architecture.md#the-correlation-path).
- **The approval path without a console**: `make decide` writes the same decision rows.

## The investigator's graph

Taken from `build_graph` in
[`services/investigator/src/investigator/graph.py`](../../services/investigator/src/investigator/graph.py).
Node names are the names in the code.

```mermaid
flowchart TB
  START([START]) --> triage["<b>triage</b><br/>cheap model"]
  triage -- "degraded:<br/>the hour's budget is spent" --> finalize
  triage --> enricher["<b>enricher</b><br/>no model: history, alert counts,<br/>assets"]
  triage --> investigator["<b>investigator</b><br/>cheap model writes SQL,<br/>the guard checks it"]
  triage --> knowledge["<b>knowledge</b><br/>no model: searches the<br/>knowledge base"]
  enricher & investigator & knowledge --> analyst["<b>analyst</b><br/>strong model: verdict with citations,<br/>checked against the evidence"]
  analyst --> responder["<b>responder</b><br/>strong model: proposes actions"]
  responder --> gate{"<b>gate</b><br/>no model: checks each<br/>action's target"}
  gate -- "at least one allowed" --> approval[/"<b>approval</b><br/>interrupt: waits for<br/>a person"/]
  gate -- "nothing allowed" --> finalize
  approval --> executor["<b>executor</b><br/>simulated: message + audit row"]
  executor --> finalize["<b>finalize</b><br/>saves the report and steps"]
  finalize --> END([END])
```

- The three middle nodes run in parallel, and `analyst` starts when all three are done.
- Text that comes from logs, alerts, query results or an earlier model answer is sanitised and
  quarantined before it enters a prompt
  ([ADR 0030](../adr/0030-injection-defence-and-action-gate.md)).
- `approval` always pauses the run. With the default backend, the four nodes that use a model also
  pause until their request is answered ([ADR 0027](../adr/0027-model-tier-exchange.md)). The state
  is checkpointed in Postgres, so a paused run survives a restart.
- `investigator` and `analyst` ask the model once more when a query fails or a claim is not backed
  by the evidence. The analyst's claims that still fail are listed in the report.
- A verdict cache hit never enters the graph
  ([ADR 0028](../adr/0028-admission-control.md)).
- Follow-up questions use a second, smaller graph that proposes no actions:
  `retrieve`, `sql_plan`, `answer_question`, `finalize`
  ([`followup.py`](../../services/investigator/src/investigator/followup.py),
  [ADR 0036](../adr/0036-follow-up-chat.md)).
