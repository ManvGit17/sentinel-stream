"""Normalise BGL lines, split them by time and aggregate to unique messages with counts.

python -m sentinel_ml.logs.prepare
"""

from __future__ import annotations

import json
import logging
import math
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import polars as pl
from sentinel_common.logmask import mask, strip_header

from sentinel_ml import config

log = logging.getLogger("logs.prepare")

BASE_MODEL = "distilbert/distilbert-base-uncased"
BASE_REVISION = "12040accade4e8a0f71eabdb258fecc2e7e948be"
SPLITS = ("train", "val", "test")
DRY_EVERY = 100  # a dry run reads every 100th line


def parse_bgl(lines: Iterable[str]) -> Iterator[tuple[int, str, int]]:
    """(unix seconds, message body, label) per line; label 1 = anomaly. Bad lines are skipped."""
    for raw in lines:
        line = raw.rstrip("\r\n")
        label, _, rest = line.partition(" ")
        seconds, _, _ = rest.partition(" ")
        if not seconds.isdigit():
            continue
        yield int(seconds), strip_header("BGL", rest), int(label != "-")


def split_bounds(seconds: list[int]) -> tuple[int, int]:
    """Timestamps where val and test start: 60% and 80% of the lines in time order."""
    ordered = sorted(seconds)
    return ordered[len(ordered) * 6 // 10], ordered[len(ordered) * 8 // 10]


def aggregate(
    rows: Iterable[tuple[str, str, int]],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """(split, message, label) rows to one row per (split, message, label) with a count.

    A message seen with both labels inside one split is dropped. Returns (per split rows,
    {"messages": n, "lines": n} dropped).
    """
    counts = Counter(rows)
    conflicts = {
        (split, message)
        for split, message, label in counts
        if label == 1 and (split, message, 0) in counts
    }
    out: dict[str, list[dict[str, Any]]] = {name: [] for name in SPLITS}
    dropped_lines = 0
    for (split, message, label), count in counts.items():
        if (split, message) in conflicts:
            dropped_lines += count
        else:
            out[split].append({"message": message, "label": label, "count": count})
    for part in out.values():
        part.sort(key=lambda row: (-row["count"], row["message"], row["label"]))
    return out, {"messages": len(conflicts), "lines": dropped_lines}


def max_length_for(lengths: list[int]) -> tuple[int, int]:
    """(p99 token length, chosen max_length): 64 if the p99 fits in it, else 128."""
    ordered = sorted(lengths)
    p99 = ordered[max(0, math.ceil(0.99 * len(ordered)) - 1)]
    return p99, 64 if p99 <= 64 else 128


def token_lengths(messages: list[str]) -> list[int]:
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL, revision=BASE_REVISION)
    encoded = tokenizer(messages, truncation=False, padding=False)["input_ids"]
    return [len(ids) for ids in encoded]


def read_masked(path: Path, every: int) -> tuple[list[int], list[str], list[int]]:
    """Column lists (seconds, masked message, label). Masking is cached per distinct body."""
    cache: dict[str, str] = {}
    seconds: list[int] = []
    messages: list[str] = []
    line_labels: list[int] = []
    with path.open(encoding="utf-8", errors="replace", newline="\n") as handle:
        sampled = (line for number, line in enumerate(handle) if number % every == 0)
        for moment, body, label in parse_bgl(sampled):
            message = cache.get(body)
            if message is None:
                message = cache[body] = mask(body)
            seconds.append(moment)
            messages.append(message)
            line_labels.append(label)
    return seconds, messages, line_labels


def prepare(raw: Path, out: Path, dry: bool) -> dict[str, Any]:
    path = raw / "loghub" / "bgl" / "BGL.log"
    if not path.is_file():
        raise SystemExit(f"missing {path} (run `make data`)")
    log.info("reading %s", path)
    seconds, messages, line_labels = read_masked(path, DRY_EVERY if dry else 1)
    val_start, test_start = split_bounds(seconds)
    splits = ("train" if s < val_start else "val" if s < test_start else "test" for s in seconds)
    parts, conflicts = aggregate(zip(splits, messages, line_labels, strict=True))

    out.mkdir(parents=True, exist_ok=True)
    schema = {"message": pl.String, "label": pl.Int8, "count": pl.Int64}
    for name in SPLITS:
        pl.DataFrame(parts[name], schema=schema).write_parquet(out / f"{name}.parquet")

    p99, max_length = max_length_for(token_lengths([row["message"] for row in parts["train"]]))
    seen = {row["message"] for row in parts["train"]}
    unseen = [row for row in parts["test"] if row["message"] not in seen]
    totals = Counter(messages)
    stats = {
        "dry_run": dry,
        "lines": len(seconds),
        "anomaly_lines": sum(line_labels),
        "distinct_messages": len(totals),
        "top_1000_line_coverage": sum(n for _, n in totals.most_common(1000)) / len(seconds),
        "val_start_unix": val_start,
        "test_start_unix": test_start,
        "conflicts_dropped": conflicts,
        "splits": {
            name: {
                "rows": len(rows),
                "lines": sum(row["count"] for row in rows),
                "anomaly_lines": sum(row["count"] for row in rows if row["label"] == 1),
                "anomaly_rows": sum(row["label"] for row in rows),
            }
            for name, rows in parts.items()
        },
        "unseen_test": {
            "messages": len(unseen),
            "lines": sum(row["count"] for row in unseen),
            "anomaly_lines": sum(row["count"] for row in unseen if row["label"] == 1),
        },
        "train_token_p99": p99,
        "max_length": max_length,
    }
    (out / "logs_stats.json").write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    log.info("wrote %s", out)
    return stats


def main() -> int:
    config.setup_logging()
    config.set_seeds()
    prepare(config.raw_dir(), config.data_dir() / "logs", config.dry_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
