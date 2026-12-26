# Evaluation

One table per area. Every number is copied from the linked report, which a script in `eval/`
wrote; `make eval-readme-check` checks that. Numbers from one laptop run are observations, not
benchmarks. Read each report for its full conditions.

## Detection

No results yet: the real models are not trained. The stand-in bundles only test the pipeline.

## Retrieval

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| hit@5, hybrid | 0.667 [0.533, 0.783] | 60 questions, 0 verified: provisional | [report](rag/report.md) | `make eval-rag` | 2026-12-24 |
| MRR@10, hybrid + MiniLM rerank | 0.546 [0.431, 0.662] | 60 questions, 0 verified: provisional | [report](rag/report.md) | `make eval-rag` | 2026-12-24 |
| hit@5, fixed chunks + hybrid + BGE rerank | 0.700 [0.583, 0.817] | 60 questions, 0 verified: provisional | [report](rag/report.md) | `make eval-rag` | 2026-12-24 |

## Agent quality

A: strong `claude-opus-5-6`, cheap `claude-sonnet-5-6`. B: strong `claude-sonnet-5-6`, cheap
`claude-haiku-5-5`. The judge is `claude-opus-5-6` (self-preference towards A is possible).

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Verdict match, A-v1 | 0.83 [0.70, 0.97] | 30 synthetic cases, 0 of 30 verified: provisional | [report](agents/quality_report.md) | `make eval-agents-report` | 2026-12-25 |
| Verdict match, B-v1 | 0.90 [0.77, 1.00] | 30 synthetic cases, 0 of 30 verified: provisional | [report](agents/quality_report.md) | `make eval-agents-report` | 2026-12-25 |
| Severity exact, A-v1 | 0.53 [0.37, 0.70] | 30 synthetic cases, 0 of 30 verified: provisional | [report](agents/quality_report.md) | `make eval-agents-report` | 2026-12-25 |
| Severity exact, B-v1 | 0.87 [0.73, 0.97] | 30 synthetic cases, 0 of 30 verified: provisional | [report](agents/quality_report.md) | `make eval-agents-report` | 2026-12-25 |
| Judge overall, A-v1 | 4.50 [4.30, 4.67] | 30 synthetic cases, 0 of 30 verified: provisional | [report](agents/quality_report.md) | `make eval-agents-report` | 2026-12-25 |
| Judge overall, B-v1 | 4.42 [4.27, 4.54] | 30 synthetic cases, 0 of 30 verified: provisional | [report](agents/quality_report.md) | `make eval-agents-report` | 2026-12-25 |

## Agent-tier capacity

Scripted answers, no model: model latency is **simulated** and cost is notional. Most incidents at
high rates are served from the cache or degraded, so these are not full-investigation rates.

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Highest offered rate that drained, 0 s delay | 200/min | simulated model latency, cap 2, 199.5 investigated a minute | [report](agents/load_report.md) | `make agent-load ARGS="--reset-leftovers"` | 2026-12-25 |
| Highest offered rate that drained, 2 s delay | 200/min | simulated model latency, cap 2, 201.5 investigated a minute | [report](agents/load_report.md) | `make agent-load ARGS="--reset-leftovers"` | 2026-12-25 |
| Highest offered rate that drained, 5 s delay | 50/min | simulated model latency, cap 2; at 200 offered, 112 left in the backlog | [report](agents/load_report.md) | `make agent-load ARGS="--reset-leftovers"` | 2026-12-25 |
| Highest offered rate that drained, 10 s delay | 10/min | simulated model latency, cap 2; at 200 offered, 370 left in the backlog | [report](agents/load_report.md) | `make agent-load ARGS="--reset-leftovers"` | 2026-12-25 |
| Verdict cache hit share, 0 s delay at 200/min | 0.643 | simulated model latency, 20 fingerprints, Zipf 1.1, degraded share 0.335 | [report](agents/load_report.md) | `make agent-load ARGS="--reset-leftovers"` | 2026-12-25 |

## Footprint

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Idle RAM, agents + app + core + ml + ops | 2,388 MiB | stand-in models in the scorers, VM memory 5,923 MiB, median of 5 samples | [report](footprint/report.md) | `make footprint PROFILE=agents,app,core,ml,ops` | 2026-12-24 |

## Ingest

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Replay rate achieved | 671.4 events/s | speed 30.0, one local run | [report](ingest/report.md) | `uv run python -m eval.ingest.check_ingest --run-summary eval/ingest/replay_summary.json` | 2026-12-21 |
| raw_flows stored against produced | 66468 of 66468 | no rows lost or repeated | [report](ingest/report.md) | `uv run python -m eval.ingest.check_ingest --run-summary eval/ingest/replay_summary.json` | 2026-12-21 |

## Correlation

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Alerts in the scan and brute-force incident | 70 of 70 | synthetic alerts; 5 duplicates changed nothing | [report](correlation/report.md) | `make check-correlation` | 2026-12-22 |

## Scoring

Stand-in models: these are pipeline observations, not detection results.

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Consumer lag after a replay | 0 | flow and log scorers, speed 30.0 | [report](scoring/report.md) | `make check-scoring` | 2026-12-21 |
| Log template cache hit rate | 99.8% | 32736 hits, 69 misses | [report](scoring/report.md) | `make check-scoring` | 2026-12-21 |

## Scorer load

No results yet: the ladders need the trained models (`make load`). The harness has only had a
smoke run with stand-ins, which is not quoted here.

## Kubernetes scaling

KEDA scaling the flow scorer on kind, one run with stand-in models. It shows that scaling works, not
that six replicas on one laptop are faster than one.

| Metric | Value | Conditions | Report | Command | Date |
| --- | --- | --- | --- | --- | --- |
| Most flow-scorer replicas | 6 (6 ready) | 2000 events/s offered, 1138/s sent; one replica before and after | [report](k8s/scale_report.md) | `make k8s-scale-demo` | 2026-12-25 |
| High load to all replicas ready | 87 s | samples about 15 s apart | [report](k8s/scale_report.md) | `make k8s-scale-demo` | 2026-12-25 |
| Highest lag | 186,111 messages | drained 378 s after the load ended, at 484/s | [report](k8s/scale_report.md) | `make k8s-scale-demo` | 2026-12-25 |
| Lag drained to one replica | 64 s | scale-down after 60 s of a lower wish | [report](k8s/scale_report.md) | `make k8s-scale-demo` | 2026-12-25 |
| kind node, idle | 1,918 MiB | 3,309 MiB together with core, ml and ops | [report](footprint/report.md) | `make footprint PROFILE=core,ml,ops` | 2026-12-25 |
