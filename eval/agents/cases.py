"""The labelled cases: loading, checking, and turning one into an incident and database rows."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sentinel_common.contracts import validator

from eval.agents import common

CASES = common.HERE / "cases.jsonl"
ATTACK_MAP = common.HERE.parents[1] / "services/correlator/src/main/resources/attack-map.json"
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "sentinelstream/agent-eval")
SEVERITIES = ("low", "medium", "high", "critical")
CATEGORIES = ("malicious", "suspicious", "benign")
TECHNIQUE_CHARS = frozenset("T0123456789.")

ALERT_COLUMNS = [
    "event_id", "ts", "source", "schema_version", "source_event_id", "kind", "src_ip", "dst_ip",
    "host", "score", "anomaly_score", "label", "model_version", "top_features",
]  # fmt: skip
FLOW_COLUMNS = [
    "event_id", "ts", "source", "schema_version", "flow_id", "orig_ts", "src_ip", "src_port",
    "dst_ip", "dst_port", "protocol", "features",
]  # fmt: skip
LOG_COLUMNS = [
    "event_id", "ts", "source", "schema_version", "log_key", "dataset", "host", "line",
]  # fmt: skip


def load_cases() -> list[dict[str, Any]]:
    with CASES.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def cases_sha256() -> str:
    """Of what decides the results: verification marks and notes are left out."""
    keep = [
        {k: v for k, v in c.items() if k not in ("verified", "verified_note")} for c in load_cases()
    ]
    text = json.dumps(keep, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def attack_map() -> dict[str, dict[str, Any]]:
    value: dict[str, dict[str, Any]] = json.loads(ATTACK_MAP.read_text(encoding="utf-8"))
    return value


def check_cases(cases: Sequence[Mapping[str, Any]]) -> list[str]:
    """What is wrong with the cases; empty when they can be run."""
    labels = attack_map()
    errors: list[str] = []
    ids = [c["id"] for c in cases]
    if len(set(ids)) != len(ids):
        errors.append("case ids repeat")
    for case in cases:
        name = case["id"]
        expected = case["expected"]
        if case["category"] not in CATEGORIES or expected["verdict"] != case["category"]:
            errors.append(f"{name}: category and expected verdict disagree")
        if expected["severity"] not in SEVERITIES:
            errors.append(f"{name}: unknown severity")
        for technique in expected["techniques"]:
            if not (technique.startswith("T") and set(technique) <= TECHNIQUE_CHARS):
                errors.append(f"{name}: not a technique id: {technique}")
        for alert in case["alerts"]:
            if f"{alert['kind']}:{alert['label']}" not in labels:
                errors.append(f"{name}: the scorers cannot emit {alert['kind']}:{alert['label']}")
        if not case["alerts"] or sum(a["count"] for a in case["alerts"]) > 500:
            errors.append(f"{name}: needs 1 to 500 alerts")
        if not isinstance(case["verified"], bool) or not case["label_rule"]:
            errors.append(f"{name}: needs a boolean verified flag and a label rule")
    return errors


def severity_of(alerts: Sequence[Mapping[str, Any]]) -> str:
    """The correlator's rule (ADR 0021): highest base, +1 for two tactics, +1 for 100 alerts."""
    entries = [attack_map()[f"{a['kind']}:{a['label']}"] for a in alerts]
    level = max(SEVERITIES.index(e["severity"]) for e in entries)
    level += len({t for e in entries for t in e["tactics"]}) >= 2
    level += sum(a["count"] for a in alerts) >= 100
    return SEVERITIES[min(level, len(SEVERITIES) - 1)]


def stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _id(case: str, what: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{case}:{what}"))


@dataclass(frozen=True)
class CaseData:
    incident: dict[str, Any]
    alerts: list[list[Any]] = field(default_factory=list)
    flows: list[list[Any]] = field(default_factory=list)
    logs: list[list[Any]] = field(default_factory=list)


def build(case: Mapping[str, Any], start: datetime) -> CaseData:
    """The incident the correlator would emit and the rows behind it, timed before `start`."""
    name = case["id"]
    end = start - timedelta(seconds=60)
    longest = max(a["spread_s"] for a in case["alerts"])
    begin = end - timedelta(seconds=longest)
    alerts: list[list[Any]] = []
    number = 0
    for alert in case["alerts"]:
        sources = alert.get("src_ips") or [alert.get("src_ip")]
        for i in range(alert["count"]):
            ts = begin + timedelta(seconds=alert["spread_s"] * i / max(alert["count"], 1))
            alerts.append(
                [
                    _id(name, str(number)),
                    ts,
                    "scorer",
                    "1.0",
                    _id(name, f"source:{number}"),
                    alert["kind"],
                    sources[i % len(sources)],
                    alert.get("dst_ip"),
                    alert.get("host"),
                    alert["score"],
                    None,
                    alert["label"],
                    f"{alert['kind']}-clf@1",
                    "[]",
                ]
            )
            number += 1
    flows: list[list[Any]] = []
    for group, flow in enumerate(case["context_flows"]):
        for i in range(flow["count"]):
            ts = begin + timedelta(seconds=flow["spread_s"] * i / max(flow["count"], 1))
            key = f"flow:{group}:{i}"
            flows.append(
                [
                    _id(name, key),
                    ts,
                    "sensor.flows",
                    "1.0",
                    _id(name, f"{key}:id"),
                    ts,
                    flow["src_ip"],
                    40000 + i % 20000,
                    flow["dst_ip"],
                    flow["dst_port"],
                    flow["protocol"],
                    flow.get("features", {}),
                ]
            )
    logs = [
        [
            _id(name, f"log:{i}"),
            begin + timedelta(seconds=line["offset_s"]),
            "sensor.logs",
            "1.0",
            line["host"],
            line["dataset"],
            line["host"],
            line["line"],
        ]
        for i, line in enumerate(case["context_logs"])
    ]
    entries = [attack_map()[f"{a['kind']}:{a['label']}"] for a in case["alerts"]]
    counts: dict[str, int] = {}
    for alert in case["alerts"]:
        counts[alert["label"]] = counts.get(alert["label"], 0) + alert["count"]
    incident = {
        "event_id": _id(name, "event"),
        "ts": stamp(start),
        "source": "correlator",
        "schema_version": "1.1",
        "incident_id": _id(name, "incident"),
        "correlation_key": case["correlation_key"],
        "first_seen": stamp(begin),
        "last_seen": stamp(max(row[1] for row in alerts)),
        "alert_count": len(alerts),
        "alert_ids": [row[0] for row in alerts],
        "counts_by_label": counts,
        "severity": severity_of(case["alerts"]),
        "tactics": sorted({t for e in entries for t in e["tactics"]}),
        "techniques": sorted({t for e in entries for t in e["techniques"]}),
        "emit_reason": "window_closed",
        "revision": 1,
    }
    validator("incidents.open").validate(incident)
    return CaseData(incident, alerts, flows, logs)
