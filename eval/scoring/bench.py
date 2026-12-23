"""Throughput of the scoring code, in process, without Kafka (`make bench-scoring`).

  uv run python -m eval.scoring.bench --bundles ml/artifacts/_dryrun

Reads the same hour as `make replay-hour` through the replayer's sources, builds the same raw
messages, and runs them through the scorers' own code in batches of 64. One warm-up pass, then the
median of three timed passes. Numbers are one run on one machine; they are not detection results.
"""

from __future__ import annotations

import argparse
import itertools
import os
import platform
import sys
import time
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Any

import numpy as np
from prometheus_client import REGISTRY
from replayer.envelope import flow_message, log_message
from replayer.sources.flows import read_flows
from replayer.sources.logs import read_bgl
from scorers import bundle, flows, logs
from scorers.reloader import Member
from sentinel_common import logmask

ROOT = Path(__file__).resolve().parents[2]
REPORT = Path(__file__).resolve().parent / "bench.md"
BATCH = 64
PASSES = 3
FLOW_ROWS, LOG_ROWS = 20_000, 10_000
FLOW_FILE = ROOT / "data/raw/cicids2017/tuesday.csv"
BGL_FILE = ROOT / "data/raw/loghub/bgl/BGL.log"
FLOW_START = datetime(2017, 7, 4, 12, 0, tzinfo=UTC)
LOG_START = datetime(2005, 6, 14, 0, 0, tzinfo=UTC)
HOUR = 3600
RUN_ID = "bench"
STAND_IN_FLOW = (
    "With stand-in models, **no detection result is reported**. Alert counts are pipeline "
    "observations, not accuracy. The stand-in LightGBM was trained on a 1% sample with early "
    "stopping, so it has far fewer trees than the real one: **flow throughput and latency are "
    "not representative**."
)
REAL_SIZE_MB = 20.0  # a DistilBERT int8 file is tens of MB


def counter(name: str) -> float:
    return REGISTRY.get_sample_value(name) or 0.0


def percentile(values: list[float], q: float) -> float:
    return float(np.percentile(values, q)) if values else 0.0


def member(folder: Path) -> Member:
    manifest = bundle.load_manifest(folder)
    return Member(manifest["model"], manifest["version_tag"], folder)


def load_flow_messages() -> list[dict[str, Any]]:
    end = FLOW_START + timedelta(seconds=HOUR)
    records = itertools.islice(read_flows([FLOW_FILE], FLOW_START, end), FLOW_ROWS)
    return [flow_message(r, RUN_ID, r.orig_ts) for r in records]


def load_log_messages() -> list[dict[str, Any]]:
    end = LOG_START + timedelta(seconds=HOUR)
    records = itertools.islice(read_bgl(BGL_FILE, LOG_START, end), LOG_ROWS)
    return [log_message(r, RUN_ID, r.orig_ts) for r in records]


