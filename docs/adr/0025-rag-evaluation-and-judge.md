# ADR 0025: RAG evaluation and the judge

- Status: accepted
- Date: 2026-12-24

## Context

The retrieval design needs a way to compare configurations, and the answers built on it need a
check that they stick to the retrieved text. There is no API key for a hosted judge.

## Decision

**Gold set** (`eval/rag/gold.jsonl`): 60 questions: behaviour 26, detection 10, mitigation 6,
Sigma 6, KEV 6, filtered 6. Each names 1 to 3 relevant documents and a short reference answer
taken only from their text. It was written from the parsed corpus before any retrieval run.
Behaviour, detection, mitigation and filtered questions may not contain the id or title words of
a relevant document, and `run_eval.py` checks this. The file was frozen after the first run; later
changes are only for factual errors or ambiguity and are logged in `eval/rag/gold_changes.md`.
The entries are drafted by Claude and **must be verified by the user**
(`make rag-gold-review`); until all 60 are, the report says the results are provisional.

**Retrieval metrics**, our own code (`eval/rag/metrics.py`): hit@5, MRR@10, recall@5 and
precision@5 on the list of documents, with 95% bootstrap intervals (2,000 resamples, fixed seed)
and paired intervals for differences. With 60 questions the intervals are wide, about ±0.1 to
±0.13 on hit@5, so only large differences can be told apart.

**RAGAS 0.4.4** (faithfulness, context precision, context recall) for `dense` and
`hybrid_rerank_bge`, on the top 5 chunks.

- There is no API call. Each model call is written as a Messages-API-shaped request, a Claude
  Code subagent answers it, and the answer is validated against its schema before it is stored.
- One model writes the answers (`claude-sonnet-5-6`) and another judges them, so no model grades
  its own text.
- Answers are keyed by a hash of the request body and committed
  (`eval/rag/judge/responses.jsonl`), so a rerun reproduces the numbers without new calls.
- `ragas` lives in its own dependency group (`rag-eval`) and stays out of the default install.

## Alternatives considered

- **A hosted judge through an API key**: none was available. The requests are already in API
  shape, so a direct backend can answer them later.
- **A small local model as judge**: does not fit next to `core` in 6 GB with useful quality.
- **Writing our own faithfulness and context metrics**: they would not be comparable with RAGAS.

## Consequences

- A subagent is not the HTTP API. It answers up to 25 requests in one context, so requests are
  not isolated from each other, and it may not follow each one exactly as the API would.
- The judge calls ask for `claude-opus-5-5`, but the subagents that answered report
  `claude-opus-5-6`. The report names the model the responses report.
- Different subagents judged different batches. For context recall, some split a reference answer
  into several statements and others treated a sentence as one, so recall scores are less
  comparable between questions than they would be with one fixed judge.
- RAGAS's faithfulness check shows the judge the passages and the statements, not the question.
  Statements that restate the scenario ("the described activity is X") can therefore count as
  unsupported, and judges did not all treat them the same way.
- The judge is itself a language model; its verdicts are a signal, not ground truth.
