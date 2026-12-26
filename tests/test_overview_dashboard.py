"""The hand-written dashboards parse, use the provisioned datasource and name real metrics."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DASHBOARDS = ROOT / "infra" / "grafana" / "dashboards"
DEFINED = re.compile(r"(Counter|Gauge|Histogram)\(\s*\"([a-z_]+)\"")
FUNCTIONS = {
    "histogram_quantile", "sum", "rate", "increase", "max", "by", "le", "scorer", "topic",
    "outcome", "role", "status", "direction",
}  # fmt: skip


def exposed() -> set[str]:
    """The series names Prometheus sees, from the metric definitions in the Python services."""
    names: set[str] = set()
    for path in (ROOT / "services").glob("*/src/**/*.py"):
        for kind, name in DEFINED.findall(path.read_text(encoding="utf-8")):
            if kind == "Counter":
                names.add(name.removesuffix("_total") + "_total")
            elif kind == "Histogram":
                names |= {f"{name}_bucket", f"{name}_sum", f"{name}_count"}
            else:
                names.add(name)
    return names


def used(expression: str) -> set[str]:
    bare = re.sub(r"\{[^}]*\}|\[[^\]]*\]", "", expression)
    return set(re.findall(r"[a-z][a-z_]+", bare)) - FUNCTIONS


@pytest.fixture
def overview() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((DASHBOARDS / "overview.json").read_text("utf-8"))
    return loaded


def test_every_metric_exists(overview: dict[str, Any]) -> None:
    known = exposed()
    for panel in overview["panels"]:
        for target in panel["targets"]:
            names = used(target["expr"])
            assert names, panel["title"]
            assert names <= known, f"{panel['title']}: {names - known}"


def test_panels_use_the_provisioned_datasource(overview: dict[str, Any]) -> None:
    provisioned = ROOT / "infra/grafana/provisioning/datasources/prometheus.yml"
    uids = {d["uid"] for d in yaml.safe_load(provisioned.read_text("utf-8"))["datasources"]}
    for panel in overview["panels"]:
        assert panel["datasource"]["uid"] in uids
        assert all(t["datasource"]["uid"] in uids for t in panel["targets"])


def test_ids_titles_and_places_are_unique(overview: dict[str, Any]) -> None:
    panels = overview["panels"]
    for values in (
        [p["id"] for p in panels],
        [p["title"] for p in panels],
        [(p["gridPos"]["x"], p["gridPos"]["y"]) for p in panels],
    ):
        assert len(set(values)) == len(values)
    uids = [json.loads(p.read_text("utf-8"))["uid"] for p in DASHBOARDS.glob("*.json")]
    assert len(set(uids)) == len(uids)
