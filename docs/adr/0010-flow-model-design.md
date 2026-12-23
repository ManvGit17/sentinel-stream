# ADR 0010: Flow model design

- Status: accepted
- Date: 2026-12-20

## Context

The flow scorer needs named classes for known attacks, some signal for unknown ones, probabilities
a threshold can be set on, and an explanation per alert.

## Decision

- **LightGBM multiclass** with fixed parameters and early stopping, no hyperparameter search. Two
  ways of handling imbalance are compared (balanced class weights capped at 50, or SMOTE up to
  20,000 rows per small class); the higher **val** macro-F1 ships.
- **Isotonic calibration** of `p_attack = 1 - p(BENIGN)`, fitted on val and stored as knots. The
  scorer applies it with `np.interp`, so the ONNX graph stays pure LightGBM.
- **Autoencoder** trained on benign train rows only. NaN handling, `sign(x)·log1p(|x|)` and
  standardisation are inside the model, so its ONNX file takes raw features.
- **Thresholds** from val, at fixed false-positive targets: τ1 is the smallest calibrated score
  with benign FPR at most 0.1%; τ2 is the 99.5th percentile of benign reconstruction error. Alert
  if either fires.
- **Excluded features:** `attempted_category` (written by the labelling, so it leaks the answer),
  IP addresses, source port, timestamps and ids. Constant features are dropped
  (`bwd_urg_flags`).
- **`dst_port` stays**, although it is a strong shortcut here (FTP-Patator is always port 21). The
  model card must say so.
- The bundle ships the native `model.txt`, so alerts can be explained with LightGBM's
  `pred_contrib` without the `shap` package.
- ONNX opset 15, the newest that onnxmltools 1.17 converts to. It declares `label` as shape `[1]`;
  the export rewrites it to `[N]`.

## Alternatives considered

- **Hyperparameter search:** more GPU-free hours for little learning value; future work.
- **Calibration inside the ONNX graph:** a custom graph to maintain for one `interp` call.
- **One-class model instead of the autoencoder** (isolation forest, one-class SVM): the
  autoencoder exports to a small ONNX graph with its preprocessing included.

## Consequences

Parity must hold between float64 LightGBM and float32 ONNX (tolerance 1e-5; up to 1e-4 is accepted
only with identical predictions). A probe on the full data with 100 rounds measured a largest
difference under 5e-7 on all test rows. The shipped model is checked again by the notebook.
SMOTE needs finite values, so for that candidate NaN becomes 0 before oversampling.
