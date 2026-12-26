"""The data model of the knowledge base and the text cleanup shared by the parsers."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

# Citations can hold one level of parentheses, as in "(Citation: Vendor (2019))".
_CITATION = re.compile(r"\(Citation:(?:[^()]|\([^()]*\))*\)")
# Link targets can hold parentheses too (Wikipedia URLs).
_LINK = re.compile(r"\[([^\]]*)\]\((?:[^()\s]|\([^()\s]*\))*\)")
# Only real HTML tags: ATT&CK text is full of placeholders such as <username> that must stay.
_TAG = re.compile(
    r"</?(?:a|b|br|code|div|em|h[1-6]|i|li|ol|p|pre|span|strong|sub|sup|table|tbody|td|th|thead|tr"
    r"|ul)\b[^<>]*>",
    re.IGNORECASE,
)


def clean_text(text: str) -> str:
    """Drop citations, keep link text, strip HTML, collapse whitespace; keep paragraph breaks."""
    text = _CITATION.sub("", text)
    text = _LINK.sub(r"\1", text)
    text = _TAG.sub(" ", text)
    paragraphs = (" ".join(p.split()) for p in re.split(r"\n\s*\n", text))
    return "\n\n".join(p.replace(" .", ".").replace(" ,", ",") for p in paragraphs if p)


@dataclass(frozen=True)
class Section:
    name: str  # "overview" | "detection" | "mitigations" | "rule" | "entry"
    text: str  # cleaned; paragraphs separated by "\n\n"


@dataclass(frozen=True)
class Document:
    doc_id: str  # "attack:T1046" | "sigma:<rule uuid>" | "kev:CVE-2024-1234"
    source: str  # "attack" | "sigma" | "kev"
    title: str
    url: str
    sections: tuple[Section, ...]
    technique_ids: tuple[str, ...] = ()  # a sub-technique lists itself and its parent
    tactics: tuple[str, ...] = ()  # ATT&CK shortnames
    extra: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    doc_id: str
    source: str
    section: str
    title: str
    url: str
    technique_ids: tuple[str, ...]
    tactics: tuple[str, ...]
    text: str
    extra: Mapping[str, str] = field(default_factory=dict)

    def payload(self) -> dict[str, object]:
        """The Qdrant payload: the fields plus `extra`, flattened."""
        payload: dict[str, object] = dict(self.extra)
        payload.update(
            chunk_id=self.chunk_id,
            doc_id=self.doc_id,
            source=self.source,
            section=self.section,
            title=self.title,
            url=self.url,
            technique_ids=list(self.technique_ids),
            tactics=list(self.tactics),
            text=self.text,
        )
        return payload
