# ADR 0024: Reranker choice

- Status: accepted
- Date: 2026-12-24

## Context

Retrieval reranks the top 20 fused chunks with a cross-encoder ([ADR 0023](0023-hybrid-retrieval.md)).
`BAAI/bge-reranker-base` was the planned model. It is large for a 6 GB Docker VM, so a small one,
`Xenova/ms-marco-MiniLM-L-6-v2`, was measured next to it.

The rule was fixed before the run: **use MiniLM unless bge beats it on hit@5 by at least 2
questions and the paired 95% interval of the difference excludes 0.**

## Decision

**MiniLM-L-6** for the agent layer.

Measured by `make eval-rag` on 60 questions (gold set **not yet verified**), on a laptop CPU with
16 fastembed threads:

| Config | hit@5 | MRR@10 | p50 ms | p95 ms | Memory added |
|---|---:|---:|---:|---:|---:|
| hybrid, no rerank | 0.667 | 0.462 | 19 | 37 | – |
| + bge-reranker-base | 0.600 | 0.501 | 4,681 | 5,946 | 1,320 MiB |
| + MiniLM-L-6 | 0.617 | 0.546 | 1,254 | 1,495 | 117 MiB |

bge had 36 hits and MiniLM 37 (difference -0.017, 95% interval [-0.083, +0.033]), so the rule
gives MiniLM.

## Alternatives considered

- **bge-reranker-base**: no measured gain, about 4 times the latency and 11 times the memory.
- **No reranker**: the highest hit@5 of the three (40 hits) and far faster, with a lower MRR. The
  intervals against bge include zero for both metrics (hit@5 -0.067 [-0.150, +0.000], MRR +0.039
  [-0.032, +0.115]). It was not part of the rule, so it was not chosen on this run.

## Consequences

- Reranking costs more than a second per query on this CPU and did not raise hit@5. Whether to
  keep it at all is worth asking again once the gold set is verified.
- The retriever takes the reranker as an argument, so changing this is a one-line change.
