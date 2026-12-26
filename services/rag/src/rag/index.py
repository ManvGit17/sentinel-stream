"""The Qdrant collections: schema, upsert and the manifest of what was built."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence

from qdrant_client import QdrantClient, models

from rag.documents import Chunk
from rag.embed import DENSE_SIZE, Embedders

log = logging.getLogger(__name__)

STRUCTURED = "kb_structured"
FIXED = "kb_fixed"
COLLECTIONS = {"structured": STRUCTURED, "fixed": FIXED}
DENSE_VECTOR = "dense"
SPARSE_VECTOR = "bm25"
PAYLOAD_INDEXES = ("source", "doc_id", "section", "technique_ids", "tactics")
UPSERT_BATCH = 256
# Point ids are uuid5(namespace, chunk_id), so indexing again is idempotent.
RAG_NAMESPACE = uuid.UUID("7d1c5c2e-3f54-4f2b-9a37-6f0a5b8e9c41")


def point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(RAG_NAMESPACE, chunk_id))


def create_collection(client: QdrantClient, name: str, *, dense_size: int = DENSE_SIZE) -> None:
    """Delete the collection if it exists and create it empty."""
    if client.collection_exists(name):
        client.delete_collection(name)
    client.create_collection(
        name,
        vectors_config={
            DENSE_VECTOR: models.VectorParams(size=dense_size, distance=models.Distance.COSINE)
        },
        sparse_vectors_config={
            SPARSE_VECTOR: models.SparseVectorParams(modifier=models.Modifier.IDF)
        },
    )
    for field_name in PAYLOAD_INDEXES:
        client.create_payload_index(
            name, field_name, field_schema=models.PayloadSchemaType.KEYWORD, wait=True
        )


def upsert_chunks(
    client: QdrantClient, name: str, chunks: Sequence[Chunk], embedders: Embedders
) -> None:
    for start in range(0, len(chunks), UPSERT_BATCH):
        batch = chunks[start : start + UPSERT_BATCH]
        texts = [c.text for c in batch]
        points = [
            models.PointStruct(
                id=point_id(chunk.chunk_id),
                vector={
                    DENSE_VECTOR: dense,
                    SPARSE_VECTOR: models.SparseVector(
                        indices=sparse.indices, values=sparse.values
                    ),
                },
                payload=chunk.payload(),
            )
            for chunk, dense, sparse in zip(
                batch, embedders.dense_docs(texts), embedders.sparse_docs(texts), strict=True
            )
        ]
        client.upsert(name, points=points, wait=True)
        log.info("indexed", extra={"collection": name, "done": start + len(batch)})


def build_collection(
    client: QdrantClient,
    name: str,
    chunks: Sequence[Chunk],
    embedders: Embedders,
    *,
    dense_size: int = DENSE_SIZE,
) -> int:
    create_collection(client, name, dense_size=dense_size)
    upsert_chunks(client, name, chunks, embedders)
    count = client.count(name, exact=True).count
    if count != len(chunks):
        raise RuntimeError(f"{name}: {count} points for {len(chunks)} chunks")
    return count
