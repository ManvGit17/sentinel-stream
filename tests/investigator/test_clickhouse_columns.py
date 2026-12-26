"""Column names are read as the read-only user, and the agent service has no admin password."""

from __future__ import annotations

from typing import Any

import pytest
import yaml
from investigator import clickhouse
from investigator.config import ROOT, Config
from investigator.sqlguard import ALLOWED_TABLES

ENV = {"CLICKHOUSE_AGENT_PASSWORD": "agent-pass", "CLICKHOUSE_DB": "sentinel"}


def fake_client(rows: list[list[str]], seen: list[Config]) -> type:
    class Fake:
        def __init__(self, config: Config) -> None:
            seen.append(config)

        def query(self, sql: str, parameters: dict[str, Any]) -> tuple[list[str], list[list[str]]]:
            assert "system.columns" in sql and parameters["tables"] == list(ALLOWED_TABLES)
            return ["table", "name"], rows

    return Fake


def test_the_columns_come_from_the_read_only_client(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Config] = []
    rows = [[table, "ts"] for table in ALLOWED_TABLES]
    monkeypatch.setattr(clickhouse, "ReadOnlyClickHouse", fake_client(rows, seen))
    found = clickhouse.load_columns(Config.from_env(ENV))
    assert found == {table: {"ts"} for table in ALLOWED_TABLES}
    assert seen[0].clickhouse_password == ""  # nothing else was given to it


def test_a_table_the_user_cannot_read_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [[table, "ts"] for table in ALLOWED_TABLES[1:]]
    monkeypatch.setattr(clickhouse, "ReadOnlyClickHouse", fake_client(rows, []))
    with pytest.raises(RuntimeError, match=f"{ALLOWED_TABLES[0]}.*ch-agent-user"):
        clickhouse.load_columns(Config.from_env(ENV))


def test_neither_compose_nor_the_chart_gives_the_agent_service_the_admin_password() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    environment = compose["services"]["agent-service"]["environment"]
    assert {"CLICKHOUSE_USER", "CLICKHOUSE_PASSWORD"}.isdisjoint(environment)
    template = ROOT / "deploy/helm/sentinelstream/templates/agent-service.yaml"
    text = template.read_text(encoding="utf-8")
    assert '"CLICKHOUSE_PASSWORD"' not in text and '"CLICKHOUSE_USER"' not in text
