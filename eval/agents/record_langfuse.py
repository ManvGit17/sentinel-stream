"""Record the finished runs as Langfuse dataset experiments (docs/adr/0037).

The task returns the run's stored output for the item: no model is called here. The evaluators
return the scores already computed. Uses the v5 experiment runner of langfuse 5.3.0.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from langfuse import Langfuse
from langfuse.experiment import Evaluation

from eval.agents import cases

DATASET = "sentinelstream-agent-eval"
EXPERIMENT = "sentinelstream agent quality"


def item_id(case_id: str) -> str:
    return f"agent-eval-{case_id}"


def upsert_dataset(client: Langfuse, chosen: Sequence[Mapping[str, Any]]) -> None:
    client.create_dataset(
        name=DATASET, description="30 labelled synthetic incidents (eval/agents/cases.jsonl)"
    )
    for case in chosen:
        incident = cases.build(case, datetime(2026, 1, 1, tzinfo=UTC)).incident
        client.create_dataset_item(
            dataset_name=DATASET,
            id=item_id(case["id"]),
            input={"scenario": case["scenario"], "incident": incident},
            expected_output=case["expected"],
            metadata={
                "case": case["id"],
                "category": case["category"],
                "label_rule": case["label_rule"],
                "verified": case["verified"],
            },
        )


def record(
    client: Langfuse,
    chosen: Sequence[Mapping[str, Any]],
    runs: Mapping[str, Mapping[str, Mapping[str, Any]]],
    run_metadata: Mapping[str, Mapping[str, str]],
) -> dict[str, str]:
    """`runs`: run -> case id -> {"output": ..., "scores": ...}. Returns run -> URL."""
    upsert_dataset(client, chosen)
    urls: dict[str, str] = {}
    for run, results in runs.items():
        by_item = {item_id(case_id): value for case_id, value in results.items()}

        def task(*, item: Any, _by_item: Any = by_item, **_: Any) -> Any:
            found = _by_item.get(item.id)
            return None if found is None else found["output"]

        def evaluate(*, metadata: Any, _results: Any = results, **_: Any) -> list[Evaluation]:
            found = _results.get((metadata or {}).get("case"))
            if found is None:
                return []
            return [Evaluation(name=k, value=float(v)) for k, v in found["scores"].items()]

        dataset = client.get_dataset(DATASET)
        outcome = dataset.run_experiment(
            name=EXPERIMENT,
            run_name=run,
            task=task,
            evaluators=[evaluate],
            max_concurrency=5,
            metadata={**run_metadata[run], "precomputed": "true"},
        )
        urls[run] = outcome.dataset_run_url or outcome.experiment_url or "(no URL returned)"
    client.flush()
    return urls
