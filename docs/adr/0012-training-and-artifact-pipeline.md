# ADR 0012: Training and artifact pipeline

- Status: accepted
- Date: 2026-12-20

## Context

There is no local GPU. Kaggle queues can be long and a failed run costs hours. The laptop's Docker
VM has 6 GB.

## Decision

- Data is prepared locally and uploaded as a private Kaggle dataset. Flows train on a Kaggle CPU
  session, DistilBERT on a T4 ([runbook](../kaggle.md)).
- Before any GPU time: a local `DRY_RUN` of every stage, both notebooks executed locally, and a
  Kaggle CPU smoke run.
- **Stage markers and checkpoints**: a rerun skips finished stages.
- Each model is a **bundle**: ONNX, metrics, a parity sample and `manifest.json` with hashes and
  signatures. `make ml-import` verifies it and re-runs parity on this machine before registering it
  in MLflow as `candidate`; `make ml-promote` sets `production`.
- **MLflow with its artifact proxy** (`--serve-artifacts`), SQLite backend, profile `ml`. Clients
  fetch artifacts over HTTP, so several scorer pods can share one store.
- **No MinIO.** `minio/minio` no longer publishes images on Docker Hub, and the proxy covers the
  need with one container less. S3-compatible options for later: RustFS 1.1.0, SeaweedFS 4.58.
- **Git LFS** for ONNX files and `model.txt`.
- Every reported metric is recomputed by `eval/detection` from the shipped ONNX files and compared
  with the bundle's own numbers.

## Settings that differ from a default install

- `MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false` and one worker: with job execution on, the container
  was OOM-killed at its 768 MB limit. Nothing here uses server-side jobs.
- `--allowed-hosts` includes `mlflow`, the name other containers use.
- The host port is `${MLFLOW_PORT:-5000}`, because another program may already hold 5000.
- `tokenizers==0.23.3`: transformers 5.27.1 requires `<0.24`, so 1.0.0 cannot be installed with it.
- `onnxscript==0.7.2`: the current `torch.onnx.export` exporter needs it.

## Alternatives considered

- **Training locally on CPU:** DistilBERT fine-tuning would take far too long.
- **Committing models without a registry:** no versions or aliases for the scorers to follow.

## Consequences

Kaggle uses its own CUDA torch, so its versions are not identical to the lock; `env.json` records
what each run used. The registry lives in Docker volumes: `make clean` deletes it, and the bundles
under `ml/artifacts/` can be imported again.
