# SentinelStream

SentinelStream is a real-time security pipeline that goes from raw network flows and system logs to
a decision a person signs off. Events stream through **Kafka**; ONNX models (LightGBM, an
autoencoder and a fine-tuned DistilBERT) score each one; a **Java Kafka Streams** service groups the
alerts into incidents; and a small **LangGraph** agent layer investigates each incident with
retrieval over MITRE ATT&CK and guarded text-to-SQL. An analyst approves or rejects every proposed
action in a web console. Actions are **only simulated**, and the logs the agent reads are treated as
hostile input. The whole stack runs on a 16 GB laptop.

> **Status.** The pipeline works end to end. The scorers currently run **stand-in models** from a
> small CPU dry run, so there are no detection results yet. See [What is not done](#what-is-not-done).

## Architecture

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
    GR["LangGraph graph<br/>(see docs/diagrams)"]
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

The numbers 1 to 6 are the approval flow. The investigator's own graph is in
[docs/diagrams/architecture.md](docs/diagrams/architecture.md), and the full description in
[docs/architecture.md](docs/architecture.md).

## Run it in 5 commands

You need Docker Desktop with about 6 GB for its VM, GNU make and
[uv](https://docs.astral.sh/uv/). The first run downloads the datasets (about 390 MB), the
knowledge-base sources, the retrieval models (about 1.2 GB) and the Python packages.

```
make env data rag-data ml-dryrun build
make up PROFILE=core,ml
make topics ch-migrate pg-migrate pg-users ch-agent-user ch-gateway-user gateway-users rag-index ml-standin
make up PROFILE=core,ml,app,agents,ui
make demo
```

1. Creates `.env` with random local passwords, downloads the data, trains the small stand-in models
   on the CPU and builds the images.
2. Starts Kafka, the databases and the model registry.
3. Creates the topics, tables and users, builds the knowledge base and registers the stand-in
   models.
4. Starts the scorers, the correlator, the investigator, the gateway and the console.
5. Replays traffic, sends a scripted attack and waits for your decision at <http://127.0.0.1:3100>.
   Log in as `analyst` with `GATEWAY_ANALYST_PASSWORD` from `.env`.

The demo's answers are **scripted by fixed rules, not written by a model**, and the console says so.
`make down` stops everything. More: [the demo](docs/demo.md),
[training the real models](docs/kaggle.md), and `make help` for all targets.

## Kubernetes and autoscaling

The scorers and the investigator also run on a local kind cluster from a Helm chart, while Kafka and
the data stores stay in Compose. KEDA adds flow scorers when the consumer lag grows, up to one per
Kafka partition, and removes them when it is gone. The investigator runs there with one replica.

```
make up PROFILE=core,ml,ops   # app and agents must be down: they share the consumer groups
make k8s-tools                # pinned kind, Helm and kubectl into .tools/, checksums verified
make k8s-up                   # the cluster, KEDA and the bridge to Compose
make k8s-images k8s-install   # build and load the images, install the chart
make k8s-status
make k8s-scale-demo           # about 12 minutes; writes eval/k8s/scale_report.md
make k8s-down
```

In the [measured run](eval/k8s/scale_report.md) the flow scorer went from 1 to 6 replicas, worked off
a lag of 186,111 messages and returned to 1; no running scorer lost all its partitions on the way.
It shows the mechanism, not more throughput: six replicas on one laptop share its CPU, and together
they drained 484 events/s. The scorers use stand-in models for now, and the trained ones will have
learned from lab traffic recorded in 2017, not from a current network.

The stack is split into Compose profiles so it runs on a 16 GB laptop. Measured memory per profile:
[`eval/footprint/report.md`](eval/footprint/report.md).

## Results

Every number comes from a script in `eval/` and can be reproduced with the command next to it. They
are observations from one laptop, not benchmarks. The full index, with conditions, is
[eval/README.md](eval/README.md).

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Flows stored against produced | 66468 of 66468 | replay at speed 30.0 | [report](eval/ingest/report.md) | `make replay-hour`, then `uv run python -m eval.ingest.check_ingest --run-summary eval/ingest/replay_summary.json` | 2026-12-21 |
| Replay rate achieved | 671.4 events/s | the same run; the rate offered, not a limit | [report](eval/ingest/report.md) | `uv run python -m eval.ingest.check_ingest --run-summary eval/ingest/replay_summary.json` | 2026-12-21 |
| Model hot reload | 4.1 s | two stand-in models swapped, container restarts: 0 | [report](eval/scoring/report.md) | `make reload-demo` | 2026-12-21 |
| Log lines answered from the template cache | 99.8% | 32736 hits, 69 misses | [report](eval/scoring/report.md) | `make check-scoring` | 2026-12-21 |
| Attack alerts grouped into one incident | 70 of 70 | synthetic scan, then brute force; 5 duplicates changed nothing | [report](eval/correlation/report.md) | `make scenario`, then `make check-correlation` | 2026-12-22 |
| Burst of incidents, most investigated at once | 2 | 50 synthetic incidents, cap 2: 4 full runs, 33 degraded, 13 from the cache | [report](eval/agents/burst_report.md) | `make burst`, then `make check-burst` | 2026-12-24 |
| Demo, from start to recorded decision | 190.3 s | unattended, scripted answers; 20.1 s of it is the readiness check | [report](eval/demo/demo_run.md) | `make demo ARGS="--auto-approve --record"` | 2026-12-26 |
| Idle memory, everything but monitoring | 3,475 MiB | stand-in models, median of 5 samples, after more than two hours of test runs, VM memory 5,923 MiB | [report](eval/footprint/report.md) | `make footprint PROFILE=agents,app,core,ml,ui` | 2026-12-26 |
| Most flow-scorer replicas under load | 6 (6 ready) | stand-in models, 2000 events/s offered, one replica before and after, one laptop | [report](eval/k8s/scale_report.md) | `make k8s-scale-demo` | 2026-12-25 |

**The agent layer is the slowest stage.** With model latency **simulated** and at most 2
investigations at once, this is the highest incident rate it kept up with. Most incidents at high
rates are answered from the cache or get a short triage only, so these are not
full-investigation rates.

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Highest rate that drained, 2 s per model call | 200/min | simulated latency; of 600 incidents 14 full, 377 cached, 209 degraded | [report](eval/agents/load_report.md) | `make agent-load ARGS="--reset-leftovers"` | 2026-12-25 |
| Highest rate that drained, 5 s per model call | 50/min | simulated latency; of 150 incidents 14 full, 94 cached, 42 degraded | [report](eval/agents/load_report.md) | `make agent-load ARGS="--reset-leftovers"` | 2026-12-25 |
| Highest rate that drained, 10 s per model call | 10/min | simulated latency; of 30 incidents 13 full, 13 cached, 4 degraded | [report](eval/agents/load_report.md) | `make agent-load ARGS="--reset-leftovers"` | 2026-12-25 |

**Provisional.** The questions and labels behind these numbers have not been checked by a person
yet. Brackets are 95% bootstrap intervals; with so few cases they are wide.

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Retrieval hit@5, dense only | 0.567 [0.433, 0.683] | 60 questions, 0 verified | [report](eval/rag/report.md) | `make eval-rag` | 2026-12-24 |
| Retrieval hit@5, dense + BM25 | 0.667 [0.533, 0.783] | 60 questions, 0 verified | [report](eval/rag/report.md) | `make eval-rag` | 2026-12-24 |
| Retrieval hit@5, with the reranker in use | 0.617 [0.483, 0.733] | 60 questions, 0 verified | [report](eval/rag/report.md) | `make eval-rag` | 2026-12-24 |
| Retrieval MRR@10, dense only | 0.372 [0.272, 0.477] | 60 questions, 0 verified | [report](eval/rag/report.md) | `make eval-rag` | 2026-12-24 |
| Retrieval MRR@10, with the reranker in use | 0.546 [0.431, 0.662] | 60 questions, 0 verified | [report](eval/rag/report.md) | `make eval-rag` | 2026-12-24 |
| Agent verdict matches the label, setup A | 0.83 [0.70, 0.97] | 30 synthetic cases, 0 verified; `claude-opus-5-6` with `claude-sonnet-5-6` | [report](eval/agents/quality_report.md) | `make eval-agents-report` | 2026-12-25 |
| Agent verdict matches the label, setup B | 0.90 [0.77, 1.00] | 30 synthetic cases, 0 verified; `claude-sonnet-5-6` with `claude-haiku-5-5` | [report](eval/agents/quality_report.md) | `make eval-agents-report` | 2026-12-25 |

**Pending.** Nothing is claimed for these yet.

| Result | Waits for | Command |
| --- | --- | --- |
| Detection quality of the flow and log models | the trained models | `make eval-detection` |
| Gap between a split by time and a random split | the trained models | `make eval-detection` |
| Scorer throughput, p95 latency and lag at 500 to 5000 events/s | the trained models | `make load` |

## Design decisions

Each one has a record with the alternatives and the consequences. All of them are in
[docs/adr/](docs/adr/).

| Decision | Why | Record |
| --- | --- | --- |
| Compose profiles with a memory limit per service | The stack has to fit a 6 GB VM, so memory is measured | [0001](docs/adr/0001-compose-profiles-and-memory-budget.md) |
| Split the flow data by time inside each day and class | A random split leaks near-duplicates; the gap is reported | [0009](docs/adr/0009-flow-data-split.md) |
| An autoencoder next to the classifier | A classifier cannot name an attack it never saw | [0010](docs/adr/0010-flow-model-design.md), [0013](docs/adr/0013-scoring-service-design.md) |
| Alert ids derived from the event and model | A redelivered event gives the same alert, so at-least-once is enough | [0013](docs/adr/0013-scoring-service-design.md) |
| Verify a model before swapping it in | A bad file is caught before it scores anything | [0014](docs/adr/0014-model-loading-and-hot-reload.md) |
| Own session logic instead of Kafka Streams' windows | Sessions need a size cap and early output for severe incidents | [0018](docs/adr/0018-sessions-and-emission.md) |
| Correlate by source and by target, then merge | Catches one source against many targets and many against one | [0019](docs/adr/0019-second-correlation-key-and-merging.md) |
| Exactly-once in the correlator only | It covers Kafka to Kafka; the edges deduplicate by id | [0020](docs/adr/0020-exactly-once-v2.md) |
| Dense and BM25 search fused by rank, then a small reranker | The larger reranker was slower and no better on these questions | [0023](docs/adr/0023-hybrid-retrieval.md), [0024](docs/adr/0024-reranker-choice.md) |
| A fixed graph, not an agent that picks its own tools | The steps are known, and it is easier to test, cost and resume | [0026](docs/adr/0026-investigator-graph.md) |
| Admission control in front of the agent | A noisy attack must not starve a serious one or spend without limit | [0028](docs/adr/0028-admission-control.md) |
| Text-to-SQL behind a parser and a read-only user | Each layer works even if the other fails | [0029](docs/adr/0029-text-to-sql-guardrails.md) |
| A gate on the action's target, then a person | A model that reads attackers' text cannot be the last check | [0030](docs/adr/0030-injection-defence-and-action-gate.md), [0031](docs/adr/0031-human-approval-and-simulated-execution.md) |

## Safety notes

- **Response actions are simulated.** An approved action is one Kafka message, which the contract
  requires to carry `"simulated": true`, and one audit row. Nothing consumes the message, and no code
  here changes a firewall, a host or a network.
- **Do not point the models at a real network.** They are trained on 2017 lab traffic (CIC-IDS2017)
  and on public supercomputer logs. They need retraining on your own data before their scores mean
  anything there.
- **Logs are hostile input.** Text from logs and alerts is sanitised and quarantined with
  [log-firewall](https://pypi.org/project/log-firewall/) before it reaches a prompt, and
  [an integration test](tests/integration/test_injection.py) checks that a log line ordering a block
  of `0.0.0.0/0` goes nowhere. This lowers the risk and does not remove it: a paraphrased order did
  reach the evidence in one evaluation case. The model did not follow it, but one case proves little.
- **It is a local lab.** Every port is bound to `127.0.0.1`, Kafka has one broker and no
  authentication, and the asset list the gate uses is the dataset's lab network.

## What is not done

- **Detection results.** The scorers run stand-in models until the training runs are finished.
- **Scorer load results**, which need the trained models.
- **Human checks**: 0 of 60 retrieval questions and 0 of 30 agent cases have been verified.
- **No live model API.** Outside the scripted demo, each model request waits until Claude Code
  subagents answer it in rounds ([ADR 0027](docs/adr/0027-model-tier-exchange.md)). No real
  model latency has been measured, and tokens and costs are estimates.
- **Langfuse tracing** is built in, but has not been checked against Langfuse Cloud.
- **Degraded incidents are not picked up again.** They are marked, and an admin can requeue them.
- **No live capture.** Events come from replayed public datasets; there is no pcap or syslog input.
- **OpenSSH logs are stored but not scored**, because the log model is trained on BGL only.

## Documentation

- [Architecture](docs/architecture.md) and [diagrams](docs/diagrams/architecture.md)
- [Architecture decision records](docs/adr/)
- [Evaluation index](eval/README.md)
- [Demo walkthrough](docs/demo.md)
- [Message contracts](contracts/)

## Data

[CIC-IDS2017](https://www.unb.ca/cic/datasets/ids-2017.html) (UNB CIC) in the corrected version of
Engelen et al., "Troubleshooting an Intrusion Detection Dataset: the CICIDS2017 Case Study" (2021),
and the BGL and OpenSSH logs from [Loghub](https://zenodo.org/records/8196385) (CC-BY-4.0). No
dataset rows are committed to this repository.

The knowledge base is built from [MITRE ATT&CK](https://attack.mitre.org/) (The MITRE Corporation,
used under its terms of use), [SigmaHQ rules](https://github.com/SigmaHQ/sigma) (Detection Rule
License) and the [CISA KEV catalogue](https://github.com/cisagov/kev-data) (CC0). The evaluation
files quote short parts of them.
