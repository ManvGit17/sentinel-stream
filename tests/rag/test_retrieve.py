from __future__ import annotations

from collections.abc import Iterator

import pytest
from qdrant_client import QdrantClient
from rag.documents import Chunk
from rag.index import STRUCTURED, build_collection, point_id
from rag.retrieve import MODES, Hit, Retriever, build_filter, collapse

from tests.rag.fakes import DIMENSIONS, FakeEmbedders, OverlapReranker, fixture_chunks


def make(chunks: list[Chunk], reranker: OverlapReranker | None = None) -> Retriever:
    client = QdrantClient(":memory:")
    embedders = FakeEmbedders()
    build_collection(client, STRUCTURED, chunks, embedders, dense_size=DIMENSIONS)
    return Retriever(client, embedders, STRUCTURED, reranker or OverlapReranker())


@pytest.fixture(scope="module")
def retriever() -> Iterator[Retriever]:
    yield make(fixture_chunks())


@pytest.mark.parametrize("mode", MODES)
def test_every_mode_returns_one_hit_per_document(retriever: Retriever, mode: str) -> None:
    hits = retriever.ranked_docs("failed logons password guessing", mode=mode)  # type: ignore[arg-type]
    assert hits
    assert len({h.doc_id for h in hits}) == len(hits)


def test_tactic_filter_excludes_other_tactics(retriever: Retriever) -> None:
    hits = retriever.search("command injection logons", tactic="command-and-control", k=5)
    assert [h.doc_id for h in hits] == ["sigma:11111111-1111-1111-1111-111111111111"]
    for mode in MODES:
        assert retriever.search("logons", mode=mode, tactic="exfiltration") == []


def test_source_and_technique_filters(retriever: Retriever) -> None:
    assert {h.source for h in retriever.search("router", source="kev")} == {"kev"}
    found = {h.doc_id for h in retriever.search("guessing", technique_id="T1110.001")}
    assert found == {"attack:T1110.001", "sigma:11111111-1111-1111-1111-111111111111"}


def test_filter_building() -> None:
    assert build_filter() is None
    built = build_filter(tactic="discovery", source="attack")
    assert built is not None
    assert isinstance(built.must, list)
    assert len(built.must) == 2


def test_reranking_reorders() -> None:
    chunks = fixture_chunks()
    query = "command injection router web interface"
    forward = make(chunks).search(query, k=10)
    backward = make(chunks, OverlapReranker(reverse=True)).search(query, k=10)
    assert forward[0].doc_id == "kev:CVE-2024-0001"
    assert backward[0].doc_id != "kev:CVE-2024-0001"


def test_rerank_needs_a_reranker(retriever: Retriever) -> None:
    bare = Retriever(retriever.client, retriever.embedders, STRUCTURED)
    with pytest.raises(ValueError, match="reranker"):
        bare.search("x")


def hit(doc: str, chunk: str) -> Hit:
    return Hit(doc, chunk, "t", "u", "attack", "s", "text", 1.0)


def test_collapse_keeps_the_best_chunk() -> None:
    hits = [hit("a", "a1"), hit("a", "a2"), hit("b", "b1"), hit("c", "c1")]
    assert [h.chunk_id for h in collapse(hits, 2)] == ["a1", "b1"]


def test_k_and_the_ten_document_cap() -> None:
    chunks = [
        Chunk(f"d{i}#x", f"d{i}", "attack", "overview", "t", "u", (), (), f"shared word {i}")
        for i in range(15)
    ]
    retriever = make(chunks)
    assert len(retriever.search("shared word", k=3)) == 3
    assert len(retriever.ranked_docs("shared word", mode="hybrid")) == 10
    assert len(retriever.ranked_docs("shared word", mode="dense", k=12)) == 12


def test_point_ids_are_stable() -> None:
    assert point_id("attack:T1046#detection-1") == point_id("attack:T1046#detection-1")
    assert point_id("a") != point_id("b")


def test_hits_carry_the_technique_ids_of_the_payload(retriever: Retriever) -> None:
    hits = retriever.search("brute force", mode="hybrid", k=10)
    expected = {c.doc_id: tuple(c.technique_ids) for c in fixture_chunks()}
    assert hits
    assert any(h.technique_ids for h in hits)
    assert all(h.technique_ids == expected[h.doc_id] for h in hits)
