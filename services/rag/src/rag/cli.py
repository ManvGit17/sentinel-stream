"""`rag-index` builds the collections; `rag-search` queries them.

python -m rag.cli index [--collections structured,fixed] [--limit-docs N]
python -m rag.cli search "<query>" [--mode ...] [--reranker bge|minilm] [--tactic ...]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qdrant_client import QdrantClient
from sentinel_common.logging import configure_logging

from rag.chunking import BUDGET, OVERLAP, WINDOW, HfTokenizer, fixed_chunks, structured_chunks
from rag.config import RagConfig
from rag.documents import Document
from rag.embed import DENSE_MODEL, RERANKERS, SPARSE_MODEL, FastEmbedders, FastEmbedReranker
from rag.index import COLLECTIONS, build_collection
from rag.retrieve import MODES, Retriever
from rag.sources.attack import counts, load_bundle, parse_attack
from rag.sources.kev import catalogue_info, parse_kev
from rag.sources.sigma import SIGMA_RELEASE, parse_sigma

RAW = Path("data/raw/rag")
ATTACK_FILE = RAW / "attack" / "enterprise-attack-20.2.json"
SIGMA_DIR = RAW / "sigma"
KEV_FILE = RAW / "kev" / "known_exploited_vulnerabilities.json"
MANIFEST = Path("data/rag/index_manifest.json")


def load_documents(limit_docs: int | None = None) -> list[Document]:
    """All documents of the three sources; `limit_docs` keeps the first N of each."""
    missing = [p for p in (ATTACK_FILE, SIGMA_DIR / "rules", KEV_FILE) if not p.exists()]
    if missing:
        raise SystemExit(f"missing {', '.join(map(str, missing))}: run `make rag-data`")
    groups = [parse_attack(ATTACK_FILE), parse_sigma(SIGMA_DIR), parse_kev(KEV_FILE)]
    return [doc for group in groups for doc in group[:limit_docs]]


def _source_info() -> dict[str, Any]:
    def sha256(path: Path) -> str:
        with path.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()

    return {
        "attack": {"version": "20.2", "sha256": sha256(ATTACK_FILE)},
        "sigma": {"release": SIGMA_RELEASE, "sha256": sha256(SIGMA_DIR / "sigma_core.zip")},
        "kev": {"sha256": sha256(KEV_FILE), **catalogue_info(KEV_FILE)},
    }


def build_index(names: Sequence[str], limit_docs: int | None, config: RagConfig) -> dict[str, Any]:
    started = time.perf_counter()
    documents = load_documents(limit_docs)
    embedders = FastEmbedders(config)
    tokenizer = HfTokenizer(embedders.tokenizer_json())
    client = QdrantClient(url=config.qdrant_url, timeout=120)
    collections: dict[str, Any] = {}
    for name in names:
        chunker = structured_chunks if name == "structured" else fixed_chunks
        chunks, stats = chunker(documents, tokenizer)
        summary = {source: s.summary() for source, s in stats.items()}
        logging.info("chunked", extra={"collection": COLLECTIONS[name], "stats": summary})
        points = build_collection(client, COLLECTIONS[name], chunks, embedders)
        collections[COLLECTIONS[name]] = {"chunker": name, "points": points, "stats": summary}
    return {
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "build_seconds": round(time.perf_counter() - started, 1),
        "limit_docs": limit_docs,
        "sources": _source_info(),
        "attack_counts": counts(load_bundle(ATTACK_FILE)),
        "models": embedders.model_files(),
        "dense_model": DENSE_MODEL,
        "sparse_model": SPARSE_MODEL,
        "chunking": {"budget": BUDGET, "window": WINDOW, "overlap": OVERLAP},
        "collections": collections,
    }


def main_index(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rag-index", description="Build the Qdrant collections.")
    parser.add_argument("--collections", default="structured,fixed")
    parser.add_argument("--limit-docs", type=int, help="first N documents per source (quick runs)")
    args = parser.parse_args(argv)
    names = [n.strip() for n in args.collections.split(",") if n.strip()]
    if unknown := [n for n in names if n not in COLLECTIONS]:
        parser.error(f"unknown collections: {unknown}")
    configure_logging("rag")
    manifest = build_index(names, args.limit_docs, RagConfig.from_env())
    # A rebuild of one collection keeps what the manifest says about the other.
    if MANIFEST.exists() and args.limit_docs is None:
        previous = json.loads(MANIFEST.read_text(encoding="utf-8"))
        if previous.get("limit_docs") is None and previous.get("sources") == manifest["sources"]:
            manifest["collections"] = {**previous["collections"], **manifest["collections"]}
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for name, info in manifest["collections"].items():
        print(f"{name}: {info['points']} points")
    print(f"Wrote {MANIFEST}")
    return 0


def main_search(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rag-search", description="Search the knowledge base.")
    parser.add_argument("query")
    parser.add_argument("--mode", choices=MODES, default="hybrid_rerank")
    parser.add_argument("--reranker", choices=sorted(RERANKERS), default="bge")
    parser.add_argument("--tactic")
    parser.add_argument("--technique")
    parser.add_argument("--source", choices=("attack", "sigma", "kev"))
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--collection", choices=sorted(COLLECTIONS), default="structured")
    args = parser.parse_args(argv)
    if not args.query.strip():
        parser.error('empty query (make rag-search Q="...")')
    config = RagConfig.from_env()
    reranker = None
    if args.mode == "hybrid_rerank":
        reranker = FastEmbedReranker(RERANKERS[args.reranker], config)
    retriever = Retriever(
        QdrantClient(url=config.qdrant_url, timeout=60),
        FastEmbedders(config),
        COLLECTIONS[args.collection],
        reranker,
    )
    hits = retriever.search(
        args.query,
        mode=args.mode,
        k=args.k,
        tactic=args.tactic,
        technique_id=args.technique,
        source=args.source,
    )
    for rank, hit in enumerate(hits, 1):
        print(f"{rank}. {hit.doc_id}  {hit.title}  score={hit.score:.4f}")
        print(f"   {hit.chunk_id}: {' '.join(hit.text.split())[:200]}")
    if not hits:
        print("no results")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    commands = {"index": main_index, "search": main_search}
    if not argv or argv[0] not in commands:
        print("usage: python -m rag.cli {index|search} ...", file=sys.stderr)
        return 2
    # Sigma and ATT&CK text is not all cp1252, which is the Windows console default.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    return commands[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main())
