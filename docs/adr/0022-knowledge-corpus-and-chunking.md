# ADR 0022: Knowledge corpus and chunking

- Status: accepted
- Date: 2026-12-24

## Context

The investigator needs text to ground its answers in: what an observed behaviour is called, how it
is detected and mitigated, which detection rules cover it and whether a CVE is being exploited.

## Decision

**Sources**, pinned and checked by sha256 (`make rag-data`):

| Source | Pin | Documents |
|---|---|---|
| MITRE ATT&CK Enterprise (STIX 2.1) | v20.2 | 706, one per live technique or sub-technique |
| Sigma `sigma_core` rules | release `r2026-07-01` | 1,377, one per rule |
| CISA Known Exploited Vulnerabilities | `cisagov/kev-data` commit `cbb262cd` | 1,863, one per CVE (catalogue 2026.12.22) |

Tactics, mitigations, groups, software and campaigns are not documents of their own: the agent asks
about techniques, rules and CVEs. Mitigation text is part of the technique it mitigates.

Since ATT&CK v18, a technique has no detection text of its own. Its **detection** section is built
from the detection strategies that `detects` it, their analytics, the analytics' log sources and
data component names.

**Chunking follows document structure**: one chunk per section (overview, detection, mitigations,
rule, entry), with a header naming the document and section, and a budget of 480 tokens counted
with the dense model's tokenizer. A longer section is split at paragraphs, then sentences. A
sentence longer than the budget is cut (54 cases, all in Sigma rules).

## Alternatives considered

**Fixed windows of 256 tokens with 32 overlap**, never crossing documents. Built as `kb_fixed` and
measured with the same retrieval and reranker (`make eval-rag`, 60 questions, gold set **not yet
verified**):

| Chunks | hit@5 | MRR@10 |
|---|---:|---:|
| structured (`hybrid_rerank_bge`) | 0.600 | 0.501 |
| fixed (`fixed_hybrid_rerank_bge`) | 0.700 | 0.518 |
| structured minus fixed, 95% interval | -0.100 [-0.183, -0.017] | -0.017 [-0.079, +0.049] |

**Fixed windows did better on hit@5**, by 6 questions, and the interval excludes zero. MRR shows no
clear difference. We keep structured chunks anyway: each chunk is a whole, named section that can
be shown and cited, and the design was fixed before the run. That is a choice against the hit@5
number, not one supported by it. The comparison used one reranker and one window size, and the
cause of the gap was not investigated.

| Collection / source | documents | chunks | tokens p50 | p95 | max |
|---|---:|---:|---:|---:|---:|
| kb_structured / attack | 706 | 2,172 | 205 | 445 | 480 |
| kb_structured / sigma | 1,377 | 1,509 | 145 | 463 | 480 |
| kb_structured / kev | 1,863 | 1,863 | 117 | 226 | 311 |
| kb_fixed / attack | 706 | 2,299 | 256 | 256 | 256 |
| kb_fixed / sigma | 1,377 | 1,717 | 147 | 256 | 256 |
| kb_fixed / kev | 1,863 | 1,881 | 114 | 223 | 256 |

## Consequences

- Revisit the chunking once the gold set is verified; if fixed windows still win, that is the
  first thing to change.
- Moving to a new ATT&CK, Sigma or KEV release means new pins and checksums, a rebuild and a new
  evaluation run.
