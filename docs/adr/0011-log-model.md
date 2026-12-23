# ADR 0011: Log model

- Status: accepted
- Date: 2026-12-20

## Context

BGL is extremely repetitive: 4,747,963 lines collapse to 15,098 distinct masked messages, and the
top 1,000 cover 99.60% of lines ([data report](../../eval/detection/data_report.md)). Training on
raw lines would spend GPU time on copies, and plain test metrics would mostly score repeats.

## Decision

- One function, `sentinel_common.logmask.normalize`, drops the header and masks IPs, node ids, hex
  and numbers. Training and serving share it.
- **Chronological split** by BGL timestamp: 60% / 20% / 20% of lines.
- Train on **unique** (message, label) rows; report metrics **weighted by line count**, which
  equals per-line metrics. A message with both labels inside one split is dropped (none found).
- Report a second view on **test messages never seen in train** (1,594 messages, 82.58% of test
  lines).
- Baseline: TF-IDF (1-2 grams) with logistic regression. Model: DistilBERT fine-tuned with
  class-weighted loss, early stopping on count-weighted anomaly F1.
- `max_length` is 64 if the p99 token length of train messages fits, else 128. Measured p99 is
  303, so **128**: the longest messages are truncated.
- Ship fp32 and **int8** (dynamic quantization). int8 must agree with fp32 on at least 99% of val
  messages with F1 within 0.01.

## Alternatives considered

- **Random split:** the same message in train and test; meaningless for a repetitive log.
- **Count as sample weight in training:** the few most common messages would dominate the loss.
- **Sequence models over log windows:** a different problem and a much bigger one.

## Consequences

The train split has only 1,818 unique rows while val has 12,182, so the message mix shifts over
time and the unseen view carries most of the test weight. OpenSSH lines are out of distribution for
this model.
