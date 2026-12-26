"""Against the running `core` stack: index the fixture corpus into Qdrant and query it."""

from __future__ import annotations

import uuid

import pytest
from qdrant_client import QdrantClient
from rag.config import RagConfig
from rag.index import build_collection
from rag.retrieve import Retriever

from tests.rag.fakes import DIMENSIONS, FakeEmbedders, fixture_chunks

pytestmark = pytest.mark.integration


def test_hybrid_query_with_and_without_a_tactic_filter() -> None:
    client = QdrantClient(url=RagConfig.from_env().qdrant_url, timeout=60)
    name = f"it_kb_{uuid.uuid4().hex[:12]}"
    embedders = FakeEmbedders()
    chunks = fixture_chunks()
    try:
        assert build_collection(client, name, chunks, embedders, dense_size=DIMENSIONS) == len(
            chunks
        )
        retriever = Retriever(client, embedders, name)
        query = "failed logons password guessing"
        unfiltered = retriever.search(query, mode="hybrid", k=10)
        filtered = retriever.search(query, mode="hybrid", k=10, tactic="command-and-control")
        assert len(unfiltered) > 1
        assert [h.doc_id for h in filtered] == ["sigma:11111111-1111-1111-1111-111111111111"]
    finally:
        client.delete_collection(name)
