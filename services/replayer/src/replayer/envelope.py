"""Build contract messages for raw.flows and raw.logs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from replayer.keys import flow_id, log_key
from replayer.sources.flows import FlowRecord
from replayer.sources.logs import LogRecord

SCHEMA_VERSION = "1.0"
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "urn:sentinelstream:replayer")


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def event_id(run_id: str, dataset: str, row_index: int) -> str:
    """Stable per run, so replaying a run again produces duplicates that ClickHouse collapses."""
    return str(uuid.uuid5(NAMESPACE, f"{run_id}:{dataset}:{row_index}"))


def flow_message(record: FlowRecord, run_id: str, ts: datetime) -> dict[str, Any]:
    return {
        "event_id": event_id(run_id, record.dataset, record.row_index),
        "ts": iso_utc(ts),
        "source": "replayer.flows",
        "schema_version": SCHEMA_VERSION,
        "flow_id": flow_id(
            record.src_ip, record.src_port, record.dst_ip, record.dst_port, record.protocol
        ),
        "orig_ts": iso_utc(record.orig_ts),
        "src_ip": record.src_ip,
        "src_port": record.src_port,
        "dst_ip": record.dst_ip,
        "dst_port": record.dst_port,
        "protocol": record.protocol,
        "features": record.features,
        "gt_label": record.gt_label,
    }


def log_message(record: LogRecord, run_id: str, ts: datetime) -> dict[str, Any]:
    return {
        "event_id": event_id(run_id, record.dataset, record.row_index),
        "ts": iso_utc(ts),
        "source": "replayer.logs",
        "schema_version": SCHEMA_VERSION,
        "log_key": log_key(record.host, record.line),
        "dataset": record.dataset,
        "host": record.host,
        "line": record.line,
        "orig_ts": iso_utc(record.orig_ts),
        "gt_label": record.gt_label,
    }
