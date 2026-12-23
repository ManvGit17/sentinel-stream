"""The Grafana panels of the Scorers dashboard, and the one list both Grafana and the check use.

  uv run python -m eval.scoring.panels      # rewrites infra/grafana/dashboards/scorers.json

`check_scoring` evaluates the same expressions against Prometheus, so a panel that shows nothing
is caught by a script, not by someone looking at a screen.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DASHBOARD = (
    Path(__file__).resolve().parents[2] / "infra" / "grafana" / "dashboards" / "scorers.json"
)
UID = "sentinelstream-scorers"
HIT_RATE = "sum(rate(log_cache_hits_total[1m]))"
MISS_RATE = "sum(rate(log_cache_misses_total[1m]))"


@dataclass(frozen=True)
class Panel:
    title: str
    expr: str
    kind: str = "timeseries"
    unit: str = "none"
    legend: str = "{{scorer}}"
    may_be_empty: bool = False


def _quantile(q: str, metric: str) -> str:
    return f"histogram_quantile({q}, sum by (le, scorer) (rate({metric}_bucket[1m])))"


PANELS: tuple[Panel, ...] = (
    Panel("Throughput (events/s)", "sum by (scorer) (rate(scorer_events_total[1m]))", unit="ops"),
    Panel(
        "Alerts/s by label",
        "sum by (scorer, label) (rate(scorer_alerts_total[1m]))",
        unit="ops",
        legend="{{scorer}} {{label}}",
    ),
    Panel("Inference p50 per batch", _quantile("0.5", "scorer_inference_seconds"), unit="s"),
    Panel("Inference p95 per batch", _quantile("0.95", "scorer_inference_seconds"), unit="s"),
    Panel("Event lag p95 (publish - ts)", _quantile("0.95", "scorer_event_lag_seconds"), unit="s"),
    Panel(
        "Template-cache hit rate",
        f"{HIT_RATE} / ({HIT_RATE} + {MISS_RATE})",
        unit="percentunit",
        legend="hit rate",
    ),
    Panel(
        "DLQ messages/s",
        "sum by (topic) (rate(dlq_total[1m]))",
        unit="ops",
        legend="{{topic}}",
        may_be_empty=True,
    ),
    Panel("Model versions", "model_info == 1", kind="table", legend="{{model}} {{version}}"),
    Panel(
        "Reload failures (15 min)",
        "sum by (model) (increase(model_reload_failures_total[15m]))",
        legend="{{model}}",
        may_be_empty=True,
    ),
)


def for_evaluation(expr: str) -> str:
    """The check runs after the replay ends, so it looks back five minutes instead of one."""
    return expr.replace("[1m]", "[5m]")


def _panel(index: int, panel: Panel) -> dict[str, Any]:
    column, row = index % 2, index // 2
    target: dict[str, Any] = {
        "refId": "A",
        "expr": panel.expr,
        "legendFormat": panel.legend,
        "datasource": {"type": "prometheus", "uid": "prometheus"},
    }
    if panel.kind == "table":
        target["instant"] = True
        target["format"] = "table"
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
        "title": "Scorers",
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
