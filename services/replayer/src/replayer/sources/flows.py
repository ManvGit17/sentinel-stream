"""Read CIC-IDS2017 flow CSVs for one time window, oldest first."""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import polars as pl

from replayer.sources import cic_columns as cic

_FILE = "_file"
_ROW = "_row"
_TS = "_ts"


@dataclass(frozen=True)
class FlowRecord:
    dataset: str  # "cic:<file name>", part of the event id
    row_index: int  # row in that file, so it does not depend on the window
    orig_ts: datetime
    src_ip: str
    src_port: int
    dst_ip: str
    dst_port: int
    protocol: int
    features: dict[str, float | None]
    gt_label: str | None


def read_flows(paths: Sequence[Path], start: datetime, end: datetime) -> Iterator[FlowRecord]:
    """Flows with start <= timestamp < end, sorted by timestamp."""
    # Compared as naive UTC: polars needs the tzdata package on Windows for zoned values.
    low, high = (moment.astimezone(UTC).replace(tzinfo=None) for moment in (start, end))
    frames = [
        # Everything is read as text; only the wanted columns are cast, below.
        pl.scan_csv(path, infer_schema=False)
        .with_row_index(_ROW)
        .with_columns(
            pl.lit(number).alias(_FILE),
            pl.col(cic.TIMESTAMP).str.to_datetime(cic.TIMESTAMP_FORMAT, time_unit="us").alias(_TS),
        )
        .filter((pl.col(_TS) >= low) & (pl.col(_TS) < high))
        for number, path in enumerate(paths)
    ]
    table = (
        pl.concat(frames)
        .with_columns(
            pl.col(cic.SRC_PORT, cic.DST_PORT, cic.PROTOCOL).cast(pl.Int64),
            pl.col(*cic.COLUMN_MAP).cast(pl.Float64, strict=False),
        )
        .sort(_TS, _FILE, _ROW)
        .collect()
    )
    names = [f"cic:{path.name}" for path in paths]
    for row in table.iter_rows(named=True):
        label: str | None = row[cic.LABEL]
        yield FlowRecord(
            dataset=names[row[_FILE]],
            row_index=row[_ROW],
            orig_ts=row[_TS].replace(tzinfo=cic.TIMEZONE),
            src_ip=row[cic.SRC_IP],
            src_port=row[cic.SRC_PORT],
            dst_ip=row[cic.DST_IP],
            dst_port=row[cic.DST_PORT],
            protocol=row[cic.PROTOCOL],
            features={
                feature: value
                if (value := row[column]) is not None and math.isfinite(value)
                else None
                for column, feature in cic.COLUMN_MAP.items()
            },
            gt_label=label.removesuffix(cic.ATTEMPTED_SUFFIX) if label else None,
        )
