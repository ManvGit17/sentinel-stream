"""Compare the retrieval configurations on the gold set.

  make eval-rag        # needs `make up PROFILE=core` and `make rag-index`

Writes eval/rag/results/{retrieval.json,runs.jsonl} and eval/rag/report.md, and prints the
comparison table.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import statistics
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil
from qdrant_client import QdrantClient, models
from rag.cli import MANIFEST
from rag.config import RagConfig
from rag.embed import RERANKERS, FastEmbedders, FastEmbedReranker
from rag.index import FIXED, STRUCTURED
from rag.retrieve import PREFETCH_LIMIT, RERANK_CANDIDATES, Mode, Retriever

from eval.rag import metrics, report

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GOLD = HERE / "gold.jsonl"
CHANGES = HERE / "gold_changes.md"
RESULTS = HERE / "results"

CATEGORY_COUNTS = {
    "behaviour": 26,
    "detection": 10,
    "mitigation": 6,
    "sigma": 6,
    "kev": 6,
    "filtered": 6,
}
# Categories whose questions must not give the answer away.
BLIND_CATEGORIES = ("behaviour", "detection", "mitigation", "filtered")
FILTER_KEYS = ("tactic", "technique_id", "source")
_DOC_ID = re.compile(r"(attack:T\d{4}(\.\d{3})?|sigma:[0-9a-f-]{36}|kev:CVE-\d{4}-\d{4,})")
_STOP_WORDS = frozenset(
    [
        *("a", "an", "and", "as", "at", "by", "for", "from", "in"),
        *("is", "of", "on", "or", "over", "the", "to", "via", "with"),
    ]
)
_WARMUP = (
    "kernel panic on a compute node",
    "an unexpected attachment arrives by email",
    "an outdated service is reachable from outside",
)


@dataclass(frozen=True)
class Config:
    name: str
    collection: str
    mode: Mode
    reranker: str | None = None


CONFIGS = (
    Config("dense", STRUCTURED, "dense"),
    Config("bm25", STRUCTURED, "sparse"),
    Config("hybrid", STRUCTURED, "hybrid"),
    Config("hybrid_rerank_bge", STRUCTURED, "hybrid_rerank", "bge"),
    Config("hybrid_rerank_minilm", STRUCTURED, "hybrid_rerank", "minilm"),
    Config("fixed_hybrid_rerank_bge", FIXED, "hybrid_rerank", "bge"),
)
HEADLINE = "hybrid_rerank_bge"
PAIRS = (
    (HEADLINE, "dense"),
    (HEADLINE, "hybrid"),
    (HEADLINE, "hybrid_rerank_minilm"),
    (HEADLINE, "fixed_hybrid_rerank_bge"),
)


def load_gold(path: Path = GOLD) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def validate_gold(entries: Sequence[Mapping[str, Any]]) -> list[str]:
    """Problems with the gold set's shape (not with its content). Empty means well formed."""
    problems = []
    ids = [e.get("id") for e in entries]
    if len(set(ids)) != len(ids):
        problems.append("ids are not unique")
    found: dict[str, int] = {}
    for entry in entries:
        key = entry.get("id")
        found[entry.get("category", "")] = found.get(entry.get("category", ""), 0) + 1
        for field in ("question", "reference_answer", "notes"):
            if not str(entry.get(field, "")).strip():
                problems.append(f"{key}: empty {field}")
        relevant = entry.get("relevant") or []
        if not 1 <= len(relevant) <= 3:
            problems.append(f"{key}: needs 1 to 3 relevant ids")
        problems += [f"{key}: bad doc id {d}" for d in relevant if not _DOC_ID.fullmatch(d)]
        chosen = entry.get("filter")
        if chosen is not None and (
            not chosen or any(k not in FILTER_KEYS or not v for k, v in chosen.items())
        ):
            problems.append(f"{key}: bad filter")
        if (entry.get("category") == "filtered") != (chosen is not None):
            problems.append(f"{key}: exactly the filtered entries carry a filter")
        if not isinstance(entry.get("verified"), bool):
            problems.append(f"{key}: verified must be a boolean")
    if found != CATEGORY_COUNTS:
        problems.append(f"category counts are {found}, expected {CATEGORY_COUNTS}")
    return problems


def _words(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words}


def flag_question(question: str, doc_id: str, title: str) -> list[str]:
    """The relevant document's id and title words that appear in the question."""
    flags = []
    technique = doc_id.partition(":")[2]
    if technique.lower() in question.lower():
        flags.append(technique)
    name = re.sub(r"\(sub-technique of T\d{4}", "", title)
    name = re.sub(r"\bT\d{4}(\.\d{3})?\b", "", name)
    flags += sorted(_words(question) & (_words(name) - _STOP_WORDS))
    return flags


