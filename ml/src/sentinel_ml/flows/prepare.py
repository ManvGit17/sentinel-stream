"""Read the five CIC-IDS2017 CSVs, deduplicate, and split per (day, class) in time order.

python -m sentinel_ml.flows.prepare
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

import polars as pl
from replayer.sources import cic_columns as cic

from sentinel_ml import config
from sentinel_ml.flows import labels

log = logging.getLogger("flows.prepare")

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")
SPLITS = ("train", "val", "test")

# `attempted_category` comes from the labelling, so it leaks the answer (ADR 0010).
EXCLUDED = frozenset({"attempted_category"})
FEATURE_SOURCES: dict[str, str] = {
    **{column: name for column, name in cic.COLUMN_MAP.items() if name not in EXCLUDED},
    cic.DST_PORT: "dst_port",
    cic.PROTOCOL: "protocol",
}
FEATURES: tuple[str, ...] = tuple(FEATURE_SOURCES.values())

DRY_FRACTION = 0.01
DRY_MIN_ROWS = 30


def read_day(path: Path, day: str) -> pl.DataFrame:
    """One day's flows: features as Float32 (what the models see), class, day, time order keys."""
    features = [
        pl.col(column).cast(pl.Float32, strict=False).alias(name)
        for column, name in FEATURE_SOURCES.items()
    ]
    frame = (
        pl.scan_csv(path, infer_schema=False)
        .with_row_index("row")
        .select(
            "row",
            pl.col(cic.TIMESTAMP).str.to_datetime(cic.TIMESTAMP_FORMAT, time_unit="us").alias("ts"),
            pl.col(cic.LABEL).alias("label"),
            *features,
        )
        .collect()
    )
    mapping = {label: labels.to_class(label) for label in frame["label"].unique().to_list()}
    return frame.with_columns(
        pl.col("label").replace_strict(mapping).alias("class"),
        pl.lit(day).alias("day"),
        # Infinity and NaN both become NaN.
        *(
            pl.when(pl.col(name).is_finite()).then(pl.col(name)).otherwise(float("nan")).alias(name)
            for name in FEATURES
        ),
    ).drop("label")


def dedupe(frame: pl.DataFrame) -> pl.DataFrame:
    """Drop exact duplicates over (features + class), keeping the first in time order."""
    return frame.sort("ts", "day", "row").unique(
        subset=[*FEATURES, "class"], keep="first", maintain_order=True
    )


def temporal_split(frame: pl.DataFrame) -> pl.DataFrame:
    """Add a `split` column: first 60% of each (day, class) train, next 20% val, last 20% test."""
    group = ["day", "class"]
    ordered = frame.sort(*group, "ts", "row").with_columns(
        pl.int_range(pl.len()).over(group).alias("_rank"),
        pl.len().over(group).alias("_size"),
    )
    split = (
        pl.when(pl.col("class").is_in(sorted(labels.RARE_CLASSES)))
        .then(pl.lit("test"))
        # Integer arithmetic: floor(0.6 n) and floor(0.8 n) without float rounding.
        .when(pl.col("_rank") < pl.col("_size") * 6 // 10)
        .then(pl.lit("train"))
        .when(pl.col("_rank") < pl.col("_size") * 8 // 10)
        .then(pl.lit("val"))
        .otherwise(pl.lit("test"))
    )
    return ordered.with_columns(split.alias("split")).drop("_rank", "_size")


def dry_sample(frame: pl.DataFrame, group: list[str]) -> pl.DataFrame:
    """1% of each group, at least DRY_MIN_ROWS where the group has that many."""
    size = pl.len().over(group)
    wanted = pl.max_horizontal((size * DRY_FRACTION).ceil(), pl.lit(DRY_MIN_ROWS))
    order = pl.int_range(pl.len()).shuffle(seed=config.SEED).over(group)
    return frame.filter(order < wanted)


def constant_features(train: pl.DataFrame) -> list[str]:
    """Features with a single value (NaN counts as a value) across the train split."""
    return [name for name in FEATURES if train[name].n_unique() <= 1]


def prepare(raw: Path, out: Path, dry: bool) -> dict[str, Any]:
    paths = {day: raw / "cicids2017" / f"{day}.csv" for day in DAYS}
    missing = [str(path) for path in paths.values() if not path.is_file()]
    if missing:
        raise SystemExit(f"missing CSVs (run `make data`): {', '.join(missing)}")

    frames = []
    for day, path in paths.items():
        log.info("reading %s", path)
        frames.append(read_day(path, day))
    full = pl.concat(frames)
    rows_read = full.height
    by_day = full.group_by("day", "class").len().sort("day", "class").to_dicts()
    deduped = dedupe(full)
    after = deduped.height
    log.info("rows: %d read, %d duplicates dropped", rows_read, rows_read - after)
    split = temporal_split(deduped)
    # Chosen on the full train split even in a dry run, so dry-run models have the real inputs.
    dropped = constant_features(split.filter(pl.col("split") == "train"))
    kept = [name for name in FEATURES if name not in dropped]
    if dry:
        split = temporal_split(dry_sample(deduped, ["day", "class"]))
    train = split.filter(pl.col("split") == "train")

    out.mkdir(parents=True, exist_ok=True)
    columns = [*kept, "class", "day", "ts", "row"]
    for name in SPLITS:
        part = split.filter(pl.col("split") == name).sort("ts", "day", "row")
        part.select(columns).write_parquet(out / f"{name}.parquet")

    stats = {
        "dry_run": dry,
        "rows_read": rows_read,
        "duplicates_dropped": rows_read - after,
        "rows_after_dedupe": after,
        "rows_used": split.height,
        "class_rows_by_day_before_dedupe": by_day,
        "split_rows": split.group_by("split", "class").len().sort("split", "class").to_dicts(),
        "features": kept,
        "constant_features_dropped": dropped,
        "train_nan_cells": int(sum(train[name].is_nan().sum() for name in kept)),
    }
    (out / "flows_stats.json").write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    log.info("wrote %s (%d features, dropped %s)", out, len(kept), dropped)
    return stats


def main() -> int:
    config.setup_logging()
    config.set_seeds()
    prepare(config.raw_dir(), config.data_dir() / "flows", config.dry_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
