# ADR 0016: SHAP on alerts

- Status: accepted
- Date: 2026-12-21

## Context

An analyst wants to know which features made a flow alert. Computing an explanation for every
event would cost more than scoring it.

## Decision

- **LightGBM `pred_contrib`** on the native booster (`model.txt`), instead of the `shap` library:
  it is the exact TreeSHAP of the model, built into LightGBM, with no extra dependency. For a
  multiclass model it returns one block of F contributions plus a bias per class.
- **Only for events that become alerts, after the decision, in one call per micro-batch.** A benign
  event never pays for it.
- **The explained class is the one in `label`** (the most likely attack class). Contributions plus
  the bias add up to that class's raw margin (a test checks this to 1e-6).
- **Raw-margin space.** A contribution is in log-odds of the class's raw score, before the softmax.
  Positive pushes towards the class, and the sizes are comparable between features of one event,
  not probabilities.
- **Top 5 by absolute contribution** as `{name, value, contribution}`; `value` is the raw feature
  value, or `null` when it was missing.
- **Capped at `SHAP_MAX_PER_BATCH` rows (32) per batch.** The rest are published with
  `top_features: []` (the contract allows "not yet computed") and counted in `shap_skipped_total`,
  so an attack burst cannot stall the consumer. The cap's default would drop to 8 if SHAP cost
  more than 50 ms per alerted row; the stand-in measurement (`eval/scoring/bench.md`) was far below
  that, with the caveat that the stand-in forest is small.
- **Alerts raised only by the autoencoder get `[]`:** there is no class to explain.
- Time is recorded separately in `shap_seconds`.

## Alternatives considered

- **The `shap` package:** heavier, slower for trees, same numbers.
- **Explain every event:** pays the cost on the 99% of events that are benign.
- **Probability-space explanations:** need a model-agnostic estimator (KernelSHAP), far slower.
- **A separate explanation service:** not needed at this size; the contract already allows late fill.

## Consequences

- The explanation comes from the native booster, not the ONNX graph; ONNX parity (1e-5) keeps the
  two in agreement, and the SHAP values are advisory.
- The real model has many more trees than the stand-in, so SHAP cost must be re-measured when the
  real models arrive (`make bench-scoring BUNDLES=ml/artifacts`).
