"""Dense, sparse and reranking models, all run by fastembed on ONNX Runtime.

Models load on first use and download into the cache folder once.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Protocol

from fastembed import SparseTextEmbedding, TextEmbedding
from fastembed.rerank.cross_encoder import TextCrossEncoder

from rag.config import RagConfig

DENSE_MODEL = "BAAI/bge-small-en-v1.5"
DENSE_SIZE = 384
SPARSE_MODEL = "Qdrant/bm25"
RERANKERS = {
    "bge": "BAAI/bge-reranker-base",
    "minilm": "Xenova/ms-marco-MiniLM-L-6-v2",
}
BATCH_SIZE = 64


@dataclass(frozen=True)
class SparseVec:
    indices: list[int]
    values: list[float]


class Embedders(Protocol):
    def dense_docs(self, texts: Sequence[str]) -> list[list[float]]: ...
    def dense_query(self, text: str) -> list[float]: ...
    def sparse_docs(self, texts: Sequence[str]) -> list[SparseVec]: ...
    def sparse_query(self, text: str) -> SparseVec: ...


class Reranker(Protocol):
    name: str

    def scores(self, query: str, texts: Sequence[str]) -> list[float]: ...


def _file_info(model: Any) -> dict[str, str]:
    """The model file fastembed loaded (ONNX; BM25 has only a config file) and its sha256."""
    inner = model.model
    # The BM25 object keeps no description of itself, so look it up by name for both kinds.
    name = inner._get_model_description(inner.model_name).model_file
    with (Path(inner._model_dir) / name).open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    return {"file": name, "sha256": digest}


class FastEmbedders:
    def __init__(self, config: RagConfig) -> None:
        self._cache = str(config.model_cache)
        self._threads = config.effective_threads

    @cached_property
    def _dense(self) -> TextEmbedding:
        return TextEmbedding(DENSE_MODEL, cache_dir=self._cache, threads=self._threads)

    @cached_property
    def _sparse(self) -> SparseTextEmbedding:
        return SparseTextEmbedding(SPARSE_MODEL, cache_dir=self._cache, threads=self._threads)

    def dense_docs(self, texts: Sequence[str]) -> list[list[float]]:
        return [v.tolist() for v in self._dense.passage_embed(list(texts), batch_size=BATCH_SIZE)]

    def dense_query(self, text: str) -> list[float]:
        vector: list[float] = next(iter(self._dense.query_embed(text))).tolist()
        return vector

    def sparse_docs(self, texts: Sequence[str]) -> list[SparseVec]:
        return [
            SparseVec(v.indices.tolist(), v.values.tolist())
            for v in self._sparse.passage_embed(list(texts), batch_size=BATCH_SIZE)
        ]

    def sparse_query(self, text: str) -> SparseVec:
        v = next(iter(self._sparse.query_embed(text)))
        return SparseVec(v.indices.tolist(), v.values.tolist())

    def tokenizer_json(self) -> Path:
        """The dense model's tokenizer file, downloading the model if needed."""
        return Path(self._dense.model._model_dir) / "tokenizer.json"  # type: ignore[attr-defined]

    def model_files(self) -> dict[str, dict[str, str]]:
        return {DENSE_MODEL: _file_info(self._dense), SPARSE_MODEL: _file_info(self._sparse)}


class FastEmbedReranker:
    def __init__(self, name: str, config: RagConfig) -> None:
        self.name = name
        self._cache = str(config.model_cache)
        self._threads = config.effective_threads

    @cached_property
    def _model(self) -> TextCrossEncoder:
        return TextCrossEncoder(self.name, cache_dir=self._cache, threads=self._threads)

    def load(self) -> None:
        _ = self._model

    def scores(self, query: str, texts: Sequence[str]) -> list[float]:
        return [float(s) for s in self._model.rerank(query, list(texts), batch_size=BATCH_SIZE)]

    def model_file(self) -> dict[str, str]:
        return _file_info(self._model)
