"""Where one flow batch's time goes, by thread setting (run inside the scorers image).

Reads real messages from raw.flows (nothing is committed) and times each stage of the scorer on
them: parse, contract check, feature matrix, ONNX, SHAP. It publishes nothing. LightGBM takes
its OpenMP thread count from OMP_NUM_THREADS when the process starts, so run it once per setting.
The commands are in eval/load/variance_notes.md. Stand-in models: not a result.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
import uuid
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from confluent_kafka import Consumer, TopicPartition
from jsonschema import Draft202012Validator
from scorers import flows
from scorers.reloader import Member
from sentinel_common.contracts import load_schema, registry, validator

TOPIC = "raw.flows"
BATCH = 64
BATCHES = 12
SHAP_ROWS = (1, 32)
MODELS = Path("/models")


def messages(count: int) -> list[bytes]:
    """The newest `count` messages, spread over the partitions."""
    consumer = Consumer(
        {
            "bootstrap.servers": os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092"),
            "group.id": f"variance-bench-{uuid.uuid4()}",
            "enable.auto.commit": False,
        }
    )
    try:
        partitions = consumer.list_topics(TOPIC, timeout=30).topics[TOPIC].partitions
        each = count // len(partitions) + 1
        starts = []
        for p in partitions:
            low, high = consumer.get_watermark_offsets(TopicPartition(TOPIC, p), timeout=30)
            starts.append(TopicPartition(TOPIC, p, max(low, high - each)))
        consumer.assign(starts)
        found: list[bytes] = []
        while len(found) < count:
            batch = consumer.consume(500, timeout=20)
            if not batch:
                break
            found += [v for m in batch if not m.error() and (v := m.value()) is not None]
        return found[:count]
    finally:
        consumer.close()


def member(name: str) -> Member:
    current = json.loads((MODELS / name / "current.json").read_text(encoding="utf-8"))
    return Member(name, current["version"], MODELS / name / current["version"])


def cheaper_check(*, unevaluated: bool, features: bool) -> Draft202012Validator:
    """The raw.flows validator without one of its two costly rules, to see what each costs."""
    schema = load_schema(TOPIC)
    if not unevaluated:
        del schema["unevaluatedProperties"]
    if not features:
        schema["properties"]["features"] = {}
    return Draft202012Validator(
        schema, registry=registry(), format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def parse(batch: list[bytes]) -> None:
    for message in batch:
        json.loads(message)


def validate(check: Draft202012Validator, values: list[dict[str, Any]]) -> None:
    for value in values:
        check.validate(value)


def timed(work: Callable[[], Any]) -> tuple[float, float]:
    """Wall and CPU milliseconds of one call (CPU counts every thread of the process)."""
    wall, cpu = time.perf_counter(), time.process_time()
    work()
    return (time.perf_counter() - wall) * 1000, (time.process_time() - cpu) * 1000


def main() -> int:
    ort_threads = int(os.environ.get("ORT_INTRA_OP_THREADS") or 2)
    clf = os.environ.get("FLOW_CLF_MODEL", "dryrun-flow-clf")
    ae = os.environ.get("FLOW_AE_MODEL", "dryrun-flow-ae")
    models = flows.load_models({clf: member(clf), ae: member(ae)}, clf, ae, ort_threads)
    checks = {
        "contract check": validator(TOPIC),
        "contract check without unevaluatedProperties": cheaper_check(
            unevaluated=False, features=True
        ),
        "contract check without the features rules": cheaper_check(
            unevaluated=True, features=False
        ),
    }
    raw = messages(BATCH * BATCHES)
    stages: dict[str, list[tuple[float, float]]] = {}
    alerted = classified = events = 0
    for start in range(0, len(raw) - BATCH + 1, BATCH):
        chunk = raw[start : start + BATCH]
        values = [json.loads(m) for m in chunk]
        matrix = flows.feature_matrix(values, models.features)
        decision = models.decide(matrix)
        events += len(chunk)
        alerted += int(decision.alerted.sum())
        classified += int(decision.by_classifier.sum())
        work: dict[str, Callable[[], Any]] = {
            "json.loads": partial(parse, chunk),
            "feature matrix": partial(flows.feature_matrix, values, models.features),
            "ONNX (classifier + autoencoder)": partial(models.decide, matrix),
        }
        for name, check in checks.items():
            work[name] = partial(validate, check, values)
        for rows in SHAP_ROWS:
            work[f"SHAP, {rows} rows"] = partial(models.explain, matrix[:rows], [1] * rows)
        for name, run in work.items():
            stages.setdefault(name, []).append(timed(run))
    result = {
        "omp_num_threads": os.environ.get("OMP_NUM_THREADS") or "unset",
        "ort_threads": ort_threads,
        "cpus": os.cpu_count(),
        "batch": BATCH,
        "batches": len(next(iter(stages.values()), [])),
        "alert_share": round(alerted / events, 4) if events else None,
        "classifier_share": round(classified / events, 4) if events else None,
        "ms_per_batch": {
            name: {
                "wall_median": round(statistics.median(w for w, _ in times), 2),
                "wall_max": round(max(w for w, _ in times), 2),
                "cpu_median": round(statistics.median(c for _, c in times), 2),
            }
            for name, times in stages.items()
        },
    }
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
