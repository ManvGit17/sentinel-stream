# Scorer memory with full-size stand-in models

Measured 2026-12-25T10:57Z by `make scorer-memory` in the `sentinelstream/scorers:dev` image.
The models have the size of the real ones and random weights. The Kafka consumer was not
running. Peaks are cumulative: each row is the highest value up to that step.

Log model: int8 64.4 MiB, 128 tokens, 512-row check.
Flow classifier: 300 rounds, 3300 trees, 14.9 MiB ONNX. **The real number of rounds is not known yet** (training allows 3,000 and stops early).

## log-scorer

| Step | Process peak MiB | Container peak MiB |
| --- | --- | --- |
| imports | 94.9 | 72.0 |
| first model: loaded and checked | 527.4 | 493.0 |
| first model: 4 batches of 64 | 537.4 | 505.4 |
| second model, first still held: loaded and checked | 917.7 | 885.9 |
| second model, first still held: 4 batches of 64 | 918.9 | 887.3 |

## flow-scorer, check in batches of 4096

| Step | Process peak MiB | Container peak MiB |
| --- | --- | --- |
| imports | 95.7 | 66.2 |
| first pair: loaded and checked | 325.8 | 289.6 |
| first pair: 4 batches of 64 and SHAP | 325.8 | 289.6 |
| second pair, first still held: loaded and checked | 406.7 | 369.1 |
| second pair, first still held: 4 batches of 64 and SHAP | 407.5 | 373.2 |

## flow-scorer, check in batches of 16

| Step | Process peak MiB | Container peak MiB |
| --- | --- | --- |
| imports | 95.2 | 62.0 |
| first pair: loaded and checked | 325.1 | 284.6 |
| first pair: 4 batches of 64 and SHAP | 325.1 | 284.6 |
| second pair, first still held: loaded and checked | 420.7 | 380.5 |
| second pair, first still held: 4 batches of 64 and SHAP | 420.7 | 380.5 |

## Limits

Highest container peak plus 25%, rounded up to 64 MiB.

| Scorer | Peak MiB | Limit MiB |
| --- | --- | --- |
| log-scorer | 887.3 | 1152 |
| flow-scorer | 373.2 | 512 |
