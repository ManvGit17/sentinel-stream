"""ONNX Runtime CPU latency. These are observations of one laptop, not benchmarks."""

from __future__ import annotations

import os
import platform
import time
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort

WARMUP = 20
TIMED = 200


def cpu() -> str:
    return f"{platform.processor() or platform.machine()}, {os.cpu_count()} logical CPUs"


def measure(onnx_path: Path, feeds: dict[str, np.ndarray[Any, Any]]) -> dict[str, float]:
    """p50 and p95 milliseconds per batch, onnxruntime's default thread count."""
    session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    for _ in range(WARMUP):
        session.run(None, feeds)
    times = []
    for _ in range(TIMED):
        start = time.perf_counter()
        session.run(None, feeds)
        times.append((time.perf_counter() - start) * 1000)
    return {"p50_ms": float(np.percentile(times, 50)), "p95_ms": float(np.percentile(times, 95))}
