"""Build alerts.scored messages (contract schema_version 1.0)."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from typing import Any

# Fixed, so the same (raw event, model) always gives the same alert id on every replica and rerun.
NAMESPACE = uuid.UUID("5f0c1c4e-6a52-4c2f-9d6e-3b1f7a6f0c11")
SCHEMA_VERSION = "1.0"
TOPIC = "alerts.scored"


@dataclass(frozen=True)
class Alert:
    key: str
    body: dict[str, Any]
    headers: tuple[tuple[str, bytes], ...] = ()

    @property
    def event_id(self) -> str:
        return str(self.body["event_id"])


def alert_event_id(source_event_id: str, model_version: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{source_event_id}|{model_version}"))


def alert_key(src_ip: str | None, host: str | None) -> str:
    """The Kafka key: the source IP, or the host when there is none."""
    key = src_ip or host
    if not key:
        raise ValueError("an alert needs a src_ip or a host")
    return key


def finite_or_none(value: float) -> float | None:
    return float(value) if math.isfinite(value) else None


def build_alert(
    *,
    source: str,
    kind: str,
    raw: dict[str, Any],
    src_ip: str | None,
    dst_ip: str | None,
    host: str | None,
    score: float,
    anomaly_score: float | None,
    label: str,
    model_version: str,
    top_features: list[dict[str, Any]],
    headers: tuple[tuple[str, bytes], ...] = (),
) -> Alert:
    body = {
        "event_id": alert_event_id(raw["event_id"], model_version),
        "ts": raw["ts"],  # the raw event's replay-clock time: the correlator windows on it
        "source": source,
        "schema_version": SCHEMA_VERSION,
        "source_event_id": raw["event_id"],
        "kind": kind,
        "src_ip": src_ip,
        "dst_ip": dst_ip,
        "host": host,
        "score": min(1.0, max(0.0, score)),
        "anomaly_score": None if anomaly_score is None else finite_or_none(anomaly_score),
        "label": label,
        "model_version": model_version,
        "top_features": top_features,
    }
    return Alert(alert_key(src_ip, host), body, headers)