def bench_flows(models: flows.FlowModels, messages: list[dict[str, Any]]) -> dict[str, Any]:
    def one_pass() -> tuple[float, list[float], int, list[float]]:
        inference, shap_ms, alerts = [], [], 0
        started = time.perf_counter()
        for i in range(0, len(messages), BATCH):
            chunk = messages[i : i + BATCH]
            matrix = flows.feature_matrix(chunk, models.features)
            tick = time.perf_counter()
            decision = models.decide(matrix)
            inference.append(time.perf_counter() - tick)
            rows = np.flatnonzero(decision.alerted & decision.by_classifier)
            alerts += int(decision.alerted.sum())
            if len(rows):
                capped = rows[:32]
                classes = [models.attack_class(decision.probabilities[r]) for r in capped]
                tick = time.perf_counter()
                models.explain(matrix[capped], classes)
                shap_ms.append((time.perf_counter() - tick) * 1000 / len(capped))
        return time.perf_counter() - started, inference, alerts, shap_ms

    one_pass()  # warm-up
    runs = [one_pass() for _ in range(PASSES)]
    best = sorted(runs, key=lambda r: r[0])[PASSES // 2]  # the median pass
    return {
        "events": len(messages),
        "events_per_s": len(messages) / best[0],
        "p50_ms": percentile(best[1], 50) * 1000,
        "p95_ms": percentile(best[1], 95) * 1000,
        "alerts": best[2],
        "shap_p50_ms": percentile(best[3], 50),
        "shap_p95_ms": percentile(best[3], 95),
    }


def bench_logs(
    folder: Path, messages: list[dict[str, Any]], cache: bool, threads: int
) -> dict[str, Any]:
    pairs = [(m["dataset"], m["line"]) for m in messages]

    def one_pass() -> tuple[float, float, float, float]:
        store = logs.TemplateCache(50_000) if cache else None
        model = logs.load_model({"log": member(folder)}, "log", "model_int8.onnx", threads, store)
        hits0, miss0, model0 = (
            counter("log_cache_hits_total"),
            counter("log_cache_misses_total"),
            counter("log_model_messages_total"),
        )
        started = time.perf_counter()
        for i in range(0, len(pairs), BATCH):
            model.score(pairs[i : i + BATCH])
        elapsed = time.perf_counter() - started
        return (
            elapsed,
            counter("log_cache_hits_total") - hits0,
            counter("log_cache_misses_total") - miss0,
            counter("log_model_messages_total") - model0,
        )

    one_pass()  # warm-up: loads and runs everything once; every timed pass starts cold
    runs = [one_pass() for _ in range(PASSES)]
    elapsed, hits, misses, reached = sorted(runs)[PASSES // 2]
    unique = len({logs.message_key(logmask.normalize(d, line)) for d, line in pairs})
    return {
        "lines": len(pairs),
        "lines_per_s": len(pairs) / elapsed,
        "hit_rate": hits / (hits + misses) if hits + misses else None,
        "unique": unique,
        "reached_model": int(reached),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bundles", type=Path, required=True)
    args = parser.parse_args(argv)
    threads = int(os.environ.get("ORT_INTRA_OP_THREADS", "2"))
    folders = {name: args.bundles / name for name in ("flow-clf", "flow-ae", "log-clf")}
    members = {"clf": member(folders["flow-clf"]), "ae": member(folders["flow-ae"])}
    models = flows.load_models(members, "clf", "ae", threads)

    flow_messages, log_messages = load_flow_messages(), load_log_messages()
    flow_result = bench_flows(models, flow_messages)
    with_cache = bench_logs(folders["log-clf"], log_messages, True, threads)
    without_cache = bench_logs(folders["log-clf"], log_messages, False, threads)

    manifests = {n: bundle.load_manifest(f) for n, f in folders.items()}
    stand_in = any(m["dry_run"] for m in manifests.values())
    size_mb = (folders["log-clf"] / "model_int8.onnx").stat().st_size / 1e6
    command = f"uv run python -m eval.scoring.bench --bundles {args.bundles.as_posix()}"
    lines = [
        "# Scoring throughput",
        "",
        "Generated by `eval/scoring/bench.py`; do not edit by hand.",
        "",
        f"- Command: `{command}`",
        f"- Run: {datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}, in process (no Kafka), "
        f"batches of {BATCH}, one warm-up pass then the median of {PASSES} timed passes",
        f"- Machine: `{platform.processor()}`, {os.cpu_count()} logical CPUs, "
        f"`ORT_INTRA_OP_THREADS={threads}`, onnxruntime {version('onnxruntime')}",
        f"- Input: the first {flow_result['events']} flows and {with_cache['lines']} BGL lines of "
        "the `make replay-hour` hour",
        "- Models: "
        + ", ".join(
            f"{n}@{m['version_tag']} (dry_run={m['dry_run']})" for n, m in manifests.items()
        ),
        f"- `model_int8.onnx`: {size_mb:.1f} MB",
        "",
    ]
    if stand_in:
        lines += [f"> {STAND_IN_FLOW}", ""]
        if size_mb < REAL_SIZE_MB:
            lines += [
                f"> The stand-in log model's int8 file is {size_mb:.1f} MB, far below the tens of "
                "MB of the real DistilBERT, so **log latency and throughput are not "
                "representative either**, and its scores are not.",
                "",
            ]
        else:
            lines += [
                "> The stand-in log model is the full DistilBERT architecture fine-tuned for a few "
                "steps: its **latency is representative and its scores are not**.",
                "",
            ]
    f = flow_result
    speedup = with_cache["lines_per_s"] / without_cache["lines_per_s"]
    lines += [
        "## Flows",
        "",
        "| Events | Events/s | Inference p50 / p95 per batch (ms) | Alerts | SHAP ms per alerted "
        "row p50 / p95 |",
        "|---:|---:|---:|---:|---:|",
        f"| {f['events']} | {f['events_per_s']:.0f} | {f['p50_ms']:.2f} / {f['p95_ms']:.2f} | "
        f"{f['alerts']} | {f['shap_p50_ms']:.2f} / {f['shap_p95_ms']:.2f} |",
        "",
        "Events/s covers feature building, both ONNX models and SHAP for the alerted rows (at most "
        "32 per batch), without Kafka or Redis.",
        "",
        "## Logs: template cache on and off",
        "",
        "Each timed pass starts with an empty cache, like a fresh process.",
        "",
        "| Cache | Lines/s | Hit rate | Unique messages | Lines that reached the model |",
        "|---|---:|---:|---:|---:|",
        *(
            f"| {name} | {r['lines_per_s']:.0f} | "
            f"{'n/a' if r['hit_rate'] is None else format(r['hit_rate'], '.1%')} | {r['unique']} | "
            f"{r['reached_model']} |"
            for name, r in (("on", with_cache), ("off", without_cache))
        ),
        "",
        f"Speed-up with the cache: {speedup:.1f}x. With the cache off, lines are still "
        "deduplicated inside a batch.",
        "",
    ]
    text = "\n".join(lines)
    REPORT.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
