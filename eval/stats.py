"""`docker stats` for every container on the host's Docker VM, ours and others' (read only).

Containers of other projects are counted but not named: the reports are public, so each one is
recorded as `other-project-N` (numbered in name order within a sample).
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import threading
import time
from collections.abc import Sequence
from typing import Any

OURS = "sentinelstream-"

UNITS = {"B": 1, "kB": 1000, "KiB": 1024, "MB": 1000**2, "MiB": 1024**2, "GB": 1000**3,
         "GiB": 1024**3}  # fmt: skip


def to_mib(text: str) -> float:
    match = re.fullmatch(r"\s*([\d.]+)\s*([A-Za-z]+)\s*", text)
    if not match or match[2] not in UNITS:
        raise ValueError(f"not a size: {text!r}")
    return float(match[1]) * UNITS[match[2]] / 1024**2


def parse(line: str) -> dict[str, Any]:
    """One row of `docker stats --format '{{json .}}'`."""
    row = json.loads(line)
    return {
        "name": row["Name"],
        "cpu_percent": float(row["CPUPerc"].rstrip("%")),
        "mem_mib": round(to_mib(row["MemUsage"].split("/")[0]), 1),
    }


def sample() -> list[dict[str, Any]]:
    result = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{json .}}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    return anonymise([parse(line) for line in result.stdout.splitlines() if line.strip()])


def anonymise(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace the names of containers that are not SentinelStream's with `other-project-N`."""
    others = sorted({r["name"] for r in rows if not r["name"].startswith(OURS)})
    labels = {name: f"other-project-{i}" for i, name in enumerate(others, 1)}
    return [{**r, "name": labels.get(r["name"], r["name"])} for r in rows]


class Sampler:
    """Samples in a thread until `stop`."""

    def __init__(self, every_s: float = 5.0) -> None:
        self.every_s = every_s
        self.samples: list[tuple[float, list[dict[str, Any]]]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            began = time.monotonic()
            # A missed sample is only a gap.
            with contextlib.suppress(subprocess.SubprocessError, ValueError, KeyError):
                self.samples.append((time.time(), sample()))
            self._stop.wait(max(0.0, self.every_s - (time.monotonic() - began)))

    def start(self) -> Sampler:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=60)


def summarise(
    samples: Sequence[tuple[float, list[dict[str, Any]]]], name: str
) -> dict[str, float] | None:
    """Mean and maximum CPU and memory of one container over the samples."""
    rows = [r for _, batch in samples for r in batch if r["name"] == name]
    if not rows:
        return None
    return {
        "samples": len(rows),
        "cpu_mean": round(sum(r["cpu_percent"] for r in rows) / len(rows), 1),
        "cpu_max": max(r["cpu_percent"] for r in rows),
        "mem_mean_mib": round(sum(r["mem_mib"] for r in rows) / len(rows), 1),
        "mem_max_mib": max(r["mem_mib"] for r in rows),
    }
