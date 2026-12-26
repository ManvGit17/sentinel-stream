"""RAGAS on `dense` and `hybrid_rerank_bge`, with every model call going through the exchange.

  make eval-rag-judge                      # one round
  make eval-rag-judge ARGS="--limit 3"     # the first 3 questions only

A round computes what it can from stored answers, records the requests it still needs, writes
them as batches and stops. When nothing is pending it writes results/judge.json and re-renders
the report. Needs the `rag-eval` dependency group, Qdrant and the results of `make eval-rag`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

# Before ragas is imported: it sends usage events unless told not to.
os.environ["RAGAS_DO_NOT_TRACK"] = "true"

import ragas
from pydantic import BaseModel
from qdrant_client import QdrantClient
from rag.config import RagConfig
from rag.index import FIXED, STRUCTURED, point_id
from ragas.llms.base import InstructorBaseRagasLLM
from ragas.metrics.collections import ContextPrecision, ContextRecall, Faithfulness

from eval.rag import metrics, report
from eval.rag.judge_exchange import ExchangeStore, make_request, response_text
from eval.rag.run_eval import CONFIGS, HEADLINE, RESULTS, load_gold

GENERATOR_MODEL = "claude-sonnet-5-6"
JUDGE_MODEL = "claude-opus-5-5"
MAX_TOKENS = 4096
JUDGED_CONFIGS = ("dense", HEADLINE)
ANSWER_SYSTEM = (
    "Answer the question in 2 to 4 sentences using only the numbered passages. Cite passage "
    "numbers like [1]. If the passages do not contain the answer, say so plainly."
)


class Answer(BaseModel):
    answer: str


class JudgePending(Exception):
    """A response this computation needs has not been answered yet."""


def request_body(
    prompt: str, response_model: type[BaseModel], model: str, system: str | None = None
) -> dict[str, Any]:
    """A Messages API request. The schema tells whoever answers what the text must hold."""
    body: dict[str, Any] = {"model": model, "max_tokens": MAX_TOKENS}
    if system:
        body["system"] = system
    body["messages"] = [{"role": "user", "content": prompt}]
    body["output_config"] = {
        "format": {"type": "json_schema", "schema": response_model.model_json_schema()}
    }
    return body


# The base class is Any to mypy when the optional ragas group is not installed.
class ExchangeLLM(InstructorBaseRagasLLM):  # type: ignore[misc, unused-ignore]
    def __init__(
        self,
        store: ExchangeStore,
        *,
        role: str,
        purpose: str,
        question_id: str,
        config: str,
        model: str = JUDGE_MODEL,
        system: str | None = None,
        seen: dict[str, tuple[str, str]] | None = None,
    ) -> None:
        self.store = store
        self.role = role
        self.purpose = purpose
        self.question_id = question_id
        self.config = config
        self.model = model
        self.system = system
        self.seen = {} if seen is None else seen  # response id -> (purpose, answering model)

    async def agenerate[T: BaseModel](self, prompt: str, response_model: type[T]) -> T:
        body = request_body(prompt, response_model, self.model, self.system)
        response = self.store.get(body)
        if response is None:
            self.store.record_pending(
                make_request(
                    body,
                    role=self.role,
                    purpose=self.purpose,
                    question_id=self.question_id,
                    config=self.config,
                )
            )
            raise JudgePending
        self.seen[response["id"]] = (self.purpose, response["model"])
        return response_model.model_validate_json(response_text(response))

    def generate[T: BaseModel](self, prompt: str, response_model: type[T]) -> T:
        return asyncio.run(self.agenerate(prompt, response_model))


def answer_prompt(question: str, passages: Sequence[str]) -> str:
    numbered = "\n\n".join(f"[{i}] {text}" for i, text in enumerate(passages, 1))
    return f"Question: {question}\n\nPassages:\n\n{numbered}"


async def score_question(
    store: ExchangeStore,
    entry: dict[str, Any],
    config: str,
    passages: list[str],
    seen: dict[str, tuple[str, str]],
) -> dict[str, float | None] | None:
    """The three scores, or None while any request is pending."""
    qid, question = entry["id"], entry["question"]

    def llm(purpose: str, **kwargs: Any) -> ExchangeLLM:
        role = "generator" if purpose == "answer" else "judge"
        return ExchangeLLM(
            store,
            role=role,
            purpose=purpose,
            question_id=qid,
            config=config,
            seen=seen,
            **kwargs,
        )

    scores: dict[str, float | None] = {}
    pending = False

    def keep(name: str, value: float) -> None:
        scores[name] = None if math.isnan(value) else float(value)

    try:
        generator = llm("answer", model=GENERATOR_MODEL, system=ANSWER_SYSTEM)
        answer = await generator.agenerate(answer_prompt(question, passages), Answer)
        faithfulness = Faithfulness(llm=llm("faithfulness"))
        result = await faithfulness.ascore(
            user_input=question, response=answer.answer, retrieved_contexts=passages
        )
        keep("faithfulness", result.value)
    except JudgePending:
        pending = True

    precision = ContextPrecision(llm=llm("context_precision"))
    # The metric asks about one passage per call and stops at the first miss. Its prompt for a
    # passage does not depend on the others, so asking one at a time records them all at once.
    primed = True
    for passage in passages:
        try:
            await precision.ascore(
                user_input=question,
                reference=entry["reference_answer"],
                retrieved_contexts=[passage],
            )
        except JudgePending:
            primed = False
    if primed:
        result = await precision.ascore(
            user_input=question,
            reference=entry["reference_answer"],
            retrieved_contexts=passages,
        )
        keep("context_precision", result.value)

    try:
        recall = ContextRecall(llm=llm("context_recall"))
        result = await recall.ascore(
            user_input=question,
            retrieved_contexts=passages,
            reference=entry["reference_answer"],
        )
        keep("context_recall", result.value)
    except JudgePending:
        pending = True

    return None if pending or not primed else scores


def load_runs() -> list[dict[str, Any]]:
    path = RESULTS / "runs.jsonl"
    if not path.exists():
        raise SystemExit("results/runs.jsonl is missing: run `make eval-rag` first")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def passages_for(
    client: QdrantClient, entry: dict[str, Any], config: str, runs: list[dict[str, Any]]
) -> list[str]:
    applied = bool(entry["filter"])
    [row] = [
        r
        for r in runs
        if r["config"] == config
        and r["question_id"] == entry["id"]
        and r["filter_applied"] == applied
    ]
    collection = {c.name: c.collection for c in CONFIGS}[config]
    if collection not in (STRUCTURED, FIXED):
        raise ValueError(collection)
    points = client.retrieve(collection, ids=[point_id(c) for c in row["chunk_ids"]])
    texts = {p.payload["chunk_id"]: p.payload["text"] for p in points if p.payload}
    if missing := [c for c in row["chunk_ids"] if c not in texts]:
        raise SystemExit(f"chunks not in the index ({missing[0]}): run `make eval-rag` again")
    return [texts[c] for c in row["chunk_ids"]]


async def run(args: argparse.Namespace) -> int:
    gold = load_gold()
    entries = gold[: args.limit] if args.limit else gold
    runs = load_runs()
    client = QdrantClient(url=RagConfig.from_env().qdrant_url, timeout=60)
    store = ExchangeStore()
    seen: dict[str, tuple[str, str]] = {}
    scores: dict[str, dict[str, dict[str, float | None]]] = {c: {} for c in JUDGED_CONFIGS}
    for config in JUDGED_CONFIGS:
        for entry in entries:
            passages = passages_for(client, entry, config, runs)
            if not passages:
                raise SystemExit(f"{entry['id']} {config}: retrieval returned nothing to judge")
            result = await score_question(store, entry, config, passages, seen)
            if result is not None:
                scores[config][entry["id"]] = result

    if pending := store.pending():
        paths = store.write_batches()
        print(f"{len(pending)} requests pending in {len(paths)} batches")
        for path in paths:
            print(f"  {path}")
        return 0

    configs: dict[str, Any] = {}
    for config, per_question in scores.items():
        summary = {}
        for name in report.JUDGE_METRICS:
            values = [v for q in per_question.values() if (v := q[name]) is not None]
            summary[name] = {**metrics.summarise(values), "n": len(values)}
        configs[config] = {"metrics": summary, "per_question": per_question}
    requests: dict[str, int] = {}
    for purpose, _ in seen.values():
        requests[purpose] = requests.get(purpose, 0) + 1
    models = {
        "generator": sorted({m for p, m in seen.values() if p == "answer"}),
        "judge": sorted({m for p, m in seen.values() if p != "answer"}),
    }
    note = args.note
    if len(entries) < len(gold):
        note = f"Subset: the first {len(entries)} questions only. {note or ''}".strip()
    command = "make eval-rag-judge"
    if args.limit:
        command += f' ARGS="--limit {args.limit}"'
    judge = {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "command": command,
        "ragas_version": ragas.__version__,
        "questions": len(entries),
        "gold_entries": len(gold),
        "note": note,
        "runs_sha256": report.runs_fingerprint(runs, JUDGED_CONFIGS),
        "models": models,
        "requests": requests,
        "configs": configs,
    }
    (RESULTS / "judge.json").write_text(
        json.dumps(judge, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    report.write()
    for config, c in configs.items():
        means = ", ".join(f"{m} {c['metrics'][m]['mean']:.3f}" for m in report.JUDGE_METRICS)
        print(f"{config}: {means}")
    print("Wrote eval/rag/results/judge.json and eval/rag/report.md")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One RAGAS round through the judge exchange.")
    parser.add_argument("--limit", type=int, help="first N questions only")
    parser.add_argument("--note", help="recorded in the report, e.g. why this is a subset")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
