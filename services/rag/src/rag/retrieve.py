"""Retrieval: dense, sparse (BM25), hybrid (RRF) and hybrid plus cross-encoder rerank."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Literal

from qdrant_client import QdrantClient, models

from rag.embed import Embedders, Reranker
from rag.index import DENSE_VECTOR, SPARSE_VECTOR, STRUCTURED

Mode = Literal["dense", "sparse", "hybrid", "hybrid_rerank"]
MODES: tuple[Mode, ...] = ("dense", "sparse", "hybrid", "hybrid_rerank")
PREFETCH_LIMIT = 50  # chunks fetched by each of the dense and sparse searches
RERANK_CANDIDATES = 20  # hybrid chunks given to the cross-encoder
MIN_DOCUMENTS = 10  # ranked documents kept for MRR@10


@dataclass(frozen=True)
class Hit:
    doc_id: str
    chunk_id: str
    title: str
    url: str
    source: str
    section: str
    text: str
    score: float
    technique_ids: tuple[str, ...] = ()


def build_filter(
    tactic: str | None = None, technique_id: str | None = None, source: str | None = None
) -> models.Filter | None:
    """All given conditions must hold. On list fields a match of any element counts."""
    wanted = {"tactics": tactic, "technique_ids": technique_id, "source": source}
    conditions: list[models.Condition] = [
        models.FieldCondition(key=key, match=models.MatchValue(value=value))
        for key, value in wanted.items()
        if value
    ]
    return models.Filter(must=conditions) if conditions else None


def collapse(hits: Iterable[Hit], limit: int) -> list[Hit]:
    """Keep each document's best (first) chunk, in rank order, up to `limit` documents."""
    documents: dict[str, Hit] = {}
    for hit in hits:
        documents.setdefault(hit.doc_id, hit)
        if len(documents) >= limit:
            break
    return list(documents.values())


def _to_hit(point: Any) -> Hit:
    payload = point.payload or {}
    return Hit(
        doc_id=payload["doc_id"],
        chunk_id=payload["chunk_id"],
        title=payload["title"],
        url=payload["url"],
        source=payload["source"],
        section=payload["section"],
        text=payload["text"],
        score=float(point.score),
        technique_ids=tuple(payload.get("technique_ids") or ()),
    )


class Retriever:
    def __init__(
        self,
        client: QdrantClient,
        embedders: Embedders,
        collection: str = STRUCTURED,
        reranker: Reranker | None = None,
    ) -> None:
        self.client = client
        self.embedders = embedders
        self.collection = collection
        self.reranker = reranker

    def _query(self, **kwargs: Any) -> list[Hit]:
        response = self.client.query_points(self.collection, with_payload=True, **kwargs)
        return [_to_hit(p) for p in response.points]

    def _sparse(self, query: str) -> models.SparseVector:
        vector = self.embedders.sparse_query(query)
        return models.SparseVector(indices=vector.indices, values=vector.values)

    def chunks(
        self, query: str, mode: Mode, query_filter: models.Filter | None = None
    ) -> list[Hit]:
        """Ranked chunks. The filter applies inside every search, not to the results."""
        if mode == "dense":
            return self._query(
                query=self.embedders.dense_query(query),
                using=DENSE_VECTOR,
                query_filter=query_filter,
                limit=PREFETCH_LIMIT,
            )
        if mode == "sparse":
            return self._query(
                query=self._sparse(query),
                using=SPARSE_VECTOR,
                query_filter=query_filter,
                limit=PREFETCH_LIMIT,
            )
        hits = self._query(
            prefetch=[
                models.Prefetch(
                    query=self.embedders.dense_query(query),
                    using=DENSE_VECTOR,
                    limit=PREFETCH_LIMIT,
                    filter=query_filter,
                ),
                models.Prefetch(
                    query=self._sparse(query),
                    using=SPARSE_VECTOR,
                    limit=PREFETCH_LIMIT,
                    filter=query_filter,
                ),
            ],
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=PREFETCH_LIMIT,
        )
        if mode == "hybrid":
            return hits
        if self.reranker is None:
            raise ValueError("hybrid_rerank needs a reranker")
        candidates = hits[:RERANK_CANDIDATES]
        if not candidates:
            return []
        scores = self.reranker.scores(query, [h.text for h in candidates])
        rescored = [replace(h, score=s) for h, s in zip(candidates, scores, strict=True)]
        return sorted(rescored, key=lambda h: h.score, reverse=True)

    def ranked_docs(
        self,
        query: str,
        *,
        mode: Mode = "hybrid_rerank",
        k: int = MIN_DOCUMENTS,
        tactic: str | None = None,
        technique_id: str | None = None,
        source: str | None = None,
    ) -> list[Hit]:
        """Up to max(k, 10) documents, each as its best chunk."""
        query_filter = build_filter(tactic, technique_id, source)
        return collapse(self.chunks(query, mode, query_filter), max(k, MIN_DOCUMENTS))

    def search(
        self,
        query: str,
        *,
        mode: Mode = "hybrid_rerank",
        k: int = 5,
        tactic: str | None = None,
        technique_id: str | None = None,
        source: str | None = None,
    ) -> list[Hit]:
        return self.ranked_docs(
            query, mode=mode, k=k, tactic=tactic, technique_id=technique_id, source=source
        )[:k]
