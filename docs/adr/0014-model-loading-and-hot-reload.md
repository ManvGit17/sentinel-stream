# ADR 0014: Model loading and hot reload

- Status: accepted
- Date: 2026-12-21

## Context

Models are trained on Kaggle and registered in MLflow (ADR 0012). The scorers must pick up a new
production version without a restart, with several replicas, and must never serve a file that is
corrupt, from a different run than its partner, or that this machine's onnxruntime does not
reproduce.

## Decision

- **Source:** the MLflow REST API through the standard library's `urllib` (four GET endpoints:
  alias, run, artifact list, artifact download). One less dependency. With the artifact proxy the
  alias's `source` is `mlflow-artifacts:/<experiment>/<run>/artifacts/bundle` (MLflow 3.18.2 returned
  exactly that form); if a different scheme appears, the run is fetched and its artifact URI used.
  A folder source (`MODEL_SOURCE=dir`) serves tests, the benchmark and the integration test.
- **Download** into `<cache>/<name>/<version>.tmp`, check every sha256 from `manifest.json`, then
  rename. Files are streamed to disk in 1 MiB chunks. A half-downloaded bundle is never used.
- **Verify before serving:** the ONNX inputs and outputs match the signature in the architecture
  doc; the parity sample stored in the bundle is run through this process's onnxruntime and
  compared with the stored outputs (the bundle's tolerances; for int8, at least 99% class agreement
  with the stored fp32 logits). A corrupt file or an onnxruntime behaviour change is caught before
  any event is scored. The log bundle's `preprocess.json` must name `sentinel_common.logmask.normalize`.
- **Pairing check (flows):** the classifier and autoencoder must have identical
  `feature_list.json` and `thresholds.json` hashes. tau1 and tau2 only mean something together.
- **Swap** is one reference assignment. The batch handler reads `holder.current` once per batch,
  so every event in a batch is scored by one model version. A new log model starts with an empty
  template cache.
- **Failure keeps the current model:** `model_reload_failures_total` is incremented, the reason is
  logged, and the next poll retries.
- **Poll** every 30 s with 20% jitter, so replicas do not poll together; they converge within one
  interval. A daemon thread does the work.
- **Last known good:** after every swap `<cache>/<name>/current.json` records the version. If the
  registry is unreachable at startup, that bundle is re-verified and loaded; with nothing cached
  the process exits with status 1 and the container restarts.
- **A change of registered model name needs a restart** (for example `dryrun-flow-clf` to
  `flow-clf` once real models exist): only versions behind an alias hot-reload.
- **`import --promote`** sets the `production` alias, but only for dry-run bundles and never for
  `flow-clf-holdout`. Real models are promoted with `make ml-promote` after `make eval-detection`.

## Alternatives considered

- **`mlflow` client in the scorers:** pulls in a large dependency tree for four GET requests.
- **Watching a shared volume:** works for one host, not for several pods.
- **Verify only hashes:** would not notice an onnxruntime change or a wrong model in the right place.
- **Swap in place:** a batch could be scored by two versions.

## Consequences

- A bad promotion cannot take the scorers down; it shows up as a counter and a log line.
- A reload costs one parity run (a few hundred rows) and a download; neither blocks scoring.
- Startup needs either MLflow or a previously populated cache volume.

## Update 2026-12-25: the log model runs in small batches

The bundle check ran its 512 messages in one ONNX call, and serving ran up to 64. With a model of
full size the first needs many gigabytes, so the log scorer could not have loaded the trained model.
Both now run at most 16 rows per call (`sentinel_common.log_model.BATCH_ROWS`, the value training and
evaluation use; it lives in the shared package because the scorer image has no training code). The
results and the tolerances are unchanged. The memory limit comes from a measurement with random
weights of the real size: `make scorer-memory`, `eval/scoring/memory.md`. The peak is reached while
the old and the new model are both loaded. The flow classifier was measured with 300 boosting rounds;
a model with many more rounds needs a new measurement.