def flagged_entries(
    entries: Sequence[Mapping[str, Any]], titles: Mapping[str, str]
) -> list[dict[str, Any]]:
    flagged = []
    for entry in entries:
        if entry["category"] not in BLIND_CATEGORIES:
            continue
        words = sorted(
            {w for d in entry["relevant"] for w in flag_question(entry["question"], d, titles[d])}
        )
        if words:
            flagged.append({"id": entry["id"], "words": words})
    return flagged


def gold_change_count(path: Path = CHANGES) -> int:
    return sum(line.startswith("- ") for line in path.read_text(encoding="utf-8").splitlines())


def load_manifest(client: QdrantClient) -> dict[str, Any]:
    if not MANIFEST.exists():
        raise SystemExit(f"{MANIFEST} is missing: run `make rag-index`")
    manifest: dict[str, Any] = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if manifest["limit_docs"] is not None:
        raise SystemExit("the index was built with --limit-docs: run `make rag-index`")
    for name in (STRUCTURED, FIXED):
        expected = manifest["collections"].get(name, {}).get("points")
        if not client.collection_exists(name) or client.count(name, exact=True).count != expected:
            raise SystemExit(f"{name} does not match the manifest: run `make rag-index`")
    return manifest


def document_titles(client: QdrantClient, doc_ids: Sequence[str]) -> dict[str, str]:
    titles: dict[str, str] = {}
    missing = []
    for doc_id in doc_ids:
        points, _ = client.scroll(
            STRUCTURED,
            scroll_filter=models.Filter(
                must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=doc_id))]
            ),
            limit=1,
            with_payload=True,
        )
        if points and points[0].payload:
            titles[doc_id] = points[0].payload["title"]
        else:
            missing.append(doc_id)
    if missing:
        raise SystemExit(f"relevant ids not in {STRUCTURED}: {', '.join(missing)}")
    return titles


def _rss_mb() -> float:
    return float(round(psutil.Process().memory_info().rss / 1024**2, 1))


def load_rerankers(config: RagConfig) -> tuple[dict[str, FastEmbedReranker], dict[str, Any]]:
    """Load both cross-encoders one at a time and record what each one adds to the process."""
    rerankers, memory = {}, {}
    for key in ("minilm", "bge"):
        reranker = FastEmbedReranker(RERANKERS[key], config)
        before = _rss_mb()
        reranker.load()
        loaded = _rss_mb()
        reranker.scores(_WARMUP[0], [w * 20 for w in _WARMUP] * 7)
        after = _rss_mb()
        rerankers[key] = reranker
        memory[key] = {
            "model": reranker.name,
            **reranker.model_file(),
            "rss_before_mb": before,
            "rss_loaded_mb": loaded,
            "rss_after_first_batch_mb": after,
        }
    return rerankers, memory


