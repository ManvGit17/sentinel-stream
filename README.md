# SentinelStream

Real-time security pipeline: network flows and system logs stream through **Kafka**, trained models
(LightGBM, an autoencoder and a fine-tuned DistilBERT log classifier, served with ONNX Runtime) score
every event, a **Java Kafka Streams** service groups alerts into incidents, and a small **LangGraph**
agent layer investigates each incident using RAG over MITRE ATT&CK and guarded text-to-SQL. An analyst
approves every response action, and actions are **simulated only**.

> Status: early development. The Kafka backbone, the replayer, ClickHouse ingestion, the training
> pipeline, the flow and log scorers and the Java correlator work. The scorers currently run
> **stand-in models** from a small CPU dry run, so no detection results are reported yet; the agents
> are not built yet. Every number that appears here later will come from a script in `eval/` together with
> the command that produced it.

## Run locally

Requirements: Docker Desktop, GNU make, [uv](https://docs.astral.sh/uv/).

```
make env              # creates .env with random local passwords
make up PROFILE=core  # Kafka, Kafka UI, Redis, Postgres, ClickHouse, Qdrant
make topics           # creates the Kafka topics
make up PROFILE=ops   # Prometheus + Grafana (optional)
make data             # downloads CIC-IDS2017 and Loghub logs (about 390 MB)
make ch-migrate       # ClickHouse tables
make replay-hour      # replays one hour of each dataset into Kafka
make down
```

The scorers read the models from the MLflow registry. With the stand-in models:

```
make up PROFILE=core,ops,ml   # adds MLflow
make ml-standin               # registers and promotes the dry-run models (see docs/kaggle.md)
make build                    # builds the scorers image
make up PROFILE=core,ops,ml,app   # the scorers and the correlator
```

To test the correlator on its own, a script writes a scripted port scan, a brute force and a
distributed brute force straight into `alerts.scored`, and a check reads `incidents.open`:

```
make correlator-test    # Java unit tests (TopologyTestDriver)
make correlator-it      # integration test against a real Kafka (Testcontainers, needs Docker)
make scenario          # about 3.5 minutes of alerts
make check-correlation # waits for the sessions to close, then writes eval/correlation/report.md
```

The stack is split into Compose profiles so it runs on a 16 GB laptop. Measured memory per profile:
[`eval/footprint/report.md`](eval/footprint/report.md).

## Documentation

- [Architecture](docs/architecture.md)
- [Architecture decision records](docs/adr/)
- [Message contracts](contracts/)

## Data

[CIC-IDS2017](https://www.unb.ca/cic/datasets/ids-2017.html) (UNB CIC) in the corrected version of
Engelen et al., "Troubleshooting an Intrusion Detection Dataset: the CICIDS2017 Case Study" (2021),
and the BGL and OpenSSH logs from [Loghub](https://zenodo.org/records/8196385) (CC-BY-4.0). No
dataset rows are committed to this repository.
