# ADR 0013: Scoring service design

- Status: accepted
- Date: 2026-12-21

## Context

Two models score two streams: flows (a LightGBM classifier and an autoencoder) and logs (a
fine-tuned DistilBERT). Their output feeds a correlator that groups alerts by source IP. The
services must keep up with a replay, never score from ground truth, and tolerate redelivery
(ADR 0008).

## Decision

- **One package, one image, two entry points** (`flow-scorer`, `log-scorer`). They share the
  registry client, the reloader, alert building, dedupe and metrics. Each container imports only
  what its entry point needs, so the flow container never loads `tokenizers` and the log container
  never loads `lightgbm`. The scorers do not depend on `sentinel-ml` (it pulls in torch); the few
  lines they repeat (calibration, softmax) are pinned to the training code by a test.
- **Micro-batches** come from `BaseConsumer` (at most 64 messages or 50 ms). A batch amortises the
  cost of one ONNX call and one Redis round trip over many events, at the price of up to 50 ms of
  waiting for a batch to fill.
- **Only alerts are published.** `alerts.scored` is "an event a model flagged"; events that were
  scored but not flagged are counted in `scorer_events_total` and dropped.
- **Alert `ts` is the raw event's `ts`** (the replay clock), so the correlator windows on event
  time and `ingested_at - ts` stays the end-to-end latency.
- **Key = `src_ip`, or `host` when there is no IP**, so the correlator reads co-partitioned data.
- **The alert `event_id` is deterministic**: a UUIDv5 of the raw `event_id` and the model version.
  A redelivered event produces the same alert id, which ClickHouse collapses (ReplacingMergeTree).
- **Flush before commit.** The handler raises if any alert is undelivered, so nothing is committed.
- **`gt_label` is never read.** A test changes and removes it and checks the output is identical.
- **Ensemble labels.** When the classifier fires (calibrated probability above tau1), the label is
  the most likely attack class (even if BENIGN is the overall argmax) and `model_version` names the
  classifier. When only the autoencoder fires (reconstruction error above tau2) the label is
  `anomaly` and `model_version` names the autoencoder: a classifier cannot name a class it never
  saw. Both versions go into Kafka headers (`model.flow-clf`, `model.flow-ae`).
- **Logs: BGL only.** The log model was trained on BGL; OpenSSH lines are out of distribution.
  Other datasets are counted in `scorer_skipped_total{reason="unsupported_dataset"}`, committed
  like any message, and never alerted. Scoring OpenSSH with a BGL model would give confident nonsense.
- **The log threshold is fixed at 0.5** (the argmax over two classes, as in evaluation). It is not
  configurable: a threshold tuned by watching the live stream would be tuning on test data.
- **Known limitation:** the log model's softmax is not calibrated, although the contract calls
  `score` a calibrated probability. The contract is unchanged; the log model card (written when the
  real model is evaluated) must say so.

## Alternatives considered

- **Two separate packages and images:** more build time and disk for little isolation.
- **Publish every event with its score:** floods `alerts.scored` and the correlator for no gain.
- **Random UUID per alert:** a redelivery would create a second alert.
- **Use the highest-scoring class even when only the autoencoder fires:** would invent a label.
- **Score OpenSSH with the BGL model:** no evidence it means anything.

## Consequences

- A duplicate raw event is harmless end to end; a lost alert is not (ADR 0015 explains the order).
- Flow alert counts depend on both thresholds, which came from one training run, so the reloader
  refuses a classifier and autoencoder pair that were not trained together (ADR 0014).
- The scorers need Redis for dedupe but never stall without it.
