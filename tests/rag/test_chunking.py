from __future__ import annotations

from rag.chunking import BUDGET, WhitespaceTokenizer, fixed_chunks, structured_chunks
from rag.documents import Document, Section

from tests.rag.fakes import fixture_documents

TOKENIZER = WhitespaceTokenizer()


def document(*sections: Section, source: str = "attack", doc_id: str = "attack:T1") -> Document:
    return Document(doc_id, source, "T1 Thing", "https://x", sections)


def tokens(text: str) -> int:
    return len(TOKENIZER.offsets(text))


def test_header_and_chunk_ids() -> None:
    chunks, stats = structured_chunks(fixture_documents(), TOKENIZER)
    by_id = {c.chunk_id: c for c in chunks}
    text = by_id["attack:T1110#detection-1"].text
    assert text.startswith("T1110 Brute Force — Detection\nDetection strategy")
    sigma = by_id["sigma:11111111-1111-1111-1111-111111111111#rule-1"]
    assert sigma.text.startswith("Sigma rule: SSH Failed Logon Burst\n")
    assert by_id["kev:CVE-2024-0001#entry-1"].text.startswith("KEV: CVE-2024-0001 Acme Router\n")
    assert stats["attack"].documents == 2
    assert stats["attack"].chunks == 4


def test_budget_is_480() -> None:
    assert BUDGET == 480


def test_split_at_paragraphs_with_part_numbers() -> None:
    body = "\n\n".join(f"p{i} " + "w " * 7 + "end." for i in range(4))
    chunks, stats = structured_chunks([document(Section("detection", body))], TOKENIZER, budget=30)
    assert [c.chunk_id for c in chunks] == ["attack:T1#detection-1", "attack:T1#detection-2"]
    assert chunks[0].text.startswith("T1 Thing — Detection (1/2)\np0 ")
    assert chunks[1].text.startswith("T1 Thing — Detection (2/2)\np2 ")
    assert all(tokens(c.text) <= 30 for c in chunks)
    assert stats["attack"].sections_split == 1
    assert stats["attack"].sentences_cut == 0


def test_long_paragraph_splits_at_sentence_ends() -> None:
    body = " ".join(f"s{i} a b c d e f g h." for i in range(6))
    chunks, stats = structured_chunks([document(Section("overview", body))], TOKENIZER, budget=30)
    assert len(chunks) > 1
    assert all(c.text.endswith(".") and tokens(c.text) <= 30 for c in chunks)
    assert stats["attack"].sentences_cut == 0


def test_over_long_sentence_is_cut() -> None:
    body = " ".join(f"w{i}" for i in range(60))
    chunks, stats = structured_chunks([document(Section("overview", body))], TOKENIZER, budget=30)
    assert stats["attack"].sentences_cut == 1
    assert all(tokens(c.text) <= 30 for c in chunks)
    words = [w for c in chunks for w in c.text.split("\n", 1)[1].split()]
    assert words == body.split()


def test_fixed_windows_overlap_and_stay_inside_a_document() -> None:
    first = document(Section("overview", " ".join(f"a{i}" for i in range(500))))
    second = document(Section("overview", "b c"), doc_id="attack:T2")
    chunks, _ = fixed_chunks([first, second], TOKENIZER)
    mine = [c for c in chunks if c.doc_id == "attack:T1"]
    assert [c.chunk_id for c in mine] == ["attack:T1#w1", "attack:T1#w2", "attack:T1#w3"]
    assert [tokens(c.text) for c in mine] == [256, 256, 54]  # 502 tokens with the title
    assert mine[0].text.split()[-32:] == mine[1].text.split()[:32]
    assert all(c.section == "window" for c in chunks)
    [other] = [c for c in chunks if c.doc_id == "attack:T2"]
    assert other.text.split() == ["T1", "Thing", "b", "c"]
