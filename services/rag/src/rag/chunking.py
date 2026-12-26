"""Two chunkers: one chunk per document section (the design), and fixed windows (the baseline).

Token counts come from the dense model's own tokenizer (tests use a whitespace tokenizer). The
model reads at most 512 tokens, so a structured chunk, header included, stays within 480.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from rag.documents import Chunk, Document, Section

log = logging.getLogger(__name__)

BUDGET = 480
WINDOW = 256
OVERLAP = 32
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_HEADER_SECTION = {
    "overview": "Overview",
    "detection": "Detection",
    "mitigations": "Mitigations",
}


class Tokenizer(Protocol):
    def offsets(self, text: str) -> list[tuple[int, int]]:
        """Character span of every token, without special tokens."""
        ...


class WhitespaceTokenizer:
    def offsets(self, text: str) -> list[tuple[int, int]]:
        return [m.span() for m in re.finditer(r"\S+", text)]


class HfTokenizer:
    """The `tokenizer.json` that ships with the dense model."""

    def __init__(self, tokenizer_json: Path) -> None:
        from tokenizers import Tokenizer as _Tokenizer

        self._tokenizer = _Tokenizer.from_file(str(tokenizer_json))
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()

    def offsets(self, text: str) -> list[tuple[int, int]]:
        encoding = self._tokenizer.encode(text, add_special_tokens=False)
        return list(encoding.offsets)


@dataclass
class ChunkStats:
    documents: int = 0
    chunks: int = 0
    token_counts: list[int] = field(default_factory=list)
    sections_split: int = 0
    sentences_cut: int = 0

    def summary(self) -> dict[str, int]:
        ordered = sorted(self.token_counts) or [0]

        def percentile(q: float) -> int:
            return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]

        return {
            "documents": self.documents,
            "chunks": self.chunks,
            "tokens_p50": percentile(0.50),
            "tokens_p95": percentile(0.95),
            "tokens_max": ordered[-1],
            "sections_split": self.sections_split,
            "sentences_cut": self.sentences_cut,
        }


def _count(tokenizer: Tokenizer, text: str) -> int:
    return len(tokenizer.offsets(text))


def _header(doc: Document, section: Section) -> str:
    if doc.source == "sigma":
        return f"Sigma rule: {doc.title}"
    if doc.source == "kev":
        return f"KEV: {doc.title}"
    return f"{doc.title} — {_HEADER_SECTION.get(section.name, section.name.title())}"


def _cut(text: str, limit: int, tokenizer: Tokenizer) -> list[str]:
    spans = tokenizer.offsets(text)
    parts = []
    for start in range(0, len(spans), limit):
        window = spans[start : start + limit]
        parts.append(text[window[0][0] : window[-1][1]])
    return parts


def _pieces(
    text: str, limit: int, tokenizer: Tokenizer, stats: ChunkStats, doc_id: str
) -> list[tuple[str, str]]:
    """(piece, joiner) pairs, each piece within `limit`: paragraphs, else sentences, else cuts."""
    pieces: list[tuple[str, str]] = []
    for paragraph in text.split("\n\n"):
        if _count(tokenizer, paragraph) <= limit:
            pieces.append((paragraph, "\n\n"))
            continue
        joiner = "\n\n"
        for sentence in _SENTENCE_END.split(paragraph):
            if _count(tokenizer, sentence) <= limit:
                pieces.append((sentence, joiner))
            else:
                stats.sentences_cut += 1
                log.warning("sentence cut at the token budget", extra={"doc_id": doc_id})
                cuts = _cut(sentence, limit, tokenizer)
                pieces.extend((cut, joiner if i == 0 else " ") for i, cut in enumerate(cuts))
            joiner = " "
    return pieces


def _pack(pieces: Sequence[tuple[str, str]], limit: int, tokenizer: Tokenizer) -> list[str]:
    parts: list[str] = []
    current, size = "", 0
    for piece, joiner in pieces:
        tokens = _count(tokenizer, piece)
        if current and size + tokens > limit:
            parts.append(current)
            current, size = "", 0
        current = current + joiner + piece if current else piece
        size += tokens
    if current:
        parts.append(current)
    return parts


def _chunk(doc: Document, section: str, part: str, text: str) -> Chunk:
    return Chunk(
        chunk_id=f"{doc.doc_id}#{part}",
        doc_id=doc.doc_id,
        source=doc.source,
        section=section,
        title=doc.title,
        url=doc.url,
        technique_ids=doc.technique_ids,
        tactics=doc.tactics,
        text=text,
        extra=doc.extra,
    )


def structured_chunks(
    documents: Iterable[Document], tokenizer: Tokenizer, *, budget: int = BUDGET
) -> tuple[list[Chunk], dict[str, ChunkStats]]:
    """One chunk per section: header line + text. Over-long sections are split into parts."""
    chunks: list[Chunk] = []
    stats: dict[str, ChunkStats] = {}
    for doc in documents:
        source = stats.setdefault(doc.source, ChunkStats())
        source.documents += 1
        for section in doc.sections:
            header = _header(doc, section)
            whole = f"{header}\n{section.text}"
            if _count(tokenizer, whole) <= budget:
                texts = [whole]
            else:
                source.sections_split += 1
                # Leave room for the header with its longest part number.
                limit = budget - _count(tokenizer, f"{header} (99/99)")
                if limit < 1:
                    raise ValueError(f"header alone exceeds the budget: {doc.doc_id}")
                parts = _pack(
                    _pieces(section.text, limit, tokenizer, source, doc.doc_id), limit, tokenizer
                )
                texts = [f"{header} ({i}/{len(parts)})\n{p}" for i, p in enumerate(parts, 1)]
            for number, text in enumerate(texts, 1):
                chunks.append(_chunk(doc, section.name, f"{section.name}-{number}", text))
                source.chunks += 1
                source.token_counts.append(_count(tokenizer, text))
    return chunks, stats


def fixed_chunks(
    documents: Iterable[Document],
    tokenizer: Tokenizer,
    *,
    window: int = WINDOW,
    overlap: int = OVERLAP,
) -> tuple[list[Chunk], dict[str, ChunkStats]]:
    """Windows of `window` tokens with `overlap`, over title + section texts, per document."""
    chunks: list[Chunk] = []
    stats: dict[str, ChunkStats] = {}
    for doc in documents:
        source = stats.setdefault(doc.source, ChunkStats())
        source.documents += 1
        text = "\n\n".join([doc.title, *(s.text for s in doc.sections)])
        spans = tokenizer.offsets(text)
        start, number = 0, 1
        while start < len(spans):
            piece = spans[start : start + window]
            body = text[piece[0][0] : piece[-1][1]]
            chunks.append(_chunk(doc, "window", f"w{number}", body))
            source.chunks += 1
            source.token_counts.append(len(piece))
            if start + window >= len(spans):
                break
            start += window - overlap
            number += 1
    return chunks, stats
