"""The Grafana panels of the Correlator dashboard, and the one list both Grafana and the check use.

  uv run python -m eval.correlation.panels      # rewrites infra/grafana/dashboards/correlator.json

`check_correlation` evaluates the same expressions against Prometheus, so a panel that shows
nothing is caught by a script, not by someone looking at a screen. The two Kafka Streams client
metrics (process rate, commit latency) are names copied from the live /metrics output of the
correlator (Micrometer, spring-kafka KafkaStreamsMicrometerListener).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DASHBOARD = (
    Path(__file__).resolve().parents[2] / "infra" / "grafana" / "dashboards" / "correlator.json"
)
UID = "sentinelstream-correlator"
STREAMS_PROCESS_RATE = "kafka_stream_thread_process_rate"
STREAMS_COMMIT_LATENCY = "kafka_stream_thread_commit_latency_avg"


@dataclass(frozen=True)
class Panel:
    title: str
    expr: str
    kind: str = "timeseries"
    unit: str = "none"
    legend: str = "{{path}}"
    may_be_empty: bool = False


PANELS: tuple[Panel, ...] = (
    Panel("Alerts in/s by path", "sum by (path) (rate(correlator_alerts_total[1m]))", unit="ops"),
    Panel(
        "Incidents/s by emit reason",
        "sum by (emit_reason) (rate(correlator_incidents_emitted_total[1m]))",
        unit="ops",
        legend="{{emit_reason}}",
    ),
    Panel(
        "Incidents/s by severity",
        "sum by (severity) (rate(correlator_incidents_emitted_total[1m]))",
        unit="ops",
        legend="{{severity}}",
    ),
    Panel("Open sessions by path", "sum by (path) (correlator_open_sessions)"),
    Panel(
        "Duplicate alerts/s",
        "sum by (path) (rate(correlator_duplicate_alerts_total[1m]))",
        unit="ops",
        may_be_empty=True,
    ),
    Panel(
        "Late alerts/s",
        "sum by (path) (rate(correlator_late_alerts_total[1m]))",
        unit="ops",
        may_be_empty=True,
    ),
    Panel(
        "Merges/s",
        "sum(rate(correlator_merges_total[1m]))",
        unit="ops",
        legend="merges",
        may_be_empty=True,
    ),
    Panel(
        "Suppressed emits/s",
        "sum(rate(correlator_suppressed_total[1m]))",
        unit="ops",
        legend="suppressed",
        may_be_empty=True,
    ),
    Panel(
        "Rejected alerts/s (to alerts.scored.dlq)",
        "sum by (reason) (rate(correlator_rejected_alerts_total[1m]))",
        unit="ops",
        legend="{{reason}}",
        may_be_empty=True,
    ),
    Panel(
        "Streams: records processed/s",
        f"sum({STREAMS_PROCESS_RATE})",
        unit="ops",
        legend="process rate",
    ),
    Panel(
        "Streams: commit latency (avg, ms)",
        f"max({STREAMS_COMMIT_LATENCY})",
        unit="ms",
        legend="commit latency",
    ),
)


def for_evaluation(expr: str) -> str:
    """The check runs after the scenario ends, so it looks back five minutes instead of one."""
    return expr.replace("[1m]", "[5m]")


def _panel(index: int, panel: Panel) -> dict[str, Any]:
    column, row = index % 2, index // 2
    target: dict[str, Any] = {
        "refId": "A",
        "expr": panel.expr,
        "legendFormat": panel.legend,
        "datasource": {"type": "prometheus", "uid": "prometheus"},
    }
    return {
        "id": index + 1,
        "type": panel.kind,
        "title": panel.title,
        "datasource": {"type": "prometheus", "uid": "prometheus"},
        "gridPos": {"x": column * 12, "y": row * 8, "w": 12, "h": 8},
        "fieldConfig": {"defaults": {"unit": panel.unit}, "overrides": []},
        "targets": [target],
    }


def dashboard() -> dict[str, Any]:
    return {
        "uid": UID,
        "title": "Correlator",
        "tags": ["sentinelstream"],
        "timezone": "utc",
        "schemaVersion": 39,
        "version": 1,
        "refresh": "10s",
        "time": {"from": "now-30m", "to": "now"},
        "panels": [_panel(i, panel) for i, panel in enumerate(PANELS)],
    }


def render() -> str:
    return json.dumps(dashboard(), indent=2) + "\n"


def main() -> int:
    DASHBOARD.parent.mkdir(parents=True, exist_ok=True)
    DASHBOARD.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {DASHBOARD}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
