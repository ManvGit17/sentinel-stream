"""Samples the flow scorer while a load run is on, to explain its speed (docs/adr/0039).

  uv run python -m eval.load.variance_probe --out eval/load/variance/run-1.json

Start it, then `make load ARGS=--smoke` in another shell. It samples while the replayer is up and
stops when the replayer ends: the scorer's own timings (per batch, from /metrics), cgroup CPU
throttling, and `docker stats` for every container. Stand-in models: not a result.
"""

from __future__ import annotations

import argparse
import itertools
import json
import subprocess
import sys
import tempfile
import time
import urllib.error
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eval import stats
from eval.load import load_math
from eval.load.run_load import PATHS, REPLAYER_PORT, command, metrics_page

EVERY_S = 5.0
WAIT_S = 600.0
SERIES: dict[str, tuple[str, dict[str, str]]] = {
    "events": ("scorer_events_total", {"scorer": "flow"}),
    "alerts": ("scorer_alerts_total", {"scorer": "flow"}),
    "batches": ("batch_size_count", {"topic": "raw.flows"}),
    "batch_messages": ("batch_size_sum", {"topic": "raw.flows"}),
    "processing_s": ("processing_seconds_sum", {"topic": "raw.flows"}),
    "handler_s": ("scorer_batch_seconds_sum", {"scorer": "flow"}),
    "onnx_s": ("scorer_inference_seconds_sum", {"scorer": "flow"}),
    "shap_s": ("shap_seconds_sum", {}),
    "shap_batches": ("shap_seconds_count", {}),
    "gc_gen2": ("python_gc_collections_total", {"generation": "2"}),
    "cpu_s": ("process_cpu_seconds_total", {}),
}


HOST_COUNTERS = (
    r"\Processor Information(_Total)\% Processor Performance",  # 100 = the CPU's base clock
    r"\Processor(_Total)\% Processor Time",
)


def replaying() -> bool:
    try:
        metrics_page(REPLAYER_PORT)
    except (urllib.error.URLError, OSError):
        return False
    return True


def read_scorer() -> dict[str, float]:
    page = metrics_page(PATHS["flows"]["port"])
    return {k: load_math.metric_total(page, name, **labels) for k, (name, labels) in SERIES.items()}


def cgroup_cpu() -> dict[str, int]:
    text = command(
        "docker", "compose", "--profile", "app", "exec", "-T", "flow-scorer",
        "cat", "/sys/fs/cgroup/cpu.stat",
    )  # fmt: skip
    return {k: int(v) for k, v in (line.split() for line in text.splitlines())}


def breakdown(first: dict[str, float], last: dict[str, float], seconds: float) -> dict[str, Any]:
    """What the scorer did between two readings, per second and per batch."""
    d = {k: last[k] - first[k] for k in first}
    batches = d["batches"] or 1
    per_batch = {
        "decode and contract check": d["processing_s"] - d["handler_s"],
        "ONNX": d["onnx_s"],
        "SHAP": d["shap_s"],
        "rest of the handler": d["handler_s"] - d["onnx_s"] - d["shap_s"],
        "outside processing (poll, commit)": seconds - d["processing_s"],
    }
    return {
        "seconds": round(seconds, 1),
        "events_per_s": round(d["events"] / seconds, 1),
        "batch_mean": round(d["batch_messages"] / batches, 1),
        "alerts_per_event": round(d["alerts"] / (d["events"] or 1), 4),
        "share_of_batches_with_shap": round(d["shap_batches"] / batches, 3),
        "cpu_cores": round(d["cpu_s"] / seconds, 2),
        "gc_gen2_collections": int(d["gc_gen2"]),
        "ms_per_batch": {k: round(v * 1000 / batches, 2) for k, v in per_batch.items()},
    }


def host_samples(text: str) -> list[list[float]]:
    """The numbers of typeperf's CSV rows: processor performance % and processor time %."""
    rows = []
    for line in text.splitlines():
        cells = [c.strip().strip('"') for c in line.split(",")]
        try:
            rows.append([round(float(c), 1) for c in cells[1:3]])
        except ValueError:
            continue
    return [r for r in rows if len(r) == 2]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sample the flow scorer during a load run.")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    deadline = time.monotonic() + WAIT_S
    while not replaying():
        if time.monotonic() > deadline:
            raise SystemExit("no replayer started")
        time.sleep(1)
    throttle_before = cgroup_cpu()
    host_file = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")  # noqa: SIM115
    host = (
        subprocess.Popen(["typeperf", *HOST_COUNTERS, "-si", "5"], stdout=host_file)
        if sys.platform == "win32"
        else None
    )
    readings: list[tuple[float, dict[str, float]]] = []
    containers = []
    while replaying():
        began = time.monotonic()
        readings.append((began, read_scorer()))
        containers.append({r["name"]: r["cpu_percent"] for r in stats.sample()})
        time.sleep(max(0.0, EVERY_S - (time.monotonic() - began)))
    throttle_after = cgroup_cpu()
    if host:
        host.terminate()
        host.wait(timeout=10)
    host_file.seek(0)
    host_rows = host_samples(host_file.read())
    host_file.close()
    if len(readings) < 3:
        raise SystemExit("the replayer ended before enough samples were taken")
    names = sorted({n for c in containers for n in c})
    result = {
        "note": "stand-in models: not a result",
        "overall": breakdown(readings[0][1], readings[-1][1], readings[-1][0] - readings[0][0]),
        "intervals": [
            breakdown(a, b, t1 - t0) for (t0, a), (t1, b) in itertools.pairwise(readings)
        ],
        "host_performance_and_busy_percent": host_rows,
        "throttled_periods": throttle_after["nr_throttled"] - throttle_before["nr_throttled"],
        "container_cpu_percent": {
            n: {
                "mean": round(sum(c.get(n, 0.0) for c in containers) / len(containers), 1),
                "max": max(c.get(n, 0.0) for c in containers),
            }
            for n in names
        },
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(result["overall"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