def _percentile(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def run_config(
    retriever: Retriever, config: Config, entries: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """One row per question; filtered questions get a second row without their filter."""
    for query in _WARMUP:
        retriever.ranked_docs(query, mode=config.mode)

    def row(entry: Mapping[str, Any], applied: bool) -> dict[str, Any]:
        chosen = entry["filter"] if applied and entry["filter"] else {}
        started = time.perf_counter()
        hits = retriever.ranked_docs(entry["question"], mode=config.mode, **chosen)
        elapsed = (time.perf_counter() - started) * 1000
        return {
            "question_id": entry["id"],
            "config": config.name,
            "filter_applied": bool(chosen),
            "doc_ids": [h.doc_id for h in hits[:10]],
            "chunk_ids": [h.chunk_id for h in hits[:5]],
            "latency_ms": round(elapsed, 2),
        }

    rows = [row(e, True) for e in entries]
    rows += [row(e, False) for e in entries if e["filter"]]
    return rows


def aggregate(
    entries: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, Any], dict[str, list[float]]]:
    """Summary of one config, and its per-question hit@5 and MRR for the paired comparisons."""
    by_id = {e["id"]: e for e in entries}
    main: dict[str, dict[str, float]] = {}
    unfiltered: dict[str, dict[str, float]] = {}
    latencies = []
    for r in rows:
        entry = by_id[r["question_id"]]
        scores = metrics.all_metrics(r["doc_ids"], set(entry["relevant"]))
        if entry["filter"] and not r["filter_applied"]:
            unfiltered[entry["id"]] = scores
        else:
            main[entry["id"]] = scores
            latencies.append(r["latency_ms"])
    order = [e["id"] for e in entries]
    series = {m: [main[i][m] for i in order] for m in main[order[0]]}
    categories = {}
    for category in CATEGORY_COUNTS:
        ids = [e["id"] for e in entries if e["category"] == category]
        categories[category] = {
            "n": len(ids),
            "hit@5": statistics.fmean(main[i]["hit@5"] for i in ids),
            "mrr@10": statistics.fmean(main[i]["mrr@10"] for i in ids),
        }
    filtered = [e["id"] for e in entries if e["filter"]]
    effect = {
        label: {m: statistics.fmean(source[i][m] for i in filtered) for m in ("hit@5", "mrr@10")}
        for label, source in (("with_filter", main), ("without_filter", unfiltered))
    }
    summary = {
        "metrics": {m: metrics.summarise(v) for m, v in series.items()},
        "by_category": categories,
        "filter_effect": {"n": len(filtered), **effect},
        "latency_ms": {
            "p50": round(_percentile(latencies, 0.50), 1),
            "p95": round(_percentile(latencies, 0.95), 1),
        },
    }
    return summary, series


def reranker_rule(bge: Sequence[float], minilm: Sequence[float]) -> dict[str, Any]:
    """Fixed before any run: MiniLM unless bge wins by 2+ questions and the interval excludes 0."""
    interval = metrics.paired_difference(bge, minilm)
    difference = int(sum(bge) - sum(minilm))
    use_bge = difference >= 2 and (interval["low"] > 0 or interval["high"] < 0)
    return {
        "bge_hits": int(sum(bge)),
        "minilm_hits": int(sum(minilm)),
        "difference_questions": difference,
        "hit@5_difference": interval,
        "chosen": "bge" if use_bge else "minilm",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate retrieval on the gold set.")
    parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

    entries = load_gold()
    if problems := validate_gold(entries):
        raise SystemExit("gold set is malformed:\n  " + "\n  ".join(problems))
    config = RagConfig.from_env()
    client = QdrantClient(url=config.qdrant_url, timeout=120)
    manifest = load_manifest(client)
    relevant = sorted({d for e in entries for d in e["relevant"]})
    titles = document_titles(client, relevant)
    flagged = flagged_entries(entries, titles)
    for item in flagged:
        print(f"flagged {item['id']}: question contains {', '.join(item['words'])}")

    embedders = FastEmbedders(config)
    embedders.dense_query(_WARMUP[0])
    embedders.sparse_query(_WARMUP[0])
    rerankers, memory = load_rerankers(config)

    rows: list[dict[str, Any]] = []
    summaries: dict[str, Any] = {}
    series: dict[str, dict[str, list[float]]] = {}
    for spec in CONFIGS:
        retriever = Retriever(
            client, embedders, spec.collection, rerankers.get(spec.reranker or "")
        )
        mine = run_config(retriever, spec, entries)
        rows += mine
        summary, series[spec.name] = aggregate(entries, mine)
        summaries[spec.name] = {
            "collection": spec.collection,
            "mode": spec.mode,
            "reranker": spec.reranker,
            **summary,
        }
        print(f"ran {spec.name}", flush=True)

    filtered_ids = {e["id"] for e in entries if e["filter"]}
    headline = {
        r["question_id"]: r
        for r in rows
        if r["config"] == HEADLINE and (r["filter_applied"] or r["question_id"] not in filtered_ids)
    }
    misses = [
        {
            "id": e["id"],
            "question": e["question"],
            "relevant": e["relevant"],
            "returned": headline[e["id"]]["doc_ids"][:5],
        }
        for e, hit in zip(entries, series[HEADLINE]["hit@5"], strict=True)
        if not hit
    ]
    args = " ".join(sys.argv[1:])
    result = {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "command": "make eval-rag" + (f' ARGS="{args}"' if args else ""),
        "gold": {
            "sha256": hashlib.sha256(GOLD.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
            "entries": len(entries),
            "verified": sum(e["verified"] for e in entries),
            "changes": gold_change_count(),
        },
        "flagged": flagged,
        "machine": {
            "cpu": platform.processor(),
            "logical_cores": os.cpu_count(),
            "fastembed_threads": config.effective_threads,
        },
        "index": {
            k: manifest[k]
            for k in ("built_at", "sources", "attack_counts", "models", "chunking", "collections")
        },
        "constants": {
            "prefetch_limit": PREFETCH_LIMIT,
            "rerank_candidates": RERANK_CANDIDATES,
            "bootstrap_resamples": metrics.RESAMPLES,
            "bootstrap_seed": metrics.SEED,
        },
        "reranker_memory": memory,
        "configs": summaries,
        "paired": [
            {
                "a": a,
                "b": b,
                **{
                    m: metrics.paired_difference(series[a][m], series[b][m])
                    for m in ("hit@5", "mrr@10")
                },
            }
            for a, b in PAIRS
        ],
        "reranker_rule": reranker_rule(
            series[HEADLINE]["hit@5"], series["hybrid_rerank_minilm"]["hit@5"]
        ),
        "misses": misses,
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "runs.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8", newline="\n"
    )
    (RESULTS / "retrieval.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    report.write()
    print()
    print("\n".join(report.comparison_table(result)))
    print(f"\nWrote {(HERE / 'report.md').relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
