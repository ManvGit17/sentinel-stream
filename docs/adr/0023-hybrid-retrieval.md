# ADR 0023: Hybrid retrieval in Qdrant

- Status: accepted
- Date: 2026-12-24

## Context

The investigator will ask the knowledge base two kinds of question: descriptions of behaviour in
an analyst's words, which share few words with ATT&CK's text, and questions that hinge on an exact
term (a product name, a file path, a tool). Dense embeddings handle the first better and keyword
search the second.

## Decision

- **One Qdrant collection with two named vectors**: `dense` (`BAAI/bge-small-en-v1.5`, 384
  dimensions, cosine) and sparse `bm25` (`Qdrant/bm25`, with Qdrant's IDF modifier).
- **Fusion by reciprocal rank** (RRF) through the Query API: two prefetches of 50 chunks each,
  one per vector, fused by rank, so the two score scales never have to be calibrated.
- **The metadata filter goes inside each prefetch**, so a filtered query still gets 50 candidates
  from each side. Filtering after fusion could leave nothing.
- **Cross-encoder rerank of the top 20** fused chunks ([ADR 0024](0024-reranker-choice.md)).
- **Collapse to documents**: each document is represented by its best chunk, so three sections of
  one technique do not fill the top 5.
- **fastembed (ONNX Runtime)** runs every model, on the CPU.
- **Qdrant v1.21.0**, matching `qdrant-client` 1.21.0.

## Alternatives considered

- **SPLADE for the sparse side**: a larger model; BM25 is the baseline the project set out with.
  SPLADE was not tested.
- **sentence-transformers with torch**: a second runtime and much larger images. The scorers
  already run on ONNX Runtime.
- **Weighted sum of scores** instead of RRF: needs score normalisation and a weight to tune on a
  gold set too small to tune on.
- **A separate keyword engine**: another service to run within 6 GB.

## Consequences

- The retriever is a library with no service of its own; the agent layer imports it.
- Models download from Hugging Face on first use, into `data/models/fastembed/`.
- Changing the dense model or the chunker means rebuilding the collection (`make rag-index`);
  point ids are derived from chunk ids, so a rebuild is idempotent.
- How much each step helps is measured, not assumed: [eval/rag/report.md](../../eval/rag/report.md).
