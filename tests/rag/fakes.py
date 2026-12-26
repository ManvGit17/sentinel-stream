"""Deterministic stand-ins for the models: no downloads, stable across processes."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from rag.chunking import WhitespaceTokenizer, structured_chunks
from rag.documents import Chunk, Document
from rag.embed import SparseVec
from rag.sources.attack import parse_attack
from rag.sources.kev import parse_kev
from rag.sources.sigma import parse_sigma

FIXTURES = Path(__file__).parent / "fixtures"
DIMENSIONS = 32


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _hash(word: str) -> int:
    return int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big")


class FakeEmbedders:
    def _dense(self, text: str) -> list[float]:
        vector = [0.0] * DIMENSIONS
        vector[0] = 0.001  # never all zeros
        for word in _words(text):
            vector[_hash(word) % DIMENSIONS] += 1.0
        return vector

    def _sparse(self, text: str) -> SparseVec:
        counts = Counter(_hash(w) for w in _words(text))
        indices = sorted(counts)
        return SparseVec(indices, [float(counts[i]) for i in indices])

    def dense_docs(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._dense(t) for t in texts]

    def dense_query(self, text: str) -> list[float]:
        return self._dense(text)

    def sparse_docs(self, texts: Sequence[str]) -> list[SparseVec]:
        return [self._sparse(t) for t in texts]

    def sparse_query(self, text: str) -> SparseVec:
        return self._sparse(text)


class OverlapReranker:
    """Scores by the number of query words in the text; `reverse` flips the order."""

    name = "overlap"

    def __init__(self, *, reverse: bool = False) -> None:
        self.sign = -1.0 if reverse else 1.0

    def scores(self, query: str, texts: Sequence[str]) -> list[float]:
        wanted = set(_words(query))
        return [self.sign * len(wanted & set(_words(t))) for t in texts]


def fixture_documents() -> list[Document]:
    return [
        *parse_attack(FIXTURES / "attack_mini.json"),
        *parse_sigma(FIXTURES / "sigma_mini"),
        *parse_kev(FIXTURES / "kev_mini.json"),
    ]


def fixture_chunks() -> list[Chunk]:
    return structured_chunks(fixture_documents(), WhitespaceTokenizer())[0]
